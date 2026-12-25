"""Persistence tests for the trade supervisor."""

from trading_bot.supervisor.trade_supervisor import TradeSupervisor


def _position(price: float = 100.0):
    return {
        "symbol": "BTCUSDT",
        "side": "long",
        "qty": 0.01,
        "entry_price": 100.0,
        "mark_price": price,
        "ticket": 7,
    }


def test_supervisor_restores_trailing_stop_after_restart(tmp_path):
    state_file = tmp_path / "supervisor.json"
    first = TradeSupervisor(
        early_exit_stop_fraction=0.5,
        breakeven_r=1.0,
        min_profit_r=0.5,
        trail_pct=0.005,
        default_stop_pct=0.05,
        state_file=str(state_file),
    )
    first.note_entry("BTCUSDT", 95.0)

    # At +1.2R, breakeven and trailing logic advance the stop.
    first.update([_position(106.0)], {})
    expected_stop = first._positions["BTCUSDT"].current_stop
    assert expected_stop > 100.0
    assert state_file.exists()

    restarted = TradeSupervisor(
        early_exit_stop_fraction=0.5,
        breakeven_r=1.0,
        min_profit_r=0.5,
        trail_pct=0.005,
        default_stop_pct=0.05,
        state_file=str(state_file),
    )
    assert restarted.tracked_count == 1
    restored = restarted._positions["BTCUSDT"]
    assert restored.initial_stop == 95.0
    assert restored.current_stop == expected_stop
    assert restored.breakeven_done is True
    assert restored.peak_price == 106.0

    # A retracement after restart still triggers the restored trailing stop.
    actions = restarted.update([_position(expected_stop - 0.01)], {})
    assert len(actions) == 1
    assert actions[0].reason == "trailing_stop"


def test_supervisor_restores_pending_entry_stop(tmp_path):
    state_file = tmp_path / "supervisor.json"
    first = TradeSupervisor(state_file=str(state_file))
    first.note_entry("XAUUSDT", 3500.0)

    restarted = TradeSupervisor(state_file=str(state_file))
    assert restarted._pending_stops == {"XAUUSDT": 3500.0}


def test_supervisor_zero_early_exit_fraction_disables_the_rule():
    """0 must disable early exit, not trigger on the first losing tick."""
    supervisor = TradeSupervisor(
        early_exit_stop_fraction=0.0,
        breakeven_r=0.0,
        min_profit_r=99.0,
        trail_pct=0.0,
        default_stop_pct=0.05,
    )
    supervisor.note_entry("BTCUSDT", 95.0)
    # Entry 100, stop 95 (risk 5). At 99 the loss is 0.2R; with the old
    # zero-threshold behavior this returned an early_exit action.
    assert supervisor.update([_position(99.0)], {}) == []
    # The hard stop still exits at the planned risk.
    actions = supervisor.update([_position(94.0)], {})
    assert len(actions) == 1
    assert actions[0].reason == "stop_loss"


def test_supervisor_drop_clears_stale_pending_entry_stop():
    supervisor = TradeSupervisor()
    supervisor.note_entry("BTCUSDT", 95.0)
    supervisor.drop("BTCUSDT")
    assert supervisor._pending_stops == {}
    assert supervisor.tracked_count == 0


def test_supervisor_ignores_corrupt_state_file(tmp_path):
    state_file = tmp_path / "supervisor.json"
    state_file.write_text("{not-json", encoding="utf-8")

    supervisor = TradeSupervisor(state_file=str(state_file))
    assert supervisor.tracked_count == 0
    assert supervisor._pending_stops == {}
