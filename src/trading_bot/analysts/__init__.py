"""Analyst team: independent "team members" contributing market analysis.

Each analyst inspects the same market data and returns a structured
:class:`Analysis` (bias + confidence + rationale). The committee
(:mod:`trading_bot.committee`) aggregates these and lets Gemini make the final
call. Analysts are pure functions of market data: they never place orders.
"""

from trading_bot.analysts.base import Analysis, Analyst, Bias
from trading_bot.analysts.momentum import MomentumAnalyst
from trading_bot.analysts.sentiment import SentimentAnalyst
from trading_bot.analysts.technical import MovingAverageAnalyst
from trading_bot.analysts.volatility import VolatilityAnalyst

__all__ = [
    "Analysis",
    "Analyst",
    "Bias",
    "MovingAverageAnalyst",
    "MomentumAnalyst",
    "VolatilityAnalyst",
    "SentimentAnalyst",
]
