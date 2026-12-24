"""Sentiment analyst: wraps the live headline-sentiment scorer.

Reuses :class:`trading_bot.data.news_sentiment.NewsSentimentProvider` so this
analyst speaks the same "gold-supportive vs gold-hostile" language the rest of
the bot already uses. A missing/unreachable feed degrades to a low-confidence
neutral read (never blocks on its own).
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from trading_bot.analysts.base import Analysis, Bias
from trading_bot.data.news_sentiment import NewsSentimentProvider
from trading_bot.logging_config import get_logger

logger = get_logger(__name__)


class SentimentAnalyst:
    """Bias from the latest gold/USD headline sentiment score (``[-1, 1]``)."""

    name = "sentiment"

    def __init__(
        self,
        provider: Optional[NewsSentimentProvider] = None,
        allow_short: bool = True,
        block_threshold: float = 0.1,
    ) -> None:
        self._provider = provider
        self.allow_short = bool(allow_short)
        self.block_threshold = float(block_threshold)

    def analyze(
        self,
        symbol: str,
        bars: List[Dict[str, Any]],
        context: Dict[str, Any],
    ) -> Analysis:
        if self._provider is None:
            return Analysis(
                analyst_name=self.name,
                symbol=symbol,
                bias=Bias.NEUTRAL,
                confidence=0.0,
                rationale="no sentiment feed configured",
            )
        score = self._provider.score()
        if score is None:
            return Analysis(
                analyst_name=self.name,
                symbol=symbol,
                bias=Bias.NEUTRAL,
                confidence=0.0,
                rationale="sentiment feed unavailable",
            )
        if score > self.block_threshold:
            return Analysis(
                analyst_name=self.name,
                symbol=symbol,
                bias=Bias.BULLISH,
                confidence=min(0.3 + abs(score) * 0.6, 0.8),
                rationale=f"headlines gold-supportive (score {score:+.2f})",
                metrics={"score": round(score, 3)},
                suggested_side="buy",
            )
        if score < -self.block_threshold and self.allow_short:
            return Analysis(
                analyst_name=self.name,
                symbol=symbol,
                bias=Bias.BEARISH,
                confidence=min(0.3 + abs(score) * 0.6, 0.8),
                rationale=f"headlines gold-hostile (score {score:+.2f})",
                metrics={"score": round(score, 3)},
                suggested_side="sell",
            )
        return Analysis(
            analyst_name=self.name,
            symbol=symbol,
            bias=Bias.NEUTRAL,
            confidence=min(abs(score) * 0.5, 0.3),
            rationale=f"headlines roughly balanced (score {score:+.2f})",
            metrics={"score": round(score, 3)},
        )
