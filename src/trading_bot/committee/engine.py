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
        strategy_confidence: Optional[float] = None,
    ) -> Decision:
        """Run the analysts and return the committee's decision."""
        held = _held_position(symbol, positions)
        context: Dict[str, Any] = {
            "allow_short": self.allow_short,
            "position": held,
            "account": account,
        }
        analyses: List[Analysis] = []
        for analyst in self.analysts:
            try:
                analysis = analyst.analyze(symbol, bars, context)
                if not isinstance(analysis, Analysis):
                    raise ValueError("analyst returned an invalid analysis")
                analyses.append(analysis)
            except Exception as exc:  # noqa: BLE001 - fail closed on incomplete reads
                logger.warning("Committee analyst %s failed: %s", getattr(analyst, "name", "unknown"), exc)
                self.last_analyses = analyses
                unavailable = Decision(
                    DecisionAction.HOLD,
                    rationale="analyst unavailable; entries paused until the next complete review",
                    source="rule",
                )
                self.last_decision = unavailable
                return unavailable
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
                decision = self._combine_strategy_confidence(
                    decision, strategy_confidence,
                )
                decision = self._apply_entry_constraints(decision, analyses)
                self.last_decision = decision
                logger.info(
                    "Committee (gemini) %s %s conf=%.2f",
                    symbol, decision.action.value, decision.confidence,
                )
                return decision

        decision = self._combine_strategy_confidence(
            self._vote(analyses, held), strategy_confidence,
        )
        decision = self._apply_entry_constraints(decision, analyses)
        self.last_decision = decision
        logger.info(
            "Committee (rule) %s %s conf=%.2f",
            symbol, decision.action.value, decision.confidence,
        )
        return decision

    def _combine_strategy_confidence(
        self, decision: Decision, strategy_confidence: Optional[float],
    ) -> Decision:
        """Combine committee conviction with the strategy's setup score.

        The entry score is the product of strategy and committee confidence;
        either weak evidence therefore lowers the final decision confidence.
        """
        if strategy_confidence is None:
            return decision
        try:
            strategy_score = float(strategy_confidence)
        except (TypeError, ValueError):
            strategy_score = 0.0
        if not 0.0 <= strategy_score <= 1.0:
            strategy_score = 0.0
        decision.confidence = max(0.0, min(1.0, decision.confidence * strategy_score))
        if (
            decision.action == DecisionAction.EXECUTE
            and decision.confidence < self.min_confidence
        ):
            return Decision(
                DecisionAction.HOLD,
                confidence=decision.confidence,
                rationale=("combined strategy/committee confidence below minimum; "
                           + decision.rationale),
                source=decision.source,
                raw=decision.raw,
            )
        return decision

    def _apply_entry_constraints(
        self, decision: Decision, analyses: List[Analysis]
    ) -> Decision:
        """Enforce configured entry policy even when a director is used.

        Consensus means a strict majority of the configured analysts agree on
        the proposed direction and no directional analyst opposes it. Neutral
        analysts abstain, but still count toward the majority requirement.
        Exits are deliberately not restricted by this entry-only rule.
        """
        if decision.action != DecisionAction.EXECUTE:
            return decision
        reason = ""
        if decision.side not in {"buy", "sell"}:
            reason = "entry has no valid direction"
        elif decision.side == "sell" and not self.allow_short:
            reason = "short entries are disabled"
        elif self.require_consensus:
            desired = Bias.BULLISH if decision.side == "buy" else Bias.BEARISH
            opposing = Bias.BEARISH if desired == Bias.BULLISH else Bias.BULLISH
            agreement = sum(a.bias == desired and a.confidence > 0 for a in analyses)
            disagreement = any(a.bias == opposing and a.confidence > 0 for a in analyses)
            if agreement <= len(self.analysts) / 2 or disagreement:
                reason = "analyst consensus requirement not met"
        if reason:
            return Decision(
                DecisionAction.HOLD,
                confidence=decision.confidence,
                rationale=f"{reason}; {decision.rationale}",
                source=decision.source,
                raw=decision.raw,
            )
        return decision

    def _vote(
        self, analyses: List[Analysis], held: Optional[Dict[str, Any]]
    ) -> Decision:
        """Deterministic confidence-weighted vote, normalized per active vote."""
        active = [a for a in analyses if a.bias != Bias.NEUTRAL and a.confidence > 0]
        net = sum(a.bias.signed * a.confidence for a in active) / max(len(active), 1)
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
