"""技术指标：固定同一起点、SMA 种子 EMA、Wilder ATR/RSI。"""
from __future__ import annotations

from typing import Sequence


def sma_seed(values: Sequence[float], period: int) -> tuple[list[float | None], float | None]:
    """前 period-1 根为 None，第 period 根为 SMA。"""
    out: list[float | None] = [None] * len(values)
    seed: float | None = None
    if len(values) >= period:
        seed = sum(values[:period]) / period
        out[period - 1] = seed
    return out, seed


def ema(values: Sequence[float], period: int, seed_at: int | None = None) -> list[float | None]:
    """EMA：默认前 period 根 SMA 作种子；seed_at 可指定从第几根开始（0-based）。"""
    out: list[float | None] = [None] * len(values)
    if len(values) < period:
        return out
    start = period - 1 if seed_at is None else max(seed_at, period - 1)
    seed = sum(values[start - period + 1:start + 1]) / period
    out[start] = seed
    k = 2.0 / (period + 1.0)
    for i in range(start + 1, len(values)):
        out[i] = out[i - 1] * (1 - k) + values[i] * k
    return out


def wilder_atr(highs: Sequence[float], lows: Sequence[float], closes: Sequence[float],
               period: int = 14) -> list[float | None]:
    n = len(closes)
    out: list[float | None] = [None] * n
    if n < period + 1:
        return out
    trs: list[float] = []
    for i in range(1, n):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        trs.append(tr)
    # 第一根 ATR = 前 period 根 TR 的 SMA，落在索引 period 上
    prev = sum(trs[:period]) / period
    out[period] = prev
    for j in range(period, len(trs)):
        prev = (prev * (period - 1) + trs[j]) / period
        out[j + 1] = prev
    return out


def wilder_rsi(closes: Sequence[float], period: int = 14) -> list[float | None]:
    n = len(closes)
    out: list[float | None] = [None] * n
    if n <= period:
        return out
    gains = [max(closes[i] - closes[i - 1], 0.0) for i in range(1, n)]
    losses = [max(closes[i - 1] - closes[i], 0.0) for i in range(1, n)]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    def value(ag: float, al: float) -> float:
        if al == 0:
            return 100.0
        rs = ag / al
        return 100.0 - 100.0 / (1.0 + rs)

    out[period] = value(avg_gain, avg_loss)
    for j in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[j]) / period
        avg_loss = (avg_loss * (period - 1) + losses[j]) / period
        out[j + 1] = value(avg_gain, avg_loss)
    return out


def percentile(values: Sequence[float], q: float) -> float | None:
    """线性插值分位数；q 为 0-1。"""
    if not values:
        return None
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    pos = q * (len(s) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def projection(current_close: float, current_ema: float, hours: Sequence[int],
               closed_hours: int = 4) -> list[dict]:
    """横盘投影 E(k)=C+(E-C)*(19/21)^k。"""
    out = []
    for h in hours:
        k = int(round(h / closed_hours))
        value = current_close + (current_ema - current_close) * ((19.0 / 21.0) ** k)
        out.append({"hours": h, "bars": k, "value": round(value, 2)})
    return out
