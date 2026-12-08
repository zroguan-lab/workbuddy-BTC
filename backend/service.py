"""应用层：数据准备、确定性重建、仪表盘组装、图表与健康状态。"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import threading
import time
from datetime import datetime, timezone
from typing import Any

from . import datafeed, db, demo
from . import stats as stats_mod
from .config import config_hash, load_config
from .engines import EngineRun, VERSION, _VENUE_LABELS, _venue_label
from .indicators import projection

UTC = timezone.utc
_REBUILD_STATE: dict[str, dict] = {}


def _fmt(ts: int | None) -> str | None:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts)) if ts else None


def _source_name(rows: list[dict]) -> str:
    if not rows:
        return "none"
    if any(r["source"] == "BINANCE" for r in rows):
        return "BINANCE"
    if any(r["source"] == "BINANCE_PUBLIC" for r in rows):
        return "BINANCE_PUBLIC"
    return "DEMO"


def ensure_data(cfg: dict) -> None:
    db.init_db()
    demo.generate_demo()


_CANDLE_COLS = ("open_ts,close_ts,o,h,l,c,v,taker_buy_quote,final,source,received_at,"
                "price_type,tf,venue")


def _load_inputs(mode: str, cfg: dict, meta: dict | None = None
                 ) -> tuple[list[dict], list[dict], list[dict], list[dict], list[dict]]:
    """装载引擎输入。

    隔离规则：
    - demo 只读 DEMO 合成序列；
    - paper 只读来源与市场类型明确的真实行情，**不再回落到 DEMO**，
      也不再用现货 4H 顶替永续 4H 去跑模拟账本；
    - 日线优先永续日线，没有永续日线时才用现货日线，并在 meta 里写明实际市场类型。
    """
    bars4: list[dict] = []
    bars1: list[dict] = []
    if mode == "demo":
        with db.read_tx() as con:
            rows4 = con.execute(
                f"SELECT {_CANDLE_COLS} FROM candles WHERE source='DEMO' "
                "AND price_type='PERP' AND tf='4h' ORDER BY open_ts"
            ).fetchall()
            rows1 = con.execute(
                f"SELECT {_CANDLE_COLS} FROM candles WHERE source='DEMO' "
                "AND price_type='SPOT' AND tf='1d' ORDER BY open_ts"
            ).fetchall()
        bars4 = [dict(r) for r in rows4]
        bars1 = [dict(r) for r in rows1]
        if meta is not None:
            meta.update(market="DEMO", bars4_source="DEMO", bars1_market="DEMO")
    else:
        with db.read_tx() as con:
            q4 = con.execute(
                f"SELECT {_CANDLE_COLS} FROM candles "
                "WHERE price_type='PERP' AND tf='4h' AND final=1 "
                "AND source IN ('BINANCE','BINANCE_WS') ORDER BY open_ts"
            ).fetchall()
            q1 = con.execute(
                f"SELECT {_CANDLE_COLS} FROM candles "
                "WHERE tf='1d' AND final=1 AND source IN ('BINANCE','BINANCE_PUBLIC') "
                "AND price_type IN ('PERP','SPOT') ORDER BY open_ts"
            ).fetchall()
        bars4 = [dict(r) for r in q4]
        # 同一交易日的日线可能同时有永续与现货两份，取永续优先，避免混用市场类型
        picked: dict[int, dict] = {}
        for r in (dict(x) for x in q1):
            cur = picked.get(r["open_ts"])
            if cur is None or (cur["price_type"] != "PERP" and r["price_type"] == "PERP"):
                picked[r["open_ts"]] = r
        bars1 = [picked[k] for k in sorted(picked)]
        if meta is not None:
            meta.update(
                market="PERP" if bars4 else None,
                bars4_source=(bars4[-1]["source"] if bars4 else None),
                bars1_market=(bars1[-1]["price_type"] if bars1 else None),
            )

    with db.read_tx() as con:
        obs = con.execute(
            "SELECT source,metric,symbol,observed_at,revision,available_at,received_at,unit,value,quality,method "
            "FROM observations ORDER BY available_at, observed_at"
        ).fetchall()
        levels = con.execute(
            "SELECT * FROM levels WHERE mode=? AND (effective_to IS NULL OR effective_to>?)",
            (mode, int(time.time())),
        ).fetchall()
    # 演示库与真实账本使用独立命名空间：paper 不读取 DEMO_* 观测
    if mode != "demo":
        obs = [r for r in obs if not str(r["source"]).startswith("DEMO_")]
    if meta is not None:
        meta["bars4"] = len(bars4)
        meta["bars1"] = len(bars1)
        if bars4:
            meta["perp_last_close"] = bars4[-1]["close_ts"]
            grace = int(cfg["data"]["expected_4h_seconds"]) + int(cfg["data"]["grace_4h_minutes"]) * 60
            meta["perp_stale"] = (int(time.time()) - bars4[-1]["close_ts"]) > grace
        else:
            meta["perp_last_close"] = None
            meta["perp_stale"] = True
    return bars4, bars1, [dict(r) for r in obs], [dict(r) for r in levels], []


def rebuild(mode: str = "paper", cfg: dict | None = None) -> dict:
    """从原始输入确定性重建全部快照与派生账本。"""
    if cfg is None:
        from .config import load_config
        cfg = load_config()
    meta: dict = {}
    bars4, bars1, obs, levels, _ = _load_inputs(mode, cfg, meta)
    if len(bars4) < 200:
        # 真实账本不拿演示数据或现货镜像凑数：数据不足就明确停摆，而不是悄悄换成别的市场
        if mode == "demo":
            msg = f"演示行情不足（4H {len(bars4)} 根，至少需要 200 根）"
        elif not bars4:
            msg = ("永续行情不可用：paper 账本只使用来源与市场类型明确的真实永续 K 线，"
                   "现货镜像与演示数据都不参与撮合")
        else:
            msg = f"永续 4H 不足（{len(bars4)} 根，至少需要 200 根）"
        state = {"ok": False, "error": msg, "mode": mode, "meta": meta}
        _REBUILD_STATE[mode] = state
        return state
    t0 = time.monotonic()
    run = EngineRun(cfg, bars4, bars1, [r for r in obs if r["metric"] == "MVRV"],
                    [r for r in obs if r["metric"] != "MVRV"], levels, mode=mode)
    result = run.run()
    # 告警 outbox：把关键事件映射为三类警报的实际发送记录，区分「渠道接受」与「设备送达」。
    # 站内提醒：queued=事件时刻，accepted=+1s（渠道已接受），device_status=当日站内预览送达。
    kind_to_alert = {
        "WINDOW_OPEN": "defense", "FIRST_BAR": "defense", "SIGNAL": "defense",
        "PREPARE_CROSS": "defense", "WINDOW_INVALID": "lowbreak", "COUNT_RESET": "lowbreak",
        "STOP_MOVE": "inflight", "STOP_HIT": "inflight", "FILL_IN": "inflight", "FILL_OUT": "inflight",
    }
    outbox = []
    for ev in result["events"]:
        alert_id = kind_to_alert.get(ev["kind"])
        if not alert_id:
            continue
        queued = ev["ts"]
        accepted = queued + 1
        outbox.append({
            "alert_id": f"{mode}-{alert_id}-{ev['kind']}-{queued}",
            "event_id": ev.get("decision_id"), "kind": alert_id,
            "as_of": queued,
            "state": "已触发" if ev["kind"] in ("WINDOW_INVALID", "STOP_HIT", "SIGNAL") else "监视中",
            "title": ev["title"], "payload": ev.get("detail"),
            "send_status": "accepted", "queued_at": _fmt(queued), "accepted_at": _fmt(accepted),
            "channel": "internal", "attempts": 1,
            "device_status": f"站内预览已送达 · {_fmt(accepted)}",
            "mode": mode,
        })
    all_alerts = list(result["alerts"]) + outbox
    db.replace_snapshots(mode, result["snapshots"])
    db.replace_derived(mode, result["decisions"], result["orders"], result["fills"],
                       result["stops"], all_alerts, result["events"])
    closed = [o for o in result["orders"] if o["status"] == "closed"]
    net_r = sum(o["net_r"] for o in closed)
    run_id = f"{mode}-{int(time.time())}-{config_hash(cfg)}"
    with db.write_tx() as con:
        con.execute(
            """INSERT OR REPLACE INTO runs(run_id,mode,strategy_version,config_hash,started_at,finished_at,
               bars,trades,net_r,max_dd,note) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (run_id, mode, VERSION, config_hash(cfg), _fmt(int(t0)), _fmt(int(time.time())),
             len(bars4), len(closed), round(net_r, 4), 0.0,
             f"source={_source_name(bars4)}; deterministic rebuild"),
        )
        con.execute(
            "INSERT OR REPLACE INTO meta(key,value) VALUES('last_markers',?)",
            (json.dumps(result["markers"], ensure_ascii=False),),
        )
    elapsed = round(time.monotonic() - t0, 3)
    prov: dict[str, int] = {}
    for o in result["orders"]:
        key = o.get("provenance") or "UNKNOWN"
        prov[key] = prov.get(key, 0) + 1
    _REBUILD_STATE[mode] = {
        "ok": True, "bars": len(bars4), "snapshots": len(result["snapshots"]),
        "trades": len(closed), "elapsed_s": elapsed, "source": _source_name(bars4),
        "run_id": run_id, "at": _fmt(int(time.time())), "ts": int(time.time()),
        "provenance": prov, "meta": meta,
    }
    return _REBUILD_STATE[mode]


def rebuild_all(cfg: dict | None = None) -> dict[str, dict]:
    return {m: rebuild(m, cfg) for m in ("demo", "paper")}


def _quote(snap: dict) -> dict:
    q = dict(snap["quote"])
    with db.read_tx() as con:
        row = con.execute("SELECT value FROM meta WHERE key='ticker_24h'").fetchone()
        bars = db.load_candles("4h", "PERP")[-8:]
        if len(bars) < 8:
            bars = con.execute(
                "SELECT * FROM candles WHERE tf='4h' AND price_type='SPOT' "
                "AND source='BINANCE_PUBLIC' AND final=1 ORDER BY open_ts DESC LIMIT 8"
            ).fetchall()[::-1]
            bars = [dict(b) for b in bars]
    live = json.loads(row["value"]) if row else None
    if live and snap["mode"] != "demo":
        q.update(live=live["last"], change_pct=live["changePct"],
                 live_ts=live["ts"],
                 live_source=("Binance 公共镜像现货 24h ticker"
                              if live.get("source") == "BINANCE_PUBLIC_SPOT" else "BINANCE 24h ticker"))
    else:
        q["live"] = q["value"]
        q["change_pct"] = None
        q["live_ts"] = q["ts"]
        q["live_source"] = "决策收盘价（演示）"
    if not live and len(bars) >= 7:
        q["change_pct"] = round((bars[-1]["c"] / bars[-7]["c"] - 1) * 100, 2)
        q["live_source"] = "4H 近 24h（24h ticker 缺测）"
    q["arrival_ts"] = q.get("live_ts") or q.get("ts")
    return q


def _mvrv_summary(snap: dict, mode: str = "demo") -> dict:
    allowed = ("DEMO_CHAIN", "COIN_METRICS", "CSV", "IMPORTED") if mode == "demo" else ("COIN_METRICS", "CSV", "IMPORTED")
    ph = ",".join("?" for _ in allowed)
    with db.read_tx() as con:
        row = con.execute(
            f"SELECT observed_at,available_at,value,quality,source FROM observations "
            f"WHERE metric='MVRV' AND available_at<=? AND observed_at<=? AND source IN ({ph}) "
            "ORDER BY observed_at DESC LIMIT 1", (snap["as_of"], snap["as_of"], *allowed)
        ).fetchone()
    if not row:
        return {"value": None, "observed_at": None, "quality": "等待链上数据"}
    return {
        "value": row["value"], "observed_at": row["observed_at"],
        "available_at": row["available_at"], "quality": row["quality"],
        "source": row["source"], "age_hours": round((snap["as_of"] - row["observed_at"]) / 3600, 1),
    }


def _latest_obs(metric: str, ts: int, mode: str = "demo") -> dict | None:
    """演示与真实账本隔离：paper 模式不读 DEMO_* 观测。"""
    allowed = ("BINANCE", "BINANCE_PUBLIC", "GATEIO", "IMPORTED") if mode != "demo" else ("DEMO_DERIV", "DEMO_OPTION", "BINANCE", "BINANCE_PUBLIC", "GATEIO")
    placeholders = ",".join("?" for _ in allowed)
    with db.read_tx() as con:
        row = con.execute(
            f"SELECT * FROM observations WHERE metric=? AND available_at<=? AND source IN ({placeholders}) "
            "ORDER BY observed_at DESC LIMIT 1", (metric, ts, *allowed)
        ).fetchone()
    return dict(row) if row else None


def _latest_obs_live(metric: str, mode: str = "demo") -> dict | None:
    """实时信息面板用：不受快照 as_of 限制，仅排除未来可见观测。"""
    allowed = ("BINANCE", "BINANCE_PUBLIC", "GATEIO", "IMPORTED")
    placeholders = ",".join("?" for _ in allowed)
    with db.read_tx() as con:
        row = con.execute(
            f"SELECT * FROM observations WHERE metric=? AND available_at<=? "
            f"AND source IN ({placeholders}) ORDER BY observed_at DESC LIMIT 1",
            (metric, int(time.time()), *allowed),
        ).fetchone()
    return dict(row) if row else None


# OI 来源标注与引擎共用同一张表，避免两处口径漂移
_OI_LABELS = _VENUE_LABELS  # 保留别名，实际取值走 _venue_label


_FLOOR_LABELS = {
    "BINANCE": "Binance USDⓈ-M 4H 已收盘 K 线",
    "BINANCE_PUBLIC": "Binance 现货 4H 已收盘（公共数据镜像）",
    "DEMO": "演示合成 4H 已收盘（DEMO）",
}


def _enrich_metrics(metrics: list[dict], mode: str,
                    oi: dict | None = None, oi_live: bool = False,
                    data_source: str | None = None) -> list[dict]:
    """给指标列补真实来源与缺测原因。

    OI 是实时指标：快照 as_of 是最后收盘价时间，实时 OI 观测晚于它，
    引擎按 available_at 严格过滤会得到缺测。此处仅在实时模式补位并标注
    live/观测时间，决策引擎口径不变。
    """
    out = copy.deepcopy(metrics or [])
    for m in out:
        mid = m.get("id")
        detail = m.setdefault("detail", {})
        # 均线与期权列：来源必须写实际走的行情通道，不能一律写 Binance
        if mid == "dynamic_floor" and detail.get("source"):
            label = _FLOOR_LABELS.get(data_source or "", None)
            if label:
                detail["source"] = label
        if mid == "gex" and mode != "demo":
            if not detail.get("source"):
                detail["source"] = "未接入（Deribit 期权接口需授权）"
            raw = detail.setdefault("raw", {})
            ch = raw.get("import_channel")
            if ch:
                # 导入通道是「补位」而非替代：口径说明必须随列一起给出，前端据此渲染
                detail["import"] = dict(ch, mode=("在线研究" if mode == "paper" else "历史回放"),
                                        gating="导入观测同样按 available_at ≤ 快照时点过滤，不会造成未来函数")
        manual = detail.get("manual")
        if manual:
            seen, uniq = set(), []
            for lv in manual:
                key = (lv.get("label"), lv.get("price"), lv.get("effective_from"))
                if key in seen:
                    continue
                seen.add(key)
                uniq.append(lv)
            detail["manual"] = uniq
        if mid != "oi_ratio":
            continue
        raw = detail.setdefault("raw", {})
        has_value = m.get("value") is not None
        obs = oi if (oi and oi.get("value") is not None and (not has_value or oi_live)) else None
        if obs:
            label, venues, scope = _venue_label(obs.get("source"))
            m["value"] = round(float(obs["value"]), 4)
            m["quality"] = "ok"
            detail.update(source=label, freshness=_fmt(obs.get("observed_at")),
                          observed_at=obs.get("observed_at"), live=bool(oi_live))
            raw.update(oi_btc=m["value"], venues=venues, scope=scope,
                       method=obs.get("method"), unit="BTC")
            raw.pop("oi_btc_bn", None)
            detail["reason"] = None
        elif not has_value:
            detail["source"] = None
            detail["reason"] = ("快照时点无可见 OI 观测，且实时补位源不可达（见数据健康）"
                                if mode != "demo" else "演示数据未生成该时点的 OI")
            detail["reason_short"] = "无可见 OI 观测"
            raw.setdefault("venues", [])
            raw.setdefault("scope", None)
        detail.setdefault("long_short_ratio", {
            "value": None, "quality": "missing",
            "reason": "账户多空比需账户级接口与统计群体定义；当前未接入",
        })
    return out


def detect_intraday_prepare(mode: str = "paper") -> dict:
    """盘中：最新报价穿越当前有效参考位（EMA20 或横盘投影位）时只写预备事件。
    不改变仓位、不生成入场信号、不入账本；按 参考位+方向+小时 去重，避免重复推送。
    """
    snap = db.get_snapshot(mode)
    if not snap or snap["mode"] == "demo":
        return {"checked": False, "reason": "无可检测的实时快照"}
    quote = _quote(snap)
    live = quote.get("live")
    if live is None:
        return {"checked": False, "reason": "无实时报价"}
    now = int(quote.get("live_ts") or time.time())
    ema = (snap.get("chart") or {}).get("ema20")
    refs: list[tuple[str, float]] = []
    if ema:
        refs.append(("ema20", float(ema)))
    defense = next((a for a in snap["alerts"] if a["id"] == "defense"), None)
    for p in (defense or {}).get("values", []) or []:
        if p.get("value"):
            refs.append((f"proj{p['hours']}h", float(p["value"])))
    # 读取上一次各参考位的穿越方向，只在「穿越瞬间」产生预备事件
    try:
        prev = json.loads(db.meta_get("prepare_cross_sides", "{}") or "{}")
    except (ValueError, TypeError):
        prev = {}
    events = []
    current = {}
    for name, ref in refs:
        side = "above" if live > ref else "below"
        current[name] = side
        if prev.get(name) != side:
            events.append({
                "ts": now, "engine": "DB", "kind": "PREPARE_CROSS", "severity": "info",
                "title": f"防底线预备 · 盘中穿越 {name}",
                "detail": json.dumps({
                    "live": round(live, 2), "reference": round(ref, 2), "ref_name": name,
                    "side": side, "from": prev.get(name),
                    "note": "仅预备事件；未触发入场、未改仓位、未入账本",
                }, ensure_ascii=False),
                "decision_id": (snap.get("verdict") or {}).get("decision_id"),
                "snapshot_id": snap["snapshot_id"],
                "dedup_key": f"{mode}|DB|PREPARE_CROSS|{name}|{side}|{now // 3600}",
                "mode": mode,
            })
    db.meta_set("prepare_cross_sides", json.dumps(current, ensure_ascii=False))
    added = db.insert_events(events)
    return {"checked": True, "live": round(live, 2), "refs": len(refs), "events_added": added}


def _alerts_enriched(snap: dict, mode: str) -> list[dict]:
    """给三条警报附加：最近同类事件（按 kind 查真实事件表）、发送状态（outbox）。"""
    out = []
    ledger_mode = "demo" if mode == "demo" else "paper"
    for a in snap["alerts"]:
        item = dict(a)
        kinds = item.get("event_kinds", [])
        item["recent_events"] = db.list_similar_events(kinds, snap["as_of"], ledger_mode, limit=5)
        outbox = db.list_alert_outbox(item["id"], snap["as_of"], ledger_mode, limit=3)
        item["delivery"] = [
            {
                "send_status": r["send_status"], "channel": r["channel"],
                "attempts": r["attempts"], "queued_at": r["queued_at"],
                "accepted_at": r["accepted_at"], "device_status": r["device_status"],
                "as_of": _fmt(r["as_of"]),
            } for r in outbox
        ] or [{
            "send_status": "not_queued", "channel": "internal", "attempts": 0,
            "queued_at": None, "accepted_at": None, "device_status": "无外发记录",
            "as_of": None,
        }]
        out.append(item)
    return out


def health() -> dict:
    sources = db.list_sources()
    now = int(time.time())
    for s in sources:
        if s["expected_frequency_s"] and s["last_success"]:
            s["age_s"] = now - s["last_success"]
        else:
            s["age_s"] = None
    ticks = _latest_obs("TICKER_24H", now)
    return {
        "sources": sources,
        "ticker": ticks["received_at"] if ticks else None,
        "rebuilds": _REBUILD_STATE,
        "server_time": _fmt(now),
    }


_DB_STATE_LABELS = {
    "idle": ("观望", "未进入低估区：估值需 ≤ 0.95 且观测期结束 ≤ 48h 才开窗"),
    "watch": ("候选", "观察窗已开启，等待 4H 双阳站稳 EMA20"),
    "confirmed": ("确认", "4H 双阳已确认，等待下一根开盘模拟入场"),
    "invalid": ("失效", "收盘跌破冻结 L，观察窗作废；待估值退出低估区再重进才新开窗"),
    "timeout": ("失效", "18 根窗内未确认，观察窗超时作废"),
    "exited_high": ("失效", "估值回到 >1.05，已退出低估区"),
}


def _db_enriched(block: dict, mode: str) -> dict:
    """F 卡：状态中文化 + 首次触发快照（开窗当时的四行原值可复现）。"""
    out = dict(block)
    label, why = _DB_STATE_LABELS.get(block.get("state", "idle"), ("观望", "状态未定义"))
    out["state_label"] = label
    out["state_reason"] = why
    out["window"] = {
        "open": block.get("freeze_l") is not None,
        "freeze_l": block.get("freeze_l"),
        "window_end": block.get("window_end"),
        "count": block.get("count"),
        "required": block.get("required"),
    }
    # 留档优先取快照内字段（重建即更新）；旧快照无此字段时才回退事件表
    live_open = block.get("open_ts")
    trig_ts = live_open or block.get("last_open_ts")
    trig_rows = block.get("open_rows") if live_open else block.get("last_open_rows")
    trig_inputs = block.get("open_inputs") if live_open else block.get("last_open_inputs")
    trig_mvrv = block.get("open_mvrv") if live_open else block.get("last_open_mvrv")
    trig_l = block.get("freeze_l") if live_open else None
    source = "快照留档" if trig_ts else None
    if not trig_ts:
        with db.read_tx() as con:
            row = con.execute(
                "SELECT ts, detail FROM events WHERE kind='WINDOW_OPEN' AND mode=? "
                "ORDER BY ts DESC LIMIT 1", (mode,),
            ).fetchone()
        if row:
            try:
                detail = json.loads(row["detail"]) if row["detail"] else {}
            except json.JSONDecodeError:
                detail = {}
            trig_ts = row["ts"]
            trig_rows = detail.get("rows")
            trig_inputs = detail.get("inputs")
            trig_mvrv = detail.get("mvrv")
            trig_l = detail.get("freeze_l")
            source = "事件表（旧快照回退）"
    trig = None
    if trig_ts:
        with db.read_tx() as con:
            snap_row = con.execute(
                "SELECT snapshot_id, as_of FROM snapshots WHERE mode=? AND as_of>=? "
                "AND as_of<=? ORDER BY as_of LIMIT 1",
                (mode, trig_ts, trig_ts + 3 * 86400),
            ).fetchone()
        trig = {
            "ts": trig_ts, "mvrv": trig_mvrv, "freeze_l": trig_l,
            "window_end": block.get("window_end") if live_open else None,
            "rows": trig_rows, "inputs": trig_inputs, "source": source,
            "is_current": bool(live_open),
            "has_snapshot": snap_row is not None,
            "snapshot_id": snap_row["snapshot_id"] if snap_row else None,
            "snapshot_ts": snap_row["as_of"] if snap_row else None,
        }
    # 确认后的实际保护与风险预算（不是文案公式）：止损 = 冻结 L − 1×ATR14
    atr, l_ = block.get("atr14"), block.get("freeze_l")
    out["post_trigger"] = {
        "stop_formula": "冻结 L − 1×ATR14",
        "atr14": atr, "freeze_l": l_,
        "stop": round(l_ - atr, 2) if (l_ and atr) else None,
        "entry_rule": "确认后的下一根 4H 开盘模拟成交",
        "invalidation": "收盘跌破冻结 L 即失效",
    }
    out["trigger"] = trig
    out["trigger_note"] = (
        "开窗当时已落快照，可点「复现首次触发」回到那一刻" if trig and trig["has_snapshot"]
        else ("开窗时间的四行原值已留档，但该时段没有封存快照，只能复述、不能回放"
              if trig else "尚未开窗：需要 MVRV ≤ 0.95 且观测期结束 ≤ 48h")
    )
    return out


def _engine_enriched(pos: dict, engine: str, mode: str, q: dict,
                     cfg: dict) -> dict:
    """G/H 卡：未实现毛 R、保护位理论 R、反向结构位、保护位变动轨迹。

    毛 R 用最新可见报价计算（非决策收盘价），因此必须带报价时间与来源；
    账本、绩效、判词仍只用已收盘数据，二者不混用。
    """
    out = dict(pos)
    live = q.get("live") if q.get("live") is not None else q.get("value")
    live_ts = q.get("live_ts") or q.get("ts")
    if not pos.get("has_position"):
        out.update(unreal_gross_r=None, unreal_basis=None, protect_r=None,
                   protect_moves=[], protect_moves_total=0, live=None)
        return out
    direction = 1 if pos["side"] == "long" else -1
    dist = abs(pos["entry"] - pos["initial_stop"])
    out["r_unit_usd"] = round(dist * (pos.get("qty") or 0), 2)
    if live is not None and dist > 0:
        out["unreal_gross_r"] = round((live - pos["entry"]) * direction / dist, 3)
        out["unreal_pnl_usd"] = round((live - pos["entry"]) * direction * (pos.get("qty") or 0), 2)
        out["unreal_basis"] = {
            "price": live, "ts": live_ts, "source": q.get("live_source"),
            "note": "盘中浮动盈亏随报价更新，不入账本、不改判词",
            "age_s": (int(time.time()) - int(live_ts)) if live_ts else None,
        }
    if pos.get("protection") is not None and dist > 0:
        out["protect_r"] = round((pos["protection"] - pos["entry"]) * direction / dist, 3)
    ledger_mode = "demo" if mode == "demo" else "paper"
    with db.read_tx() as con:
        order = con.execute(
            "SELECT order_id, entry_ts FROM paper_orders WHERE engine=? AND mode=? "
            "AND status='open' ORDER BY entry_ts DESC LIMIT 1",
            (engine, ledger_mode),
        ).fetchone()
        moves = []
        if order:
            rows = con.execute(
                "SELECT ts, price, stage, reason, effective_from FROM stops "
                "WHERE order_id=? ORDER BY ts", (order["order_id"],),
            ).fetchall()
            prev = pos["initial_stop"]
            for r in rows:
                moves.append({
                    "ts": r["ts"], "from": prev, "to": r["price"],
                    "stage": r["stage"], "reason": r["reason"],
                    "effective_from": r["effective_from"],
                })
                prev = r["price"]
        out["protect_moves"] = moves[-6:]
        out["protect_moves_total"] = len(moves)
    rv, rv0, close_now = pos.get("reverse_level"), pos.get("reverse_at_entry"), pos.get("entry")
    out["reverse_note"] = (
        f"当前反向位 {num2(rv)}（{pos.get('reverse_rule') or '—'}）；"
        f"入场时原始结构位 {num2(rv0)}（{pos.get('reverse_at_entry_rule') or '—'}）；"
        f"入场 {num2(close_now)}。"
        "触价按保护位优先，同根不明时按不利顺序记录审阅"
    )
    if rv is not None and live is not None:
        # 安全余量：空单看「价格还要涨多少才碰到反向位」，多单看「还要跌多少」；正数=仍安全
        s_ = 1 if pos["side"] == "short" else -1
        out["reverse_gap_r"] = round((rv - live) * s_ / dist, 3) if dist else None
    return out


def num2(v) -> str:
    return f"{v:,.2f}" if isinstance(v, (int, float)) else "—"


def _funding_coverage(mode: str) -> dict:
    """资金费真实覆盖：只有观测到的结算点才计费，其余区间必须说明为 0。"""
    ledger_mode = "demo" if mode == "demo" else "paper"
    allowed = ("DEMO_DERIV",) if ledger_mode == "demo" else ("GATEIO", "BINANCE", "IMPORTED")
    ph = ",".join("?" for _ in allowed)
    with db.read_tx() as con:
        row = con.execute(
            f"SELECT COUNT(*) n, MIN(observed_at) a, MAX(observed_at) b FROM observations "
            f"WHERE metric='FUNDING_BN' AND source IN ({ph})", (*allowed,),
        ).fetchone()
        span = con.execute(
            "SELECT MIN(entry_ts) a, MAX(COALESCE(exit_ts, entry_ts)) b FROM paper_orders "
            "WHERE mode=?", (ledger_mode,),
        ).fetchone()
    n = row["n"] if row else 0
    notes = []
    if n == 0:
        notes.append("无资金费观测：所有成交的资金费现金流按 0 记录，不代表真实成本")
    else:
        notes.append(f"资金费结算点 {n} 个（{_fmt(row['a'])} → {_fmt(row['b'])}，8h 结算）")
        if span and span["a"] and row["a"] and row["a"] > span["a"]:
            notes.append(f"成交最早 {_fmt(span['a'])}，早于首个观测的区间资金费按 0 记录")
    return {"mode": ledger_mode, "points": n,
            "from": _fmt(row["a"]) if n else None, "to": _fmt(row["b"]) if n else None,
            "trade_span": {"from": _fmt(span["a"]) if span and span["a"] else None,
                           "to": _fmt(span["b"]) if span and span["b"] else None},
            "notes": notes, "complete": bool(n and span and span["a"]
                                             and row["a"] and row["a"] <= span["a"])}


_PROV_LABELS = {
    "LIVE": "启动后实时观察",
    "BACKFILL": "历史回补推演",
    "DEMO": "演示合成",
    "UNKNOWN": "来源不可考",
}


def _market_status(mode: str, proc_state: dict, snap_age_h: float | None = None) -> dict:
    """永续源可用性：过期就如实说，并标明哪些成交是回补推演出来的。"""
    meta = proc_state.get("meta") or {}
    prov = proc_state.get("provenance") or {}
    last = meta.get("perp_last_close")
    stale = meta.get("perp_stale")
    if mode == "demo":
        stale = False            # 合成序列谈「过期」没有意义，避免误标
    failed = proc_state.get("ok") is False
    paused = bool(mode == "paper" and (failed or stale))
    if mode == "demo":
        note = "演示合成行情：只用于验证界面与规则，不可用于判断真实行情"
    elif failed:
        note = proc_state.get("error") or "永续行情不可用，账本已暂停"
    elif stale:
        note = (f"永续 4H 最后可信收盘 {_fmt(last)}，已超过 4 小时 + 30 分钟宽限未更新："
                "已暂停基于永续源的新信号，现货镜像仅用于图表展示，不写入永续账本")
    else:
        note = f"永续 4H 已同步至 {_fmt(last)}"
    if paused and snap_age_h is not None:
        # 停摆后页面仍会渲染停摆前最后一份快照，必须说明它不是当前行情。
        note = f"{note}；页面展示的是停摆前最后一份快照（{snap_age_h} 小时前），不代表当前可用行情"
    return {
        "bar_market": meta.get("market"),
        "daily_market": meta.get("bars1_market"),
        "last_close_ts": last,
        "last_close_text": _fmt(last),
        "stale": bool(stale),
        "paused": paused,
        "snapshot_age_h": snap_age_h,
        "note": note,
        "provenance": [{"key": k, "label": _PROV_LABELS.get(k, k), "count": v}
                       for k, v in sorted(prov.items(), key=lambda x: -x[1])],
    }


def dashboard(mode: str = "demo", as_of: int | None = None, cfg: dict | None = None) -> dict:
    if cfg is None:
        from .config import load_config
        cfg = load_config()
    snap = db.get_snapshot("replay" if mode == "replay" else mode, as_of) if mode != "replay" else None
    if mode == "replay" and as_of is not None:
        snap = db.snapshot_at("paper", as_of) or db.snapshot_at("demo", as_of)
    if not snap:
        rng = db.snapshot_range(mode if mode != "replay" else "paper")
        return {"ok": False, "error": "无给定时间点的可见快照",
                "available": rng, "mode": mode, "as_of": as_of}
    if mode == "replay":
        snap = dict(snap, mode="replay")
    funding = _latest_obs("FUNDING_BN", snap["as_of"], mode)
    oi = _latest_obs("OI_BTC_BN", snap["as_of"], mode)
    oi_live = False
    if mode == "paper" and not oi:
        # OI 是实时指标，快照 as_of 是最后收盘价时间；面板单独标注实时来源，
        # 决策引擎仍按 available_at 严格防未来函数。
        oi = _latest_obs_live("OI_BTC_BN", mode)
        oi_live = oi is not None
    mvrv = _mvrv_summary(snap, mode)
    with db.read_tx() as con:
        recv_row = con.execute(
            "SELECT MAX(last_success) ts FROM sources WHERE last_success IS NOT NULL "
            "AND source IN ('COLLECTOR','BINANCE','BINANCE_PUBLIC','GATEIO_DERIV','BINANCE_WS')"
        ).fetchone()
        push_row = con.execute("SELECT value FROM meta WHERE key='sse_last_push'").fetchone()
    last_receive_ts = recv_row["ts"] if recv_row else None
    last_push_ts = int(push_row["value"]) if push_row and push_row["value"] else None
    ledger_mode = "demo" if mode == "demo" else "paper"
    proc_state = _REBUILD_STATE.get(ledger_mode, {})
    last_process_ts = proc_state.get("ts")
    with db.read_tx() as con:
        closed = con.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(net_r),0) r FROM paper_orders WHERE status='closed' AND mode=?",
            (ledger_mode,),
        ).fetchone()
        open_n = con.execute(
            "SELECT COUNT(*) n FROM paper_orders WHERE status='open' AND mode=?", (ledger_mode,)
        ).fetchone()
    q = _quote(snap)
    return {
        "ok": True, "mode": mode, "as_of": snap["as_of"],
        "as_of_text": datetime.fromtimestamp(snap["as_of"], UTC).strftime("%Y-%m-%d %H:%M"),
        "snapshot_id": snap["snapshot_id"],
        "header": {
            "name": "恒星 BTC 日线 + 4H 顶底与波段裁决台",
            "symbol": cfg["symbol"],
            "venue": ("Binance USDⓈ-M BTCUSDT 永续" if _REBUILD_STATE.get(mode, {}).get("source") == "BINANCE"
                      else "Binance BTCUSDT 现货（公共数据镜像）" if _REBUILD_STATE.get(mode, {}).get("source") == "BINANCE_PUBLIC"
                      else "Binance USDⓈ-M BTCUSDT 永续（演示）"),
            "mode_label": {"demo": "离线演示", "paper": "模拟撮合", "replay": "历史回放"}[mode],
            "beijing_time": datetime.fromtimestamp(int(time.time()), UTC).astimezone().strftime("%Y-%m-%d %H:%M:%S"),
            "decision_time": snap["as_of"], "decision_close": _fmt(snap["as_of"]),
            "quote": q,
            "market": _market_status(mode, proc_state, snap_age_h=round(
                (int(time.time()) - snap["as_of"]) / 3600, 1)),
            "diagnostics": {
                "schema_version": db.SCHEMA_VERSION,
                "migration": db.migration_report(),
                "rebuild": {k: proc_state.get(k) for k in
                            ("ok", "error", "bars", "source", "provenance", "meta")},
            },
            "mvrv": mvrv,
            "premium": {"value": None, "unit": "USD/BTC", "quality": "缺测",
                        "reason": "需要同步 BTC-USD / BTC-USDT 中间价与 USDT/USD，时差上限 10s"},
            "funding": {
                "bn": {"value": funding["value"] if funding else None,
                       "unit": "decimal/8h", "ts": funding["observed_at"] if funding else None,
                       "source": funding["source"] if funding else None,
                       "method": funding["method"] if funding else None},
                "okx": {"value": None, "quality": "缺测", "reason": "对照源未接入"},
            },
            "status": {
                "last_receive": _fmt(last_receive_ts), "last_receive_ts": last_receive_ts,
                "last_process": proc_state.get("at"), "last_process_ts": last_process_ts,
                "last_push": _fmt(last_push_ts), "last_push_ts": last_push_ts,
                "equity": round(10000 * (1 + closed["r"] * cfg["risk_budget_usd"] / 10000), 2),
                "positions": open_n["n"], "closed_trades": closed["n"],
                "closed_text": "尚无已平仓交易" if closed["n"] == 0 else None,
            },
            "data_source": _REBUILD_STATE.get(mode, {}).get("source", "DEMO"),
            "source_hint": "离线演示数据（不可用于投资决策）"
                if (mode == "demo" or _REBUILD_STATE.get(mode, {}).get("source") == "DEMO")
                else ("Binance 公共镜像现货行情 + Gate.io 资金费率/OI 跨源补位 + 模拟撮合"
                      if (_REBUILD_STATE.get(mode, {}).get("source") == "BINANCE_PUBLIC"
                          and funding and funding.get("source") == "GATEIO")
                      else ("Binance 公共镜像现货真实行情 + 模拟撮合（资金费/OI 缺测）"
                            if _REBUILD_STATE.get(mode, {}).get("source") == "BINANCE_PUBLIC"
                            else "Binance 真实历史 + 模拟撮合")),
        },
        "verdict": snap["verdict"],
        "alerts": _alerts_enriched(snap, mode),
        "metrics": _enrich_metrics(snap["metrics"], mode, oi, oi_live,
                                   _REBUILD_STATE.get(mode, {}).get("source")),
        "db": _db_enriched(snap["db"], mode),
        "t2": _engine_enriched(snap["t2"], "T2", mode, q, cfg),
        "t1": _engine_enriched(snap["t1"], "T1", mode, q, cfg),
        "funding_coverage": _funding_coverage(mode),
        "chart": snap["chart"],
        "health": health(),
        "config": cfg,
        "version": VERSION,
        "config_hash": config_hash(cfg),
        "oi": {"value": oi["value"] if oi else None, "unit": "BTC", "ts": oi["observed_at"] if oi else None,
               "source": oi["source"] if oi else None, "method": oi["method"] if oi else None,
               "live": oi_live},
    }


_CYCLE_CACHE: dict[tuple, list[dict]] = {}


def _cycle_events(bars: list[dict], mode: str, end: int) -> list[dict]:
    """周期事件：当时信号 + 人工注释 + 事后极值，并标注快照可得性。

    纯函数结果按（模式/首尾时点/根数）缓存：缩放、切对数轴都不会重算。
    """
    from . import cycle

    if not bars:
        return []
    key = (mode, len(bars), bars[0]["open_ts"], bars[-1]["open_ts"])
    if key in _CYCLE_CACHE:
        markers = copy.deepcopy(_CYCLE_CACHE[key])
    else:
        markers = cycle.cycle_markers(bars)
        _CYCLE_CACHE[key] = copy.deepcopy(markers)

    # 人工注释：只作观察记录，不进入绩效
    with db.read_tx() as con:
        notes = con.execute(
            "SELECT ts, title, detail FROM events WHERE kind='MANUAL_NOTE' "
            "AND mode=? AND ts<=? ORDER BY ts", (mode, end),
        ).fetchall()
        snaps = con.execute(
            "SELECT snapshot_id, as_of FROM snapshots WHERE mode=? AND as_of<=? ORDER BY as_of",
            (mode, end),
        ).fetchall()
    for r in notes:
        markers.append({
            "kind": "note", "category": "manual", "label": r["title"] or "人工注释",
            "ts": r["ts"], "price": None, "first_visible": r["ts"],
            "version": "manual", "rule": "人工注释（不进入策略绩效）",
            "reason": r["detail"] or "人工观察记录",
        })

    # 快照可得性：信号当日或之后 2 天内是否有封存快照，决定能否「回到当时」
    snap_by_day: dict[int, dict] = {}
    for s in snaps:
        snap_by_day.setdefault(int(s["as_of"]) // 86400, dict(s))
    for m in markers:
        m["has_snapshot"] = False
        m["snapshot_id"] = None
        m["snapshot_ts"] = None
        if m.get("category") != "signal":
            continue
        for d in (0, 1, 2):
            hit = snap_by_day.get(int(m["first_visible"] or m["ts"]) // 86400 + d)
            if hit:
                m.update(has_snapshot=True, snapshot_id=hit["snapshot_id"],
                         snapshot_ts=hit["as_of"])
                break
    markers.sort(key=lambda m: m["ts"])
    return markers


def chart(view: str, mode: str, as_of: int | None = None, snapshot_id: str | None = None,
          cfg: dict | None = None, window_bars: int = 90, history_bars: int = 240) -> dict:
    if cfg is None:
        from .config import load_config
        cfg = load_config()
    snap = db.get_snapshot(mode if mode != "replay" else "paper", as_of)
    if not snap:
        snap = db.get_snapshot("demo", as_of)
    if not snap:
        return {"ok": False, "error": "无可用快照"}
    end = snap["as_of"]
    if mode == "demo":
        c4 = [dict(r) for r in db.load_candles("4h", "PERP")]
        # 演示日线用独立 venue，避免与真实现货日线共用唯一键而写不进去
        c1 = ([dict(r) for r in db.load_candles("1d", "SPOT")]
              + [dict(r) for r in db.load_candles("1d", "SPOT", venue="BINANCE_DEMO")])
        c4 = [r for r in c4 if r.get("source") == "DEMO"]
        c1 = [r for r in c1 if r.get("source") == "DEMO"]
    else:
        with db.read_tx() as con:
            rr4 = con.execute(
                "SELECT open_ts,close_ts,o,h,l,c,v,taker_buy_quote,final,source,received_at "
                "FROM candles WHERE tf='4h' AND final=1 AND source IN ('BINANCE','BINANCE_WS') ORDER BY open_ts"
            ).fetchall()
            rr1 = con.execute(
                "SELECT open_ts,close_ts,o,h,l,c,v,taker_buy_quote,final,source,received_at,price_type "
                "FROM candles WHERE tf='1d' AND final=1 AND source IN ('BINANCE','BINANCE_PUBLIC') ORDER BY open_ts"
            ).fetchall()
        c4 = [dict(r) for r in rr4]
        # 同一交易日可能同时有永续与现货日线：展示层取永续优先，不把两份拼成重复序列
        picked: dict[int, dict] = {}
        for r in (dict(x) for x in rr1):
            cur = picked.get(r["open_ts"])
            if cur is None or (cur["price_type"] != "PERP" and r["price_type"] == "PERP"):
                picked[r["open_ts"]] = r
        c1 = [picked[k] for k in sorted(picked)]
        if len(c4) < 200:
            # 现货 4H 只用于展示（图表/十字线），不参与 paper 账本撮合
            with db.read_tx() as con:
                rr4 = con.execute(
                    "SELECT open_ts,close_ts,o,h,l,c,v,taker_buy_quote,final,source,received_at "
                    "FROM candles WHERE tf='4h' AND final=1 AND source='BINANCE_PUBLIC' ORDER BY open_ts"
                ).fetchall()
            c4 = [dict(r) for r in rr4]
    if view == "cycle":
        bars = [b for b in c1 if b["close_ts"] <= end]
        rows = [[b["open_ts"], b["c"]] for b in bars]
        markers = _cycle_events(bars, mode, end)
        years = []
        for b in bars:
            if b["open_ts"] % 86400 == 0:
                d = datetime.fromtimestamp(b["open_ts"], UTC)
                if d.month == 1 and d.day == 1:
                    years.append({"ts": b["open_ts"], "label": str(d.year)})
        cov = {
            "from": rows[0][0] if rows else None,
            "to": rows[-1][0] if rows else None,
            "days": len(rows),
            "years": round(len(rows) / 365.25, 2) if rows else 0,
        }
        # 样本内 = 有封存快照、可做「回到当时」的区间；更早的日线属样本外历史
        with db.read_tx() as con:
            sr = con.execute(
                "SELECT MIN(as_of) AS a, MAX(as_of) AS b FROM snapshots WHERE mode=?",
                ("demo" if mode == "demo" else "paper",),
            ).fetchone()
        sample = {"from": sr["a"], "to": sr["b"]} if sr and sr["a"] else None
        return {
            "ok": True, "view": "cycle", "market": "SPOT 日线（长周期）",
            "range": {"from": cov["from"], "to": cov["to"]},
            "coverage": cov, "sample": sample,
            "out_of_sample": ({"from": cov["from"], "to": (sample["from"] - 86400) if sample else cov["to"]}
                              if cov["from"] and (not sample or sample["from"] > cov["from"]) else None),
            "rows": rows, "markers": markers, "years": years,
            "current": {"ts": end, "price": snap["quote"]["value"]},
        }
    if view == "4h":
        # 一次取足 240 根（40 天）用于回看，前端默认只显示最近 90 根（15 天），滑块再往回拖
        bars = [b for b in c4 if b["close_ts"] <= end][-int(history_bars):]
        from .indicators import ema, wilder_atr
        closes = [b["c"] for b in bars]
        full = [b["c"] for b in c4 if b["close_ts"] <= end]
        e_full = ema(full, 20)
        e = e_full[-len(bars):]
        atr = wilder_atr([b["h"] for b in bars], [b["l"] for b in bars], closes, 14)
        proj = projection(closes[-1], snap["chart"]["ema20"] or closes[-1], cfg["projection"]["hours"])
        with db.read_tx() as con:
            stops = con.execute(
                "SELECT ts,price,stage,reason FROM stops WHERE ts<=? ORDER BY ts DESC LIMIT 12", (end,)
            ).fetchall()
            fills = con.execute(
                "SELECT ts,price,note,order_id FROM fills WHERE ts<=? ORDER BY ts DESC LIMIT 12", (end,)
            ).fetchall()
        src = bars[-1].get("source") if bars else None
        t2, t1 = snap.get("t2") or {}, snap.get("t1") or {}
        positions = []
        if t2.get("has_position"):
            positions.append({
                "engine": "T2", "label": "4H 引擎", "tf": "4H",
                "side": t2.get("side"), "qty": t2.get("qty"), "entry": t2.get("entry"),
                "entry_ts": t2.get("entry_ts"),
                "stop": t2.get("protection") if t2.get("protection") is not None else t2.get("stop"),
                "reverse_level": t2.get("reverse_level"),
            })
        if t1.get("has_position"):
            positions.append({
                "engine": "T1", "label": "日线引擎", "tf": "1D",
                "side": t1.get("side"), "qty": t1.get("qty"), "entry": t1.get("entry"),
                "entry_ts": t1.get("entry_ts"), "stop": t1.get("protection"),
                "reverse_level": t1.get("reverse_level"),
            })
        highs = [b["h"] for b in bars]
        lows = [b["l"] for b in bars]
        return {
            "ok": True, "view": "4h",
            "market": ("SPOT 4H（公共数据镜像，短周期）" if src == "BINANCE_PUBLIC"
                       else "PERP 4H（短周期）"),
            "bars": [[b["open_ts"] * 1000, b["o"], b["c"], b["l"], b["h"]] for b in bars],
            "ema20": [[b["open_ts"] * 1000, ev] for b, ev in zip(bars, e) if ev],
            "atr14": [[b["open_ts"] * 1000, av] for b, av in zip(bars, atr) if av],
            "protection_4h": snap["chart"]["protection_4h"],
            "protection_1d": snap["chart"]["protection_1d"],
            "reference_bottom": snap["chart"]["reference_bottom"],
            "current": {"ts": end, "price": closes[-1],
                        "bar_ts": bars[-1]["open_ts"] if bars else None},
            "projection": proj,
            "window": {
                "bars": len(bars), "default_bars": min(int(window_bars), len(bars)),
                "from": bars[0]["open_ts"] if bars else None,
                "to": bars[-1]["open_ts"] if bars else None,
                "hours": 4,
            },
            "stats": {
                "high": max(highs) if highs else None,
                "low": min(lows) if lows else None,
                "change_pct": (round((closes[-1] / closes[0] - 1) * 100, 2)
                               if len(closes) > 1 and closes[0] else None),
                "atr14": next((v for _t, v in reversed(
                    [[b["open_ts"] * 1000, av] for b, av in zip(bars, atr) if av])), None),
            },
            "positions": positions,
            "events": {
                "stops": [dict(r) for r in stops], "fills": [dict(r) for r in fills],
            },
        }
    return {"ok": False, "error": "未知图表视图"}


def snapshot_times(mode: str, limit: int = 400) -> dict:
    with db.read_tx() as con:
        rows = con.execute(
            "SELECT as_of FROM snapshots WHERE mode=? ORDER BY as_of DESC LIMIT ?",
            (mode, limit),
        ).fetchall()
    return {"ok": True, "times": [r["as_of"] for r in rows]}


def events(after_id: int = 0, mode: str | None = None) -> dict:
    return {"ok": True, "events": db.list_events(after_id)}


def trades(engine: str | None = None, mode: str | None = None) -> dict:
    rows = db.list_trades(engine, mode=mode)
    out_rows = []
    for r in rows:
        item = dict(r)
        if r["status"] == "closed" and r["initial_risk"]:
            # 毛 R 只含价格损益；净 R = 毛 R − 双边手续费 + 带符号资金费
            item["gross_r"] = round(r["pnl"] / r["initial_risk"], 4)
            item["fee_r"] = round(r["fee"] / r["initial_risk"], 4)
            item["funding_r"] = round(r["funding"] / r["initial_risk"], 4)
        else:
            item["gross_r"] = item["fee_r"] = item["funding_r"] = None
        out_rows.append(item)
    closed = [r for r in out_rows if r["status"] == "closed"]
    wins = [r for r in closed if r["net_r"] > 0]
    losses = [r for r in closed if r["net_r"] < 0]
    pf = (sum(r["net_r"] for r in wins) / abs(sum(r["net_r"] for r in losses))
          if losses and sum(r["net_r"] for r in losses) != 0 else None)
    return {
        "ok": True, "trades": out_rows,
        "summary": {
            "closed": len(closed), "wins": len(wins), "losses": len(losses),
            "net_r": round(sum(r["net_r"] for r in closed), 3),
            "gross_r": round(sum(r["gross_r"] or 0 for r in closed), 3),
            "fee_usd": round(sum(r["fee"] or 0 for r in closed), 2),
            "funding_usd": round(sum(r["funding"] or 0 for r in closed), 2),
            "profit_factor": round(pf, 3) if pf is not None else None,
            "pf_reason": None if pf is not None else ("无成交" if not closed else "无负净收益成交"),
        },
        "funding_coverage": _funding_coverage(mode or "paper"),
        "cost_model": {"taker_fee_rate": "见 /api/config", "slippage_bps": "见 /api/config",
                       "note": "毛 R 仅价格损益；净 R 扣双边手续费并加带符号资金费，滑点已体现在模拟成交价"},
    }


# --------------------------------------------------------------- 绩效与回测
_BACKTEST_CACHE: dict[str, dict] = {}
_RESEARCH_STATE: dict[str, Any] = {"running": False}

# 第一批修复改了撮合时序，修正前跑出来的绩效数字不再等价，统一挂这条标记。
MATCHING_REVISION = (
    "撮合逻辑已修正（日线信号不再提前成交、开仓当根止损生效），"
    "本区数字为修正前口径，标记「待重算」；点「重新回测」后以新口径为准。"
)


def research_state() -> dict:
    return {"coverage": db.research_coverage("4h"), "backfill": dict(_RESEARCH_STATE),
            "cached": len(_BACKTEST_CACHE)}


def research_backfill(years: int = 3) -> dict:
    """后台回补 4H 长历史。只写 candles_research，不影响生产重建。"""
    if _RESEARCH_STATE.get("running"):
        return {"ok": True, "running": True, "started_at": _RESEARCH_STATE.get("started_at")}
    _RESEARCH_STATE.update(running=True, years=years, started_at=_fmt(int(time.time())),
                           error=None, result=None)

    def work() -> None:
        try:
            res = datafeed.ensure_4h_history(int(years * 365))
            _RESEARCH_STATE.update(result=res, error=None if res.get("ok") else res.get("error"))
        except Exception as exc:  # 网络/代理异常不能把状态卡在 running
            _RESEARCH_STATE.update(error=f"{type(exc).__name__}: {exc}")
        finally:
            _RESEARCH_STATE.update(running=False, finished_at=_fmt(int(time.time())))
            _BACKTEST_CACHE.clear()

    threading.Thread(target=work, daemon=True, name="research-backfill").start()
    return {"ok": True, "running": True, "years": years}


def _research_bars(years: int) -> list[dict]:
    cutoff = int(time.time()) - int(years * 365 * 86400)
    return [b for b in db.load_research_candles("4h") if b["open_ts"] >= cutoff]


def backtest(years: int = 3, cfg: dict | None = None, refresh: bool = False) -> dict:
    """在内存里跑长样本：不写快照、不写账本，只回答「这套规则长期怎么样」。"""
    if cfg is None:
        cfg = load_config()
    bars4 = _research_bars(years)
    stored = db.research_coverage("4h")
    if len(bars4) < 400:
        return {"ok": False, "needs_backfill": True, "requested_years": years,
                "stored_bars": stored["bars"],
                "error": f"研究库只有 {stored['bars']} 根 4H，不足 400 根；先回补长历史"}
    with db.read_tx() as con:
        bars1 = [dict(r) for r in con.execute(
            "SELECT open_ts,close_ts,o,h,l,c,v,taker_buy_quote,final,source,received_at "
            "FROM candles WHERE tf='1d' AND final=1 AND source IN ('BINANCE','BINANCE_PUBLIC') "
            "ORDER BY open_ts").fetchall()]
        obs = [dict(r) for r in con.execute(
            "SELECT source,metric,symbol,observed_at,revision,available_at,received_at,unit,"
            "value,quality,method FROM observations ORDER BY available_at, observed_at").fetchall()]
    obs = [r for r in obs if not str(r["source"]).startswith("DEMO_")]
    obs_max = max((r["available_at"] for r in obs), default=0)
    key = "|".join(str(x) for x in (years, config_hash(cfg), len(bars4),
                                    bars4[-1]["open_ts"], len(bars1), obs_max))
    if not refresh and key in _BACKTEST_CACHE:
        return _BACKTEST_CACHE[key]
    t0 = time.monotonic()
    run = EngineRun(cfg, bars4, bars1, [r for r in obs if r["metric"] == "MVRV"],
                    [r for r in obs if r["metric"] != "MVRV"], [], mode="backtest", light=True)
    result = run.run()
    warmup = int(cfg["t2"]["warmup_bars"])
    coverage = {
        "bars": len(bars4), "daily_bars": len(bars1),
        "from": bars4[0]["open_ts"], "to": bars4[-1]["open_ts"],
        "days": round(len(bars4) * 4 / 24, 1),
        "effective_from": bars4[min(warmup, len(bars4) - 1)]["open_ts"],
        "requested_years": years, "stored_bars": stored["bars"],
        "source": "research 4H（现货镜像分页回补）+ 生产日线",
        "run_elapsed_s": None,
    }
    want_days = years * 365
    shortage = coverage["days"] < want_days * 0.95
    coverage["short"] = shortage
    coverage["note"] = (f"研究库只覆盖 {coverage['days']} 天，未达请求的 {years} 年"
                        if shortage else None)
    notes = [f"请求 {years} 年，研究库实际覆盖 {coverage['days']} 天"
             f"（{_fmt(coverage['from'])} → {_fmt(coverage['to'])}）。"
             + ("回补更多历史需再跑一次「回补 4H 历史」。" if shortage else "")]
    out = stats_mod.summarize(
        result["orders"], cfg, mode="backtest", source="backtest", coverage=coverage,
        extra_notes=notes + [
            f"前 {warmup} 根 4H 为指标预热（EMA50），实际可交易区间从 "
            f"{_fmt(coverage['effective_from'])} 起。",
            "回测用内存撮合，不写快照；与页面上的在线研究账本相互独立。",
            "MVRV 只有演示源，在线研究/回测里 DB 引擎因此从未开闸——这是数据缺口，不是规则结论。",
        ],
    )
    out["coverage"]["run_elapsed_s"] = round(time.monotonic() - t0, 2)
    out["config_hash"] = config_hash(cfg)
    out["open_orders"] = [{k: o.get(k) for k in ("engine", "side", "entry", "entry_ts",
                                                 "initial_stop", "qty")}
                          for o in result["orders"] if o.get("status") != "closed"]
    _BACKTEST_CACHE.clear()
    _BACKTEST_CACHE[key] = out
    return out


def stats(mode: str = "paper", source: str = "ledger", years: float = 3,
          cfg: dict | None = None, refresh: bool = False) -> dict:
    if source == "backtest":
        out = backtest(int(years), cfg, refresh)
        out["matching_note"] = MATCHING_REVISION
        notes = out.get("notes")
        if isinstance(notes, list):
            notes.insert(0, MATCHING_REVISION)
        return out
    if cfg is None:
        cfg = load_config()
    ledger_mode = "paper" if mode != "demo" else "demo"
    rows = db.list_trades(mode=ledger_mode, limit=5000)
    closed = [r for r in rows if r["status"] == "closed"]
    enter = [r["entry_ts"] for r in rows if r.get("entry_ts")]
    exit_ = [r["exit_ts"] for r in closed if r.get("exit_ts")]
    coverage = {
        "bars": None, "from": min(enter) if enter else None,
        "to": max(exit_) if exit_ else None,
        "days": (round((max(exit_) - min(enter)) / 86400, 1)
                 if enter and exit_ else None),
        "source": "封存快照重放出的模拟账本",
        "note": "账本样本长度 = 已封存 4H 快照范围；要看几年，请切到长样本回测",
    }
    out = stats_mod.summarize(rows, cfg, mode=ledger_mode, source="ledger",
                              coverage=coverage)
    if ledger_mode == "demo":
        out["notes"].insert(0,
            "当前是演示账本：合成 4H 序列的 lag-1 自相关 −0.069（真实 −0.010），"
            "趋势突破规则在合成噪声上系统性吃亏，这里的负 R 只说明链路在跑，"
            "规则结论请看「长样本回测」。")
    out["config_hash"] = config_hash(cfg)
    out["funding_coverage"] = _funding_coverage(ledger_mode)
    out["matching_note"] = MATCHING_REVISION
    out["notes"].insert(0, MATCHING_REVISION)
    out["open_orders"] = [{k: o.get(k) for k in ("engine", "side", "entry", "entry_ts",
                                                 "initial_stop", "qty")}
                          for o in rows if o["status"] != "closed"]
    return out


def verify_replay(cfg: dict | None = None) -> dict:
    """相同输入重建两次，比较快照与账本的规范哈希。"""
    if cfg is None:
        from .config import load_config
        cfg = load_config()
    bars4, bars1, obs, levels, _ = _load_inputs("paper", cfg)
    hashes = []
    for _ in range(2):
        run = EngineRun(cfg, bars4, bars1, [r for r in obs if r["metric"] == "MVRV"],
                        [r for r in obs if r["metric"] != "MVRV"], levels, mode="verify")
        res = run.run()
        payload = json.dumps(
            {"snap": res["snapshots"][-1], "orders": res["orders"], "stops": res["stops"]},
            sort_keys=True, ensure_ascii=False,
        )
        hashes.append(hashlib.sha256(payload.encode()).hexdigest())
    return {"ok": hashes[0] == hashes[1], "hashes": hashes,
            "bars": len(bars4), "version": VERSION, "config_hash": config_hash(cfg)}


IMPORT_METRICS = {
    "DVOL": ("指数", "DVOL 指数（年化隐含波动率，%）"),
    "GEX": ("指数", "按行权价汇总的 gamma 敞口（USD），正负号按 dealer 视角"),
    "PUT_OI_WALL": ("指数", "单档 Put 未平仓量（BTC）；symbol 位填 BTC-P-<行权价>"),
    "OI_BTC_BN": ("持仓", "永续合约未平仓量，换算为 BTC 数量"),
    "MVRV": ("链上", "MVRV 比率"),
    "PREMIUM_USD": ("溢价", "BTC-USD 相对现货溢价（%）"),
}


def import_template(kind: str = "dvol_gex") -> str:
    """导入模板：字段口径与示例行，避免用户猜列名。"""
    head = ("source,metric,symbol,observed_at,available_at,value,unit,quality,method,reason\n")
    ts = int(time.time() // 3600 * 3600)
    if kind == "oi":
        rows = [
            f"IMPORTED,OI_BTC_BN,BTCUSDT,{ts},{ts},68420.5,BTC,imported,CSV 手工导入,"
            "交易所合约页读数\n",
        ]
        note = "# OI 单位必须是 BTC（张数×合约面值），不要直接填张数或名义美元\n"
    elif kind == "mvrv":
        rows = [f"IMPORTED,MVRV,BTC,{ts - 86400},{ts},1.87,ratio,imported,CSV 手工导入,链上数据站日更\n"]
        note = "# MVRV 建议给日更值，observed_at 用数据发布日期，available_at 用实际可得时间\n"
    else:
        rows = [
            f"IMPORTED,DVOL,BTC,{ts},{ts},48.6,%,imported,CSV 手工导入,Deribit DVOL 日线\n",
            f"IMPORTED,GEX,BTC,{ts},{ts},-215000000,USD,imported,CSV 手工导入,按行权价汇总 gamma\n",
            f"IMPORTED,PUT_OI_WALL,BTC-P-60000,{ts},{ts},1820.4,BTC,imported,CSV 手工导入,近月 Put 集中位\n",
            f"IMPORTED,PUT_OI_WALL,BTC-P-58000,{ts},{ts},1240.9,BTC,imported,CSV 手工导入,近月 Put 集中位\n",
        ]
        note = ("# PUT_OI_WALL 每档一行，symbol 用 BTC-P-<行权价>；GEX 单位 USD，"
                "负值表示 dealer 净空 gamma。导入值同样受 available_at 裁剪\n")
    return note + head + "".join(rows)


def import_observations(rows: list[dict]) -> dict:
    required = {"source", "metric", "symbol", "observed_at", "available_at", "value", "unit"}
    for r in rows:
        missing = required - set(r)
        if missing:
            return {"ok": False, "error": f"缺少字段: {sorted(missing)}", "row": r}
    warnings: list[str] = []
    for r in rows:
        metric = str(r.get("metric") or "").upper()
        r["metric"] = metric
        if metric not in IMPORT_METRICS:
            warnings.append(f"未登记指标 {metric}：不会进入任何指标列，仅留存原始观测")
        if metric == "PUT_OI_WALL":
            sym = str(r.get("symbol") or "")
            if not sym.upper().startswith("BTC"):
                r["symbol"] = f"BTC-P-{sym}"
            if _strike_from_symbol(r["symbol"]) is None:
                warnings.append(f"PUT_OI_WALL 的 symbol「{r['symbol']}」取不到行权价，该档不会显示")
        try:
            r["observed_at"] = int(r["observed_at"])
            r["available_at"] = int(r["available_at"])
        except (TypeError, ValueError):
            return {"ok": False, "error": "observed_at / available_at 必须是 Unix 秒"}
        if r["available_at"] < r["observed_at"]:
            warnings.append("available_at 早于 observed_at，已按 observed_at 处理（防未来函数）")
            r["available_at"] = r["observed_at"]
        r.setdefault("revision", 1)
        r.setdefault("received_at", _fmt(int(time.time())))
        r.setdefault("quality", "imported")
        r.setdefault("method", "user CSV import")
        r.setdefault("reason", None)
    n = db.upsert_observations(rows)
    return {"ok": True, "imported": n, "warnings": warnings,
            "metrics": sorted({r["metric"] for r in rows})}


def _strike_from_symbol(symbol: str) -> float | None:
    for part in str(symbol or "").replace("_", "-").split("-"):
        try:
            v = float(part)
        except (TypeError, ValueError):
            continue
        if v > 0:
            return v
    return None

