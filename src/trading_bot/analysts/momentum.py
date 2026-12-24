"""Momentum analyst: RSI extremes plus MACD signal-line state."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from trading_bot.analysts.base import Analysis, Bias
from trading_bot.logging_config import get_logger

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


def _rsi(prices: List[float], period: int = 14) -> Optional[float]:
    if len(prices) < period + 1:
        return None
    gains: List[float] = []
    losses: List[float] = []
    for i in range(1, len(prices)):
        d = prices[i] - prices[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0:
        # A completely flat market has no momentum in either direction.
        return 50.0 if avg_gain == 0 else 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def _ema_series(prices: List[float], period: int) -> List[float]:
    if not prices:
        return []
    k = 2.0 / (period + 1)
    out: List[float] = [prices[0]]
    for p in prices[1:]:
        out.append(p * k + out[-1] * (1 - k))
    return out


def _macd(
    prices: List[float], fast: int = 12, slow: int = 26, signal: int = 9
) -> Optional[Dict[str, float]]:
    if len(prices) < slow + signal:
        return None
    ema_fast = _ema_series(prices, fast)
    ema_slow = _ema_series(prices, slow)
    macd_line = [f - s for f, s in zip(ema_fast, ema_slow, strict=True)]
    signal_line = _ema_series(macd_line, signal)
    hist = [m - s for m, s in zip(macd_line, signal_line, strict=True)]
    return {
        "macd": macd_line[-1],
        "signal": signal_line[-1],
        "hist": hist[-1],
        "hist_prev": hist[-2],
    }


class MomentumAnalyst:
    """Bias from RSI (overbought/oversold) and MACD momentum.

    Bullish when MACD histogram is rising out of negative territory and RSI is
    recovering; bearish in the mirror image. Reversals against strong momentum
    are down-weighted so this analyst does not fight the tape.
    """

    name = "momentum"

    def __init__(
        self,
        rsi_period: int = 14,
        macd_fast: int = 12,
        macd_slow: int = 26,
        macd_signal: int = 9,
        allow_short: bool = True,
    ) -> None:
        self.rsi_period = max(2, int(rsi_period))
        self.macd_fast = macd_fast
        self.macd_slow = macd_slow
        self.macd_signal = macd_signal
        self.allow_short = bool(allow_short)

    def analyze(
        self,
        symbol: str,
        bars: List[Dict[str, Any]],
        context: Dict[str, Any],
    ) -> Analysis:
        closes = _closes(bars)
        rsi = _rsi(closes, self.rsi_period)
        macd = _macd(closes, self.macd_fast, self.macd_slow, self.macd_signal)
        if rsi is None or macd is None:
            return Analysis(
                analyst_name=self.name,
                symbol=symbol,
                bias=Bias.NEUTRAL,
                confidence=0.0,
                rationale="insufficient bars for RSI/MACD",
            )

        rising = macd["hist"] > macd["hist_prev"]
        falling = macd["hist"] < macd["hist_prev"]
        above_zero = macd["macd"] > 0
        score = 0.0
        if rising and above_zero:
            score += 0.6
        elif rising:
            score += 0.3
        elif falling and not above_zero:
            score -= 0.6
        elif falling:
            score -= 0.3
        if rsi < 35:
            score += 0.3
        elif rsi < 45:
            score += 0.1
        elif rsi > 65:
            score -= 0.3
        elif rsi > 55:
            score -= 0.1

        metrics = {"rsi": round(rsi, 2), **macd}
        if score > 0.4:
            return Analysis(
                analyst_name=self.name,
                symbol=symbol,
                bias=Bias.BULLISH,
                confidence=min(0.4 + score * 0.5, 0.85),
                rationale=f"MACD momentum up (hist {macd['hist']:+.2f}), RSI {rsi:.0f}",
                metrics=metrics,
                suggested_side="buy",
            )
        if score < -0.4 and self.allow_short:
            return Analysis(
                analyst_name=self.name,
                symbol=symbol,
                bias=Bias.BEARISH,
                confidence=min(0.4 + abs(score) * 0.5, 0.85),
                rationale=f"MACD momentum down (hist {macd['hist']:+.2f}), RSI {rsi:.0f}",
                metrics=metrics,
                suggested_side="sell",
            )
        return Analysis(
            analyst_name=self.name,
            symbol=symbol,
            bias=Bias.NEUTRAL,
            confidence=0.1,
            rationale=f"mixed momentum (hist {macd['hist']:+.2f}, RSI {rsi:.0f})",
            metrics=metrics,
        )
