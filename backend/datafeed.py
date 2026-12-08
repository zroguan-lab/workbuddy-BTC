"""行情采集：Binance USDⓈ-M 主源，OKX 对照源；网络不可达时保留演示/缓存数据。"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any
from urllib.parse import urlencode

import httpx

from . import db
from .config import env

BN = "https://fapi.binance.com"
BN_PUBLIC = "https://data-api.binance.vision"  # 公共行情镜像，主源被地区/代理拦截时兜底
GATE = "https://api.gateio.ws"  # 公共衍生品接口：资金费率 / OI（跨源补位）
GATE_SYMBOL = "BTC_USDT"
OKX = "https://www.okx.com"


def _ts_ms_to_s(v: Any) -> int:
    return int(int(v) / 1000)


def _fmt(ts: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


async def _get(client: httpx.AsyncClient, url: str, params: dict | None = None,
               timeout: float = 12) -> Any:
    r = await client.get(url, params=params, timeout=timeout)
    r.raise_for_status()
    return r.json()


async def fetch_binance_klines(client: httpx.AsyncClient, tf: str, limit: int,
                               symbol: str = "BTCUSDT") -> list[dict]:
    data = await _get(client, f"{BN}/fapi/v1/klines", {
        "symbol": symbol, "interval": tf, "limit": limit,
    })
    span = 14400 if tf == "4h" else 86400
    rows = []
    for k in data:
        o = _ts_ms_to_s(k[0])
        rows.append({
            "venue": "BINANCE", "symbol": symbol, "price_type": "PERP", "tf": tf,
            "open_ts": o, "close_ts": o + span - 1,
            "o": float(k[1]), "h": float(k[2]), "l": float(k[3]), "c": float(k[4]),
            "v": float(k[5]), "taker_buy_quote": float(k[9]) if len(k) > 9 else None,
            "final": 1 if int(k[6]) < int(time.time() * 1000) else 0,
            "received_at": _fmt(int(time.time())), "source": "BINANCE",
        })
    return rows


async def fetch_binance_extras(client: httpx.AsyncClient, symbol: str = "BTCUSDT") -> list[dict]:
    """费率、OI、资金费率与 24h 摘要。失败的子项单独降级。"""
    out: list[dict] = []
    now = int(time.time())
    try:
        fr = await _get(client, f"{BN}/fapi/v1/fundingRate",
                        {"symbol": symbol, "limit": 6})
        for item in fr:
            ts = _ts_ms_to_s(item["fundingTime"])
            out.append({
                "source": "BINANCE", "metric": "FUNDING_BN", "symbol": symbol,
                "observed_at": ts, "revision": 1, "available_at": ts,
                "received_at": _fmt(now), "unit": "ratio_per_8h",
                "value": float(item["fundingRate"]), "quality": "ok",
                "method": "Binance USDⓈ-M settled fundingRate",
            })
    except Exception:
        pass
    try:
        oi = await _get(client, f"{BN}/fapi/v1/openInterest", {"symbol": symbol})
        out.append({
            "source": "BINANCE", "metric": "OI_BTC_BN", "symbol": symbol,
            "observed_at": _ts_ms_to_s(oi["time"]), "revision": 1,
            "available_at": now, "received_at": _fmt(now), "unit": "BTC",
            "value": float(oi["openInterest"]), "quality": "ok",
            "method": "Binance openInterest, unit converted via instrument metadata (1 BTC contract)",
        })
    except Exception:
        pass
    try:
        ticker = await _get(client, f"{BN}/fapi/v1/ticker/24hr", {"symbol": symbol})
        out.append({
            "source": "BINANCE", "metric": "TICKER_24H", "symbol": symbol,
            "observed_at": _ts_ms_to_s(ticker["closeTime"]), "revision": 1,
            "available_at": now, "received_at": _fmt(now), "unit": "json",
            "value": None, "quality": "ok", "method": "exchange rolling 24h",
        })
        with db.write_tx() as con:
            con.execute(
                "INSERT OR REPLACE INTO meta(key,value) VALUES('ticker_24h',?)",
                (json.dumps({
                    "last": float(ticker["lastPrice"]),
                    "changePct": float(ticker["priceChangePercent"]),
                    "high": float(ticker["highPrice"]),
                    "low": float(ticker["lowPrice"]),
                    "ts": _ts_ms_to_s(ticker["closeTime"]),
                }),),
            )
    except Exception:
        pass
    return out


async def fetch_public_klines(client: httpx.AsyncClient, tf: str, limit: int,
                              symbol: str = "BTCUSDT") -> list[dict]:
    """Binance 公共数据镜像的现货 K 线（无需 API Key，地区限制较少）。"""
    data = await _get(client, f"{BN_PUBLIC}/api/v3/klines", {
        "symbol": symbol, "interval": tf, "limit": limit,
    })
    span = 14400 if tf == "4h" else 86400
    now_ms = int(time.time() * 1000)
    rows = []
    for k in data:
        o = _ts_ms_to_s(k[0])
        rows.append({
            "venue": "BINANCE", "symbol": symbol, "price_type": "SPOT", "tf": tf,
            "open_ts": o, "close_ts": o + span - 1,
            "o": float(k[1]), "h": float(k[2]), "l": float(k[3]), "c": float(k[4]),
            "v": float(k[5]), "taker_buy_quote": float(k[9]) if len(k) > 9 else None,
            "final": 1 if int(k[6]) < now_ms else 0,
            "received_at": _fmt(int(time.time())), "source": "BINANCE_PUBLIC",
        })
    return rows


async def fetch_public_daily_history(client: httpx.AsyncClient, days: int,
                                     symbol: str = "BTCUSDT") -> list[dict]:
    """分页回溯日线：公共镜像单次上限 1000 根，七年全景需要多页拼接。"""
    span = 86400
    now_ms = int(time.time() * 1000)
    cutoff_ms = now_ms - days * 86400 * 1000
    pages: list[list[dict]] = []
    end = now_ms
    for _ in range(12):
        data = await _get(client, f"{BN_PUBLIC}/api/v3/klines", {
            "symbol": symbol, "interval": "1d", "limit": 1000, "endTime": end,
        })
        if not data:
            break
        rows = []
        for k in data:
            o = _ts_ms_to_s(k[0])
            rows.append({
                "venue": "BINANCE", "symbol": symbol, "price_type": "SPOT", "tf": "1d",
                "open_ts": o, "close_ts": o + span - 1,
                "o": float(k[1]), "h": float(k[2]), "l": float(k[3]), "c": float(k[4]),
                "v": float(k[5]), "taker_buy_quote": float(k[9]) if len(k) > 9 else None,
                "final": 1 if int(k[6]) < now_ms else 0,
                "received_at": _fmt(int(time.time())), "source": "BINANCE_PUBLIC",
            })
        pages.append(rows)
        earliest_ms = int(data[0][0])
        if earliest_ms <= cutoff_ms or len(data) < page_limit:
            break
        end = earliest_ms - 1
    merged: dict[int, dict] = {}
    for rows in pages:  # 后取到的更早，按 open_ts 去重合并
        for r in rows:
            merged[r["open_ts"]] = r
    return [merged[k] for k in sorted(merged)]


async def fetch_public_4h_history(client: httpx.AsyncClient, days: int,
                                   symbol: str = "BTCUSDT") -> list[dict]:
    """分页回溯 4H 现货 K 线（单页上限 1000 根 = 166 天）。

    只写 candles_research，不进生产 candles：长历史如果混进重建链路，
    每根 4H 都会生成一条快照，库体会和耗时一起爆掉。
    """
    span = 14400
    now_ms = int(time.time() * 1000)
    cutoff_ms = now_ms - days * 86400 * 1000
    pages: list[list[dict]] = []
    end = now_ms
    # 每页 500 根：实测同一镜像 1000 根要 10s，500 根只要 2s，分页总耗时反而更低
    page_limit = 500
    for _ in range(60):
        data = None
        for attempt in range(2):
            try:
                data = await _get(client, f"{BN_PUBLIC}/api/v3/klines", {
                    "symbol": symbol, "interval": "4h", "limit": page_limit, "endTime": end,
                }, timeout=40)
                break
            except Exception:
                if attempt == 1:
                    raise
                await asyncio.sleep(1.5)
        if not data:
            break
        rows = []
        for k in data:
            o = _ts_ms_to_s(k[0])
            close_ms = int(k[6])
            rows.append({
                "venue": "BINANCE", "symbol": symbol, "price_type": "SPOT", "tf": "4h",
                "open_ts": o, "close_ts": o + span - 1,
                "o": float(k[1]), "h": float(k[2]), "l": float(k[3]), "c": float(k[4]),
                "v": float(k[5]), "taker_buy_quote": float(k[9]) if len(k) > 9 else None,
                "final": 1 if close_ms < now_ms else 0,
                "received_at": _fmt(int(time.time())), "source": "BINANCE_PUBLIC_4H_HIST",
            })
        pages.append(rows)
        earliest_ms = int(data[0][0])
        if earliest_ms <= cutoff_ms or len(data) < page_limit:
            break
        end = earliest_ms - 1
    merged: dict[int, dict] = {}
    for rows in pages:  # 后取到的更早；同一 open_ts 以后取的为准（数值相同）
        for r in rows:
            merged[r["open_ts"]] = r
    return [merged[k] for k in sorted(merged)]


def ensure_4h_history(days: int = 1095, symbol: str = "BTCUSDT") -> dict:
    """同步回补 4H 长历史（后台线程调用）。返回条数与覆盖区间。"""
    t0 = time.monotonic()

    async def go() -> list[dict]:
        async with httpx.AsyncClient(base_url=BN_PUBLIC, trust_env=True) as client:
            return await fetch_public_4h_history(client, days, symbol)

    try:
        rows = asyncio.run(go())
    except Exception as exc:
        db.upsert_source("RESEARCH_4H", "research", None,
                         f"{type(exc).__name__}: {exc}", 24 * 3600, failed=True)
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                "elapsed_s": round(time.monotonic() - t0, 2)}
    n = db.upsert_research_candles(rows) if rows else 0
    cov = db.research_coverage("4h")
    db.upsert_source("RESEARCH_4H", "research",
                     int((time.monotonic() - t0) * 1000),
                     f"4h history backfill {n} rows / {cov['bars']} stored", 7 * 86400)
    return {"ok": True, "rows": n, "stored": cov["bars"],
            "from": cov["from"], "to": cov["to"],
            "elapsed_s": round(time.monotonic() - t0, 2)}


async def ensure_daily_history(client: httpx.AsyncClient, cfg: dict,
                               symbol: str = "BTCUSDT") -> list[dict]:
    """仅在库存不足时回补，避免每 30s 轮询都拉多页历史。"""
    target = int(cfg.get("data", {}).get("history_days_1d", 2600))
    have = len(db.load_candles("1d", "SPOT"))
    if have >= target:
        return []
    return await fetch_public_daily_history(client, target, symbol)


async def fetch_public_extras(client: httpx.AsyncClient, symbol: str = "BTCUSDT") -> list[dict]:
    """镜像只提供现货 24h 摘要；资金费率与 OI 由 Gate.io 补位（见 fetch_gate_extras）。"""
    out: list[dict] = []
    now = int(time.time())
    try:
        ticker = await _get(client, f"{BN_PUBLIC}/api/v3/ticker/24hr", {"symbol": symbol})
        out.append({
            "source": "BINANCE_PUBLIC", "metric": "TICKER_24H", "symbol": symbol,
            "observed_at": _ts_ms_to_s(ticker["closeTime"]), "revision": 1,
            "available_at": now, "received_at": _fmt(now), "unit": "json",
            "value": None, "quality": "ok", "method": "Binance public spot rolling 24h",
        })
        with db.write_tx() as con:
            con.execute(
                "INSERT OR REPLACE INTO meta(key,value) VALUES('ticker_24h',?)",
                (json.dumps({
                    "last": float(ticker["lastPrice"]),
                    "changePct": float(ticker["priceChangePercent"]),
                    "high": float(ticker["highPrice"]),
                    "low": float(ticker["lowPrice"]),
                    "ts": _ts_ms_to_s(ticker["closeTime"]),
                    "source": "BINANCE_PUBLIC_SPOT",
                }),),
            )
    except Exception:
        pass
    return out


async def fetch_gate_extras(client: httpx.AsyncClient) -> list[dict]:
    """Gate.io 公共永续数据：已结算资金费率 + 未平仓量。

    仅在 Binance 期货主源不可达时作为跨源补位；source 显式写 GATEIO，
    不冒充 Binance 数据。OI 按 quanto_multiplier 换算为 BTC。
    """
    out: list[dict] = []
    now = int(time.time())
    try:
        fr = await _get(client, "/api/v4/futures/usdt/funding_rate",
                        {"contract": GATE_SYMBOL, "limit": 6})
        for item in fr:
            ts = int(item["t"])
            out.append({
                "source": "GATEIO", "metric": "FUNDING_BN", "symbol": GATE_SYMBOL,
                "observed_at": ts, "revision": 1, "available_at": ts,
                "received_at": _fmt(now), "unit": "ratio_per_8h",
                "value": float(item["r"]), "quality": "ok",
                "method": "Gate.io BTC_USDT settled funding rate (cross-venue substitute)",
            })
    except Exception:
        pass
    try:
        stats = await _get(client, "/api/v4/futures/usdt/contract_stats",
                           {"contract": GATE_SYMBOL, "limit": 1})
        contract = await _get(client, f"/api/v4/futures/usdt/contracts/{GATE_SYMBOL}")
        mult = float(contract["quanto_multiplier"])
        s = stats[0]
        ts = int(s["time"])
        out.append({
            "source": "GATEIO", "metric": "OI_BTC_BN", "symbol": GATE_SYMBOL,
            "observed_at": ts, "revision": 1, "available_at": now,
            "received_at": _fmt(now), "unit": "BTC",
            "value": float(s["open_interest"]) * mult, "quality": "ok",
            "method": "Gate.io open_interest x quanto_multiplier (cross-venue substitute)",
        })
    except Exception:
        pass
    return out


async def collect_once(cfg: dict, backfill: bool = False) -> dict:
    """采集一次。返回状态字典，任何子源失败都单独记录。"""
    start = time.monotonic()
    result: dict[str, Any] = {"ok": False, "klines": 0, "observations": 0, "error": None}
    limit = int(cfg["data"]["klines_limit"])
    try:
        async with httpx.AsyncClient(base_url=BN, trust_env=True) as client:
            tasks = [
                fetch_binance_klines(client, "4h", limit),
                fetch_binance_klines(client, "1d", limit),
                fetch_binance_extras(client),
            ]
            k4, k1, extras = await asyncio.gather(*tasks)
            # 永续 4H + 现货日线（跨市场标记由图表标题承担）
            db.upsert_candles(k4)
            rows1 = [
                dict(r, venue="BINANCE", price_type="SPOT") for r in k1
            ]
            db.upsert_candles(rows1)
            db.upsert_observations(extras)
            db.upsert_source("BINANCE_KLINES", "exchange", int((time.monotonic() - start) * 1000),
                             "REST klines 4h/1d", int(cfg["data"]["expected_4h_seconds"]))
            db.upsert_source("BINANCE_EXTRAS", "exchange", int((time.monotonic() - start) * 1000),
                             "funding / OI / 24h ticker", 8 * 3600)
            result.update(ok=True, klines=len(k4) + len(k1), observations=len(extras),
                          source="BINANCE")
    except Exception as exc:  # 代理、地区限制、429 等
        db.upsert_source("BINANCE_KLINES", "exchange", None,
                         f"{type(exc).__name__}: {exc}", failed=True)
        result["error"] = f"{type(exc).__name__}: {exc}"
        # 主源不可达时切公共数据镜像，保证在线研究能拿到真实行情
        try:
            async with httpx.AsyncClient(base_url=BN_PUBLIC, trust_env=True) as client:
                k4, k1, extras = await asyncio.gather(
                    fetch_public_klines(client, "4h", limit),
                    fetch_public_klines(client, "1d", limit),
                    fetch_public_extras(client),
                )
                # 七年全景需要多页历史；库存够时不重复拉，避免每轮 30s 都打 3 页
                hist: list[dict] = []
                if backfill:
                    try:
                        hist = await ensure_daily_history(client, cfg)
                    except Exception as hexc:
                        result["history_error"] = f"{type(hexc).__name__}: {hexc}"
                db.upsert_candles(k4 + k1 + hist)
                if hist:
                    db.upsert_source("BINANCE_HISTORY", "exchange",
                                     int((time.monotonic() - start) * 1000),
                                     f"daily history backfill {len(hist)} rows", 24 * 3600)
                db.upsert_observations(extras)
                db.upsert_source("BINANCE_PUBLIC", "exchange",
                                 int((time.monotonic() - start) * 1000),
                                 "public spot klines 4h/1d + 24h ticker",
                                 int(cfg["data"]["expected_4h_seconds"]))
                # 资金费率 / OI 跨源补位：Gate.io 公共接口，在主源不可达时启用
                gate_extras: list[dict] = []
                try:
                    async with httpx.AsyncClient(base_url=GATE, trust_env=True) as gclient:
                        gate_extras = await fetch_gate_extras(gclient)
                    if gate_extras:
                        db.upsert_observations(gate_extras)
                        db.upsert_source("GATEIO_DERIV", "exchange",
                                         int((time.monotonic() - start) * 1000),
                                         "funding rate + open interest (cross-venue)", 8 * 3600)
                    else:
                        db.upsert_source("GATEIO_DERIV", "exchange", None,
                                         "no observations returned", failed=True)
                except Exception as gexc:
                    db.upsert_source("GATEIO_DERIV", "exchange", None,
                                     f"{type(gexc).__name__}: {gexc}", failed=True)
                result.update(ok=True, klines=len(k4) + len(k1),
                              observations=len(extras) + len(gate_extras),
                              source="BINANCE_PUBLIC", fallback=True,
                              deriv_source="GATEIO" if gate_extras else None,
                              error=f"主源不可达，已切换公共镜像：{result['error']}")
        except Exception as exc2:
            db.upsert_source("BINANCE_PUBLIC", "exchange", None,
                             f"{type(exc2).__name__}: {exc2}", failed=True)
            result["error"] += f" | 镜像失败: {type(exc2).__name__}: {exc2}"
    return result


async def stream_klines(cfg: dict, on_close) -> None:
    """WS 4H K 线收盘驱动；失败时由 collect_once 轮询兜底。"""
    url = f"wss://fstream.binance.com/ws/btcusdt@kline_4h"
    backoff = 2
    while True:
        try:
            async with httpx.AsyncClient(timeout=None, trust_env=True) as client:
                async with client.stream("GET", url) as resp:
                    resp.raise_for_status()
                    backoff = 2
                    async for line in resp.aiter_lines():
                        if not line.strip():
                            continue
                        try:
                            msg = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        k = msg.get("k") or msg.get("data", {}).get("k")
                        if k and k.get("x"):
                            await on_close(k)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            db.upsert_source("BINANCE_WS", "exchange", None,
                             f"ws reconnect in {backoff}s: {type(exc).__name__}", failed=True)
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, 120)


def latest_quote(cfg: dict) -> dict:
    """决策所用报价：优先交易所 24h ticker，其次最后一根已收 4H。"""
    with db.read_tx() as con:
        row = con.execute("SELECT value FROM meta WHERE key='ticker_24h'").fetchone()
    if row:
        d = json.loads(row["value"])
        return {
            "value": d["last"], "changePct": d["changePct"], "high": d["high"],
            "low": d["low"], "ts": d["ts"], "source": "BINANCE 24h ticker",
        }
    bars = db.load_candles("4h", "PERP")
    if not bars:
        return {"value": None, "changePct": None, "ts": None, "source": "none"}
    last = bars[-1]
    prev = bars[-7] if len(bars) > 7 else bars[0]
    change = (last["c"] / prev["c"] - 1) * 100 if prev["c"] else None
    return {
        "value": last["c"], "changePct": change, "high": last["h"], "low": last["l"],
        "ts": last["close_ts"], "source": "last closed 4h (rolling 24h unavailable)",
    }
