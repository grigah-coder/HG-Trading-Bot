"""Deterministic market-regime classification for entry filtering.

This is a rule-based guard, not a predictive model. It uses closed OHLC bars,
ATR expansion, directional efficiency and normalized net movement. Insufficient
or malformed input is classified UNKNOWN and must not authorize new entries.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional

from trading_bot.strategy.indicators import atr


@dataclass(frozen=True)
class Regime:
    """Snapshot of the detected market regime."""

    state: str
    direction: str
    atr_pct: Optional[float]
    atr_ratio: Optional[float]
    efficiency_ratio: Optional[float]
    slope_atr: Optional[float]
    reason: str

    def to_dict(self) -> Dict[str, Any]:
        """Return JSON-safe diagnostic metadata."""
        return asdict(self)

    def allows(self, side: str) -> bool:
        """Allow entries only when direction and regime agree."""
        normalized = str(side or "").strip().lower()
        return (
            self.state == "TREND"
            and self.direction == normalized
            and normalized in {"buy", "sell"}
        )


def classify_regime(
    bars: List[Dict[str, Any]],
    *,
    lookback: int = 50,
    atr_period: int = 14,
    min_efficiency: float = 0.28,
    min_slope_atr: float = 1.5,
    high_volatility_ratio: float = 2.5,
    max_atr_pct: float = 0.05,
    abnormal_bar_atr_multiple: float = 6.0,
    abnormal_bar_pct: float = 0.08,
) -> Regime:
    """Classify the latest closed-bar regime without forecasting.

    Priority: malformed/abnormal data, high volatility, directional trend,
    then range. All thresholds are configurable at the call site.
    """
    unknown = Regime("UNKNOWN", "", None, None, None, None, "insufficient or invalid bars")
    if not isinstance(bars, list) or len(bars) < max(lookback + 1, atr_period + 2):
        return unknown

    rows: List[tuple[float, float, float, float]] = []
    for bar in bars[-max(lookback + atr_period + 2, 200):]:
        try:
            op = float(bar["open"])
            high = float(bar["high"])
            low = float(bar["low"])
            close = float(bar["close"])
        except (KeyError, TypeError, ValueError, OverflowError):
            return unknown
        if not all(math.isfinite(v) and v > 0 for v in (op, high, low, close)):
            return unknown
        if high < max(op, close, low) or low > min(op, close, high):
            return unknown
        rows.append((op, high, low, close))

    highs = [row[1] for row in rows]
    lows = [row[2] for row in rows]
    closes = [row[3] for row in rows]
    atr_values = atr(highs, lows, closes, atr_period)
    current_atr = atr_values[-1] if atr_values else None
    valid_atr = [value for value in atr_values[-lookback:] if value is not None and value > 0]
    if current_atr is None or current_atr <= 0 or len(valid_atr) < max(5, lookback // 2):
        return unknown

    sorted_atr = sorted(valid_atr)
    median_atr = sorted_atr[len(sorted_atr) // 2]
    last_close = closes[-1]
    atr_pct = current_atr / last_close
    atr_ratio = current_atr / median_atr if median_atr > 0 else None

    # One extreme candle or close-to-close gap invalidates this decision.
    recent = rows[-lookback:]
    for index, row in enumerate(recent):
        candle_range = row[1] - row[2]
        if candle_range > max(abnormal_bar_atr_multiple * median_atr, abnormal_bar_pct * row[3]):
            return Regime(
                "ABNORMAL", "", atr_pct, atr_ratio, None, None,
                "extreme candle range relative to recent ATR",
            )
        if index:
            gap = abs(row[3] - recent[index - 1][3])
            if gap > max(abnormal_bar_atr_multiple * median_atr, abnormal_bar_pct * row[3]):
                return Regime(
                    "ABNORMAL", "", atr_pct, atr_ratio, None, None,
                    "extreme close-to-close gap relative to recent ATR",
                )

    if atr_ratio is not None and (atr_ratio >= high_volatility_ratio or atr_pct >= max_atr_pct):
        return Regime(
            "HIGH_VOLATILITY", "", atr_pct, atr_ratio, None, None,
            "ATR expansion or absolute ATR percentage exceeds limit",
        )

    window = closes[-(lookback + 1):]
    path = sum(abs(window[i] - window[i - 1]) for i in range(1, len(window)))
    net = window[-1] - window[0]
    efficiency = abs(net) / path if path > 0 else 0.0
    slope_atr = net / current_atr
    if efficiency >= min_efficiency and abs(slope_atr) >= min_slope_atr:
        direction = "buy" if net > 0 else "sell"
        return Regime(
            "TREND", direction, atr_pct, atr_ratio, efficiency, slope_atr,
            "directional efficiency and ATR-normalized movement confirm trend",
        )
    return Regime(
        "RANGE", "", atr_pct, atr_ratio, efficiency, slope_atr,
        "directional movement is insufficient; avoid breakout/crossover entries",
    )
