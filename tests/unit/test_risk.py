"""Unit tests for the Phase 5 independent risk engine."""

from __future__ import annotations

from typing import Any, Dict

import pytest

from trading_bot.config.settings import Settings
from trading_bot.exceptions import (
    RiskDataUnavailableError,
)
from trading_bot.risk import rules
from trading_bot.risk.engine import RiskEngine

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

class _FakeState:
    """Minimal stand-in for AppState capturing circuit breaker calls."""

    def __init__(self) -> None:
        self.tripped = False
        self.reset_called = False

    def trip_circuit_breaker(self, when=None) -> None:  # noqa: ARG002
        self.tripped = True

    def reset_circuit_breaker(self) -> None:
        self.reset_called = True


def _settings(**overrides: Any) -> Settings:
    # Keep unit tests hermetic: no shared on-disk risk state unless a test
    # explicitly opts in by passing risk_state_file.
    overrides.setdefault("risk_state_file", "")
    return Settings(**overrides)


def _account(equity: float = 10000.0, cash: float = 10000.0,
             blocked: bool = False, status: str = "active") -> Dict[str, Any]:
    return {
        "account_id": "acct-1",
        "status": status,
        "currency": "USD",
        "cash": cash,
        "equity": equity,
        "portfolio_value": equity,
        "buying_power": equity,
        "long_market_value": 0.0,
        "short_market_value": 0.0,
        "account_blocked": blocked,
        "trading_blocked": blocked,
        "transfers_blocked": False,
        "day_trade_count": 0,
        "last_equity": equity,
        "day_pl": 0.0,
        "day_pl_pct": 0.0,
    }


def _position(symbol: str = "AAPL", qty: float = 0.0) -> Dict[str, Any]:
    return {
        "symbol": symbol,
        "asset_id": "",
        "exchange": "",
        "asset_class": "us_equity",
        "qty": qty,
        "avg_entry_price": 0.0,
        "current_price": 0.0,
        "market_value": 0.0,
        "cost_basis": 0.0,
        "unrealized_pl": 0.0,
        "unrealized_plpc": 0.0,
        "unrealized_intraday_pl": 0.0,
        "unrealized_intraday_plpc": 0.0,
        "current_date": "2024-01-01",
        "lastday_price": 0.0,
        "change_today": 0.0,
        "side": "long" if qty > 0 else "flat",
    }


def _signal(symbol: str = "AAPL", side: str = "buy", price: float = 100.0,
            qty: float = 10.0, stop_pct: float = 0.02,
            take_pct: float = 0.04) -> Dict[str, Any]:
    return {
        "symbol": symbol,
        "side": side,
        "quantity": qty,
        "price": price,
        "stop_loss_pct": stop_pct,
        "take_profit_pct": take_pct,
        "signal_id": "sig-1",
    }


# ---------------------------------------------------------------------------
# Rules tests
# ---------------------------------------------------------------------------

class TestAccountTradable:
    def test_active_account_passes(self):
        ok, reason, _ = rules.check_account_tradable(_account())
        assert ok is True
        assert reason == "account tradable"

    def test_blocked_account_rejected(self):
        ok, reason, _ = rules.check_account_tradable(_account(blocked=True))
        assert ok is False
        assert "blocked" in reason

    def test_missing_account_rejected(self):
        ok, reason, _ = rules.check_account_tradable({})
        assert ok is False
        assert "unavailable" in reason

    def test_non_tradable_status_rejected(self):
        ok, reason, _ = rules.check_account_tradable(_account(status="suspended"))
        assert ok is False
        assert "not tradable" in reason


class TestConcurrentPositions:
    def test_under_limit_passes(self):
        positions = [_position("AAPL", 10)]
        ok, reason, _ = rules.check_concurrent_positions(
            positions, _settings(max_concurrent_positions=2),
        )
        assert ok is True

    def test_at_limit_rejected(self):
        positions = [_position("AAPL", 10), _position("MSFT", 5)]
        ok, reason, _ = rules.check_concurrent_positions(
            positions, _settings(max_concurrent_positions=2),
        )
        assert ok is False
        assert "max concurrent" in reason


class TestSymbolNotAlreadyHeld:
    def test_not_held_passes(self):
        ok, _, _ = rules.check_symbol_not_already_held(
            _signal(symbol="AAPL"), [_position("MSFT", 5)],
        )
        assert ok is True

    def test_already_held_rejected(self):
        ok, reason, _ = rules.check_symbol_not_already_held(
            _signal(symbol="AAPL"), [_position("AAPL", 10)],
        )
        assert ok is False
        assert "already holding" in reason


class TestPositionSize:
    def test_signal_confidence_scales_risk_sized_quantity(self):
        full, _ = rules.compute_position_size(
            _signal(price=100.0), _account(), _settings(),
        )
        half, _ = rules.compute_position_size(
            {**_signal(price=100.0), "confidence": 0.5},
            _account(), _settings(),
        )
        assert half == pytest.approx(full * 0.5)

    def test_risk_formula_equity_times_risk_over_stop_distance(self):
        # size = (10000 * 0.01) / abs(100 - 98) = 100 / 2 = 50
        qty, _ = rules.compute_position_size(
            {**_signal(price=100.0), "stop_price": 98.0, "stop_loss_pct": 0.02},
            _account(equity=10000.0),
            _settings(
                max_portfolio_risk_pct=0.01,
                position_size_pct=1.0,
                max_shares_per_trade=1000,
                daily_loss_limit_enabled=False,
            ),
        )
        assert qty == pytest.approx(50.0)

    def test_sizes_by_pct_of_equity(self):
        # equity 10000 * 0.03 = 300 notional / price 100 = 3 shares
        qty, reason = rules.compute_position_size(
            _signal(price=100.0), _account(equity=10000.0),
            _settings(position_size_pct=0.03),
        )
        assert qty == pytest.approx(3.0)

    def test_capped_by_notional(self):
        settings = _settings(position_size_pct=0.5, max_position_notional=50.0)
        qty, reason = rules.compute_position_size(
            _signal(price=100.0), _account(equity=10000.0), settings,
        )
        assert qty == pytest.approx(0.5)  # 50 / 100

    def test_capped_by_max_shares(self):
        settings = _settings(max_shares_per_trade=2)
        qty, reason = rules.compute_position_size(
            _signal(price=100.0), _account(equity=10000.0), settings,
        )
        assert qty == pytest.approx(2.0)

    def test_no_price_returns_zero(self):
        qty, reason = rules.compute_position_size(
            {"symbol": "AAPL", "side": "buy", "quantity": 10}, _account(),
            _settings(),
        )
        assert qty == 0.0
        assert "price" in reason

    def test_no_equity_returns_zero(self):
        qty, reason = rules.compute_position_size(
            _signal(price=100.0), _account(equity=0.0, cash=0.0),
            _settings(),
        )
        assert qty == 0.0

    def test_tiny_equity_returns_zero_below_min_lot(self):
        from trading_bot.instrument import InstrumentSpec

        spec = InstrumentSpec(
            symbol="BTCUSDT", value_per_lot=1.0, volume_min=0.001,
            volume_step=0.001, volume_max=100.0, digits=2,
        )
        # $10 equity * 0.5% = $0.05 risk; stop distance $60 → size ≈ 0.00083
        # rounds below the 0.001 minimum lot.
        qty, reason = rules.compute_position_size(
            _signal(price=100.0, stop_pct=0.6),
            _account(equity=10.0, cash=10.0),
            _settings(
                max_portfolio_risk_pct=0.005,
                position_size_pct=1.0,
                daily_loss_limit_enabled=False,
            ),
            spec,
        )
        assert qty == 0.0
        assert "smallest tradable" in reason

    def test_exact_min_notional_boundary(self):
        from trading_bot.instrument import InstrumentSpec

        spec = InstrumentSpec(
            symbol="BTCUSDT", value_per_lot=1.0, volume_min=0.01,
            volume_step=0.01, volume_max=100.0, digits=2,
        )
        # Risk budget exactly covers min lot: equity * risk / stop = 0.01
        # stop_distance = 1.0 at price 100 → need equity * risk = 0.01
        # equity=100, risk=0.0001 → budget 0.01 → size 0.01
        qty, reason = rules.compute_position_size(
            {**_signal(price=100.0), "stop_price": 99.0, "stop_loss_pct": 0.01},
            _account(equity=100.0, cash=100.0),
            _settings(
                max_portfolio_risk_pct=0.0001,
                position_size_pct=1.0,
                max_shares_per_trade=1000,
                daily_loss_limit_enabled=False,
            ),
            spec,
        )
        assert qty == pytest.approx(0.01)
        assert "sized to" in reason

    def test_stop_equals_entry_returns_zero(self):
        qty, reason = rules.compute_position_size(
            {**_signal(price=100.0), "stop_price": 100.0, "stop_loss_pct": 0.0},
            _account(),
            _settings(),
        )
        assert qty == 0.0
        assert "stop distance" in reason

    def test_rounds_down_at_lot_step_boundary(self):
        from trading_bot.instrument import InstrumentSpec

        spec = InstrumentSpec(
            symbol="XAUUSD", value_per_lot=1.0, volume_min=0.01,
            volume_step=0.01, volume_max=100.0, digits=2,
        )
        # by_risk = (10000 * 0.01) / 2 = 50; with step 0.01 stays 50.
        # Use a risk budget that lands between steps: (10000*0.005)/3 ≈ 16.666
        # → rounds down to 16.66
        qty, _ = rules.compute_position_size(
            {**_signal(price=100.0), "stop_price": 97.0, "stop_loss_pct": 0.03},
            _account(equity=10000.0),
            _settings(
                max_portfolio_risk_pct=0.005,
                position_size_pct=1.0,
                max_shares_per_trade=1000,
                daily_loss_limit_enabled=False,
            ),
            spec,
        )
        assert qty == pytest.approx(16.66)
        assert qty < 16.6666667


class TestPortfolioRisk:
    def test_within_limit_passes(self):
        ok, reason, _ = rules.check_portfolio_risk(
            _signal(price=100.0, qty=10, stop_pct=0.02),
            _account(equity=10000.0), 10.0, _settings(max_portfolio_risk_pct=0.01),
        )
        # risk = 100*0.02*10 = 20; max = 10000*0.01 = 100 -> pass
        assert ok is True

    def test_exceeds_limit_rejected(self):
        ok, reason, _ = rules.check_portfolio_risk(
            _signal(price=100.0, qty=1000, stop_pct=0.02),
            _account(equity=10000.0), 1000.0,
            _settings(max_portfolio_risk_pct=0.01),
        )
        # risk = 100*0.02*1000 = 2000; max = 100 -> reject
        assert ok is False
        assert "exceeds" in reason


class TestStopLossBand:
    def test_within_band_passes(self):
        ok, _, _ = rules.check_stop_loss_band(
            _signal(stop_pct=0.02), _settings(stop_loss_min_pct=0.01,
                                              stop_loss_max_pct=0.05),
        )
        assert ok is True

    def test_below_min_rejected(self):
        ok, reason, _ = rules.check_stop_loss_band(
            _signal(stop_pct=0.005), _settings(stop_loss_min_pct=0.01,
                                               stop_loss_max_pct=0.05),
        )
        assert ok is False
        assert "below minimum" in reason

    def test_above_max_rejected(self):
        ok, reason, _ = rules.check_stop_loss_band(
            _signal(stop_pct=0.2), _settings(stop_loss_min_pct=0.01,
                                             stop_loss_max_pct=0.05),
        )
        assert ok is False
        assert "above maximum" in reason


class TestRewardRisk:
    def test_acceptable_ratio_passes(self):
        # stop 2%, take 4% -> reward/risk = 0.04/0.02 = 2.0 >= 1.0
        ok, _, _ = rules.check_reward_risk(
            _signal(stop_pct=0.02, take_pct=0.04),
            _settings(min_reward_risk_ratio=1.0),
        )
        assert ok is True

    def test_below_minimum_rejected(self):
        # stop 2%, take 1% -> ratio 0.5 < 2.0 -> reject
        ok, reason, _ = rules.check_reward_risk(
            _signal(stop_pct=0.02, take_pct=0.01),
            _settings(min_reward_risk_ratio=2.0),
        )
        assert ok is False
        assert "below minimum" in reason


class TestDailyLossLimit:
    def test_disabled_passes(self):
        ok, _, _ = rules.check_daily_loss_limit(
            9999.0, _settings(daily_loss_limit_enabled=False),
        )
        assert ok is True

    def test_under_limit_passes(self):
        ok, _, _ = rules.check_daily_loss_limit(
            100.0, _settings(daily_loss_limit_usd=250.0),
        )
        assert ok is True

    def test_at_limit_rejected(self):
        ok, reason, _ = rules.check_daily_loss_limit(
            250.0, _settings(daily_loss_limit_usd=250.0),
        )
        assert ok is False
        assert "reached" in reason

    def test_pct_limit_applies(self):
        # equity 10000 * 0.0025 = 25; loss 30 > 25 -> reject
        ok, _, _ = rules.check_daily_loss_limit(
            30.0, _settings(daily_loss_limit_usd=999999.0,
                            daily_loss_limit_pct=0.0025), equity=10000.0,
        )
        assert ok is False


# ---------------------------------------------------------------------------
# RiskEngine tests
# ---------------------------------------------------------------------------

class TestRiskEngineHappyPath:
    def test_approves_valid_signal(self):
        engine = RiskEngine(_settings())
        decision = engine.assess(
            _signal(price=100.0, qty=10, stop_pct=0.012, take_pct=0.04),
            _account(equity=10000.0),
            [],
        )
        assert decision["approved"] is True
        assert decision["order"] is not None
        # Risk-based sizing: both the per-trade and daily percentage budgets
        # are 0.5% ($50), yielding $50 / (100 * 1.2%) = 41.67 shares.
        assert decision["qty"] == pytest.approx(41.6667, abs=0.01)
        assert decision["planned_risk_usd"] == pytest.approx(50.0, abs=0.01)
        assert decision["stop_price"] == pytest.approx(98.8)
        assert decision["limit_price"] == pytest.approx(104.0)
        assert all(r["passed"] for r in decision["rules"])

    def test_rejects_blocked_account(self):
        engine = RiskEngine(_settings())
        decision = engine.assess(
            _signal(), _account(blocked=True), [],
        )
        assert decision["approved"] is False
        assert decision["rejection_reason"] is not None

    def test_rejects_position_limit(self):
        settings = _settings(max_concurrent_positions=1)
        engine = RiskEngine(settings)
        decision = engine.assess(
            _signal(symbol="MSFT"), _account(),
            [_position("AAPL", 10)],
        )
        assert decision["approved"] is False

    def test_rejects_already_held(self):
        engine = RiskEngine(_settings(max_concurrent_positions=5))
        decision = engine.assess(
            _signal(symbol="AAPL"), _account(),
            [_position("AAPL", 10)],
        )
        assert decision["approved"] is False
        assert "already holding" in decision["rejection_reason"]

    def test_rejects_no_price(self):
        engine = RiskEngine(_settings())
        decision = engine.assess(
            {"symbol": "AAPL", "side": "buy", "quantity": 10},
            _account(), [],
        )
        assert decision["approved"] is False

    def test_raises_on_missing_account(self):
        engine = RiskEngine(_settings())
        with pytest.raises(RiskDataUnavailableError):
            engine.assess(_signal(), {}, [])


class TestCircuitBreaker:
    def test_is_halted_after_trip(self):
        state = _FakeState()
        engine = RiskEngine(_settings(), state=state)
        engine.trip_circuit_breaker("manual halt")
        assert engine.is_halted() is True
        assert state.tripped is True

    def test_assess_rejects_when_halted(self):
        state = _FakeState()
        engine = RiskEngine(_settings(), state=state)
        engine.trip_circuit_breaker("halted")
        decision = engine.assess(_signal(), _account(), [])
        assert decision["approved"] is False
        assert decision["rejection_reason"] == "halted"

    def test_reset_clears_halt(self):
        state = _FakeState()
        engine = RiskEngine(_settings(), state=state)
        engine.trip_circuit_breaker("halted")
        engine.reset_circuit_breaker()
        assert engine.is_halted() is False
        assert state.reset_called is True

    def test_trip_exposes_halt_reason_and_reset_allows_entries(self):
        engine = RiskEngine(_settings())
        engine.trip_circuit_breaker("data feed stale")
        assert engine.is_halted() is True
        assert engine.halt_reason == "data feed stale"
        rejected = engine.assess(
            _signal(price=100.0, stop_pct=0.012, take_pct=0.04),
            _account(),
            [],
        )
        assert rejected["approved"] is False
        engine.reset_circuit_breaker()
        assert engine.is_halted() is False
        assert engine.halt_reason == ""
        allowed = engine.assess(
            _signal(price=100.0, stop_pct=0.012, take_pct=0.04),
            _account(),
            [],
        )
        assert allowed["approved"] is True

    def test_daily_loss_trips_breaker(self):
        state = _FakeState()
        engine = RiskEngine(
            _settings(daily_loss_limit_usd=100.0), state=state,
        )
        engine.record_loss(150.0)
        assert engine.is_halted() is True
        assert state.tripped is True

    def test_reset_daily_clears_loss_tracker(self):
        engine = RiskEngine(_settings())
        engine.record_loss(50.0)
        engine.reset_daily()
        # fresh engine state; record_loss added 50 but reset cleared it
        assert engine._daily_loss_usd == 0.0

    def test_reset_daily_state_clears_profit_target_block(self):
        engine = RiskEngine(_settings(
            daily_profit_target_enabled=True, daily_profit_target_usd=50.0,
        ))
        engine.record_trade_result(60.0, ref="t1")
        blocked = engine.assess(
            _signal(price=100.0, stop_pct=0.012, take_pct=0.04),
            _account(),
            [],
        )
        assert blocked["approved"] is False
        assert "profit target" in blocked["rejection_reason"]
        engine.reset_daily_state()
        resumed = engine.assess(
            _signal(price=100.0, stop_pct=0.012, take_pct=0.04),
            _account(),
            [],
        )
        assert resumed["approved"] is True


class TestRiskStatePersistence:
    """Daily loss and breaker state survive restarts via risk_state_file."""

    def test_loss_is_persisted_and_reloaded(self, tmp_path):
        """Daily loss survives a restart on the same trading day."""
        path = str(tmp_path / "risk_state.json")
        first = RiskEngine(_settings(risk_state_file=path))
        first.record_loss(50.0)
        assert first._daily_loss_usd == 50.0

        second = RiskEngine(_settings(risk_state_file=path))
        assert second._daily_loss_usd == 50.0
        assert second.is_halted() is False

    def test_halt_is_persisted_and_reloaded(self, tmp_path):
        """A daily-loss halt is restored from disk after a restart."""
        path = str(tmp_path / "risk_state.json")
        first = RiskEngine(
            _settings(risk_state_file=path, daily_loss_limit_usd=100.0),
        )
        first.record_loss(150.0)
        assert first.is_halted() is True

        second = RiskEngine(
            _settings(risk_state_file=path, daily_loss_limit_usd=100.0),
        )
        assert second.is_halted() is True
        assert "daily loss" in second._halt_reason

    def test_new_trading_day_resets_daily_loss_and_halt(self, tmp_path):
        """A stale date clears the loss budget and its halt."""
        import json

        path = tmp_path / "risk_state.json"
        path.write_text(json.dumps({
            "version": 1,
            "date": "2000-01-01",
            "daily_loss_usd": 200.0,
            "halted": True,
            "reason": "daily loss limit reached ($200.00)",
        }))

        engine = RiskEngine(_settings(risk_state_file=str(path)))
        assert engine._daily_loss_usd == 0.0
        assert engine.is_halted() is False

    def test_same_day_state_is_preserved(self, tmp_path):
        """Same-day persisted loss and manual halt are preserved."""
        import json

        path = tmp_path / "risk_state.json"
        engine = RiskEngine(_settings(risk_state_file=str(path)))
        today = engine._market_today()
        path.write_text(json.dumps({
            "version": 1,
            "date": today,
            "daily_loss_usd": 120.0,
            "halted": True,
            "reason": "manual halt",
        }))

        reloaded = RiskEngine(_settings(risk_state_file=str(path)))
        assert reloaded._daily_loss_usd == 120.0
        assert reloaded.is_halted() is True


# ---------------------------------------------------------------------------
# Per-trade risk vs daily loss limit (aggregate budget enforcement)
# ---------------------------------------------------------------------------

def _gold_spec():
    from trading_bot.instrument import InstrumentSpec

    # XAUUSD-like: $100 per $1 move per lot, 0.01 lot minimum/step.
    return InstrumentSpec(
        symbol="XAUUSD", value_per_lot=100.0, volume_min=0.01,
        volume_step=0.01, volume_max=100.0, digits=2, spread=0.0,
    )


def _gold_signal(price=3650.0, stop_pct=0.012):
    return {
        "symbol": "XAUUSD", "side": "buy", "price": price,
        "stop_loss_pct": stop_pct, "take_profit_pct": 0.04,
        "signal_id": "gold-1",
    }


def _gold_account(equity=100000.0):
    account = _account(equity=equity, cash=equity)
    account["status"] = "demo"
    return account


class TestDailyBudgetCompatibility:
    """A single trade must never plan to lose more than the daily budget."""

    def test_defaults_are_compatible(self):
        settings = _settings()
        assert settings.max_portfolio_risk_pct <= settings.daily_loss_limit_pct

    def test_sizing_capped_by_daily_limit(self):
        # $100k equity: per-trade 0.5% = $500 and daily limit min($500,
        # 0.5% of equity) = $500. One lot risks $4,380, so the size is
        # floored to 0.11 lots ($481.80 planned risk).
        spec = _gold_spec()
        engine = RiskEngine(_settings(), instruments=lambda symbol: spec)
        decision = engine.assess(_gold_signal(), _gold_account(), [])
        assert decision["approved"] is True
        assert decision["qty"] == pytest.approx(0.11)
        assert decision["planned_risk_usd"] <= 500.0
        assert decision["daily_limit_usd"] == pytest.approx(500.0)

    def test_trade_breaching_remaining_daily_budget_is_rejected(self):
        # $460 of today's $500 budget already lost: the smallest lot risks
        # $43.80 at the stop, which no longer fits, so the trade is refused.
        spec = _gold_spec()
        engine = RiskEngine(_settings(), instruments=lambda symbol: spec)
        engine.record_loss(460.0)
        assert engine.is_halted() is False  # under the limit, just nearly
        decision = engine.assess(_gold_signal(), _gold_account(), [])
        assert decision["approved"] is False
        assert "daily" in decision["rejection_reason"]

    def test_aggregate_open_risk_is_reserved(self):
        # An open position already risks $481.80 of the $500 daily budget; a
        # second trade's minimum-lot risk ($43.80) no longer fits.
        spec = _gold_spec()
        settings = _settings(max_concurrent_positions=5)
        engine = RiskEngine(settings, instruments=lambda symbol: spec)
        open_position = {
            "symbol": "OTHER", "qty": 0.11, "side": "long",
            "avg_entry_price": 3650.0, "sl": 3650.0 * 0.988,
        }
        decision = engine.assess(
            _gold_signal(), _gold_account(), [open_position],
        )
        assert decision["approved"] is False
        assert "daily" in decision["rejection_reason"]

    def test_pending_position_without_stop_reserves_full_budget(self):
        # Approved-but-unfilled entries have no SL yet; they reserve the
        # full per-trade budget rather than counting as zero risk.
        spec = _gold_spec()
        settings = _settings(max_concurrent_positions=5)
        engine = RiskEngine(settings, instruments=lambda symbol: spec)
        pending = {"symbol": "OTHER", "qty": 0.05, "side": "long",
                   "pending": True}
        decision = engine.assess(
            _gold_signal(), _gold_account(), [pending],
        )
        assert decision["approved"] is False
        assert "daily" in decision["rejection_reason"]

    def test_portfolio_risk_rule_reports_daily_budget(self):
        spec = _gold_spec()
        ok, reason, _ = rules.check_portfolio_risk(
            _gold_signal(), _gold_account(), 0.02, _settings(), spec,
            open_risk_usd=450.0, daily_loss_usd=0.0,
        )
        # 0.02 lots risks $87.60 but only $50 of the daily budget remains.
        assert ok is False
        assert "remaining daily" in reason


@pytest.mark.parametrize("field", ["price", "stop_loss_pct", "take_profit_pct"])
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_nonfinite_signal_values_are_rejected(field, bad):
    signal = _signal()
    signal[field] = bad
    result = RiskEngine(_settings()).assess(signal, _account(), [])
    assert result["approved"] is False
    assert result["order"] is None


def test_unknown_equity_positions_or_open_contract_fail_closed():
    engine = RiskEngine(_settings())
    with pytest.raises(RiskDataUnavailableError):
        engine.assess(_signal(), _account(equity=float("nan")), [])
    with pytest.raises(RiskDataUnavailableError):
        engine.assess(_signal(), _account(), [{"symbol": "OTHER", "qty": float("nan")}])
    with pytest.raises(RiskDataUnavailableError):
        engine.record_loss(float("nan"))
    def missing_instrument(symbol):
        raise RiskDataUnavailableError("unknown contract")
    engine = RiskEngine(_settings(max_concurrent_positions=5), instruments=missing_instrument)
    with pytest.raises(RiskDataUnavailableError):
        engine.assess(_signal(), _account(), [{"symbol": "OTHER", "qty": 1}])
