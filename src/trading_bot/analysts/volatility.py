"""Volatility analyst: Donchian breakout state plus an ATR regime read."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from trading_bot.analysts.base import Analysis, Bias
from trading_bot.logging_config import get_logger
from trading_bot.strategy.indicators import atr

logger = get_logger(__name__)


def _closes(bars: List[Dict[str, Any]]) -> List[float]:
    out: List[float] = []
    for b in bars or []:
        try:
            c = float(b.get("close"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if c > 0:
            out.append(c)
    return out


class VolatilityAnalyst:
    """Bias from Donchian channel breaks and the ATR volatility regime.

    A close beyond the prior channel is a breakout (bullish above, bearish
    below). When price is inside the channel the read is neutral, but the ATR
    regime (expanding vs contracting) is reported so the committee knows
    whether a move is likely to be a real trend or noise.
    """

    name = "volatility"

    def __init__(self, donchian_period: int = 20, atr_period: int = 14) -> None:
        self.donchian_period = max(2, int(donchian_period))
        self.atr_period = max(1, int(atr_period))

    def analyze(
        self,
        symbol: str,
        bars: List[Dict[str, Any]],
        context: Dict[str, Any],
    ) -> Analysis:
        if not bars or len(bars) < self.donchian_period + 2:
            return Analysis(
                analyst_name=self.name,
                symbol=symbol,
                bias=Bias.NEUTRAL,
                confidence=0.0,
                rationale="insufficient bars for Donchian",
            )
        highs = [float(b.get("high", 0)) for b in bars]  # type: ignore[arg-type]
        lows = [float(b.get("low", 0)) for b in bars]  # type: ignore[arg-type]
        closes = _closes(bars)
        window = self.donchian_period
        hh = max(highs[-window - 1 : -1]) if len(highs) > window else max(highs[:-1])
        ll = min(lows[-window - 1 : -1]) if len(lows) > window else min(lows[:-1])
        last = closes[-1]
        atr_vals = atr(highs, lows, closes, self.atr_period)
        atr_now = atr_vals[-1]
        atr_prev = atr_vals[-self.atr_period - 1] if len(atr_vals) > self.atr_period else None
        expanding = (
            atr_now is not None
            and atr_prev is not None
            and atr_now > atr_prev
        )
        metrics = {
            "channel_high": hh,
            "channel_low": ll,
            "last_close": last,
            "atr": atr_now,
            "atr_expanding": expanding,
        }
        if last > hh:
            return Analysis(
                analyst_name=self.name,
                symbol=symbol,
                bias=Bias.BULLISH,
                confidence=0.7 if expanding else 0.55,
                rationale=f"close {last:.2f} broke above Donchian high {hh:.2f}",
                metrics=metrics,
                suggested_side="buy",
            )
        if last < ll:
            return Analysis(
                analyst_name=self.name,
                symbol=symbol,
                bias=Bias.BEARISH,
                confidence=0.7 if expanding else 0.55,
                rationale=f"close {last:.2f} broke below Donchian low {ll:.2f}",
                metrics=metrics,
                suggested_side="sell",
            )
        return Analysis(
            analyst_name=self.name,
            symbol=symbol,
            bias=Bias.NEUTRAL,
            confidence=0.2,
            rationale="price inside Donchian channel (no breakout)",
            metrics=metrics,
        )
