"""Pure technical indicators.

All functions are stateless and operate on plain lists of prices, returning a
list aligned to the input (``None`` where there is insufficient history). No
look-ahead: value at index ``i`` only depends on prices at ``<= i``.
"""

from __future__ import annotations

import math
from typing import List, Optional, Sequence


def sma(prices: Sequence[Optional[float]], period: int) -> List[Optional[float]]:
    """Compute the simple moving average.

    ``result[i]`` is the mean of ``prices[max(0, i-period+1) .. i]`` when at
    least ``period`` finite prices are available up to ``i``, else ``None``.
    """
    if period < 1:
        raise ValueError(f"period must be >= 1, got {period!r}")
    result: List[Optional[float]] = []
    window: List[float] = []
    window_sum = 0.0
    for p in prices:
        if p is None:
            result.append(None)
            continue
        try:
            v = float(p)
        except (TypeError, ValueError):
            result.append(None)
            continue
        if not math.isfinite(v):
            result.append(None)
            continue
        window.append(v)
        window_sum += v
        if len(window) > period:
            window_sum -= window.pop(0)
        if len(window) >= period:
            result.append(window_sum / len(window))
        else:
            result.append(None)
    return result


def ema(prices: List[Optional[float]], period: int) -> List[Optional[float]]:
    """Exponential moving average.

    Seed with the first ``period`` prices' SMA; thereafter recurse with
    ``alpha = 2 / (period + 1)``. Returns ``None`` until the seed window is
    full.
    """
    if period < 1:
        raise ValueError(f"period must be >= 1, got {period!r}")
    alpha = 2.0 / (period + 1.0)
    result: List[Optional[float]] = []
    seeded = False
    buffer: List[float] = []
    prev: Optional[float]
    for p in prices:
        if p is None:
            result.append(None)
            continue
        try:
            v = float(p)
        except (TypeError, ValueError):
            result.append(None)
            continue
        if not math.isfinite(v):
            result.append(None)
            continue
        buffer.append(v)
        if not seeded:
            if len(buffer) < period:
                result.append(None)
                continue
            prev = sum(buffer) / period
            seeded = True
            result.append(prev)
            continue
        if prev is None:  # pragma: no cover - seeded above
            prev = v
        prev = alpha * v + (1.0 - alpha) * prev
        result.append(prev)
    return result


def atr(
    highs: Sequence[Optional[float]],
    lows: Sequence[Optional[float]],
    closes: Sequence[Optional[float]],
    period: int,
) -> List[Optional[float]]:
    """Average True Range (Wilder's smoothing).

    ``result[i]`` needs ``period`` true ranges and only depends on bars at
    indices ``<= i`` (no look-ahead).
    """
    if period < 1:
        raise ValueError(f"period must be >= 1, got {period!r}")
    result: List[Optional[float]] = []
    true_ranges: List[float] = []
    prev_close: Optional[float] = None
    avg: Optional[float] = None
    for high, low, close in zip(highs, lows, closes, strict=False):
        if high is None or low is None or close is None:
            result.append(None)
            prev_close = None
            continue
        try:
            h, lo, c = float(high), float(low), float(close)
        except (TypeError, ValueError):
            result.append(None)
            prev_close = None
            continue
        if prev_close is None:
            true_range = h - lo
        else:
            true_range = max(h - lo, abs(h - prev_close), abs(lo - prev_close))
        prev_close = c
        true_ranges.append(true_range)
        if avg is None:
            if len(true_ranges) < period:
                result.append(None)
                continue
            avg = sum(true_ranges[-period:]) / period
        else:
            avg = (avg * (period - 1) + true_range) / period
        result.append(avg)
    return result



def crossover(fast: List[Optional[float]], slow: List[Optional[float]]) -> List[bool]:
    """Element-wise strict crossover: ``fast[i] > slow[i] and fast[i-1] <= slow[i-1]``."""
    out: List[bool] = []
    for i in range(len(fast)):
        f_cur = fast[i]
        s_cur = slow[i] if i < len(slow) else None
        if f_cur is None or s_cur is None:
            out.append(False)
            continue
        if i == 0:
            out.append(False)
            continue
        f_prev = fast[i - 1]
        s_prev = slow[i - 1] if i - 1 < len(slow) else None
        if f_prev is None or s_prev is None:
            out.append(False)
            continue
        out.append(f_cur > s_cur and f_prev <= s_prev)
    return out


def crossunder(fast: List[Optional[float]], slow: List[Optional[float]]) -> List[bool]:
    """Element-wise strict crossunder: ``fast[i] < slow[i] and fast[i-1] >= slow[i-1]``."""
    out: List[bool] = []
    for i in range(len(fast)):
        f_cur = fast[i]
        s_cur = slow[i] if i < len(slow) else None
        if f_cur is None or s_cur is None:
            out.append(False)
            continue
        if i == 0:
            out.append(False)
            continue
        f_prev = fast[i - 1]
        s_prev = slow[i - 1] if i - 1 < len(slow) else None
        if f_prev is None or s_prev is None:
            out.append(False)
            continue
        out.append(f_cur < s_cur and f_prev >= s_prev)
    return out
