"""Prompt construction for the Gemini-directed committee decision.

Builds a compact, schema-aligned prompt: the director is told the role, the
hard risk constraints, the open position (if any), and each analyst's read.
Gemini is asked to return strict JSON matching
:data:`trading_bot.llm.gemini._DECISION_SCHEMA`.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from trading_bot.analysts.base import Analysis
from trading_bot.llm.base import LLMMessage

_SYSTEM = (
    "You are the DIRECTOR of a risk-controlled trading committee for a single "
    "symbol. Several independent analysts each give you a bias (bullish/bearish/"
    "neutral) with a 0..1 confidence and a short rationale. Your job is to make "
    "ONE final decision: EXECUTE (open/keep a position in a given direction), "
    "HOLD (do nothing this pass), or CLOSE (exit the open position now).\n"
    "Hard constraints you must respect:\n"
    "- Only ONE position may be open at a time.\n"
    "- You are a DIRECTOR of intent, not a risk engine. Never size the trade or "
    "override loss limits; the risk engine enforces those separately.\n"
    "- Analyst confidence values are heuristic scores, not calibrated probabilities; never treat them as odds of success.\n"
    "- Do not invent prices, news, market facts, or forecasts that are not present in the supplied analyst reads and account context.\n"
    "- EXECUTE is a directional confirmation only: do not invent a new setup, and do not override the deterministic strategy or the independent risk engine.\n"
    "- Prefer HOLD when analysts disagree or confidence is low.\n"
    "- CLOSE only when the open position's thesis has clearly broken or risk has "
    "deteriorated; do not churn.\n"
    "Respond ONLY with JSON: "
    '{"action": "EXECUTE|HOLD|CLOSE", "side": "buy|sell|none", '
    '"confidence": 0.0-1.0, "rationale": "short reason", '
    '"suggested_risk_pct": null}.'
)


def _position_block(position: Optional[Dict[str, Any]]) -> str:
    if not position:
        return "- Open position: NONE"
    side = str(position.get("side", "long")).lower()
    qty = position.get("qty") or position.get("quantity") or 0
    entry = position.get("entry_price") or position.get("price") or "?"
    pnl = position.get("unrealized_pnl") or position.get("pnl")
    pnl_txt = f", unrealized PnL {pnl}" if pnl is not None else ""
    return f"- Open position: {side} {qty} @ {entry}{pnl_txt}"


def build_committee_messages(
    symbol: str,
    analyses: List[Analysis],
    position: Optional[Dict[str, Any]],
    account: Optional[Dict[str, Any]],
    equity: Optional[float] = None,
) -> List[LLMMessage]:
    """Return the system + user messages for one committee decision."""
    equity_txt = (
        f"approx {equity:.2f}" if equity is not None else "unknown"
    )
    account_txt = f"- Account equity: {equity_txt}"
    if account and isinstance(account, dict):
        if account.get("equity") is not None:
            account_txt = f"- Account equity: {account['equity']}"
    lines = [
        f"Symbol: {symbol}",
        account_txt,
        _position_block(position),
        "- Analyst reads:",
    ]
    for a in analyses:
        side = a.suggested_side or "-"
        lines.append(
            f"  * {a.analyst_name}: {a.bias.value} (conf {a.confidence:.2f}, "
            f"side {side}) - {a.rationale}"
        )
    lines.append(
        "What is your decision? Reply with the JSON schema only."
    )
    return [
        LLMMessage(role="system", content=_SYSTEM),
        LLMMessage(role="user", content="\n".join(lines)),
    ]
