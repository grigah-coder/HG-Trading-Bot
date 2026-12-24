"""Technical analyst: dual moving-average crossover (trend follower)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from trading_bot.analysts.base import Analysis, Bias
from trading_bot.logging_config import get_logger
from trading_bot.strategy.indicators import crossover, crossunder, sma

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


class MovingAverageAnalyst:
    """Bias from the most recent fast/slow SMA cross, plus trend state.

    Emits a bullish read on a fresh bullish cross (or a mild bullish read while
    price sits above a rising slow average); mirror for bearish.
    """

    name = "technical_ma"

    def __init__(
        self,
        fast_period: int = 10,
        slow_period: int = 30,
        allow_short: bool = True,
    ) -> None:
        self.fast_period = max(2, int(fast_period))
        self.slow_period = max(self.fast_period + 1, int(slow_period))
        self.allow_short = bool(allow_short)

    def _neutral(self, symbol: str, reason: str) -> Analysis:
        return Analysis(
            analyst_name=self.name,
            symbol=symbol,
            bias=Bias.NEUTRAL,
            confidence=0.0,
            rationale=reason,
        )

    def analyze(
        self,
        symbol: str,
        bars: List[Dict[str, Any]],
        context: Dict[str, Any],
    ) -> Analysis:
        closes = _closes(bars)
        if len(closes) < self.slow_period + 2:
            return self._neutral(symbol, "insufficient bars for MA cross")
        fast = sma(closes, self.fast_period)
        slow = sma(closes, self.slow_period)
        if fast[-1] is None or slow[-1] is None:
            return self._neutral(symbol, "MA not yet defined")
        cross_up = crossover(fast, slow)
        cross_down = crossunder(fast, slow)
        just_up = any(cross_up[-3:])
        just_down = any(cross_down[-3:])
        last_fast = float(fast[-1])  # type: ignore[arg-type]
        last_slow = float(slow[-1])  # type: ignore[arg-type]
        separation = (last_fast - last_slow) / last_slow if last_slow else 0.0

        if just_up and not just_down:
            return Analysis(
                analyst_name=self.name,
                symbol=symbol,
                bias=Bias.BULLISH,
                confidence=min(0.5 + abs(separation) * 200.0, 0.9),
                rationale=f"fast SMA crossed above slow SMA (sep {separation:+.4%})",
                metrics={"fast": last_fast, "slow": last_slow, "separation": separation},
                suggested_side="buy",
            )
        if just_down and not just_up:
            if not self.allow_short:
                return Analysis(
                    analyst_name=self.name,
                    symbol=symbol,
                    bias=Bias.NEUTRAL,
                    confidence=0.0,
                    rationale="bearish cross but shorts disabled",
                    metrics={"fast": last_fast, "slow": last_slow},
                )
            return Analysis(
                analyst_name=self.name,
                symbol=symbol,
                bias=Bias.BEARISH,
                confidence=min(0.5 + abs(separation) * 200.0, 0.9),
                rationale=f"fast SMA crossed below slow SMA (sep {separation:+.4%})",
                metrics={"fast": last_fast, "slow": last_slow, "separation": separation},
                suggested_side="sell",
            )
        if last_fast > last_slow:
            return Analysis(
                analyst_name=self.name,
                symbol=symbol,
                bias=Bias.BULLISH,
                confidence=0.3,
                rationale="price above slow SMA (established uptrend)",
                metrics={"fast": last_fast, "slow": last_slow, "separation": separation},
            )
        if last_fast < last_slow:
            bias = Bias.BEARISH if self.allow_short else Bias.NEUTRAL
            return Analysis(
                analyst_name=self.name,
                symbol=symbol,
                bias=bias,
                confidence=0.3 if self.allow_short else 0.0,
                rationale="price below slow SMA (established downtrend)",
                metrics={"fast": last_fast, "slow": last_slow, "separation": separation},
            )
        return self._neutral(symbol, "fast and slow SMA level")
