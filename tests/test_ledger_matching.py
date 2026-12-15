"""撮合时序回归测试：信号→成交的先后、开仓当根止损、日线信号不提前成交。

这些用例锁住两个曾经出现的账本失真：
1. 日线收盘信号被记成「同一根的更早开盘」成交（成交早于信号）；
2. 4H 开盘成交后当根已触及初始止损，却拖到下一根才退出。

时间轴说明：BASE 对齐到 UTC 00:00 且是 4H 网格起点，这样每天第 6 根 4H 的
开盘时刻恰为 20:00 UTC，其收盘时刻等于当日日线收盘，用于驱动日线信号。
"""
import math

from backend.config import load_config
from backend.engines import EngineRun

BASE = 1699920000          # 2023-11-14 00:00:00 UTC，4H 网格与日界同时对齐
DAY = 86400
BAR_S = 14400


def bar(ts, o, h, l, c):
    return {
        "venue": "TEST", "symbol": "BTCUSDT", "price_type": "PERP", "tf": "4h",
        "open_ts": ts, "close_ts": ts + BAR_S - 1, "o": o, "h": h, "l": l, "c": c,
        "v": 100, "taker_buy_quote": 5000, "final": 1,
        "received_at": "2026-01-01T00:00:00Z", "source": "TEST",
    }


def _daily_from(bars):
    """把 4H 序列按 UTC 日聚合，取每天最后一根的收盘作为日线。"""
    buckets = {}
    for b in bars:
        day_start = b["open_ts"] // DAY * DAY
        buckets.setdefault(day_start, []).append(b)
    daily = []
    for day_start in sorted(buckets):
        last = max(buckets[day_start], key=lambda x: x["open_ts"])
        d = bar(day_start, buckets[day_start][0]["o"],
                max(x["h"] for x in buckets[day_start]),
                min(x["l"] for x in buckets[day_start]),
                last["c"])
        d.update(tf="1d", price_type="SPOT", close_ts=day_start + DAY - 1)
        daily.append(d)
    return daily


def _run(bars, cfg=None):
    cfg = cfg or load_config()
    return EngineRun(cfg, bars, _daily_from(bars), [], [], [], mode="test")


def _trend_bars(n=260, start=50000.0, step=-40.0, span=80.0):
    """构造单调趋势的 4H 序列，供通道突破使用。"""
    out = []
    for i in range(n):
        p = start + step * i
        out.append(bar(BASE + i * BAR_S, p, p + span, p - span, p + step / 2))
    return out


def _next_ts(bars):
    return bars[-1]["open_ts"] + BAR_S


# ---------------------------------------------------------- 一、成交不早于信号
def test_t2_fills_on_next_bar_open_not_signal_bar():
    """4H 信号在本根收盘确认，成交必须落在下一根开盘。"""
    bars = _trend_bars()
    low20 = min(b["l"] for b in bars[-20:])
    bars.append(bar(_next_ts(bars), low20, low20 + 20, low20 - 400, low20 - 300))
    sig_bar = bars[-1]
    nxt_ts = _next_ts(bars)
    bars.append(bar(nxt_ts, sig_bar["c"], sig_bar["c"] + 10, sig_bar["c"] - 10, sig_bar["c"]))

    run = _run(bars)
    res = run.run()

    t2 = [o for o in res["orders"] if o["engine"] == "T2"]
    assert t2, "应当产生一笔 T2 空单"
    order = t2[0]
    dec = next(d for d in res["decisions"] if d["decision_id"] == order["signal_id"])
    assert dec["as_of"] == sig_bar["close_ts"], "信号时点应为信号所在根的收盘时刻"
    assert order["entry_ts"] == nxt_ts, "成交应落在下一根开盘"
    assert order["entry_ts"] > dec["as_of"], "成交不得早于信号确认"


def test_all_orders_fill_not_before_signal():
    """扫描全部订单：成交时刻不得早于信号确认时刻。"""
    bars = _trend_bars()
    low20 = min(b["l"] for b in bars[-20:])
    bars.append(bar(_next_ts(bars), low20, low20 + 20, low20 - 400, low20 - 300))
    bars.append(bar(_next_ts(bars), low20 - 300, low20 - 280, low20 - 340, low20 - 320))
    res = _run(bars).run()
    dec = {d["decision_id"]: d for d in res["decisions"]}
    early = [o for o in res["orders"]
             if o["signal_id"] in dec and o["entry_ts"] < dec[o["signal_id"]]["as_of"]]
    assert early == [], f"存在成交早于信号的订单：{early}"


def test_daily_signal_waits_for_next_4h_bar():
    """日线收盘确认的信号，最早只能在下一根 4H 开盘成交（北京 08:00）。"""
    cfg = load_config()
    bars, price = [], 30000.0
    for _ in range(320):
        for _k in range(6):
            price *= 1.0008
            o = price * 0.999
            bars.append(bar(_next_ts(bars) if bars else BASE,
                            o, price * 1.002, price * 0.997, price))

    run = EngineRun(cfg, bars, _daily_from(bars), [], [], [], mode="test")
    res = run.run()

    t1 = [o for o in res["orders"] if o["engine"] == "T1"]
    assert t1, "持续上涨样本应产生 T1 多单，否则该用例空转"
    dec = {d["decision_id"]: d for d in res["decisions"]}
    for o in t1:
        anchor = dec[o["signal_id"]]["as_of"]
        assert o["entry_ts"] >= anchor, "T1 成交早于日线信号确认"
        # 日线 close_ts = 当日 23:59:59 UTC，下一根 4H 开盘 = 次日 00:00:00 UTC，相差 1 秒
        assert o["entry_ts"] - anchor == 1, "日线信号应在紧邻的下一根 4H 开盘成交"


# ---------------------------------------------------------- 二、开仓当根止损
def _breakout_then(gap_open, bar_high, bar_low, bar_close):
    """下跌趋势 + 跌破 20 根低点 → 下一根开盘成交。"""
    bars = _trend_bars()
    low20 = min(b["l"] for b in bars[-20:])
    bars.append(bar(_next_ts(bars), low20, low20 + 20, low20 - 400, low20 - 300))
    ts = _next_ts(bars)
    bars.append(bar(ts, gap_open, bar_high, bar_low, bar_close))
    run = _run(bars)
    return run, run.run(), ts


def test_short_stop_hit_on_entry_bar():
    """空单：开盘成交当根即触及初始止损 → 当根退出，含滑点与双边手续费。"""
    run, res, ts = _breakout_then(39000, 39900, 38800, 39800)
    t2 = [o for o in res["orders"] if o["engine"] == "T2"]
    assert t2, "应当产生 T2 空单"
    o = t2[0]
    stop = o["initial_stop"]
    assert o["entry_ts"] == ts
    assert o["status"] == "closed", f"当根应已止损退出，实际 {o['status']}"
    assert o["close_reason"] == "STOP"
    assert o["exit_ts"] == ts + BAR_S - 1, "退出时刻应为该根收盘"
    slip = run.cfg["slippage_bps"] / 10000
    assert math.isclose(o["exit_price"], round(stop * (1 + slip), 2), abs_tol=0.02)
    assert o["fee"] > 0 and o["net_r"] < 0


def test_short_position_kept_when_stop_not_touched():
    """对照：当根未触及止损 → 仓位保留。"""
    run, res, ts = _breakout_then(39000, 39100, 38800, 39050)
    t2 = [o for o in res["orders"] if o["engine"] == "T2"]
    assert t2, "应当产生 T2 空单"
    o = t2[0]
    assert o["entry_ts"] == ts
    assert o["status"] == "open", "未触及止损时应继续持仓"


def test_long_stop_hit_on_entry_bar():
    """多单：开盘成交当根即触及初始止损 → 当根退出。"""
    bars = _trend_bars(start=40000.0, step=40.0)
    high20 = max(b["h"] for b in bars[-20:])
    bars.append(bar(_next_ts(bars), high20, high20 + 400, high20 - 20, high20 + 300))
    ts = _next_ts(bars)
    bars.append(bar(ts, 50800, 50900, 49600, 49800))
    run = _run(bars)
    res = run.run()
    t2 = [o for o in res["orders"] if o["engine"] == "T2"]
    assert t2, "应当产生 T2 多单"
    o = t2[0]
    assert o["entry_ts"] == ts
    assert o["status"] == "closed", f"多单当根应止损，实际 {o['status']}"
    assert o["close_reason"] == "STOP"
    slip = run.cfg["slippage_bps"] / 10000
    assert math.isclose(o["exit_price"], round(o["initial_stop"] * (1 - slip), 2), abs_tol=0.02)


# ---------------------------------------------------------- 三、保护位下一根生效
def test_protection_move_effective_next_bar():
    """保护位调整记录 effective_from = 调整时刻 + 1，即下一根才生效。"""
    bars = _trend_bars()
    low20 = min(b["l"] for b in bars[-20:])
    bars.append(bar(_next_ts(bars), low20, low20 + 20, low20 - 400, low20 - 300))
    entry_close = low20 - 300
    # 入场根小幅波动（不触初始止损 39260），之后连续下跌推动浮盈跨过 0.8R
    bars.append(bar(_next_ts(bars), entry_close, entry_close + 40, entry_close - 60, entry_close - 20))
    for k in range(1, 5):
        p = entry_close - 20 - 400 * k
        bars.append(bar(_next_ts(bars), p, p + 80, p - 120, p - 60))
    run = _run(bars)
    res = run.run()
    t2 = [o for o in res["orders"] if o["engine"] == "T2"]
    assert t2, "应产生 T2 空单以验证保护位"
    assert res["stops"], "浮盈跨 0.8R 后应产生保护位调整"
    for s in res["stops"]:
        assert s["effective_from"] == s["ts"] + 1, "保护位必须从下一根起生效"
