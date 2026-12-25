"""Safety checks for the committee and its entry gate."""

from types import SimpleNamespace

import pytest

from trading_bot.analysts.base import Analysis, Bias
from trading_bot.analysts.momentum import MomentumAnalyst, _rsi
from trading_bot.committee.decision import Decision, DecisionAction, parse_decision
from trading_bot.committee.engine import Committee
from trading_bot.engine import TradingEngine


class Analyst:
    def __init__(self, bias, confidence=0.8):
        self.name = bias.value
        self.bias = bias
        self.confidence = confidence

    def analyze(self, symbol, bars, context):
        return Analysis(self.name, symbol, self.bias, self.confidence, "example")


class Director:
    def __init__(self, side="buy"):
        self.side = side
        self.calls = 0

    def complete_json(self, messages):
        self.calls += 1
        return {"action": "EXECUTE", "side": self.side, "confidence": 0.9}


@pytest.mark.parametrize("confidence", [float("nan"), float("inf"), -1, 2, "invalid"])
def test_invalid_director_confidence_cannot_authorize_entry(confidence):
    decision = parse_decision({"action": "EXECUTE", "side": "buy", "confidence": confidence})
    assert decision.action == DecisionAction.HOLD
    assert decision.side is None
    assert not decision.allows_entry("buy")


@pytest.mark.parametrize("side", [None, "", "none", "sideways", 42])
def test_director_must_give_an_explicit_valid_side(side):
    decision = parse_decision({"action": "EXECUTE", "side": side, "confidence": 0.95})
    assert decision.action == DecisionAction.HOLD
    assert not decision.allows_entry("buy")
    assert not Decision(DecisionAction.EXECUTE, side=None).allows_entry("sell")


@pytest.mark.parametrize("use_director", [False, True])
def test_consensus_policy_applies_to_rule_and_director(use_director):
    analysts = [Analyst(Bias.BULLISH), Analyst(Bias.BULLISH), Analyst(Bias.BEARISH), Analyst(Bias.NEUTRAL)]
    director = Director() if use_director else None
    committee = Committee(analysts, llm=director, require_consensus=True)
    assert committee.decide("BTCUSDT", []).action == DecisionAction.HOLD
    committee.analysts = [Analyst(Bias.BULLISH) for _ in range(3)] + [Analyst(Bias.NEUTRAL)]
    decision = committee.decide("BTCUSDT", [])
    assert decision.action == DecisionAction.EXECUTE
    assert decision.side == "buy"


def test_director_cannot_enable_disabled_shorts():
    committee = Committee([Analyst(Bias.BEARISH)], llm=Director("sell"), allow_short=False)
    assert committee.decide("BTCUSDT", []).action == DecisionAction.HOLD


def test_vote_confidence_is_not_inflated_by_many_weak_analysts():
    committee = Committee([Analyst(Bias.BULLISH, 0.2) for _ in range(4)], min_confidence=0.5)
    decision = committee.decide("BTCUSDT", [])
    assert decision.action == DecisionAction.HOLD
    assert decision.confidence == pytest.approx(0.2)


def test_strategy_confidence_is_part_of_committee_entry_score():
    committee = Committee([Analyst(Bias.BULLISH)], llm=Director(), min_confidence=0.5)
    decision = committee.decide("BTCUSDT", [], strategy_confidence=0.5)
    assert decision.action == DecisionAction.HOLD
    assert decision.confidence == pytest.approx(0.45)


def test_failed_analyst_holds_instead_of_using_partial_evidence():
    class Broken:
        name = "broken"
        def analyze(self, *args):
            raise RuntimeError("feed failed")
    director = Director()
    committee = Committee([Analyst(Bias.BULLISH), Broken()], llm=director)
    assert committee.decide("BTCUSDT", []).action == DecisionAction.HOLD
    assert director.calls == 0


def test_committee_failure_blocks_entries_but_preserves_exit_signals():
    class BrokenCommittee:
        def decide(self, *args):
            raise RuntimeError("unavailable")
    engine = object.__new__(TradingEngine)
    engine.committee = BrokenCommittee()
    engine.state_publisher = None
    engine.settings = SimpleNamespace(committee_gate_entries=True)
    engine._committee_suppression_reasons = {}
    summary = {"errors": [], "entries_blocked": 0, "ignored_sells": 0}
    result = engine._apply_committee_gate(
        [{"symbol": "BTCUSDT", "side": "buy"}, {"symbol": "XAUUSDT", "side": "sell", "exit_only": True}],
        {}, [], {}, summary,
    )
    assert all(signal["exit_only"] for signal in result)
    assert summary["entries_blocked"] == 1
    assert len(summary["errors"]) == 2


def test_committee_hold_is_advisory_when_entry_gate_is_disabled():
    class HoldingCommittee:
        def decide(self, *args):
            return Decision(
                DecisionAction.HOLD, confidence=0.1,
                rationale="no consensus: weak evidence",
            )

    engine = object.__new__(TradingEngine)
    engine.committee = HoldingCommittee()
    engine.settings = SimpleNamespace(committee_gate_entries=False)
    engine.state_publisher = None
    engine._committee_suppression_reasons = {}
    summary = {"errors": [], "entries_blocked": 0, "ignored_sells": 0}

    result = engine._apply_committee_gate(
        [{"symbol": "BTCUSDT", "side": "buy"}], {}, [], {}, summary,
    )

    assert result == [{"symbol": "BTCUSDT", "side": "buy"}]
    assert summary["entries_blocked"] == 0


def test_flat_rsi_is_neutral_and_falling_macd_can_vote_bearish(monkeypatch):
    assert _rsi([100.0] * 40) == 50.0
    monkeypatch.setattr("trading_bot.analysts.momentum._rsi", lambda *args: 50.0)
    monkeypatch.setattr("trading_bot.analysts.momentum._macd", lambda *args: {"macd": -1.0, "signal": -0.5, "hist": -0.5, "hist_prev": -0.2})
    result = MomentumAnalyst().analyze("BTCUSDT", [{"close": 100.0}] * 40, {})
    assert result.bias == Bias.BEARISH


def test_non_finite_analyst_confidence_is_not_promoted():
    assert Analysis("bad", "BTCUSDT", Bias.BULLISH, float("nan"), "bad").confidence == 0
