"""确定性演示数据：七年日线与近 500 天 4H，覆盖完整牛熊周期。
所有数值由固定种子生成，重复运行得到完全一致的快照。"""
from __future__ import annotations

import math
import random
import time
from datetime import datetime, timedelta, timezone

from . import db

DAY = 86400
H4 = 14400
UTC = timezone.utc

# (日期, BTC USD, MVRV) 锚点，形状参考真实周期但数值为合成
ANCHORS = [
    ("2020-01-01", 8200, 1.12),
    ("2020-03-12", 4900, 0.72),
    ("2020-07-01", 9100, 1.45),
    ("2020-12-31", 29000, 2.35),
    ("2021-04-14", 63500, 3.65),
    ("2021-07-20", 29800, 1.28),
    ("2021-11-10", 69000, 2.85),
    ("2022-01-24", 33200, 1.35),
    ("2022-06-18", 18600, 0.82),
    ("2022-11-21", 15600, 0.56),
    ("2023-03-14", 24800, 0.92),
    ("2023-10-01", 27000, 1.05),
    ("2023-12-31", 42200, 1.42),
    ("2024-03-14", 73800, 2.62),
    ("2024-09-06", 52500, 1.48),
    ("2025-01-20", 109000, 3.12),
    ("2025-04-09", 76200, 1.82),
    ("2025-08-14", 123500, 2.94),
    ("2026-01-12", 89500, 1.76),
    ("2026-05-20", 62400, 1.12),
    ("2026-09-30", 46800, 0.91),
    ("2026-11-20", 44900, 1.16),
    ("2026-12-04", 43700, 1.08),
    ("2026-12-05", 43800, 0.92),
    ("2026-12-06", 44600, 0.845),
]


def _anchor_ts(date_str: str) -> int:
    return int(datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=UTC).timestamp())


def _interp(ts: int, field: int, noise: float, rng: random.Random) -> float:
    # field=1 价格（对数插值），field=2 MVRV（线性插值）
    pts = [(_anchor_ts(d), vals[field - 1]) for d, *vals in ANCHORS]
    if ts <= pts[0][0]:
        base = pts[0][1]
    elif ts >= pts[-1][0]:
        base = pts[-1][1]
    else:
        base = pts[-1][1]
        for (t0, v0), (t1, v1) in zip(pts, pts[1:]):
            if t0 <= ts <= t1:
                w = (ts - t0) / (t1 - t0)
                if field == 1:
                    base = math.exp(math.log(v0) * (1 - w) + math.log(v1) * w)
                else:
                    base = v0 + (v1 - v0) * w
                break
    return base * (1 + rng.uniform(-noise, noise))


def _fmt(ts: int) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _candle(venue: str, symbol: str, price_type: str, tf: str, open_ts: int,
            o: float, h: float, l: float, c: float, v: float, buy: float,
            source: str) -> dict:
    return {
        "venue": venue, "symbol": symbol, "price_type": price_type, "tf": tf,
        "open_ts": open_ts, "close_ts": open_ts + (DAY if tf == "1d" else H4) - 1,
        "o": round(o, 2), "h": round(h, 2), "l": round(l, 2), "c": round(c, 2),
        "v": round(v, 4), "taker_buy_quote": round(buy, 2), "final": 1,
        "received_at": _fmt(open_ts), "source": source,
    }


def generate_demo(force: bool = False) -> bool:
    """生成演示库。已有 DEMO 数据时默认跳过。返回 True 表示本次生成。"""
    with db.read_tx() as con:
        exists = con.execute(
            "SELECT 1 FROM candles WHERE source='DEMO' LIMIT 1"
        ).fetchone()
    if exists and not force:
        return False

    rng = random.Random(20261206)
    now = int(time.time())
    last_closed_4h = (now // H4) * H4 - H4
    start_4h = last_closed_4h - 500 * 24 * 6 * H4 // 24  # 500 天
    start_4h = last_closed_4h - 500 * DAY
    end_daily = ((now // DAY) * DAY) - DAY  # 上一完整 UTC 日
    start_daily = _anchor_ts("2020-01-01")

    # 4H 序列：以锚点曲线为中心，加入均值回复噪声
    closes: list[float] = []
    ts_list: list[int] = []
    level = _interp(start_4h, 1, 0.0, rng)
    t = start_4h
    while t <= last_closed_4h:
        anchor = _interp(t + H4, 1, 0.0, rng)
        drift = math.log(anchor / level) * 0.18
        recent = t > last_closed_4h - 20 * DAY
        shock = rng.gauss(0, 0.004 if recent else (0.010 if anchor > 30000 else 0.015))
        level = level * math.exp(drift + shock)
        closes.append(level)
        ts_list.append(t)
        t += H4

    rows4: list[dict] = []
    for i, ts in enumerate(ts_list):
        o = closes[i - 1] if i else closes[0] * 0.998
        c = closes[i]
        spread = c * abs(rng.gauss(0, 0.0075)) + c * 0.0015
        h = max(o, c) + spread * rng.uniform(0.3, 1.0)
        l = min(o, c) - spread * rng.uniform(0.3, 1.0)
        vol = c * rng.uniform(15, 55)
        buy_ratio = min(0.92, max(0.08, 0.5 + (c - o) / max(c, 1) * 4 + rng.gauss(0, 0.06)))
        rows4.append(
            _candle("BINANCE", "BTCUSDT", "PERP", "4h", ts, o, h, l, c, vol,
                    vol * c * buy_ratio, "DEMO")
        )

    # 日线：早期由锚点直接生成，重叠期聚合同 4H，保证一致
    by_day: dict[int, list[dict]] = {}
    for r in rows4:
        by_day.setdefault(r["open_ts"] // DAY * DAY, []).append(r)

    rows1: list[dict] = []
    t = start_daily
    while t <= end_daily:
        bars = by_day.get(t)
        if bars and len(bars) == 6:
            rows1.append(
                _candle("BINANCE_DEMO", "BTCUSDT", "SPOT", "1d", t,
                        bars[0]["o"], max(b["h"] for b in bars), min(b["l"] for b in bars),
                        bars[-1]["c"], sum(b["v"] for b in bars),
                        sum(b["taker_buy_quote"] for b in bars), "DEMO")
            )
        else:
            c = _interp(t + DAY, 1, 0.006, rng)
            o = c * (1 + rng.gauss(0, 0.012))
            h = max(o, c) * (1 + abs(rng.gauss(0, 0.012)))
            l = min(o, c) * (1 - abs(rng.gauss(0, 0.012)))
            rows1.append(
                _candle("BINANCE_DEMO", "BTCUSDT", "SPOT", "1d", t, o, h, l, c,
                        c * rng.uniform(600, 2200), 0, "DEMO")
            )
        t += DAY

    # 链上日频 MVRV：available_at 延后 6 小时发布
    mvrv_rows = []
    for bar in rows1:
        d = datetime.fromtimestamp(bar["open_ts"], UTC).date().isoformat()
        value = max(0.30, _interp(bar["open_ts"] + DAY, 2, 0.018, rng))
        mvrv_rows.append({
            "source": "DEMO_CHAIN", "metric": "MVRV", "symbol": "BTCUSDT",
            "observed_at": bar["close_ts"], "revision": 1,
            "available_at": bar["close_ts"] + 6 * 3600,
            "received_at": _fmt(bar["close_ts"] + 6 * 3600), "unit": "ratio",
            "value": round(value, 5), "quality": "ok",
            "method": "synthetic demo / not investment data",
        })

    # 4H 频率的演示辅助观测：费率、OI、多空比、DVOL、溢价、主动买量占比
    aux: list[dict] = []
    for i, r in enumerate(rows4):
        ts = r["close_ts"]
        cyc = math.sin(i / 90.0)
        aux.append({
            "source": "DEMO_DERIV", "metric": "FUNDING_BN", "symbol": "BTCUSDT",
            "observed_at": ts, "revision": 1, "available_at": ts, "received_at": _fmt(ts),
            "unit": "ratio_per_8h", "value": round(0.0001 + cyc * 0.00012, 8),
            "quality": "ok", "method": "synthetic",
        })
        aux.append({
            "source": "DEMO_DERIV", "metric": "OI_BTC_BN", "symbol": "BTCUSDT",
            "observed_at": ts, "revision": 1, "available_at": ts, "received_at": _fmt(ts),
            "unit": "BTC", "value": round(180000 * (1 + cyc * 0.18 + i / 40000), 2),
            "quality": "ok", "method": "synthetic",
        })
        if i % 2 == 0:
            aux.append({
                "source": "DEMO_DERIV", "metric": "LS_ACCOUNT_BN", "symbol": "BTCUSDT",
                "observed_at": ts, "revision": 1, "available_at": ts, "received_at": _fmt(ts),
                "unit": "ratio", "value": round(1.05 + cyc * 0.28, 4),
                "quality": "ok", "method": "synthetic / top accounts",
            })
        if i % 6 == 0:
            aux.append({
                "source": "DEMO_OPTION", "metric": "DVOL", "symbol": "BTC",
                "observed_at": ts, "revision": 1, "available_at": ts, "received_at": _fmt(ts),
                "unit": "percent", "value": round(52 + abs(cyc) * 18 + rng.uniform(-3, 3), 2),
                "quality": "ok", "method": "synthetic",
            })

    with db.write_tx() as con:
        # 同一 (venue,symbol,price_type,tf,open_ts) 与真实 K 线可能相撞：
        # 用 OR IGNORE 逐行写入，真实数据永远优先，但演示日线/4H 不会被整体跳过
        # （此前「存在真实数据就整段不写」导致演示模式没有日线，周期图为空）。
        con.execute("DELETE FROM candles WHERE source='DEMO'")
        con.executemany(
            """INSERT OR IGNORE INTO candles(venue,symbol,price_type,tf,open_ts,close_ts,o,h,l,c,v,
               taker_buy_quote,final,received_at,source)
               VALUES(:venue,:symbol,:price_type,:tf,:open_ts,:close_ts,:o,:h,:l,:c,:v,
               :taker_buy_quote,:final,:received_at,:source)""", rows1 + rows4
        )
        con.execute("DELETE FROM observations WHERE source LIKE 'DEMO_%'")
        con.executemany(
            """INSERT INTO observations(source,metric,symbol,observed_at,revision,available_at,
               received_at,unit,value,quality,method)
               VALUES(:source,:metric,:symbol,:observed_at,:revision,:available_at,
               :received_at,:unit,:value,:quality,:method)""", mvrv_rows + aux
        )
        con.execute(
            """INSERT OR IGNORE INTO levels(mode,kind,label,price,effective_from,effective_to,source,author,reason,created_at)
               VALUES('demo','manual','人工参考 · 平衡底',42500,?,NULL,'MANUAL','research','合成演示参考位',?)""",
            (_anchor_ts("2026-10-01"), _fmt(int(time.time()))),
        )
        con.execute(
            """INSERT OR IGNORE INTO levels(mode,kind,label,price,effective_from,effective_to,source,author,reason,created_at)
               VALUES('demo','manual','人工参考 · 分批观察下沿',40800,?,NULL,'MANUAL','research','合成演示参考位',?)""",
            (_anchor_ts("2026-10-01"), _fmt(int(time.time()))),
        )
    return True
