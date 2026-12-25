"""Unit tests for the daily performance manager (profit target, trade cap,
consecutive-loss cooldown) and its enforcement inside the risk engine."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict

import pytest

from trading_bot.config.settings import Settings
from trading_bot.risk.daily import DailyPerformanceManager
from trading_bot.risk.engine import RiskEngine

UTC = timezone.utc


def _clock_at(start: datetime):
    """Return a fake clock advancing from ``start`` via ``.advance()``."""
    state = {"now": start}

    def clock() -> datetime:
        return state["now"]

    def advance(**kwargs: Any) -> datetime:
        state["now"] = state["now"] + timedelta(**kwargs)
        return state["now"]

    clock.advance = advance  # type: ignore[attr-defined]
    return clock


def _settings(**overrides: Any) -> Settings:
    overrides.setdefault("risk_state_file", "")
    return Settings(**overrides)


def _manager(**overrides: Any) -> tuple[DailyPerformanceManager, Any]:
    start = datetime(2026, 12, 21, 14, 0, tzinfo=UTC)  # a Monday
    clock = _clock_at(start)
    settings = _settings(**overrides)
    manager = DailyPerformanceManager(settings, clock=clock)
    return manager, clock


def _signal(price: float = 100.0, side: str = "buy") -> Dict[str, Any]:
    return {
        "symbol": "BTCUSDT",
        "side": side,
        "price": price,
        "quantity": 1.0,
        "stop_loss_pct": 0.01,
        "take_profit_pct": 0.02,
        "signal_id": "sig-1",
    }


def _account(equity: float = 10000.0) -> Dict[str, Any]:
    return {
        "status": "demo", "cash": equity, "equity": equity,
        "account_blocked": False, "trading_blocked": False,
    }


# ---------------------------------------------------------------------------
# Daily profit target
# ---------------------------------------------------------------------------

def test_profit_target_disabled_by_default() -> None:
    manager, _ = _manager()
    manager.record_result(10_000.0)
    assert manager.entries_block_reason() is None


def test_profit_target_usd_blocks_entries_when_reached() -> None:
    manager, _ = _manager(
        daily_profit_target_enabled=True, daily_profit_target_usd=100.0,
    )
    manager.record_result(99.0)
    assert manager.entries_block_reason() is None
    manager.record_result(1.0)
    reason = manager.entries_block_reason()
    assert reason is not None and "profit target" in reason


def test_profit_target_partial_fill_of_threshold_not_block() -> None:
    manager, _ = _manager(
        daily_profit_target_enabled=True, daily_profit_target_usd=100.0,
    )
    manager.record_result(50.0)
    manager.record_result(-20.0)  # losses reduce the day's P&L
    assert manager.entries_block_reason() is None


def test_profit_target_pct_uses_equity_and_lower_form_binds() -> None:
    manager, _ = _manager(
        daily_profit_target_enabled=True,
        daily_profit_target_usd=1000.0,
        daily_profit_target_pct=0.01,  # 1% of 10k = 100
    )
    manager.record_result(100.0)
    reason = manager.entries_block_reason(equity=10_000.0)
    assert reason is not None and "profit target" in reason


def test_profit_target_resets_next_market_day() -> None:
    manager, clock = _manager(
        daily_profit_target_enabled=True, daily_profit_target_usd=50.0,
    )
    manager.record_result(60.0)
    assert manager.entries_block_reason() is not None
    clock.advance(days=1)
    assert manager.entries_block_reason() is None


# ---------------------------------------------------------------------------
# Max trades per day
# ---------------------------------------------------------------------------

def test_max_trades_per_day_blocks_after_cap() -> None:
    manager, _ = _manager(max_trades_per_day=2)
    manager.note_entry()
    manager.note_entry()
    reason = manager.entries_block_reason()
    assert reason is not None and "max trades per day" in reason


def test_max_trades_per_day_ref_dedup() -> None:
    manager, _ = _manager(max_trades_per_day=2)
    manager.note_entry(ref="order-1")
    manager.note_entry(ref="order-1")  # re-reported submission: ignored
    manager.note_entry(ref="order-2")
    reason = manager.entries_block_reason()
    assert reason is not None and "max trades per day" in reason


def test_max_trades_per_day_resets_next_day() -> None:
    manager, clock = _manager(max_trades_per_day=1)
    manager.note_entry()
    assert manager.entries_block_reason() is not None
    clock.advance(days=1)
    assert manager.entries_block_reason() is None


def test_max_trades_per_day_zero_disables() -> None:
    manager, _ = _manager(max_trades_per_day=0)
    for _ in range(50):
        manager.note_entry()
    assert manager.entries_block_reason() is None


# ---------------------------------------------------------------------------
# Consecutive losses / cooldown
# ---------------------------------------------------------------------------

def test_consecutive_loss_cooldown_blocks_for_configured_minutes() -> None:
    manager, clock = _manager(
        max_consecutive_losses=3, consecutive_loss_cooldown_minutes=60,
    )
    for _ in range(3):
        manager.record_result(-10.0)
    reason = manager.entries_block_reason()
    assert reason is not None and "cooldown" in reason
    clock.advance(minutes=59)
    assert manager.entries_block_reason() is not None
    clock.advance(minutes=1)
    assert manager.entries_block_reason() is None


def test_win_resets_loss_streak() -> None:
    manager, _ = _manager(max_consecutive_losses=3)
    manager.record_result(-10.0)
    manager.record_result(-10.0)
    manager.record_result(15.0)  # win resets the streak
    manager.record_result(-10.0)
    manager.record_result(-10.0)
    assert manager.entries_block_reason() is None  # only 2 in a row


def test_breakeven_result_does_not_change_streak() -> None:
    manager, _ = _manager(max_consecutive_losses=2)
    manager.record_result(-5.0)
    manager.record_result(0.0)
    manager.record_result(-5.0)
    reason = manager.entries_block_reason()
    assert reason is not None and "cooldown" in reason


def test_cooldown_not_lifted_early_by_win() -> None:
    manager, clock = _manager(
        max_consecutive_losses=2, consecutive_loss_cooldown_minutes=30,
    )
    manager.record_result(-5.0)
    manager.record_result(-5.0)
    clock.advance(minutes=1)
    manager.record_result(20.0)  # a win while blocked (existing position)
    assert manager.entries_block_reason() is not None
    clock.advance(minutes=29)
    assert manager.entries_block_reason() is None


def test_zero_cooldown_minutes_blocks_until_next_market_day() -> None:
    settings = _settings(
        max_consecutive_losses=2,
        consecutive_loss_cooldown_minutes=0,
        market_timezone="UTC",
    )
    start = datetime(2026, 12, 21, 23, 30, tzinfo=UTC)
    clock = _clock_at(start)
    manager = DailyPerformanceManager(settings, clock=clock)
    manager.record_result(-5.0)
    manager.record_result(-5.0)
    reason = manager.entries_block_reason()
    assert reason is not None and "cooldown" in reason
    clock.advance(minutes=15)  # 23:45 UTC: still the same market day
    assert manager.entries_block_reason() is not None
    clock.advance(minutes=20)  # 00:05 UTC: the next market day has begun
    assert manager.entries_block_reason() is None


def test_market_day_rollover_uses_configured_timezone() -> None:
    settings = _settings(
        daily_profit_target_enabled=True, daily_profit_target_usd=10.0,
        market_timezone="America/New_York",
    )
    # 2026-12-21 20:00 UTC = 15:00 America/New_York, same market day.
    clock = _clock_at(datetime(2026, 12, 21, 20, 0, tzinfo=UTC))
    manager = DailyPerformanceManager(settings, clock=clock)
    manager.record_result(11.0)
    assert manager.entries_block_reason() is not None
    # 2026-12-22 03:00 UTC = 22:00 Dec 21 in New York: still the same day.
    clock.advance(hours=7)
    assert manager.entries_block_reason() is not None
    clock.advance(hours=4)  # 07:00 UTC Dec 22 = 02:00 Dec 22 New York
    assert manager.entries_block_reason() is None


# ---------------------------------------------------------------------------
# Recording validity
# ---------------------------------------------------------------------------

def test_record_result_dedup_by_ref() -> None:
    manager, _ = _manager(daily_profit_target_enabled=True,
                          daily_profit_target_usd=50.0)
    manager.record_result(30.0, ref="income:1")
    manager.record_result(30.0, ref="income:1")  # duplicate ignored
    # Without dedup the double count would reach the target and block.
    assert manager.entries_block_reason() is None


def test_record_result_from_past_day_is_ignored() -> None:
    manager, clock = _manager(daily_profit_target_enabled=True,
                              daily_profit_target_usd=50.0)
    clock.advance(days=2)
    manager.record_result(999.0, when=clock() - timedelta(days=2))
    assert manager.entries_block_reason() is None


def test_record_result_rejects_invalid_values() -> None:
    manager, _ = _manager()
    with pytest.raises(ValueError):
        manager.record_result(float("nan"))
    with pytest.raises(ValueError):
        manager.record_result(float("inf"))


def test_note_entry_and_results_rollover_mid_call() -> None:
    manager, clock = _manager(max_trades_per_day=1)
    manager.note_entry()
    clock.advance(days=1)
    manager.note_entry()  # new day: the cap applies to today only
    assert manager.entries_block_reason() is not None


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------

def test_snapshot_and_load_round_trip() -> None:
    manager, clock = _manager(
        daily_profit_target_enabled=True, daily_profit_target_usd=50.0,
        max_consecutive_losses=2, consecutive_loss_cooldown_minutes=60,
    )
    manager.note_entry(ref="order-1")
    manager.record_result(-10.0, ref="t1")
    manager.record_result(-10.0, ref="t2")  # arms a 60-minute cooldown
    snapshot = manager.snapshot_state()
    restored = DailyPerformanceManager(
        _settings(
            daily_profit_target_enabled=True, daily_profit_target_usd=50.0,
            max_consecutive_losses=2, consecutive_loss_cooldown_minutes=60,
        ),
        clock=clock,
    )
    restored.load_state(json.loads(json.dumps(snapshot)))
    reason = restored.entries_block_reason()
    assert reason is not None and "cooldown" in reason
    # The day's entry count survives too.
    assert restored.snapshot_state()["entries"] == 1


def test_load_state_resets_day_scoped_fields_on_new_day() -> None:
    manager, _ = _manager(max_trades_per_day=1)
    manager.note_entry()
    snapshot = manager.snapshot_state()
    clock = _clock_at(datetime(2026, 12, 23, 0, 0, tzinfo=UTC))
    restored = DailyPerformanceManager(_settings(max_trades_per_day=1), clock=clock)
    restored.load_state(snapshot)
    # New day: entries reset; the loss streak would persist but is zero here.
    assert restored.entries_block_reason() is None


def test_load_state_keeps_streak_across_days() -> None:
    manager, _ = _manager(max_consecutive_losses=2,
                          consecutive_loss_cooldown_minutes=0)
    manager.record_result(-10.0)
    manager.record_result(-10.0)
    snapshot = manager.snapshot_state()
    clock = _clock_at(datetime(2026, 12, 23, 0, 0, tzinfo=UTC))
    restored = DailyPerformanceManager(
        _settings(max_consecutive_losses=2, consecutive_loss_cooldown_minutes=0),
        clock=clock,
    )
    restored.load_state(snapshot)
    # Zero-minute cooldown is "until next market day": restored on the new
    # day it has already expired, but the streak itself survives.
    assert restored.snapshot_state()["consecutive_losses"] == 2


# ---------------------------------------------------------------------------
# Risk engine enforcement
# ---------------------------------------------------------------------------

def test_risk_engine_blocks_entry_at_profit_target() -> None:
    engine = RiskEngine(_settings(
        daily_profit_target_enabled=True, daily_profit_target_usd=100.0,
    ))
    engine.record_trade_result(100.0, ref="t1")
    decision = engine.assess(_signal(), _account(), [])
    assert not decision["approved"]
    assert "profit target" in decision["rejection_reason"]
    rule_names = [r["name"] for r in decision["rules"]]
    assert "daily_performance" in rule_names


def test_risk_engine_blocks_entry_at_trade_cap() -> None:
    engine = RiskEngine(_settings(max_trades_per_day=1))
    engine.note_entry(ref="order-1")
    decision = engine.assess(_signal(), _account(), [])
    assert not decision["approved"]
    assert "max trades per day" in decision["rejection_reason"]


def test_risk_engine_blocks_entry_during_cooldown() -> None:
    engine = RiskEngine(_settings(
        max_consecutive_losses=1, consecutive_loss_cooldown_minutes=30,
        daily_loss_limit_pct=0,  # keep the USD loss limit out of the way
    ))
    engine.record_trade_result(-50.0, ref="t1")
    decision = engine.assess(_signal(), _account(), [])
    assert not decision["approved"]
    assert "cooldown" in decision["rejection_reason"]


def test_risk_engine_cooldown_expires_and_allows_entries() -> None:
    start = datetime(2026, 12, 21, 14, 0, tzinfo=UTC)
    clock = _clock_at(start)
    engine = RiskEngine(
        _settings(
            max_consecutive_losses=1,
            consecutive_loss_cooldown_minutes=30,
            daily_loss_limit_pct=0,
        ),
        clock=clock,
    )
    engine.record_trade_result(-50.0, ref="t1")
    blocked = engine.assess(_signal(), _account(), [])
    assert not blocked["approved"]
    assert "cooldown" in blocked["rejection_reason"]
    # Advance past the 30-minute cooldown; entries resume.
    clock.advance(minutes=35)
    allowed = engine.assess(_signal(), _account(), [])
    assert allowed["approved"] is True


def test_risk_engine_profit_target_does_not_trip_breaker() -> None:
    """Reaching the target blocks entries but exits must keep running."""
    engine = RiskEngine(_settings(
        daily_profit_target_enabled=True, daily_profit_target_usd=100.0,
    ))
    engine.record_trade_result(100.0, ref="t1")
    assert not engine.is_halted()  # not a circuit-breaker halt


def test_risk_engine_profit_target_resumes_after_market_day_roll() -> None:
    """Profit target is not permanent: next market day allows entries again."""
    start = datetime(2026, 12, 21, 14, 0, tzinfo=UTC)
    clock = _clock_at(start)
    engine = RiskEngine(
        _settings(
            daily_profit_target_enabled=True, daily_profit_target_usd=50.0,
        ),
        clock=clock,
    )
    engine.record_trade_result(60.0, ref="t1")
    blocked = engine.assess(_signal(), _account(), [])
    assert not blocked["approved"]
    assert "profit target" in blocked["rejection_reason"]
    clock.advance(days=1)
    resumed = engine.assess(_signal(), _account(), [])
    assert resumed["approved"] is True


def test_risk_engine_negative_result_still_enforces_loss_limit() -> None:
    engine = RiskEngine(_settings(daily_loss_limit_usd=50.0))
    engine.record_trade_result(-60.0, ref="t1")
    assert engine.is_halted()
    assert "daily loss" in engine.halt_reason.lower()
    decision = engine.assess(_signal(), _account(), [])
    assert not decision["approved"]


def test_risk_engine_positive_result_does_not_change_daily_loss() -> None:
    engine = RiskEngine(_settings(daily_loss_limit_usd=50.0))
    engine.record_trade_result(80.0, ref="t1")
    assert engine.daily_loss_usd == 0.0
    assert not engine.is_halted()


def test_risk_engine_result_ref_dedup() -> None:
    engine = RiskEngine(_settings(daily_loss_limit_usd=50.0))
    engine.record_trade_result(-20.0, ref="t1")
    engine.record_trade_result(-20.0, ref="t1")  # duplicate ignored
    assert engine.daily_loss_usd == pytest.approx(20.0)


def test_risk_engine_daily_state_persists_with_performance() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        path = f"{tmp}/risk_state.json"
        engine = RiskEngine(_settings(
            risk_state_file=path,
            daily_profit_target_enabled=True, daily_profit_target_usd=100.0,
            max_consecutive_losses=2,
        ))
        engine.note_entry(ref="order-1")
        engine.record_trade_result(-10.0, ref="t1")
        engine.record_trade_result(-10.0, ref="t2")
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
        perf = payload["daily_performance"]
        assert perf["entries"] == 1
        assert perf["consecutive_losses"] == 2
        assert perf["realized_pnl_usd"] == pytest.approx(-20.0)
        # Reload: the day's entries and streak survive the restart.
        reloaded = RiskEngine(_settings(
            risk_state_file=path,
            daily_profit_target_enabled=True, daily_profit_target_usd=100.0,
            max_consecutive_losses=2,
        ))
        decision = reloaded.assess(_signal(), _account(), [])
        assert not decision["approved"]  # cooldown armed from the streak


def test_risk_engine_old_state_file_loads_without_performance_block() -> None:
    """A v1 state file (no daily_performance key) must load cleanly."""
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        path = f"{tmp}/risk_state.json"
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({
                "version": 1,
                "date": datetime.now(UTC).date().isoformat(),
                "daily_loss_usd": 10.0,
                "loss_refs": [],
                "halted": False,
                "reason": "",
            }, handle)
        engine = RiskEngine(_settings(risk_state_file=path))
        assert engine.daily_loss_usd == pytest.approx(10.0)
        decision = engine.assess(_signal(), _account(), [])
        assert decision["approved"]


def test_risk_engine_set_clock_updates_daily_manager() -> None:
    engine = RiskEngine(_settings(max_trades_per_day=1))
    engine.note_entry(ref="order-1")
    clock = _clock_at(datetime(2026, 12, 22, 0, 0, tzinfo=UTC))
    engine.set_clock(clock)
    decision = engine.assess(_signal(), _account(), [])
    assert decision["approved"]  # new market day under the simulated clock
