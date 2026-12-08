"""账本撮合审计：扫描全部模拟订单，报告「成交早于信号确认」的笔数。

用法：
    python scripts/audit_fills.py            # 打印审计表
    python scripts/audit_fills.py --json     # 输出 JSON（便于对比修复前后）

判定口径：
- 订单的 signal_id 能对上 decisions.decision_id 时，比较 entry_ts 与 decision.as_of；
- 反向退出（signal_id="reverse-exit"）等无决策锚点的订单单独计数，不混入统计。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend import service                              # noqa: E402
from backend.config import load_config                    # noqa: E402
from backend.engines import EngineRun                    # noqa: E402


def bj(ts: int) -> str:
    return datetime.fromtimestamp(int(ts), timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def scan(mode: str, cfg: dict) -> dict:
    meta: dict = {}
    bars4, bars1, obs, levels, _ = service._load_inputs(mode, cfg, meta)
    if len(bars4) < 200:
        return {"mode": mode, "skipped": True,
                "reason": f"可用 4H 仅 {len(bars4)} 根，未达撮合下限", "meta": meta}
    run = EngineRun(cfg, bars4, bars1, [r for r in obs if r["metric"] == "MVRV"],
                    [r for r in obs if r["metric"] != "MVRV"], levels, mode=mode)
    res = run.run()
    dec = {d["decision_id"]: d for d in res["decisions"]}
    early, no_anchor, rows = [], 0, []
    for o in res["orders"]:
        anchor = dec.get(o["signal_id"])
        if anchor is None:
            no_anchor += 1
        else:
            gap = o["entry_ts"] - anchor["as_of"]
            if gap < 0:
                early.append({"engine": o["engine"], "entry": o["entry"],
                              "entry_bj": bj(o["entry_ts"]), "signal_bj": bj(anchor["as_of"]),
                              "gap_s": gap})
            rows.append({"engine": o["engine"], "side": o["side"], "entry": o["entry"],
                         "signal_bj": bj(anchor["as_of"]), "fill_bj": bj(o["entry_ts"]),
                         "gap_s": gap, "provenance": o.get("provenance"),
                         "status": o["status"], "close_reason": o["close_reason"]})
    return {
        "mode": mode, "skipped": False, "bars4": len(bars4),
        "orders": len(res["orders"]),
        "closed": len([o for o in res["orders"] if o["status"] == "closed"]),
        "orders_without_signal": no_anchor,
        "early_count": len(early), "early": early,
        "t1": [r for r in rows if r["engine"] == "T1"],
        "provenance": _prov(res["orders"]),
    }


def _prov(orders: list[dict]) -> dict:
    out: dict[str, int] = {}
    for o in orders:
        k = o.get("provenance") or "UNKNOWN"
        out[k] = out.get(k, 0) + 1
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--mode", default="demo")
    args = ap.parse_args()
    cfg = load_config()
    service.ensure_data(cfg)
    report = scan(args.mode, cfg)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
        return 0
    if report.get("skipped"):
        print(f"[{report['mode']}] 跳过：{report['reason']}")
        return 0
    print(f"[{report['mode']}] 4H {report['bars4']} 根 · 订单 {report['orders']} 笔 "
          f"（已平 {report['closed']}）· 成交来源 {report['provenance']}")
    print(f"  无决策锚点的订单：{report['orders_without_signal']} 笔（反向退出等，不计入时序统计）")
    print(f"  成交早于信号确认：{report['early_count']} 笔")
    for e in report["early"]:
        print(f"    {e['engine']} 信号 {e['signal_bj']} → 成交 {e['entry_bj']} "
              f"（早 {-e['gap_s']} 秒）@ {e['entry']}")
    if report["t1"]:
        print("  T1 明细：")
        for r in report["t1"][:12]:
            print(f"    {r['side']:5} 信号 {r['signal_bj']} → 成交 {r['fill_bj']} "
                  f"（+{r['gap_s']}s）@ {r['entry']} {r['status']}/{r['close_reason'] or '-'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
