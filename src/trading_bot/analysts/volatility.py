"""Volatility analyst: ATR-based risk context (no directional vote).

It reports whether current
volatility is compressed, normal, or stretched relative to its recent
history, and whether a stretched market argues against chasing a
mean-reversion bounce (stops would be very wide). It stays neutral on
direction — the Bollinger analyst and the strategy own direction —
but its confidence reflects how usable the volatility regime is.
"""

from __future__ import annotations

from typing import Any, Dict, List

from trading_bot.analysts.base import Analysis, Bias
from trading_bot.logging_config import get_logger
from trading_bot.strategy.indicators import atr as atr_series

logger = get_logger(__name__)


class ATRAnalyst:
    """Volatility-regime analyst built on ATR.

    Compressed/expanding volatility is reported through metrics and
    rationale. Direction stays neutral by design; confidence is low
    when volatility is stretched (poor conditions for bounce entries
    with ATR stops) and moderate otherwise.
    """

    name = "atr_volatility"

    def __init__(
        self,
        atr_period: int = 14,
        lookback: int = 50,
        allow_short: bool = True,
    ) -> None:
        self.atr_period = max(2, int(atr_period))
        self.lookback = max(10, int(lookback))
        self.allow_short = bool(allow_short)

    def analyze(
        self,
        symbol: str,
        bars: List[Dict[str, Any]],
        context: Dict[str, Any],
    ) -> Analysis:
        highs: List[float] = []
        lows: List[float] = []
        closes: List[float] = []
        for b in bars or []:
            try:
                h = float(b.get("high"))  # type: ignore[arg-type]
                lo = float(b.get("low"))  # type: ignore[arg-type]
                c = float(b.get("close"))  # type: ignore[arg-type]
            except (TypeError, ValueError):
                continue
            if h > 0 and lo > 0 and c > 0:
                highs.append(h)
                lows.append(lo)
                closes.append(c)
        values = atr_series(highs, lows, closes, self.atr_period)
        if len(values) < self.atr_period + 2 or values[-1] is None:
            return Analysis(
                analyst_name=self.name,
                symbol=symbol,
                bias=Bias.NEUTRAL,
                confidence=0.0,
                rationale="insufficient bars for ATR",
            )
        current = float(values[-1] or 0.0)
        window = [v for v in values[-self.lookback:] if v is not None]
        if not window or current <= 0:
            return Analysis(
                analyst_name=self.name,
                symbol=symbol,
                bias=Bias.NEUTRAL,
                confidence=0.0,
                rationale="ATR not ready",
            )
        avg = sum(window) / len(window)
        ratio = current / avg if avg > 0 else 1.0
        close = closes[-1]
        metrics = {
            "atr": round(current, 6),
            "atr_avg": round(avg, 6),
            "atr_ratio": round(ratio, 4),
            "atr_pct": round(100.0 * current / close, 4) if close else 0.0,
        }
        if ratio >= 1.8:
            return Analysis(
                analyst_name=self.name,
                symbol=symbol,
                bias=Bias.NEUTRAL,
                confidence=0.05,
                rationale=(
                    f"volatility stretched (ATR {ratio:.2f}x average); "
                    f"bounce stops would be very wide"
                ),
                metrics=metrics,
            )
        if ratio <= 0.6:
            return Analysis(
                analyst_name=self.name,
                symbol=symbol,
                bias=Bias.NEUTRAL,
                confidence=0.3,
                rationale=(
                    f"volatility compressed (ATR {ratio:.2f}x average); "
                    f"tight ranges suit range-bounce entries"
                ),
                metrics=metrics,
            )
        return Analysis(
            analyst_name=self.name,
            symbol=symbol,
            bias=Bias.NEUTRAL,
            confidence=0.2,
            rationale=f"volatility normal (ATR {ratio:.2f}x average)",
            metrics=metrics,
        )
