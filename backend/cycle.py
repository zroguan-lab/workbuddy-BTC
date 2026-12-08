"""E 区周期事件：严格区分「当时信号」「人工注释」「事后极值」。

口径约定（写进详情抽屉，避免事后视角污染绩效）：

- `signal`：只用到当日及之前的数据即可判定的信号（收盘确认后才可见），
  带 `version` 与 `first_visible`；确认根之前不可见，因此可用于绩效。
- `posthoc`：摆动极值只有事后回看才知道，必须注明「此后第 N 根才确认」，
  不进入策略绩效，也不作为放行依据。
- `manual`：人工注释（事件表 kind=MANUAL_NOTE），只作观察记录，同样不进入绩效。

缩放、切换对数轴都不会重算信号：本模块是纯函数，输入相同则输出逐字节一致。
"""
from __future__ import annotations

from .indicators import ema

CYCLE_VERSION = "cycle-v1"
SWING_WINDOW = 60          # 摆动极值的左右观察窗（日线根数）
MIN_SIGNAL_GAP_DAYS = 30   # 同类信号最小间隔，避免同一轮行情刷出一串三角
DROP_PCT = 0.30            # 底部信号要求的 90 日跌幅
RISE_PCT = 0.60            # 顶部信号要求的 90 日涨幅


def _pct_change(series: list[float], i: int, back: int) -> float | None:
    j = i - back
    if j < 0 or series[j] <= 0:
        return None
    return series[i] / series[j] - 1.0


def cycle_markers(bars: list[dict]) -> list[dict]:
    """从日线生成三类事件；bars 必须按 open_ts 升序且已裁剪到快照时点。"""
    n = len(bars)
    if n < 120:
        return []
    closes = [b["c"] for b in bars]
    e20 = ema(closes, 20)
    e50 = ema(closes, 50)
    ts = [b["open_ts"] for b in bars]

    # ---------- 当时信号（收盘确认即可见） ----------
    signals: list[dict] = []
    last_bottom = last_top = -10 ** 9
    for i in range(90, n):
        c, prev = closes[i], closes[i - 1]
        drop = _pct_change(closes, i, 90)
        rise = _pct_change(closes, i, 90)
        e20v, e50v = e20[i], e50[i]
        if e20v is None or e50v is None:
            continue
        # 底部：90 日跌幅够深 + 收盘重新站上 EMA20 且收阳（确认根即首次可见日）
        if (drop is not None and drop <= -DROP_PCT and c > e20v and c > prev
                and i - last_bottom >= MIN_SIGNAL_GAP_DAYS):
            signals.append({
                "kind": "bottom", "category": "signal",
                "label": f"底部确认 · 90日跌 {drop * 100:.0f}%",
                "ts": ts[i], "price": round(c, 2), "first_visible": ts[i],
                "version": CYCLE_VERSION,
                "rule": "90 日跌幅 ≥ 30% 后首次收盘站上 EMA20 且收阳",
                "reason": "收盘即确认，当日收盘后可见，可用于绩效",
            })
            last_bottom = i
        # 顶部：90 日涨幅够大 + 收盘跌回 EMA20 下方且收阴
        if (rise is not None and rise >= RISE_PCT and c < e20v and c < prev
                and i - last_top >= MIN_SIGNAL_GAP_DAYS):
            signals.append({
                "kind": "top", "category": "signal",
                "label": f"顶部确认 · 90日涨 {rise * 100:.0f}%",
                "ts": ts[i], "price": round(c, 2), "first_visible": ts[i],
                "version": CYCLE_VERSION,
                "rule": "90 日涨幅 ≥ 60% 后首次收盘跌破 EMA20 且收阴",
                "reason": "收盘即确认，当日收盘后可见，可用于绩效",
            })
            last_top = i

    # ---------- 事后极值（摆动高低点） ----------
    posthoc: list[dict] = []
    for i in range(SWING_WINDOW, n - SWING_WINDOW):
        seg = closes[i - SWING_WINDOW:i + SWING_WINDOW + 1]
        c = closes[i]
        is_high = c >= max(seg)
        is_low = c <= min(seg)
        if not (is_high or is_low):
            continue
        # 事后确认所需根数：从极值日起，价格反向走出 15% 的第一根
        confirm_idx = None
        for j in range(i + 1, min(n, i + 120)):
            if is_low and closes[j] >= c * 1.15:
                confirm_idx = j
                break
            if is_high and closes[j] <= c * 0.85:
                confirm_idx = j
                break
        confirm_bars = (confirm_idx - i) if confirm_idx is not None else None
        posthoc.append({
            "kind": "top" if is_high else "bottom", "category": "posthoc",
            "label": f"摆动{'高' if is_high else '低'}点 · 事后标注",
            "ts": ts[i], "price": round(c, 2),
            "first_visible": ts[confirm_idx] if confirm_idx is not None else None,
            "confirm_bars": confirm_bars,
            "version": "posthoc",
            "rule": f"±{SWING_WINDOW} 根内的收盘{'最高' if is_high else '最低'}点，事后回看才成立",
            "reason": (f"此后第 {confirm_bars} 根才确认（反向 15%）"
                       if confirm_bars is not None else "样本末端尚未确认"),
        })

    # 摆动点可能极密（横盘期），按 20 日窗口再做一次稀疏化，且不与 signal 同日重复
    posthoc.sort(key=lambda m: m["ts"])
    seen: list[dict] = []
    for m in posthoc:
        if any(abs(m["ts"] - p["ts"]) < 20 * 86400 and p["kind"] == m["kind"] for p in seen):
            continue
        seen.append(m)
    signal_days = [(m["kind"], m["ts"]) for m in signals]
    posthoc = [m for m in seen
               if not any(m["kind"] == k and abs(m["ts"] - t) < 20 * 86400
                          for k, t in signal_days)]

    return signals + posthoc
