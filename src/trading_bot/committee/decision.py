"""The committee's decision contract and a tolerant parser."""

from __future__ import annotations

from dataclasses import dataclass, field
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
        self.confidence = max(0.0, min(1.0, float(self.confidence)))
        if self.action != DecisionAction.EXECUTE:
            self.side = None
        elif self.side is not None:
            self.side = str(self.side).strip().lower()
            if self.side not in {"buy", "sell"}:
                self.side = None

    def allows_entry(self, side: str) -> bool:
        """True when this decision permits opening ``side``."""
        if self.action == DecisionAction.EXECUTE and self.side in (None, side):
            return True
        return False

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
    # Tolerate lower-case / mixed input.
    for action in DecisionAction:
        if action.value.lower() == text.lower():
            return action
    return None


def parse_decision(
    payload: Dict[str, Any], *, min_confidence: float = 0.5
) -> Decision:
    """Build a :class:`Decision` from a Gemini JSON payload.

    Malformed payloads degrade to a safe ``HOLD``. An ``EXECUTE`` below
    ``min_confidence`` is downgraded to ``HOLD`` so the risk engine never acts
    on a half-hearted call.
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
    side = payload.get("side") or None
    if isinstance(side, str) and side.strip().lower() in {"none", "null", "n/a"}:
        side = None
    risk = payload.get("suggested_risk_pct")
    try:
        risk = float(risk) if risk is not None else None
    except (TypeError, ValueError):
        risk = None
    rationale = str(payload.get("rationale", ""))[:500]

    decision = Decision(
        action=action,
        side=side,
        confidence=confidence,
        rationale=rationale,
        suggested_risk_pct=risk,
        source="gemini",
        raw=str(payload)[:200],
    )
    if action == DecisionAction.EXECUTE and confidence < min_confidence:
        logger.info(
            "Committee EXECUTE confidence %.2f < %.2f -> HOLD",
            confidence,
            min_confidence,
        )
        decision.action = DecisionAction.HOLD
        decision.rationale = (
            f"weak EXECUTE confidence {confidence:.2f} (min {min_confidence:.2f}); "
            + decision.rationale
        )
    return decision
