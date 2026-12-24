"""The committee's decision contract and a fail-closed parser."""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, Optional

from trading_bot.logging_config import get_logger

logger = get_logger(__name__)


class DecisionAction(str, Enum):
    """What the director wants done with this symbol."""

    EXECUTE = "EXECUTE"
    HOLD = "HOLD"
    CLOSE = "CLOSE"


@dataclass
class Decision:
    """The AI director's final call for one symbol."""

    action: DecisionAction
    side: Optional[str] = None  # "buy" / "sell" (only for EXECUTE)
    confidence: float = 0.0
    rationale: str = ""
    suggested_risk_pct: Optional[float] = None
    source: str = "rule"  # "gemini" | "rule"
    raw: str = ""

    def __post_init__(self) -> None:
        """Normalize confidence and restrict entry sides."""
        try:
            confidence = float(self.confidence)
        except (TypeError, ValueError):
            confidence = 0.0
        self.confidence = max(0.0, min(1.0, confidence)) if math.isfinite(confidence) else 0.0
        if self.action != DecisionAction.EXECUTE:
            self.side = None
        elif self.side is not None:
            self.side = str(self.side).strip().lower()
            if self.side not in {"buy", "sell"}:
                self.side = None

    def allows_entry(self, side: str) -> bool:
        """Return whether an explicit decision permits opening ``side``."""
        return self.action == DecisionAction.EXECUTE and self.side in {"buy", "sell"} and self.side == side

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serializable view of this decision."""
        return {
            "action": self.action.value,
            "side": self.side,
            "confidence": round(self.confidence, 4),
            "rationale": self.rationale,
            "suggested_risk_pct": self.suggested_risk_pct,
            "source": self.source,
        }


def _norm_action(value: Any) -> Optional[DecisionAction]:
    text = str(value or "").strip().upper()
    for action in DecisionAction:
        if action.value == text:
            return action
    return None


def parse_decision(
    payload: Dict[str, Any], *, min_confidence: float = 0.5
) -> Decision:
    """Parse the director's JSON, converting unsafe entries to ``HOLD``.

    Entry decisions need a finite confidence and an explicit buy/sell side.
    The director's output is untrusted input; absent, malformed or ambiguous
    values must never become permission to enter either direction.
    """
    if not isinstance(payload, dict):
        return Decision(DecisionAction.HOLD, rationale="empty LLM payload", source="gemini")
    action = _norm_action(payload.get("action"))
    if action is None:
        return Decision(
            DecisionAction.HOLD,
            rationale=f"unrecognized action: {payload.get('action')!r}",
            source="gemini",
            raw=str(payload)[:200],
        )
    try:
        confidence = float(payload.get("confidence", 0.0))
    except (TypeError, ValueError):
        confidence = 0.0
    if not math.isfinite(confidence) or not 0.0 <= confidence <= 1.0:
        confidence = 0.0
    risk = payload.get("suggested_risk_pct")
    try:
        risk = float(risk) if risk is not None else None
        if risk is not None and not math.isfinite(risk):
            risk = None
    except (TypeError, ValueError):
        risk = None

    decision = Decision(
        action=action,
        side=payload.get("side"),
        confidence=confidence,
        rationale=str(payload.get("rationale", ""))[:500],
        suggested_risk_pct=risk,
        source="gemini",
        raw=str(payload)[:200],
    )
    if action == DecisionAction.EXECUTE and (
        decision.confidence < min_confidence or decision.side is None
    ):
        reason = "missing or invalid side" if decision.side is None else (
            f"weak confidence {decision.confidence:.2f} (min {min_confidence:.2f})"
        )
        logger.info("Committee EXECUTE rejected: %s", reason)
        decision.action = DecisionAction.HOLD
        decision.side = None
        decision.rationale = f"{reason}; {decision.rationale}"
    return decision
