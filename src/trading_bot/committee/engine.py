"""The committee: runs analysts, asks Gemini, decides, or votes."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from trading_bot.analysts.base import Analysis, Analyst, Bias
from trading_bot.committee.decision import Decision, DecisionAction, parse_decision
from trading_bot.committee.prompts import build_committee_messages
from trading_bot.llm.base import LLMClient
from trading_bot.logging_config import get_logger

logger = get_logger(__name__)


def _held_position(
    symbol: str, positions: Optional[List[Dict[str, Any]]]
) -> Optional[Dict[str, Any]]:
    """Return the open position for ``symbol`` (non-zero quantity), if any."""
    for p in positions or []:
        if str(p.get("symbol", "")).upper() != symbol.upper():
            continue
        try:
            qty = float(p.get("qty") or p.get("quantity") or 0)
        except (TypeError, ValueError):
            qty = 0.0
        if qty != 0:
            return p
    return None


def _equity_of(account: Optional[Dict[str, Any]]) -> Optional[float]:
    if isinstance(account, dict):
        try:
            return float(account.get("equity"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
    return None


class Committee:
    """Aggregates analyst reads and produces one final decision.

    With an :class:`LLMClient` (Gemini) it delegates the final call to the AI
    director; without one (or on any LLM failure) it falls back to
    deterministic weighted voting so the bot keeps operating. The decision is
    intent only — the independent risk engine still approves every order.
    """

    def __init__(
        self,
        analysts: List[Analyst],
        llm: Optional[LLMClient] = None,
        *,
        min_confidence: float = 0.5,
        allow_short: bool = True,
        require_consensus: bool = False,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self.analysts = list(analysts)
        self.llm = llm
        self.min_confidence = max(0.0, min(1.0, float(min_confidence)))
        self.allow_short = bool(allow_short)
        self.require_consensus = bool(require_consensus)
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self.last_analyses: List[Analysis] = []
        self.last_decision: Optional[Decision] = None

    def decide(
        self,
        symbol: str,
        bars: List[Dict[str, Any]],
        positions: Optional[List[Dict[str, Any]]] = None,
        account: Optional[Dict[str, Any]] = None,
    ) -> Decision:
        """Run the analysts and return the committee's decision."""
        held = _held_position(symbol, positions)
        context: Dict[str, Any] = {
            "allow_short": self.allow_short,
            "position": held,
            "account": account,
        }
        analyses = [
            a.analyze(symbol, bars, context) for a in self.analysts
        ]
        self.last_analyses = analyses

        decision: Decision
        if self.llm is not None:
            messages = build_committee_messages(
                symbol, analyses, held, account, _equity_of(account)
            )
            try:
                payload = self.llm.complete_json(messages)
            except Exception as exc:  # noqa: BLE001 - never let the LLM break the loop
                logger.warning("Committee LLM call failed: %s", exc)
                payload = None
            if payload:
                decision = parse_decision(
                    payload, min_confidence=self.min_confidence
                )
                decision.source = "gemini"
                self.last_decision = decision
                logger.info(
                    "Committee (gemini) %s %s conf=%.2f",
                    symbol, decision.action.value, decision.confidence,
                )
                return decision

        decision = self._vote(analyses, held)
        self.last_decision = decision
        logger.info(
            "Committee (rule) %s %s conf=%.2f",
            symbol, decision.action.value, decision.confidence,
        )
        return decision

    def _vote(
        self, analyses: List[Analysis], held: Optional[Dict[str, Any]]
    ) -> Decision:
        """Deterministic weighted-vote fallback (no LLM required)."""
        net = sum(a.bias.signed * a.confidence for a in analyses)
        threshold = max(self.min_confidence, 0.3)
        reasons = "; ".join(
            f"{a.analyst_name}={a.bias.value}({a.confidence:.2f})" for a in analyses
        )
        if held is not None:
            held_side = str(held.get("side", "long")).lower()
            if (held_side != "short" and net < -threshold) or (
                held_side == "short" and net > threshold
            ):
                return Decision(
                    DecisionAction.CLOSE,
                    confidence=min(abs(net), 1.0),
                    rationale=f"analysts turned against open {held_side}: {reasons}",
                    source="rule",
                )
            return Decision(
                DecisionAction.HOLD,
                confidence=min(abs(net), 1.0),
                rationale=f"keep open {held_side}, no contrary consensus: {reasons}",
                source="rule",
            )

        if net > threshold:
            return Decision(
                DecisionAction.EXECUTE,
                side="buy",
                confidence=min(net, 1.0),
                rationale=f"majority bullish: {reasons}",
                source="rule",
            )
        if net < -threshold and self.allow_short:
            return Decision(
                DecisionAction.EXECUTE,
                side="sell",
                confidence=min(abs(net), 1.0),
                rationale=f"majority bearish: {reasons}",
                source="rule",
            )
        return Decision(
            DecisionAction.HOLD,
            confidence=min(abs(net), 1.0),
            rationale=f"no consensus: {reasons}",
            source="rule",
        )
