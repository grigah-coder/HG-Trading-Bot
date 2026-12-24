"""Analyst committee: many analysts, one AI-directed final decision.

The committee runs every configured analyst, summarizes their reads, and asks
Gemini (free tier) for the final ``EXECUTE`` / ``HOLD`` / ``CLOSE`` call. If
Gemini is unavailable it falls back to deterministic weighted voting, so the
bot still trades under a clear, inspectable rule. The risk engine remains the
sole gatekeeper — the committee only decides *direction and intent*.
"""

from trading_bot.committee.decision import Decision, DecisionAction, parse_decision
from trading_bot.committee.engine import Committee

__all__ = ["Decision", "DecisionAction", "parse_decision", "Committee"]
