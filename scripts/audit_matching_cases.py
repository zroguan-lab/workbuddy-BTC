"""撮合对照证据：打印两类修复前后的可核对数据（北京时间）。

用法：
    python scripts/audit_matching_cases.py

输出三组：
1. T1 日线信号 → 4H 成交（信号时刻 / 成交时刻 / 成交价）；
2. T2 空单开仓当根触及初始止损；
3. T2 多单开仓当根触及初始止损。
4. 对照组：当根未触及止损。

同一份脚本在修复前/后分别运行即可得到 PR 里的对照表。
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tests.test_ledger_matching import (     # noqa: E402
    BAR_S, BASE, _breakout_then, _daily_from, _next_ts, _run, _trend_bars, bar,
)
from backend.config import load_config              # noqa: E402
from backend.engines import EngineRun              # noqa: E402


def bj(ts: int) -> str:
    return datetime.fromtimestamp(int(ts), timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def pick(res: dict, engine: str) -> dict | None:
    rows = [o for o in res["orders"] if o["engine"] == engine]
    return rows[0] if rows else None


def show_t1() -> None:
    cfg = load_config()
    bars, price = [], 30000.0
    for _ in range(320):
        for _k in range(6):
            price *= 1.0008
            o = price * 0.999
            bars.append(bar(_next_ts(bars) if bars else BASE,
                            o, price * 1.002, price * 0.997, price))
    res = EngineRun(cfg, bars, _daily_from(bars), [], [], [], mode="test").run()
    dec = {d["decision_id"]: d for d in res["decisions"]}
    rows = [o for o in res["orders"] if o["engine"] == "T1"]
    print(f"【一】T1 日线信号成交时刻（共 {len(rows)} 笔）")
    for o in rows[:3]:
        sig = dec[o["signal_id"]]["as_of"]
        print(f"  {o['side']:5} 信号确认 {bj(sig)} | 成交 {bj(o['entry_ts'])} | 差 {o['entry_ts'] - sig:+d}s "
              f"| 成交价 {o['entry']} | {o['status']}/{o['close_reason'] or '-'}")


def show_case(label: str, args) -> None:
    if args is None:
        bars = _trend_bars(start=40000.0, step=40.0)
        high20 = max(b["h"] for b in bars[-20:])
        bars.append(bar(_next_ts(bars), high20, high20 + 400, high20 - 20, high20 + 300))
        ts = _next_ts(bars)
        bars.append(bar(ts, 50800, 50900, 49600, 49800))
        res = _run(bars).run()
    else:
        _run_obj, res, ts = _breakout_then(*args)
    o = pick(res, "T2")
    if not o:
        print(f"{label}：未产生订单")
        return
    exit_txt = "-" if o["exit_ts"] is None else bj(o["exit_ts"])
    same_bar = "是" if o["exit_ts"] is not None and o["exit_ts"] < ts + BAR_S else "否"
    print(f"{label} | {o['side']} 成交 {bj(o['entry_ts'])} @ {o['entry']} | 初始止损 {o['initial_stop']} "
          f"| 状态 {o['status']}/{o['close_reason'] or '-'} | 退出 {exit_txt} 当根退出={same_bar} "
          f"| 手续费 {o['fee']:.2f} | 净R {o['net_r']:+.3f}")


def main() -> int:
    show_t1()
    print("【二】T2 开仓当根止损")
    show_case("  空单·触及", (39000, 39900, 38800, 39800))
    show_case("  多单·触及", None)
    show_case("  空单·未触及(对照)", (39000, 39100, 38800, 39050))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
