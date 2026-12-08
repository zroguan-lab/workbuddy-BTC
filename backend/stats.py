"""绩效统计：把逐笔账本折成「这套规则值不值」的指标。

纯函数，不读库、不写库。输入是 paper_orders 同构的行（closed / open 混排），
输出按引擎分组、按年分组、R 分布与净值回撤序列，供 /api/stats 与前端复用。
"""
from __future__ import annotations

import math
from typing import Any, Iterable

ENGINES = ("DB", "T2", "T1")
ENGINE_LABEL = {"DB": "DB 深底反转", "T2": "T2 4H 波段", "T1": "T1 日线波段"}


def _f(x: Any) -> float | None:
    return float(x) if isinstance(x, (int, float)) and math.isfinite(x) else None


def _mean(xs: list[float]) -> float | None:
    return round(sum(xs) / len(xs), 4) if xs else None


def _std(xs: list[float]) -> float | None:
    if len(xs) < 2:
        return None
    m = sum(xs) / len(xs)
    var = sum((x - m) ** 2 for x in xs) / (len(xs) - 1)
    return math.sqrt(var)


def _max_dd(curve: list[float]) -> tuple[float, int]:
    """净值曲线（R 累计）的最大回撤与对应序号（回撤为正数）。"""
    peak, worst, idx = 0.0, 0.0, 0
    for i, v in enumerate(curve):
        peak = max(peak, v)
        dd = peak - v
        if dd > worst:
            worst, idx = dd, i
    return round(worst, 3), idx


def _group(orders: list[dict], cfg: dict) -> dict:
    closed = [o for o in orders if o.get("status") == "closed" and _f(o.get("net_r")) is not None]
    closed.sort(key=lambda o: (o.get("exit_ts") or 0))
    opens = [o for o in orders if o.get("status") != "closed"]
    rs = [float(o["net_r"]) for o in closed]
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r < 0]
    flat = [r for r in rs if r == 0]
    risk = float(cfg.get("risk_budget_usd") or 1000)
    cum, curve, equity = 0.0, [], []
    peak = 0.0
    for o in closed:
        r = float(o["net_r"])
        cum += r
        peak = max(peak, cum)
        equity.append({
            "ts": o.get("exit_ts"), "engine": o.get("engine"), "r": round(r, 4),
            "cum": round(cum, 4), "dd": round(cum - peak, 4),
            "price": o.get("exit_price"), "reason": o.get("close_reason"),
        })
        curve.append(cum)
    dd_r, dd_idx = _max_dd(curve)
    std = _std(rs)
    mean = _mean(rs)
    t_stat = (round(mean / (std / math.sqrt(len(rs))), 2)
              if std and len(rs) > 1 and std > 0 else None)
    mae = [_f(o.get("mae_r")) for o in closed]
    mfe = [_f(o.get("mfe_r")) for o in closed]
    holds = []
    for o in closed:
        h = _f(o.get("bars_held"))
        if h is None and o.get("exit_ts") and o.get("entry_ts"):
            h = (float(o["exit_ts"]) - float(o["entry_ts"])) / 14400.0
        holds.append(h)
    return {
        "trades": len(closed), "open": len(opens),
        "wins": len(wins), "losses": len(losses), "flat": len(flat),
        "win_rate": round(len(wins) / len(closed), 4) if closed else None,
        "net_r": round(cum, 3), "gross_r": round(sum(float(o.get("pnl") or 0)
                                                     / float(o.get("initial_risk") or 1)
                                                     for o in closed), 3),
        "fee_r": round(sum(float(o.get("fee") or 0) / float(o.get("initial_risk") or 1)
                           for o in closed), 3),
        "funding_r": round(sum(float(o.get("funding") or 0) / float(o.get("initial_risk") or 1)
                               for o in closed), 3),
        "net_usd": round(cum * risk, 2),
        "avg_r": mean, "median_r": (round(sorted(rs)[len(rs) // 2], 4) if rs else None),
        "std_r": round(std, 4) if std is not None else None,
        "t_stat": t_stat,
        "avg_win_r": _mean(wins), "avg_loss_r": _mean(losses),
        "payoff": (round(_mean(wins) / abs(_mean(losses)), 3)
                   if wins and losses and _mean(losses) else None),
        "profit_factor": (round(sum(wins) / abs(sum(losses)), 3)
                          if losses and sum(losses) else None),
        "max_dd_r": dd_r, "max_dd_at": (closed[dd_idx].get("exit_ts") if closed else None),
        "best_r": round(max(rs), 3) if rs else None,
        "worst_r": round(min(rs), 3) if rs else None,
        "avg_bars_held": _mean([h for h in holds if h is not None]),
        "avg_mae_r": _mean([x for x in mae if x is not None]),
        "avg_mfe_r": _mean([x for x in mfe if x is not None]),
        "stop_hits": sum(1 for o in closed if (o.get("close_reason") or "").startswith("STOP")),
        "equity": equity,
        "max_dd_idx": dd_idx,
    }


def _r_hist(orders: list[dict]) -> list[dict]:
    edges = [-math.inf, -2, -1.5, -1, -0.5, 0, 0.5, 1, 1.5, 2, 3, math.inf]
    labels = ["≤-2R", "-2~-1.5", "-1.5~-1", "-1~-0.5", "-0.5~0", "0~0.5",
              "0.5~1", "1~1.5", "1.5~2", "2~3", ">3R"]
    counts = [0] * len(labels)
    for o in orders:
        if o.get("status") != "closed":
            continue
        r = _f(o.get("net_r"))
        if r is None:
            continue
        for k in range(len(labels)):
            if edges[k] <= r < edges[k + 1]:
                counts[k] += 1
                break
    return [{"bucket": labels[k], "count": counts[k]} for k in range(len(labels))]


def _by_year(orders: list[dict]) -> list[dict]:
    buckets: dict[str, list[float]] = {}
    for o in orders:
        if o.get("status") != "closed":
            continue
        ts, r = _f(o.get("exit_ts")), _f(o.get("net_r"))
        if ts is None or r is None:
            continue
        key = str(__import__("time").gmtime(int(ts)).tm_year)
        buckets.setdefault(key, []).append(r)
    out = []
    for year in sorted(buckets):
        rs = buckets[year]
        wins = [r for r in rs if r > 0]
        out.append({"year": year, "trades": len(rs), "net_r": round(sum(rs), 3),
                    "win_rate": round(len(wins) / len(rs), 4) if rs else None})
    return out


def summarize(orders: Iterable[dict], cfg: dict, *, mode: str, source: str,
              coverage: dict, extra_notes: list[str] | None = None) -> dict:
    rows = list(orders)
    groups = []
    for eng in ENGINES:
        g = _group([o for o in rows if o.get("engine") == eng], cfg)
        g["engine"] = eng
        g["label"] = ENGINE_LABEL.get(eng, eng)
        groups.append(g)
    total = _group(rows, cfg)
    total["engine"] = "ALL"
    total["label"] = "合计"

    notes: list[str] = []
    if total["trades"] < 30:
        notes.append(f"样本 {total['trades']} 笔，低于 30 笔：胜率与期望 R 的置信区间很宽，"
                     "只能看方向，不能当结论。")
    if total["t_stat"] is not None and abs(total["t_stat"]) < 2:
        notes.append(f"期望 R 的 t 值 {total['t_stat']}，未达 2：当前样本无法证明这套规则有正期望。")
    db_group = next(g for g in groups if g["engine"] == "DB")
    if db_group["trades"] == 0:
        notes.append("DB 引擎 0 笔：开闸依赖 MVRV ≤ 0.95，当前 MVRV 缺测或未进入低估区，"
                     "不是规则失效，是前置条件从未满足。")
    if total["funding_r"] == 0:
        notes.append("资金费 R 为 0：无结算点观测或持仓未跨结算，成本只含手续费与滑点。")
    notes.extend(extra_notes or [])
    return {
        "ok": True, "mode": mode, "source": source,
        "generated_at": __import__("time").strftime("%Y-%m-%dT%H:%M:%SZ",
                                                    __import__("time").gmtime()),
        "config_hash": None, "risk_budget_usd": cfg.get("risk_budget_usd"),
        "coverage": coverage,
        "total": total, "groups": groups,
        "by_year": _by_year(rows), "r_hist": _r_hist(rows),
        "notes": notes,
        "columns": {
            "net_r": "净 R =（价格损益 − 双边手续费 + 带符号资金费）/ 入场冻结风险",
            "max_dd_r": "按平仓顺序累计净 R 的峰谷差，单位 R",
            "mae_r": "持仓期最大不利偏移（价格口径，负值），不含费用",
            "mfe_r": "持仓期最大有利偏移（价格口径，正值），不含费用",
            "t_stat": "mean(R) / (std(R)/√n)，|t|≥2 才勉强算显著",
        },
    }
