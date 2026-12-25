"""Technical analyst: Bollinger-band + RSI reversal state.

It votes with the strategy's own language: bullish when price is stretched below the lower band
(bounce expected), bearish when stretched above the upper band, and
neutral inside the bands.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from trading_bot.analysts.base import Analysis, Bias
from trading_bot.logging_config import get_logger
from trading_bot.strategy.indicators import bollinger_bands, rsi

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


class BollingerAnalyst:
    """Bias from Bollinger-band extremes confirmed by RSI.

    Bullish when the close is below the lower band with RSI oversold
    (the mean-reversion buy setup), bearish in the mirror image, and
    neutral inside the bands. Confidence scales with how far outside
    the band the close is and how extreme RSI is.
    """

    name = "bollinger"

    def __init__(
        self,
        bb_period: int = 20,
        bb_stddev: float = 2.0,
        rsi_period: int = 14,
        rsi_oversold: float = 30.0,
        rsi_overbought: float = 70.0,
        allow_short: bool = True,
    ) -> None:
        self.bb_period = max(2, int(bb_period))
        self.bb_stddev = float(bb_stddev)
        self.rsi_period = max(2, int(rsi_period))
        self.rsi_oversold = float(rsi_oversold)
        self.rsi_overbought = float(rsi_overbought)
        self.allow_short = bool(allow_short)

    def analyze(
        self,
        symbol: str,
        bars: List[Dict[str, Any]],
        context: Dict[str, Any],
    ) -> Analysis:
        closes = _closes(bars)
        need = max(self.bb_period, self.rsi_period) + 1
        if len(closes) < need:
            return Analysis(
                analyst_name=self.name,
                symbol=symbol,
                bias=Bias.NEUTRAL,
                confidence=0.0,
                rationale="insufficient bars for Bollinger/RSI",
            )
        mids, uppers, lowers = bollinger_bands(
            closes, self.bb_period, self.bb_stddev
        )
        rsi_values: List[Optional[float]] = rsi(closes, self.rsi_period)
        close = closes[-1]
        lower, upper = lowers[-1], uppers[-1]
        rsi_now = rsi_values[-1]
        if lower is None or upper is None or rsi_now is None:
            return Analysis(
                analyst_name=self.name,
                symbol=symbol,
                bias=Bias.NEUTRAL,
                confidence=0.0,
                rationale="band/RSI not ready",
            )
        band_width = max(upper - lower, 1e-9)
        metrics = {
            "rsi": round(rsi_now, 2),
            "bb_mid": round(mids[-1] or 0.0, 6),
            "bb_upper": round(upper, 6),
            "bb_lower": round(lower, 6),
            "close_vs_band": round((close - (mids[-1] or close)) / band_width, 4),
        }
        if close <= lower and rsi_now <= self.rsi_oversold:
            intensity = min(1.0, (lower - close) / band_width * 2.0 + 0.5)
            return Analysis(
                analyst_name=self.name,
                symbol=symbol,
                bias=Bias.BULLISH,
                confidence=min(0.45 + 0.35 * intensity, 0.85),
                rationale=(
                    f"close below lower band, RSI {rsi_now:.0f} oversold "
                    f"(bounce setup)"
                ),
                metrics=metrics,
                suggested_side="buy",
            )
        if close >= upper and rsi_now >= self.rsi_overbought and self.allow_short:
            intensity = min(1.0, (close - upper) / band_width * 2.0 + 0.5)
            return Analysis(
                analyst_name=self.name,
                symbol=symbol,
                bias=Bias.BEARISH,
                confidence=min(0.45 + 0.35 * intensity, 0.85),
                rationale=(
                    f"close above upper band, RSI {rsi_now:.0f} overbought "
                    f"(fade setup)"
                ),
                metrics=metrics,
                suggested_side="sell",
            )
        return Analysis(
            analyst_name=self.name,
            symbol=symbol,
            bias=Bias.NEUTRAL,
            confidence=0.1,
            rationale=f"inside bands, RSI {rsi_now:.0f}",
            metrics=metrics,
        )
