"""研究 v1 引擎：DB / T2 / T1，共享保护，模拟撮合与账本。
所有状态由已收盘 K 线驱动；同一输入 + 同一配置重放得到完全相同的结果。
"""
from __future__ import annotations

import bisect
import hashlib
import json
import math
import time
from datetime import datetime, timezone
from typing import Any

from .config import config_hash
from .indicators import ema, percentile, projection, wilder_atr, wilder_rsi

VERSION = "research-v1.0"

# 观测来源 → 展示标签；跨源补位必须如实标注，不冒充 Binance 主源
_VENUE_LABELS = {
    "BINANCE": ("Binance USDⓈ-M BTCUSDT 永续", ["BINANCE"], "仅 BN"),
    "BINANCE_PUBLIC": ("Binance 现货 BTCUSDT（公共镜像，无永续 OI）",
                       ["BINANCE_PUBLIC"], "仅现货镜像"),
    "GATEIO": ("Gate.io BTC_USDT 永续（跨源补位，非 Binance）",
               ["GATEIO"], "仅 GATE · 跨源补位"),
    "IMPORTED": ("导入观测（CSV，方法与来源见 method）", ["IMPORTED"], "导入"),
    "DEMO_DERIV": ("演示合成 OI（DEMO_DERIV）", ["DEMO"], "演示合成"),
}


def _venue_label(src: str | None) -> tuple[str | None, list[str], str | None]:
    """来源标签唯一口径：跨源补位与 CSV 导入都必须如实标注，不能冒充原始交易所。"""
    if not src:
        return (None, [], None)
    if src in _VENUE_LABELS:
        return _VENUE_LABELS[src]
    if str(src).upper().startswith("IMPORTED"):
        base = _VENUE_LABELS["IMPORTED"]
        return (f"{base[0]}·{src}", [src], "导入")
    return (src, [src], None)


def _fmt(ts: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _strike_of(symbol: str) -> float | None:
    """从选项符号取行权价：BTC-P-60000 / BTC-60000-P / 60000 均可用。"""
    for part in str(symbol or "").replace("_", "-").split("-"):
        try:
            v = float(part)
        except (TypeError, ValueError):
            continue
        if v > 0:
            return v
    return None


def _decision_id(engine: str, ts: int, ch: str, mode: str = "demo") -> str:
    raw = f"{mode}|{engine}|{ts}|{ch}"
    return engine.lower() + "-" + hashlib.sha1(raw.encode()).hexdigest()[:12]


def _round(x: float | None, n: int = 2) -> float | None:
    return round(x, n) if isinstance(x, (int, float)) and math.isfinite(x) else None


class EngineRun:
    def __init__(self, cfg: dict, bars4: list[dict], bars1: list[dict],
                 mvrv: list[dict], aux: list[dict], levels: list[dict],
                 mode: str = "demo", light: bool = False):
        self.cfg = cfg
        self.ch = config_hash(cfg)
        self.bars = bars4
        self.daily = bars1
        self.mode = mode
        # light=True 时不构造快照（判词/指标/警报），只跑撮合：长样本回测用
        self.light = light
        self.snapshots: list[dict] = []
        self.decisions: list[dict] = []
        self.orders: list[dict] = []
        self.fills: list[dict] = []
        self.stops: list[dict] = []
        self.alerts: list[dict] = []
        self.events: list[dict] = []
        self.last_decision: dict[str, str] = {}
        self._seq = 0

        c4 = [b["c"] for b in bars4]
        h4 = [b["h"] for b in bars4]
        l4 = [b["l"] for b in bars4]
        self.ema20 = ema(c4, cfg["t2"]["ema_fast"])
        self.ema50 = ema(c4, cfg["t2"]["ema_slow"])
        self.atr4 = wilder_atr(h4, l4, c4, cfg["db"]["atr_period"])
        self.rsi4 = wilder_rsi(c4, 14)

        c1 = [b["c"] for b in bars1]
        h1 = [b["h"] for b in bars1]
        l1 = [b["l"] for b in bars1]
        self.ema50d = ema(c1, cfg["t1"]["ema_slow"])
        self.atr1 = wilder_atr(h1, l1, c1, 14)

        self.mvrv = self._prepare_mvrv(mvrv)
        self.funding = self._prepare_funding(aux)
        self.levels = levels
        self._mvrv_avail = [r["available_at"] for r in self.mvrv]
        self._aux = {}
        for metric in ("OI_BTC_BN", "DVOL", "GEX"):
            rows = self._dedupe_obs(
                [r for r in aux if r["metric"] == metric and r["value"] is not None]
            )
            self._aux[metric] = ([r["available_at"] for r in rows],
                                 [r["value"] for r in rows],
                                 [r.get("source") for r in rows])
        # Put OI 集中位按行权价分行存储（observations 的 symbol 位放 BTC-P-<strike>），
        # 因此不能走上面的「同一时点只留一条」去重。
        self._put_walls: dict[str, tuple[list[int], list[float], list[str]]] = {}
        for r in aux:
            if r.get("metric") != "PUT_OI_WALL" or r.get("value") is None:
                continue
            sym = r.get("symbol") or ""
            avail, vals, srcs = self._put_walls.setdefault(sym, ([], [], []))
            avail.append(r["available_at"])
            vals.append(float(r["value"]))
            srcs.append(r.get("source"))
        for sym, (avail, vals, srcs) in list(self._put_walls.items()):
            order = sorted(range(len(avail)), key=lambda k: avail[k])
            self._put_walls[sym] = ([avail[k] for k in order],
                                    [vals[k] for k in order],
                                    [srcs[k] for k in order])
        self._put_strike = {sym: _strike_of(sym) for sym in self._put_walls}
        self._daily_by_close = {d["close_ts"]: j for j, d in enumerate(bars1)}
        self._mvrv_cache: dict[int, dict | None] = {}

        self.positions: dict[str, dict | None] = {"DB": None, "T2": None, "T1": None}
        self.pending: dict[str, dict | None] = {"DB": None, "T2": None, "T1": None}
        self.db_state: dict[str, Any] = {
            "window": None, "count": 0, "allow_open": True, "last_signal": None,
            "state": "idle", "freeze_l": None, "window_end": None,
        }
        self.t1_state: dict[str, Any] = {
            "high_observation": None, "top_risk": None, "state": "warmup",
            "threshold": None, "last_daily_ts": None, "last_daily_close": None,
            "last_daily_ema50": None,
        }
        self.day_index = -1
        self._daily_closed: list[dict] = []
        self._last_daily_ts = 0
        self.markers: list[dict] = []

    # ---------------------------------------------------------------- 工具
    @staticmethod
    def _prepare_mvrv(rows: list[dict]) -> list[dict]:
        latest: dict[int, dict] = {}
        for r in rows:
            k = r["observed_at"]
            if k not in latest or r["revision"] >= latest[k]["revision"]:
                latest[k] = r
        return sorted(latest.values(), key=lambda r: (r["available_at"], r["observed_at"]))

    @staticmethod
    def _dedupe_obs(rows: list[dict]) -> list[dict]:
        """同一观测时点只保留一条：Binance 主源优先，其次跨源补位。"""
        latest: dict[int, dict] = {}
        for r in rows:
            k = r["observed_at"]
            cur = latest.get(k)
            if cur is None or (r.get("source") == "BINANCE" and cur.get("source") != "BINANCE"):
                latest[k] = r
        return sorted(latest.values(), key=lambda r: r["available_at"])

    @classmethod
    def _prepare_funding(cls, rows: list[dict]) -> list[dict]:
        out = [r for r in rows if r["metric"] == "FUNDING_BN" and r["value"] is not None]
        return cls._dedupe_obs(out)

    def _mvrv_at(self, ts: int) -> dict | None:
        cached = self._mvrv_cache.get(ts)
        if cached is not None:
            return cached
        hi = bisect.bisect_right(self._mvrv_avail, ts)
        best = None
        for r in self.mvrv[:hi]:
            if r["observed_at"] <= ts and (best is None or r["observed_at"] >= best["observed_at"]):
                best = r
        self._mvrv_cache[ts] = best
        return best

    def _aux_at(self, metric: str, ts: int):
        avail, values, _sources = self._aux.get(metric, ([], [], []))
        k = bisect.bisect_right(avail, ts)
        return values[k - 1] if k else None

    def _aux_src_at(self, metric: str, ts: int) -> str | None:
        """返回该时点可见观测的真实来源（跨源补位时必须如实标注）。"""
        avail, _values, sources = self._aux.get(metric, ([], [], []))
        k = bisect.bisect_right(avail, ts)
        return sources[k - 1] if k else None

    def _put_walls_at(self, ts: int, limit: int = 3) -> list[dict]:
        """该时点可见的 Put OI 集中位，按 OI 降序保留前 limit 档。"""
        out = []
        for sym, (avail, vals, srcs) in self._put_walls.items():
            k = bisect.bisect_right(avail, ts)
            if not k:
                continue
            out.append({"symbol": sym, "strike": self._put_strike.get(sym),
                        "oi_btc": _round(vals[k - 1], 4),
                        "source": srcs[k - 1], "observed_at": avail[k - 1]})
        out.sort(key=lambda r: (r["oi_btc"] or 0), reverse=True)
        return out[:limit]

    def _funding_cashflow(self, side: str, qty: float, entry: float,
                          t0: int, t1: int) -> float:
        total = 0.0
        for r in self.funding:
            if t0 < r["observed_at"] <= t1:
                # 多头付正费率，空头收正费率
                total += (-1 if side == "long" else 1) * qty * entry * float(r["value"])
        return total

    def _qty(self, entry: float, stop: float) -> float:
        dist = abs(entry - stop)
        if dist <= 0:
            return 0.0
        cost = entry * (self.cfg["taker_fee_rate"] * 2 + self.cfg["slippage_bps"] / 10000 * 2)
        raw = self.cfg["risk_budget_usd"] / (dist + cost)
        step = self.cfg["step_qty"]
        qty = math.floor(raw / step) * step
        qty = max(self.cfg["min_qty"], min(qty, self.cfg["max_position_btc"]))
        return round(qty, 6)

    def _event(self, ts: int, engine: str, kind: str, severity: str,
               title: str, detail: Any, decision_id: str | None = None) -> None:
        self._seq += 1
        key = f"{self.mode}|{engine}|{kind}|{ts}|{self._seq if kind in ('STOP_MOVE',) else ''}"
        self.events.append({
            "ts": ts, "engine": engine, "kind": kind, "severity": severity,
            "title": title, "detail": json.dumps(detail, ensure_ascii=False) if not isinstance(detail, str) else detail,
            "decision_id": decision_id, "snapshot_id": f"{self.mode}-btc-{_fmt(ts)[:13]}",
            "dedup_key": key, "mode": self.mode,
        })

    def _decision(self, engine: str, ts: int, bar_ts: int, inputs: dict,
                  state: dict, results: dict, nxt: str, invalidation: str) -> str:
        did = _decision_id(engine, bar_ts, self.ch, self.mode)
        self.last_decision[engine] = did
        if any(d["decision_id"] == did for d in self.decisions):
            return did
        self.decisions.append({
            "decision_id": did, "engine": engine, "version": f"{VERSION}::{self.mode}", "mode": self.mode,
            "config_hash": self.ch, "as_of": ts, "bar_ts": bar_ts,
            "inputs": json.dumps(inputs, ensure_ascii=False),
            "state": json.dumps(state, ensure_ascii=False),
            "rule_results": json.dumps(results, ensure_ascii=False),
            "next_trigger": nxt, "invalidation": invalidation,
        })
        return did

    def _open_order(self, pos: dict, ts: int, price: float, reason: str) -> None:
        oid = f"{self.mode}-{pos['engine'].lower()}-{ts}-{reason}"
        qty = pos["qty"]
        fee = qty * price * self.cfg["taker_fee_rate"]
        pos["order_id"] = oid
        self.orders.append({
            "order_id": oid, "signal_id": pos["signal_id"], "engine": pos["engine"],
            "mode": self.mode, "side": pos["side"], "status": "open",
            "qty": qty, "entry": round(price, 2), "entry_ts": ts,
            "initial_stop": round(pos["initial_stop"], 2),
            "initial_risk": round(pos["initial_risk"], 2),
            "exit_price": None, "exit_ts": None, "close_reason": None,
            "fee": round(fee, 2), "funding": 0.0, "pnl": 0.0, "net_r": 0.0,
            "provenance": pos.get("provenance", "UNKNOWN"),
        })
        self.fills.append({
            "fill_id": oid + "-in", "order_id": oid, "ts": ts,
            "side": "BUY" if pos["side"] == "long" else "SELL",
            "price": round(price, 2), "qty": qty, "fee": round(fee, 2),
            "liquidity": "TAKER", "note": reason,
        })
        self._event(ts, pos["engine"], "FILL_IN", "info",
                    f"{pos['engine']} 模拟开{'多' if pos['side']=='long' else '空'}",
                    {"price": round(price, 2), "qty": qty, "stop": round(pos["initial_stop"], 2)})

    def _close_order(self, pos: dict, ts: int, price: float, reason: str) -> None:
        oid = pos["order_id"]
        order = next((o for o in self.orders if o["order_id"] == oid), None)
        if not order:
            return
        qty = pos["qty"]
        fee = qty * price * self.cfg["taker_fee_rate"]
        direction = 1 if pos["side"] == "long" else -1
        pnl = (price - pos["entry"]) * qty * direction
        funding = self._funding_cashflow(pos["side"], qty, pos["entry"], pos["entry_ts"], ts)
        initial_risk = pos["initial_risk"] or 1.0
        net_r = (pnl - fee - order["fee"] + funding) / initial_risk
        order.update(status="closed", exit_price=round(price, 2), exit_ts=ts,
                     close_reason=reason, fee=round(order["fee"] + fee, 2),
                     funding=round(funding, 2), pnl=round(pnl, 2), net_r=round(net_r, 4),
                     # 持仓期最大有利/不利偏移（价格口径、按初始风险归一，不含费用）
                     mae_r=round(pos.get("mae_r", 0.0), 3),
                     mfe_r=round(pos.get("mfe_r", 0.0), 3),
                     bars_held=max(0, int(round((ts - pos["entry_ts"]) / 14400))))
        self.fills.append({
            "fill_id": oid + "-out", "order_id": oid, "ts": ts,
            "side": "SELL" if pos["side"] == "long" else "BUY",
            "price": round(price, 2), "qty": qty, "fee": round(fee, 2),
            "liquidity": "TAKER", "note": reason,
        })
        self._event(ts, pos["engine"], "FILL_OUT", "info",
                    f"{pos['engine']} 平仓 · {reason}",
                    {"price": round(price, 2), "net_r": round(net_r, 4), "reason": reason})

    def _enter(self, engine: str, side: str, ts: int, price: float, stop: float,
               signal: str, atr: float, provenance: str = "UNKNOWN") -> dict:
        slip = self.cfg["slippage_bps"] / 10000
        fill = price * (1 + slip) if side == "long" else price * (1 - slip)
        if side == "long" and stop >= fill:
            return None
        if side == "short" and stop <= fill:
            return None
        qty = self._qty(fill, stop)
        dist = abs(fill - stop)
        pos = {
            "engine": engine, "side": side, "qty": qty, "entry": fill,
            "entry_ts": ts, "initial_stop": stop, "stop": stop,
            "dist": dist, "initial_risk": qty * dist, "stage": 0,
            "signal_id": signal, "order_id": None, "atr": atr,
            "mae_r": 0.0, "mfe_r": 0.0, "provenance": provenance,
        }
        if qty <= 0 or dist <= 0:
            return None
        self._open_order(pos, ts, fill, signal)
        return pos

    def _track_excursion(self, engine: str, bar: dict) -> None:
        """持仓期最大有利/不利偏移，单位 R（以入场时的止损距离归一）。"""
        pos = self.positions[engine]
        if not pos or pos["dist"] <= 0:
            return
        direction = 1 if pos["side"] == "long" else -1
        fav = bar["h"] if direction > 0 else bar["l"]
        adv = bar["l"] if direction > 0 else bar["h"]
        mfe = (fav - pos["entry"]) * direction / pos["dist"]
        mae = (adv - pos["entry"]) * direction / pos["dist"]
        if mfe > pos.get("mfe_r", 0.0):
            pos["mfe_r"] = mfe
        if mae < pos.get("mae_r", 0.0):
            pos["mae_r"] = mae

    def _check_stop(self, engine: str, bar: dict, ts: int) -> None:
        pos = self.positions[engine]
        if not pos:
            return
        stop = pos["stop"]
        hit = (bar["l"] <= stop <= bar["h"])
        gap = (bar["o"] <= stop) if pos["side"] == "long" else (bar["o"] >= stop)
        if hit or gap:
            slip = self.cfg["slippage_bps"] / 10000
            px = stop * (1 - slip) if pos["side"] == "long" else stop * (1 + slip)
            # 跳空越过止损：首个可成交价
            if gap and not hit:
                px = bar["o"]
            self._close_order(pos, ts, px, "STOP")
            self.positions[engine] = None
            self._event(ts, engine, "STOP_HIT", "warning", f"{engine} 保护位触发",
                        {"stop": round(stop, 2), "fill": round(px, 2)})

    def _update_protection(self, engine: str, close: float, ts: int,
                           recent_extrema: float) -> None:
        pos = self.positions[engine]
        if not pos or pos["dist"] <= 0:
            return
        pcfg = self.cfg["protection"]
        direction = 1 if pos["side"] == "long" else -1
        r = (close - pos["entry"]) * direction / pos["dist"]
        stage = pos["stage"]
        stop = pos["stop"]
        reason = ""
        # 先补 0.8R 保本步：同一根从 0.7R 直接跳到 2R 时，不能跳过保本直接吃极值位，
        # 否则保护位可能停在入场之上（空单）造成「已到 1.5R 却仍亏 0.13R」。
        if r >= pcfg["breakeven_at_r"] and stage < 1:
            fee = pos["entry"] * self.cfg["taker_fee_rate"] * 2
            be = pos["entry"] + fee if direction > 0 else pos["entry"] - fee
            stop = max(stop, be) if direction > 0 else min(stop, be)
            stage, reason = 1, f"浮盈 {r:.2f}R · 推至含费成本价"
        # 再按近三根极值移动，且只能朝盈利方向、不得劣于保本价
        if r >= pcfg["trail_at_r"] and stage < 2:
            candidate = recent_extrema
            if direction > 0:
                trail = max(stop, candidate) if candidate < close else stop
            else:
                trail = min(stop, candidate) if candidate > close else stop
            if abs(trail - stop) > 1e-8:
                stop = trail
                stage, reason = 2, f"浮盈 {r:.2f}R · 近三根极值移动"
            elif stage == 1:
                stage = 2          # 保本价已优于极值位，阶段仍前进到 2，但保护位不变
                reason = f"浮盈 {r:.2f}R · 保本价已优于三根极值位，维持不动"
        new_stop = stop
        if new_stop is not None and abs(new_stop - pos["stop"]) > 1e-8:
            prev_stop = pos["stop"]
            pos["stop"] = new_stop
            pos["stage"] = stage
            sid = f"stop-{self.mode}-{engine}-{ts}-{stage}-{len(self.stops)}"
            self.stops.append({
                "stop_id": sid, "order_id": pos["order_id"], "ts": ts,
                "price": round(new_stop, 2), "stage": stage, "reason": reason,
                "effective_from": ts + 1,
            })
            # from = 变动前保护位，to = 新保护位；只朝盈利方向移动
            self._event(ts, engine, "STOP_MOVE", "info", f"{engine} 保护位调整",
                        {"from": round(prev_stop, 2), "to": round(new_stop, 2),
                         "stage": stage, "r": _round(r, 3), "reason": reason,
                         "close": round(close, 2)})

    # ------------------------------------------------------------- 主循环
    def run(self) -> dict:
        n = len(self.bars)
        # 成交来源逐根标注：区分回补历史推演出来的成交与启动后实际观察到的成交
        for b in self.bars:
            b["provenance"] = self._bar_provenance(b)
        for i, bar in enumerate(self.bars):
            ts = bar["close_ts"]
            # 撮合顺序：先执行「上一根收盘确认、本根开盘成交」的待成交信号，
            # 再对本根做止损检查，最后才处理本根收盘产生的新信号。
            # 顺序不能颠倒：日线收盘信号必须等到下一根可交易 K 线开盘才成交，
            # 否则会用「尚未发生的收盘价」在更早的开盘价成交（未来函数）。
            self._process_pending(i, bar, ts)

            for _eng in ("DB", "T2", "T1"):
                if self.positions[_eng]:
                    self._track_excursion(_eng, bar)

            # 本根开盘刚成交的仓位同样接受本根止损检查（初始止损当根生效）
            self._check_stop("DB", bar, ts)
            self._check_stop("T2", bar, ts)
            self._check_stop("T1", bar, ts)

            # 已完成日线在 UTC 00:00 收盘，4H 20:00 UTC 根收盘对应日线收盘；
            # 此处只产生待成交信号，成交落在下一根 00:00 UTC 开盘（北京 08:00）。
            if bar["open_ts"] % 86400 == 20 * 3600:
                self._process_daily_close(bar, ts)

            self._process_db(i, bar, ts)
            self._process_t2(i, bar, ts)

            if self.positions["DB"]:
                self._update_protection(
                    "DB", bar["c"], ts,
                    min(b["l"] for b in self.bars[max(0, i - 2):i + 1]),
                )
            if self.positions["T2"]:
                self._update_protection(
                    "T2", bar["c"], ts,
                    min(b["l"] for b in self.bars[max(0, i - 2):i + 1])
                    if self.positions["T2"]["side"] == "long"
                    else max(b["h"] for b in self.bars[max(0, i - 2):i + 1]),
                )
            if not self.light:
                self.snapshots.append(self._snapshot(i, bar, ts))
        return {
            "snapshots": self.snapshots, "decisions": self.decisions, "orders": self.orders,
            "fills": self.fills, "stops": self.stops, "alerts": self.alerts,
            "events": self.events, "markers": self.markers,
        }

    def _process_pending(self, i: int, bar: dict, ts: int) -> None:
        for engine in ("DB", "T2", "T1"):
            p = self.pending[engine]
            if not p:
                continue
            slip = self.cfg["slippage_bps"] / 10000
            price = bar["o"] * (1 + slip if p["side"] == "long" else 1 - slip)
            if p.get("exit_only"):
                old = self.positions[engine]
                if old:
                    self._close_order(old, bar["open_ts"], price, "REVERSE_EXIT")
                    self.positions[engine] = None
            else:
                pos = self._enter(engine, p["side"], bar["open_ts"], bar["o"],
                                  p["stop"], p["signal"], p.get("atr", 0),
                                  provenance=bar.get("provenance", "UNKNOWN"))
                if pos:
                    self.positions[engine] = pos
                else:
                    self._event(bar["open_ts"], engine, "ENTRY_CANCEL", "warning",
                                f"{engine} 入场取消", p)
            self.pending[engine] = None

    def _bar_provenance(self, bar: dict) -> str:
        """成交来源：LIVE 表示收盘后才收到、属工作台实际观察；BACKFILL 表示回补历史推演。"""
        if self.mode == "demo":
            return "DEMO"
        raw = bar.get("received_at")
        if not raw:
            return "UNKNOWN"
        try:
            txt = str(raw).replace("Z", "+00:00")
            recv = int(datetime.fromisoformat(txt).timestamp())
        except Exception:
            return "UNKNOWN"
        grace = int(self.cfg["data"].get("grace_4h_minutes", 30)) * 60
        return "LIVE" if recv - int(bar["close_ts"]) <= grace else "BACKFILL"

    # ------------------------------------------------------------------ DB
    def _process_db(self, i: int, bar: dict, ts: int) -> None:
        cfg = self.cfg["db"]
        obs = self._mvrv_at(ts)
        value = obs["value"] if obs else None
        age_h = (ts - obs["observed_at"]) / 3600 if obs else None
        fresh = obs is not None and age_h is not None and age_h <= cfg["mvrv_max_age_hours"]
        close, open_ = bar["c"], bar["o"]
        w = self.db_state["window"]
        results: dict[str, Any] = {
            "mvrv": _round(value, 4), "mvrv_age_h": _round(age_h, 1),
            "fresh": fresh, "count": self.db_state["count"],
            "ema20": _round(self.ema20[i], 2),
        }

        # 结构失效优先于同根入场
        if w and fresh and close < w["L"]:
            self._event(ts, "DB", "WINDOW_INVALID", "warning", "周期观察失效 · 结构位已失守",
                        {"low": close, "freeze_l": w["L"]})
            self._archive_window("invalid")
            self.db_state.update(window=None, count=0, allow_open=False,
                                 state="invalid", window_end=None)
            w = None
            results["invalidated"] = True
        elif w and fresh and value is not None and value > cfg["mvrv_exit"]:
            self._archive_window("exited_high")
            self.db_state.update(window=None, count=0, allow_open=False,
                                 state="exited_high", freeze_l=None, window_end=None)
            w = None
            results["exited_high"] = True
        elif w and i >= w["end_i"]:
            self._archive_window("timeout")
            self.db_state.update(window=None, count=0, allow_open=False,
                                 state="timeout", window_end=None)
            w = None
            results["timeout"] = True

        if w is None:
            if value is not None and value > cfg["mvrv_exit"]:
                self.db_state["allow_open"] = True
            if (fresh and value is not None and value <= cfg["mvrv_oversold"]
                    and self.db_state["allow_open"] and self.positions["DB"] is None):
                lookback = cfg["freeze_lookback_bars"]
                l = min(b["l"] for b in self.bars[max(0, i - lookback):i])
                self.db_state.update(
                    window={"start_i": i, "L": l, "end_i": i + cfg["window_bars"]},
                    count=0, allow_open=False, state="watch", freeze_l=l,
                    window_end=self.bars[min(i + cfg["window_bars"], len(self.bars) - 1)]["close_ts"],
                )
                # 开窗当时的判定原样留档：之后可复现「当时怎么判的」，不靠事后重算
                open_rows = self._db_rows(i)
                open_inputs = {"close": _round(close, 2), "open": _round(open_, 2),
                               "ema20": _round(self.ema20[i], 2),
                               "lookback_bars": lookback}
                self.db_state.update(open_ts=ts, open_mvrv=_round(value, 4),
                                     open_rows=open_rows, open_inputs=open_inputs)
                self._event(ts, "DB", "WINDOW_OPEN", "info", "周期低估观察窗开启",
                            {"mvrv": _round(value, 4), "freeze_l": _round(l, 2),
                             "bars": cfg["window_bars"], "window_end": self.db_state["window_end"],
                             "rows": open_rows, "inputs": open_inputs})
                results["window_opened"] = True
                w = self.db_state["window"]
        elif fresh and i > w["start_i"]:
            e = self.ema20[i]
            good = close > open_ and e is not None and close > e
            count = self.db_state["count"] + 1 if good else 0
            self.db_state["count"] = count
            results["count"] = count
            results["bar_good"] = good
            if count == 1:
                self._event(ts, "DB", "FIRST_BAR", "info", "第 1 根已确认，等待下一次收盘",
                            {"open": open_, "close": close, "ema20": _round(e, 2)})
            elif count >= cfg["required_bars"] and self.positions["DB"] is None and not self.pending["DB"]:
                self.db_state["state"] = "confirmed"
                atr = self.atr4[i]
                stop = w["L"] - atr if atr else w["L"] * 0.98
                did = self._decision("DB", ts, ts, results, dict(self.db_state),
                                     {"double_green": True, "above_ema": True},
                                     "下一根 4H 开盘模拟成交", f"收盘跌破冻结 L={w['L']:.2f}")
                self.pending["DB"] = {
                    "side": "long", "stop": stop, "signal": did, "atr": atr,
                }
                self.markers.append({
                    "ts": ts, "kind": "bottom", "price": close, "engine": "DB",
                    "version": VERSION, "first_visible": ts, "label": "双阳确认",
                })
                self._event(ts, "DB", "SIGNAL", "important", "4H 双阳已确认 · 等待模拟入场",
                            {"count": count, "freeze_l": _round(w["L"], 2),
                             "stop": _round(stop, 2)}, did)
                self.alerts.append({
                    "alert_id": f"alert-db-confirm-{ts}", "event_id": did, "kind": "低位失守",
                    "as_of": ts, "state": "已触发",
                    "title": "4H 双阳已确认 · 等待模拟入场",
                    "payload": json.dumps(results, ensure_ascii=False),
                    "send_status": "accepted", "queued_at": _fmt(ts),
                })
            elif count == 0 and results.get("bar_good") is False:
                self._event(ts, "DB", "COUNT_RESET", "info", "4H 确认中断 · 计数回到 0/2",
                            {"close": close, "ema20": _round(e, 2) if e else None})
        else:
            results["paused"] = not fresh

        did = self._decision("DB", ts, ts, results, dict(self.db_state), results,
                             self._db_next(), "收盘跌破冻结 L" if w else "估值退出低估区")
        self.db_state["last_decision"] = did

    def _db_next(self) -> str:
        if self.positions["DB"]:
            return "按保护位管理"
        if self.pending["DB"]:
            return "下一根开盘成交"
        if self.db_state["window"]:
            return f"等待双阳 {self.db_state['count']}/2"
        return "等待 MVRV 重新进入低估区"

    # ------------------------------------------------------------------ T2
    def _process_t2(self, i: int, bar: dict, ts: int) -> None:
        cfg = self.cfg["t2"]
        if i < cfg["warmup_bars"]:
            return
        close = bar["c"]
        pos = self.positions["T2"]
        e20, e50 = self.ema20[i], self.ema50[i]
        results: dict[str, Any] = {"ema20": _round(e20, 2), "ema50": _round(e50, 2)}

        if pos:
            direction = 1 if pos["side"] == "long" else -1
            r = (close - pos["entry"]) * direction / pos["dist"] if pos["dist"] else 0
            results.update(unrealized_r=_round(r, 3), stage=pos["stage"],
                           protection=_round(pos["stop"], 2))
            prev = self.bars[max(0, i - cfg["channel_bars"]):i]
            opposite = (close > max(b["h"] for b in prev) if pos["side"] == "short"
                        else close < min(b["l"] for b in prev))
            if opposite:
                self.pending["T2"] = {
                    "side": "long" if pos["side"] == "short" else "short",
                    "stop": pos["stop"], "signal": "reverse-exit", "atr": self.atr4[i] or 0,
                    "exit_only": True,
                }
                results["reverse_exit"] = True
        else:
            prev = self.bars[max(0, i - cfg["channel_bars"]):i]
            hi, lo = max(b["h"] for b in prev), min(b["l"] for b in prev)
            atr = self.atr4[i]
            if e20 is not None and e50 is not None and atr:
                side = None
                if close < lo and e20 < e50:
                    side = "short"
                elif close > hi and e20 > e50:
                    side = "long"
                if side:
                    stop = (close + cfg["atr_multiple"] * atr if side == "short"
                            else close - cfg["atr_multiple"] * atr)
                    did = self._decision("T2", ts, ts, dict(results, breakout=side),
                                         {"state": "pending"},
                                         {"channel": cfg["channel_bars"], "side": side},
                                         "下一根 4H 开盘模拟成交",
                                         f"反向收盘突破 20 根通道 / 保护位 {stop:.2f}")
                    self.pending["T2"] = {"side": side, "stop": stop,
                                          "signal": did, "atr": atr}
                    self._event(ts, "T2", "SIGNAL", "important",
                                f"T2 {'空' if side=='short' else '多'}单候选 · 等待次根开盘",
                                {"close": close, "channel_low": lo, "channel_high": hi,
                                 "stop": _round(stop, 2)}, did)
                    results["signal"] = side
        self._decision("T2", ts, ts, results, self._pos_state("T2"), results,
                       "按保护位管理" if pos else "等待 20 根通道突破", "")

    # ------------------------------------------------------------------ T1
    def _process_daily_close(self, bar4: dict, ts: int) -> None:
        """在 4H 20:00 UTC 根收盘时处理对应当日日线收盘。"""
        j = self._daily_by_close.get(ts)
        if j is None:
            return
        self.day_index = j
        d = self.daily[j]
        cfg = self.cfg["t1"]
        close = d["c"]
        e = self.ema50d[j]
        atr = self.atr1[j]
        if j < cfg["warmup_bars"]:
            return

        # 周期逃顶：过去 730 个当时可见日值（排除当天）
        hist = []
        for x in self.mvrv:
            if x["observed_at"] < d["close_ts"] and x["available_at"] <= d["close_ts"]:
                hist.append(float(x["value"]))
        if len(hist) >= cfg["cycle_percentile_window"]:
            thr = percentile(hist[-cfg["cycle_percentile_window"]:], cfg["cycle_percentile"])
            current = self._mvrv_at(d["close_ts"])
            cv = current["value"] if current else None
            self.t1_state["threshold"] = _round(thr, 4)
            if cv is not None and cv >= thr:
                if not self.t1_state["high_observation"]:
                    self.t1_state["high_observation"] = d["close_ts"]
                    self.t1_state["top_risk"] = None
                    self.markers.append({
                        "ts": d["close_ts"], "kind": "top", "price": close,
                        "engine": "T1", "version": VERSION,
                        "first_visible": d["close_ts"], "label": "MVRV 高估观察",
                    })
                    self._event(d["close_ts"], "T1", "CYCLE_HIGH", "warning",
                                "周期顶部 · MVRV 高估观察",
                                {"mvrv": cv, "threshold": _round(thr, 4)})
            if self.t1_state["high_observation"] and not self.t1_state["top_risk"]:
                elapsed = (d["close_ts"] - self.t1_state["high_observation"]) // 86400
                if elapsed > cfg["top_confirm_bars"]:
                    self.t1_state["high_observation"] = None  # 过期撤销
                else:
                    prev = self.daily[max(0, j - cfg["exit_channel_bars"]):j]
                    if close < min(b["l"] for b in prev):
                        self.t1_state["top_risk"] = d["close_ts"]
                        self._event(d["close_ts"], "T1", "CYCLE_TOP_CONFIRM", "alert",
                                    "顶部风险确认 · 30 日内首次跌破 20 日低点",
                                    {"close": close, "threshold": _round(thr, 4)})
        else:
            self.t1_state["state"] = "warmup"

        pos = self.positions["T1"]
        if pos:
            direction = 1 if pos["side"] == "long" else -1
            r = (close - pos["entry"]) * direction / pos["dist"] if pos["dist"] else 0
            self._update_protection("T1", close, d["close_ts"],
                                    min(b["l"] for b in self.daily[max(0, j - 2):j + 1])
                                    if direction > 0
                                    else max(b["h"] for b in self.daily[max(0, j - 2):j + 1]))
            prev = self.daily[max(0, j - cfg["exit_channel_bars"]):j]
            opposite = (close > max(b["h"] for b in prev) if pos["side"] == "short"
                        else close < min(b["l"] for b in prev))
            if opposite:
                self.pending["T1"] = {
                    "side": "long" if pos["side"] == "short" else "short",
                    "stop": pos["stop"], "signal": "reverse-exit", "atr": atr or 0,
                    "exit_only": True,
                }
        elif e and atr and j >= cfg["warmup_bars"]:
            prev = self.daily[max(0, j - cfg["entry_channel_bars"]):j]
            hi, lo = max(b["h"] for b in prev), min(b["l"] for b in prev)
            ep = e - self.ema50d[j - 1] if j > 0 else 0
            side = None
            if close < lo and ep < 0:
                side = "short"
            elif close > hi and ep > 0:
                side = "long"
            if side:
                stop = (close + cfg["atr_multiple"] * atr if side == "short"
                        else close - cfg["atr_multiple"] * atr)
                did = self._decision("T1", d["close_ts"], d["close_ts"],
                                     {"close": close, "ema50": e, "slope": ep},
                                     {"state": "pending", "side": side},
                                     {"entry_channel": cfg["entry_channel_bars"]},
                                     "下一根日线开盘模拟成交", "反向收盘突破 20 日通道")
                self.pending["T1"] = {"side": side, "stop": stop, "signal": did, "atr": atr}
                self._event(d["close_ts"], "T1", "SIGNAL", "important",
                            f"T1 日线{'空' if side=='short' else '多'}单候选",
                            {"close": close, "stop": _round(stop, 2)}, did)
        self.t1_state["state"] = "持仓" if pos else "观望"
        self.t1_state["last_daily_ts"] = d["close_ts"]
        self.t1_state["last_daily_close"] = _round(close, 2)
        self.t1_state["last_daily_ema50"] = _round(e, 2)
        self._decision("T1", d["close_ts"], d["close_ts"], {"close": close},
                       self.t1_state, {}, "等待日线收盘", "")

    # -------------------------------------------------------------- 展示层
    def _pos_state(self, engine: str) -> dict:
        pos = self.positions[engine]
        if not pos:
            return {"has_position": False, "state": "空仓"}
        direction = 1 if pos["side"] == "long" else -1
        return {
            "has_position": True, "side": pos["side"], "qty": pos["qty"],
            "entry": _round(pos["entry"], 2), "entry_ts": pos["entry_ts"],
            "initial_stop": _round(pos["initial_stop"], 2),
            "protection": _round(pos["stop"], 2),
            "stage": pos["stage"],
        }

    def _alerts(self, i: int, bar: dict, ts: int, quote: float) -> list[dict]:
        cfg = self.cfg
        e = self.ema20[i]
        proj = projection(quote, e or quote, cfg["projection"]["hours"]) if e else []
        w = self.db_state["window"]
        l = w["L"] if w else self.db_state.get("freeze_l")
        pos = self.positions["T2"] or self.positions["T1"]
        protection_r = None
        if pos:
            direction = 1 if pos["side"] == "long" else -1
            protection_r = round((pos["entry"] - pos["stop"]) * direction / max(pos["dist"], 1e-9), 2)
        # 盘中穿越只产生预备事件，不改变仓位/不入账本；实际 live 价在 service 层判断。
        return [
            {
                "id": "defense", "state": "监视中", "title": "防底线预备",
                "value": _round(e, 2), "unit": "USDT",
                "values": proj,
                "event_kinds": ["WINDOW_OPEN", "FIRST_BAR", "SIGNAL", "PREPARE_CROSS"],
                "trigger_ts": ts,
                "detail": {
                    "definition": "当前 EMA20 与横盘 24/48/72h 投影；E(k)=C+(E−C)×(19/21)^k；盘中穿越仅出预备事件",
                    "raw": {"ema20": _round(e, 2), "close": quote,
                            "projected": [{"h": p["hours"], "v": _round(p["value"], 2)} for p in proj]},
                    "source": "Binance 4H 已收盘 K 线 / 研究 v1",
                    "quality": "ok" if e else "missing",
                },
            },
            {
                "id": "lowbreak", "state": "已触发" if self.db_state["state"] == "invalid"
                        else ("已解除" if self.db_state["state"] in ("timeout", "exited_high") else
                              ("监视中" if l else "缺测")),
                "title": "低位失守",
                "value": _round(l, 2), "unit": "USDT",
                "event_kinds": ["WINDOW_INVALID", "WINDOW_OPEN", "COUNT_RESET"],
                "trigger_ts": ts,
                "detail": {
                    "definition": "开窗前 6 根已收 4H 最低价冻结为结构失效位；收盘跌破即失效",
                    "raw": {"freeze_l": _round(l, 2), "count": self.db_state["count"],
                            "window_bars": cfg["db"]["window_bars"],
                            "state": self.db_state["state"],
                            "trigger": "4H 收盘价 < 冻结 L" if self.db_state["state"] == "invalid" else "未触发"},
                    "source": "研究 v1 · DB 引擎", "quality": "ok" if l else "missing",
                    "reason": "观察窗未开启" if l is None else None,
                },
            },
            {
                "id": "inflight", "state": "监视中" if pos else "缺测",
                "title": "在途单保护",
                "value": protection_r, "unit": "R",
                "event_kinds": ["STOP_MOVE", "STOP_HIT", "FILL_IN", "FILL_OUT"],
                "trigger_ts": ts,
                "detail": {
                    "definition": "策略、保护位与保护位理论 R；0.8R 推至含费成本，1.5R 近三根极值移动",
                    "raw": self._pos_state("T2") if self.positions["T2"] else self._pos_state("T1"),
                    "source": "模拟撮合账本", "quality": "ok" if pos else "missing",
                    "reason": "无在途仓位" if not pos else None,
                },
            },
        ]

    def _metrics(self, i: int, bar: dict, ts: int) -> list[dict]:
        obs = self._mvrv_at(ts)
        mvrv = obs["value"] if obs else None
        e = self.ema20[i]
        proj = projection(bar["c"], e or bar["c"], self.cfg["projection"]["hours"]) if e else []
        oi = self._aux_at("OI_BTC_BN", ts)
        oi_src = self._aux_src_at("OI_BTC_BN", ts)
        oi_label, oi_venues, oi_scope = _venue_label(oi_src)
        dvol = self._aux_at("DVOL", ts)
        dvol_src = self._aux_src_at("DVOL", ts)
        gex = self._aux_at("GEX", ts)
        gex_src = self._aux_src_at("GEX", ts)
        walls = self._put_walls_at(ts)
        opt_label = _venue_label(dvol_src or gex_src)[0]
        if self.mode == "demo":
            opt_source = "演示合成 DVOL（DEMO_OPTION）"
            gex_reason = "GEX 模型未配置（演示库只合成 DVOL 与 Put OI，不做 gamma 汇总）"
        elif dvol or gex or walls:
            opt_source = opt_label
            gex_reason = None if gex else (
                "已接入 DVOL，但 GEX 尚未导入：需按行权价汇总 gamma 敞口后以 metric=GEX 导入")
        else:
            opt_source = None
            gex_reason = ("GEX 模型未配置（需合约乘数与到期范围 7–30 天）；"
                          "可用 metric=GEX 导入每日聚合值")
        gex_raw = {
            "dvol": _round(dvol, 3), "dvol_source": dvol_src,
            "gex": _round(gex, 2), "gex_unit": "USD gamma 敞口", "gex_source": gex_src,
            "put_walls": walls, "gex_reason": gex_reason,
            "import_channel": {
                "endpoint": "POST /api/import",
                "template": "GET /api/import/template?kind=dvol_gex",
                "metrics": ["DVOL", "GEX", "PUT_OI_WALL"],
                "note": "PUT_OI_WALL 的 symbol 位填 BTC-P-<行权价>，value 填该档 Put OI（BTC）",
            },
        }
        freeze_l = self.db_state.get("freeze_l")
        db_state = self.db_state["state"]
        db_count = self.db_state["count"]
        if freeze_l:
            hard_stop_reason = None
        elif db_state == "invalid":
            hard_stop_reason = "观察窗已失效（收盘跌破冻结 L），需重新开窗后才会重新冻结前低"
        elif db_state == "idle" and not db_count:
            hard_stop_reason = ("DB 观察窗未开启（idle · 0/2 根确认）；开窗后才冻结前 6 根 4H 低点，"
                                "此时 L 无定义")
        else:
            hard_stop_reason = f"观察窗 {db_state} · 计数 {db_count}/2，前低尚未冻结"
        return [
            {
                "id": "dynamic_floor", "title": "动态防底均线", "value": _round(e, 2),
                "unit": "USDT", "quality": "ok" if e else "missing",
                "detail": {"definition": "4H EMA20（SMA 种子）", "source": "Binance 4H 收盘",
                           "freshness": _fmt(ts), "raw": {"ema20": _round(e, 4)},
                           "reason": None if e else "已收盘 4H 不足 20 根，EMA20 尚未形成",
                           "reason_short": None if e else "K 线不足 20 根"},
            },
            {
                "id": "hard_stop", "title": "抄底硬止损基准", "value": _round(freeze_l, 2),
                "unit": "USDT", "quality": "ok" if freeze_l else "missing",
                "detail": {"definition": "开窗前 6 根 4H 低点；入场止损 = L − 1×ATR14",
                           "source": "DB 研究 v1", "freshness": _fmt(ts),
                           "raw": {"L": _round(freeze_l, 2),
                                   "atr14": _round(self.atr4[i], 2),
                                   "window_state": db_state, "count": db_count},
                           "reason": hard_stop_reason,
                           "reason_short": None if freeze_l else "观察窗未开启"},
            },
            {
                "id": "buy_bands", "title": "分批观察价带", "value": [p["value"] for p in proj],
                "unit": "USDT", "quality": "ok" if proj else "missing",
                "detail": {"definition": "EMA20 横盘投影 24/48/72h；人工观察位另列",
                           "source": "研究 v1 / 人工参考", "freshness": _fmt(ts),
                           "raw": proj,
                           "reason": None if proj else "EMA20 缺测，无法做横盘投影",
                           "reason_short": None if proj else "EMA20 缺测",
                           "manual": [
                               {"label": lv["label"], "price": lv["price"],
                                "author": lv["author"], "source": lv.get("source"),
                                "effective_from": lv["effective_from"],
                                "effective_to": lv.get("effective_to"),
                                "reason": lv["reason"]} for lv in self.levels
                           ]},
            },
            {
                "id": "oi_ratio", "title": "多所 OI 与多空比", "value": _round(oi, 4),
                "unit": "BTC", "quality": "ok" if oi else "missing",
                "detail": {
                    "definition": "按各所 instrument metadata 换算为 BTC 数量后合计；张数、名义美元与币数不相加；"
                                  "账户多空比需单独标注统计群体与周期",
                    "source": oi_label if oi else None,
                    "freshness": _fmt(ts),
                    "raw": {"oi_btc": _round(oi, 4),
                            "venues": oi_venues if oi else [],
                            "source_row": oi_src,
                            "scope": oi_scope if oi else None},
                    "long_short_ratio": {"value": None, "quality": "missing",
                                         "reason": "账户多空比需账户级接口与统计群体定义；当前未接入"},
                    "reason": None if oi else "快照时点无可见 OI 观测",
                    "reason_short": None if oi else "无可见 OI 观测",
                },
            },
            {
                "id": "gex", "title": "GEX / Put 集中位", "value": _round(dvol, 3),
                "unit": "DVOL %", "quality": "ok" if dvol else "method_unverified",
                "detail": {"definition": "DVOL 为期权隐含波动率；GEX 按行权价汇总 gamma 敞口，"
                                         "Put 集中位取 Put OI 前 3 档",
                           "source": opt_source,
                           "freshness": _fmt(ts),
                           "raw": gex_raw,
                           "reason": (None if dvol else
                                      "Deribit 期权接口未接入：DVOL 与 Put OI 均缺测；"
                                      "GEX 模型同时未配置。可用 CSV 导入通道补位"),
                           "reason_short": None if dvol else "Deribit 未接入 · 可导入"},
            },
        ]

    def _verdict(self, i: int, bar: dict, ts: int) -> dict:
        db_count = self.db_state["count"]
        state = self.db_state["state"]
        pos = self.positions["T2"] or self.positions["T1"]
        obs = self._mvrv_at(ts)
        fresh = obs is not None and (ts - obs["observed_at"]) <= self.cfg["db"]["mvrv_max_age_hours"] * 3600
        if not fresh:
            title = "周期指标过期 · 4H 波段继续更新"
            evidence = "MVRV 最新已发布日期超出 48h 宽限，DB 暂停确认"
        elif state == "invalid":
            title = "周期观察失效 · 结构位已失守"
            evidence = f"4H 收盘跌破冻结 L={self.db_state.get('freeze_l') or 0:.2f}"
        elif self.pending["DB"]:
            title = "4H 双阳已确认 · 等待模拟入场"
            evidence = "第 2 根阳线收盘站上 EMA20，次根开盘模拟成交"
        elif db_count == 1:
            title = "周期低估观察 · 第 1 根已确认，等待下一次收盘"
            evidence = "本根 close>open 且 close>EMA20，计数 1/2"
        elif state in ("watch", "confirmed"):
            title = "周期低估观察 · 等待 4H 双阳站稳 EMA20"
            evidence = f"MVRV={_round(obs['value'], 3) if obs else '—'}，观察窗 {db_count}/2"
        elif pos:
            title = f"低估观察等待 · {pos['engine']} {'空' if pos['side']=='short' else '多'}单按保护位管理"
            evidence = f"保护位 {pos['stop']:.2f}，当前阶段 {pos['stage']}"
        else:
            title = "空仓 · 等待触发"
            evidence = "三引擎均未产生新信号"
        waiting = self._db_next()
        existing = (f"{pos['engine']} {'空' if pos['side']=='short' else '多'}单继续按保护位管理"
                    if pos else "无在途仓位")
        dvol = self._aux_at("DVOL", ts)
        # 预估单笔损失：有仓用冻结的 initial_risk；无仓按当前价、1×ATR14 止损距离与
        # 双边成本反推仓位，得到「若此刻按规则入场」的预期风险敞口（非承诺成交）。
        budget = self.cfg["risk_budget_usd"]
        if pos:
            loss_usd = round(pos["initial_risk"], 2)
            loss_basis = "在途单冻结风险（入场时 initial_risk）"
            loss_qty = pos["qty"]
            loss_entry = pos["entry"]
            loss_stop = pos["initial_stop"]
        else:
            atr = self.atr4[i] if i < len(self.atr4) else None
            if atr and atr > 0 and bar["c"] > 0:
                loss_qty = self._qty(bar["c"], bar["c"] - atr)
                loss_entry = bar["c"]
                loss_stop = bar["c"] - atr
                loss_usd = round(loss_qty * (abs(loss_entry - loss_stop) + loss_entry * (
                    self.cfg["taker_fee_rate"] * 2 + self.cfg["slippage_bps"] / 10000 * 2)), 2)
                loss_basis = "假设此刻按 1×ATR14 止损入场（预估，未成交）"
            else:
                loss_qty, loss_entry, loss_stop, loss_usd = None, None, None, None
                loss_basis = "ATR14 缺测，无法预估"
        loss_text = ("—" if loss_usd is None else
                     f"{loss_usd:.0f} USD / {loss_usd/max(budget,1):.2f} R_budget")
        risk_bars = [
            {"label": "单笔风险上限", "value": f"{budget} USD",
             "tone": "gold"},
            {"label": "预估单笔损失", "value": loss_text, "tone": "red"},
            {"label": "移动止损", "value": "+0.8R 成本价 → +1.5R 近三根",
             "tone": "blue"},
        ]
        return {
            "title": title, "evidence": evidence, "waiting": waiting, "existing": existing,
            "risk_cap": budget, "dvol": dvol, "risk_bars": risk_bars,
            "loss_estimate": {
                "usd": loss_usd, "ratio_r_budget": (round(loss_usd / budget, 3)
                                                    if loss_usd is not None else None),
                "qty": loss_qty, "entry": _round(loss_entry, 2), "stop": _round(loss_stop, 2),
                # 方向决定止损在入场之上还是之下：空单止损必须高于入场，前端/测试按此校验
                "side": (pos["side"] if pos else "long"),
                "engine": (pos["engine"] if pos else "DB"),
                "basis": loss_basis, "frozen": bool(pos),
            },
            "frozen_params": {
                "version": VERSION, "config_hash": self.ch,
                "mvrv_oversold": self.cfg["db"]["mvrv_oversold"],
                "mvrv_exit": self.cfg["db"]["mvrv_exit"],
                "window_bars": self.cfg["db"]["window_bars"],
                "required_bars": self.cfg["db"]["required_bars"],
                "atr_period": self.cfg["db"]["atr_period"],
                "taker_fee_rate": self.cfg["taker_fee_rate"],
                "slippage_bps": self.cfg["slippage_bps"],
            },
            "decision_id": self.db_state.get("last_decision"),
            "decision_ids": {k: v for k, v in self.last_decision.items()},
            "decision_scope": "标题对应 DB 周期环境；4H 动作由 T2/T1 卡各自 decision_id 给出",
        }

    def _archive_window(self, reason: str) -> None:
        """观察窗结束后保留「上次开窗」判据，F 卡仍能复现当时判断。"""
        st = self.db_state
        if st.get("open_ts"):
            st.update(last_open_ts=st.get("open_ts"), last_open_mvrv=st.get("open_mvrv"),
                      last_open_rows=st.get("open_rows"),
                      last_open_inputs=dict(st.get("open_inputs") or {}, closed_by=reason),
                      open_ts=None, open_rows=None)

    def _channel(self, bars: list[dict], end: int, n: int, side: str) -> float | None:
        prev = bars[max(0, end - n):end]
        if len(prev) < 2:
            return None
        return _round(max(b["h"] for b in prev) if side == "short"
                      else min(b["l"] for b in prev), 2)

    def _reverse_level_4h(self, i: int, side: str) -> float | None:
        """当前的 4H 反向结构位：收盘反向突破它即退出。"""
        return self._channel(self.bars, i, self.cfg["t2"]["channel_bars"], side)

    def _reverse_level_1d(self, side: str) -> float | None:
        return self._channel(self.daily, self.day_index, self.cfg["t1"]["exit_channel_bars"], side)

    def _reverse_at_entry(self, engine: str, pos: dict) -> float | None:
        """入场时的原始结构位：证明这笔仓是从哪条通道破出来的。"""
        if engine == "T2":
            book, n = self.bars, self.cfg["t2"]["channel_bars"]
        elif engine == "T1":
            book, n = self.daily, self.cfg["t1"]["entry_channel_bars"]
        else:
            return None
        idx = bisect.bisect_left([b["close_ts"] for b in book], pos["entry_ts"])
        return self._channel(book, idx, n, pos["side"])

    def _snapshot(self, i: int, bar: dict, ts: int) -> dict:
        pos4 = self._pos_state("T2")
        pos1 = self._pos_state("T1")
        posdb = self._pos_state("DB")
        return {
            "snapshot_id": f"{self.mode}-btc-{_fmt(ts)}",
            "mode": self.mode, "as_of": ts, "basis": "closed_4h",
            "symbol": self.cfg["symbol"], "version": VERSION, "config_hash": self.ch,
            "quote": {
                "value": bar["c"], "ts": bar["close_ts"],
                "source": "last closed 4h (decision basis)",
            },
            "verdict": self._verdict(i, bar, ts),
            "alerts": self._alerts(i, bar, ts, bar["c"]),
            "metrics": self._metrics(i, bar, ts),
            "db": {
                "state": self.db_state["state"], "count": self.db_state["count"],
                "required": self.cfg["db"]["required_bars"],
                "freeze_l": _round(self.db_state.get("freeze_l"), 2),
                "window_end": self.db_state.get("window_end"),
                "atr14": _round(self.atr4[i], 2),
                "ema20": _round(self.ema20[i], 2),
                "open_ts": self.db_state.get("open_ts"),
                "open_mvrv": self.db_state.get("open_mvrv"),
                "open_rows": self.db_state.get("open_rows"),
                "open_inputs": self.db_state.get("open_inputs"),
                "last_open_ts": self.db_state.get("last_open_ts"),
                "last_open_mvrv": self.db_state.get("last_open_mvrv"),
                "last_open_rows": self.db_state.get("last_open_rows"),
                "last_open_inputs": self.db_state.get("last_open_inputs"),
                "position": posdb, "rows": self._db_rows(i),
                "decision_id": self.last_decision.get("DB"),
            },
            "t2": {
                **pos4,
                "decision_id": self.last_decision.get("T2"),
                "ema20": _round(self.ema20[i], 2), "ema50": _round(self.ema50[i], 2),
                "atr14": _round(self.atr4[i], 2), "rsi14": _round(self.rsi4[i], 2),
                "stage_name": ["初始止损", "含费成本保护", "近三根极值移动"][min(pos4.get("stage", 0), 2)],
                "reverse_level": (self._reverse_level_4h(i, pos4["side"])
                                  if pos4.get("has_position") else None),
                "reverse_at_entry": (self._reverse_at_entry("T2", self.positions["T2"])
                                     if self.positions["T2"] else None),
                "reverse_at_entry_rule": f"入场时突破的前 {self.cfg['t2']['channel_bars']} 根 4H 通道上/下沿",
                "reverse_rule": f"收盘反向突破前 {self.cfg['t2']['channel_bars']} 根 4H 另一侧通道",
                "cycle": "4H",
            },
            "t1": {
                **pos1,
                "decision_id": self.last_decision.get("T1"),
                "cycle_state": self.t1_state["state"],
                "threshold": self.t1_state.get("threshold"),
                "high_observation": self.t1_state.get("high_observation"),
                "top_risk": self.t1_state.get("top_risk"),
                "daily_decision_ts": self.t1_state.get("last_daily_ts"),
                "daily_close": self.t1_state.get("last_daily_close"),
                "daily_ema50": self.t1_state.get("last_daily_ema50"),
                "reverse_level": (self._reverse_level_1d(pos1["side"])
                                  if pos1.get("has_position") else None),
                "reverse_at_entry": (self._reverse_at_entry("T1", self.positions["T1"])
                                     if self.positions["T1"] else None),
                "reverse_at_entry_rule": f"入场时突破的前 {self.cfg['t1']['entry_channel_bars']} 个日线通道上/下沿",
                "reverse_rule": f"收盘反向突破前 {self.cfg['t1']['exit_channel_bars']} 个日线另一侧通道",
                "cycle": "1D",
            },
            "chart": {
                "ema20": _round(self.ema20[i], 2),
                "protection_4h": _round(self.positions["T2"]["stop"], 2)
                    if self.positions["T2"] else None,
                "protection_1d": _round(self.positions["T1"]["stop"], 2)
                    if self.positions["T1"] else None,
                "reference_bottom": next((lv["price"] for lv in self.levels
                                          if lv["kind"] == "manual" and "平衡底" in (lv["label"] or "")), None),
            },
        }

    def _db_rows(self, i: int) -> list[dict]:
        obs = self._mvrv_at(self.bars[i]["close_ts"])
        rows = [
            {"label": "估值低位", "value": _round(obs["value"], 4) if obs else "缺测",
             "threshold": self.cfg["db"]["mvrv_oversold"],
             "status": "pass" if obs and obs["value"] <= self.cfg["db"]["mvrv_oversold"] else "观察",
             "participates": True,
             "raw": {"mvrv": _round(obs["value"], 6) if obs else None,
                     "observed_at": obs["observed_at"] if obs else None}},
            {"label": "底部结构", "value": _round(self.db_state.get("freeze_l"), 2),
             "threshold": "收盘不破 L", "status": "pass" if self.db_state["window"] else "观察",
             "participates": True,
             "raw": {"L": _round(self.db_state.get("freeze_l"), 2)}},
            {"label": "4H 双阳计数", "value": f"{self.db_state['count']}/{self.cfg['db']['required_bars']}",
             "threshold": "close>open 且 close>EMA20", "status": "pass" if self.db_state["count"] >= 2 else "观察",
             "participates": True, "raw": {"count": self.db_state["count"]}},
            {"label": "资金确认", "value": "辅助项缺测", "threshold": "主动买入占比 > 0.51",
             "status": "缺测", "participates": False,
             "raw": {"note": "未列入研究 v1 放行条件"}},
        ]
        return rows
