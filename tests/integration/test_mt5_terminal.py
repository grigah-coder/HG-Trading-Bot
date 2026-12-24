"""The real components, wired as in production, against a simulated terminal.

Every test here covers a way the bot failed against real MT5 behaviour while
its mock-based tests passed. See :mod:`tests.fake_mt5` for what is simulated.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from tests.fake_mt5 import FakeMT5
from trading_bot import __main__ as app
from trading_bot.broker.mt5_adapter import Mt5BrokerAdapter
from trading_bot.config.settings import Settings, load_settings
from trading_bot.engine import TradingEngine
from trading_bot.exceptions import BrokerUnavailableError, OrderRejectedError
from trading_bot.mt5_time import ServerClock
from trading_bot.state import AppState

FLAT = [3592.0] * 60
CROSS_UP = [*[3592.0 - i * 0.1 for i in range(59)], 3650.0]
CROSS_DOWN = [*[3592.0 + i * 0.1 for i in range(59)], 3500.0]


@pytest.fixture
def terminal(monkeypatch):
    fake = FakeMT5()
    monkeypatch.setattr("trading_bot.broker.mt5_adapter.mt5", fake)
    monkeypatch.setattr("trading_bot.data.mt5_provider.mt5", fake)
    monkeypatch.setattr("trading_bot.data.mt5_provider._BAR_SYNC_INTERVAL", 0)
    # A weekday, so the suite also passes on weekends.
    monkeypatch.setattr(
        "trading_bot.data.mt5_provider.Mt5DataProvider.is_market_open",
        lambda self: True,
    )
    return fake


@pytest.fixture
def settings(tmp_path):
    return Settings(
        mt5_login=123456, mt5_password="pw", mt5_server="MetaQuotes-Demo",
        mt5_server_utc_offset=2, indicator_cache_ttl=0.001,
        db_path=str(tmp_path / "bot.sqlite"),
        trade_ledger_file=str(tmp_path / "ledger.json"),
        risk_state_file=str(tmp_path / "risk.json"),
        pending_exits_file=str(tmp_path / "pending_exits.json"),
        telegram_state_file=str(tmp_path / "notified.json"),
    )


class Bot:
    """The production component graph, driven one iteration at a time."""

    def __init__(self, settings, terminal):
        self.terminal = terminal
        self.state = AppState()
        self.parts = app._build_components(settings, self.state)
        self.engine = TradingEngine(settings=settings, state=self.state, **self.parts)
        self.engine.validate()
        self.parts["broker_adapter"].verify_connection()
        self.engine.reconcile_startup()
        self.state.start("test")

    def step(self, closes=FLAT):
        self.terminal.closes = list(closes)
        provider = self.parts["data_provider"]
        for cache in (provider._bars_cache, provider._freshness_cache):
            cache._store.clear()
        return self.engine.run_iteration()

    def buy(self):
        self.terminal.bid = 3650.0
        summary = self.step(CROSS_UP)
        assert summary["orders"] == 1, summary
        return self.terminal.positions[-1]


@pytest.fixture
def bot(settings, terminal):
    return Bot(settings, terminal)


# ---------------------------------------------------------------------------
# Entry: data, sizing, order request
# ---------------------------------------------------------------------------
def test_buy_is_sized_in_lots_and_accepted(bot, terminal):
    position = bot.buy()
    # Risk-based sizing: the budget is the lower of the per-trade limit
    # (0.25% of $100k = $250) and the daily loss limit ($250); one lot
    # risks $3,650 * 1.2% * 100 = $4,380, so 0.057 lots, floored to 0.05.
    assert position.volume == 0.05
    assert position.sl == pytest.approx(3650.0 * 0.988, abs=0.01)
    assert position.tp == pytest.approx(3650.0 * 1.04, abs=0.01)
    assert terminal.requests[-1]["type_filling"] == terminal.ORDER_FILLING_FOK


def test_size_below_the_minimum_lot_is_refused_with_a_reason(settings, terminal):
    small = settings.model_copy(update={"max_position_notional": 2500.0})
    bot = Bot(small, terminal)
    terminal.bid = 3650.0
    summary = bot.step(CROSS_UP)
    assert (summary["rejected"], summary["orders"]) == (1, 0)
    assert terminal.requests == []


def test_two_hour_old_price_from_a_utc_plus_2_server_is_stale(bot, terminal):
    terminal.tick_age = 110 * 60
    summary = bot.step(CROSS_UP)
    assert any("stale" in e for e in summary["errors"])
    assert terminal.positions == []


def test_no_trade_on_old_bars_even_when_the_price_is_live(bot, terminal):
    terminal.history_lag = 2 * 3600
    terminal.bid = 3650.0
    summary = bot.step(CROSS_UP)
    assert any("stale" in e for e in summary["errors"])
    assert terminal.positions == []


def test_screen_shows_when_the_bot_can_and_cannot_trade(bot, terminal, monkeypatch):
    lines = []
    for level in ("info", "warning"):
        monkeypatch.setattr(
            f"trading_bot.engine.logger.{level}",
            lambda msg, *args: lines.append(msg % args),
        )

    def new_status():
        lines.clear()
        bot.step()
        return [line for line in lines if line.startswith("Status:")]

    assert "OK" in new_status()[0]
    assert new_status() == []  # unchanged: not repeated every minute
    terminal.history_lag = 2 * 3600
    assert "stale" in new_status()[0]
    assert new_status() == []
    terminal.history_lag = 0
    assert "OK" in new_status()[0]
    repeats = [new_status() for _ in range(60)]
    assert sum(map(len, repeats)) == 1  # hourly sign of life


def test_bars_that_are_still_downloading_are_waited_for(bot, terminal):
    terminal.history_lag, terminal.history_synced_after = 2 * 3600, 2
    bot.buy()


def test_bars_exclude_the_forming_bar_and_use_utc(bot, terminal):
    terminal.closes = [100.0 + i for i in range(40)]
    terminal.bid = 999.0
    bars = bot.parts["data_provider"].get_historical_bars("XAUUSD", 30, "5 minutes")
    assert len(bars) == 30
    assert bars[-1]["close"] == 139.0
    age = datetime.now(timezone.utc) - datetime.fromisoformat(bars[-1]["timestamp"])
    assert timedelta(minutes=5) <= age <= timedelta(minutes=11)


# ---------------------------------------------------------------------------
# Exit and loss tracking
# ---------------------------------------------------------------------------
def test_sell_closes_the_position_instead_of_opening_a_short(settings, terminal):
    bot = Bot(settings.model_copy(update={"allow_short": False}), terminal)
    position = bot.buy()
    summary = bot.step(CROSS_DOWN)
    assert summary["exits"] == 1
    assert terminal.positions == []
    assert terminal.requests[-1]["position"] == position.ticket


def test_rejected_exit_is_retried_until_it_succeeds(bot, terminal):
    bot.buy()
    terminal.next_retcode = terminal.TRADE_RETCODE_REQUOTE
    assert bot.step(CROSS_DOWN)["failed"] == 1
    assert len(terminal.positions) == 1
    assert bot.step(FLAT)["exits"] == 1
    assert terminal.positions == []


def test_other_positions_are_never_touched(settings, terminal):
    bot = Bot(settings.model_copy(update={"allow_short": False}), terminal)
    terminal._open({"symbol": "XAUUSD", "type": 0, "volume": 1.0, "magic": 0}, 3600.0)
    bot.buy()  # not blocked by the manual position
    bot.step(CROSS_DOWN)
    assert [p.magic for p in terminal.positions] == [0]
    with pytest.raises(OrderRejectedError, match="not opened by this bot"):
        bot.parts["broker_adapter"].close_position_ticket(terminal.positions[0].ticket)


def test_stop_loss_hits_count_toward_the_daily_limit(bot, terminal):
    position = bot.buy()
    terminal.move_price(3600.0)
    bot.step()
    expected = (position.price_open - position.sl) * position.volume * 100
    risk = bot.parts["risk_engine"]
    assert risk._daily_loss_usd == pytest.approx(expected, abs=0.01)
    stats = bot.parts["database"].ledger_stats()
    assert (stats["losses"], stats["trade_count"]) == (1, 1)
    assert stats["realized_pl"] == pytest.approx(-expected, abs=0.01)


def test_loss_on_a_position_closed_by_hand_is_counted(bot, terminal):
    position = bot.buy()
    terminal.bid = 3640.0
    terminal.close_by_hand(position)
    bot.step()
    assert bot.parts["risk_engine"]._daily_loss_usd > 0


def test_loss_while_the_bot_was_off_is_counted_once(bot, settings, terminal):
    bot.buy()
    terminal.move_price(3600.0)
    first = Bot(settings, terminal)
    loss = first.parts["risk_engine"]._daily_loss_usd
    assert loss > 0
    assert Bot(settings, terminal).parts["risk_engine"]._daily_loss_usd == loss


def test_daily_limit_blocks_entries_but_not_exits(settings, terminal):
    # A $100 daily budget still sizes the first trade (0.02 lots); a $150
    # realized loss then trips the breaker.
    bot = Bot(settings.model_copy(update={"daily_loss_limit_usd": 100.0}), terminal)
    bot.buy()
    bot.parts["risk_engine"].record_loss(150.0)
    assert bot.step(CROSS_DOWN)["exits"] == 1
    assert terminal.positions == []
    bot.parts["strategy"]._seen_ids.clear()  # same bar, so same signal id
    assert bot.step(CROSS_UP)["entries_blocked"] == 1
    assert terminal.positions == []


def test_halt_clears_on_the_next_market_day(bot, monkeypatch):
    risk = bot.parts["risk_engine"]
    risk.record_loss(10_000.0)
    assert risk.is_halted()
    monkeypatch.setattr(risk, "_market_today", lambda: "2099-01-01")
    assert not risk.is_halted()


# ---------------------------------------------------------------------------
# Connection and account safety
# ---------------------------------------------------------------------------
def test_unknown_positions_block_new_entries(bot, terminal, monkeypatch):
    def fail():
        raise BrokerUnavailableError("timeout")

    monkeypatch.setattr(bot.parts["broker_adapter"], "get_positions", fail)
    terminal.bid = 3650.0
    assert bot.step(CROSS_UP)["orders"] == 0
    assert terminal.positions == []


def test_terminal_restart_is_recovered(bot, terminal):
    terminal.shutdown()
    bot.buy()


def test_real_account_is_refused_at_startup(settings, terminal):
    terminal.trade_mode = terminal.ACCOUNT_TRADE_MODE_REAL
    adapter = Mt5BrokerAdapter(settings)
    with pytest.raises(OrderRejectedError):
        adapter.verify_connection()


def test_different_account_in_the_terminal_is_refused(settings, terminal):
    terminal.login = 999
    with pytest.raises(OrderRejectedError, match="not MT5_LOGIN"):
        Mt5BrokerAdapter(settings).verify_connection()


def test_unknown_symbol_fails_with_guidance(settings, terminal):
    with pytest.raises(BrokerUnavailableError, match="MT5_SYMBOL"):
        Mt5BrokerAdapter(settings.model_copy(update={"mt5_symbol": "GOLD"}))


# ---------------------------------------------------------------------------
# Broker clock
# ---------------------------------------------------------------------------
def _clock(offset_hours, tick_ages):
    """Feed one tick per second whose age is given by ``tick_ages``."""
    now = [1_800_000_000.0]
    clock = ServerClock(clock=lambda: datetime.fromtimestamp(now[0], timezone.utc))
    for age in tick_ages:
        clock.observe(now[0] + offset_hours * 3600 - age)
        now[0] += 1
    return clock


@pytest.mark.parametrize("hours", [-5, 0, 2, 3, 5.5])
def test_server_offset_is_detected_from_live_ticks(hours):
    clock = _clock(hours, [0, 0])
    assert clock.is_known
    assert clock.offset == timedelta(hours=hours)


def test_server_offset_is_not_guessed_from_a_frozen_tick():
    assert not _clock(2, [7200, 7201, 7202]).is_known


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------
def test_env_example_is_reported_as_unconfigured(monkeypatch):
    from pathlib import Path

    monkeypatch.setattr("os.environ", {})
    root = Path(__file__).resolve().parents[2]
    settings = load_settings(root / ".env.example")
    assert settings.mt5_login == 0
    assert settings.is_paper()


def test_env_example_matches_the_defaults(monkeypatch):
    from pathlib import Path

    monkeypatch.setattr("os.environ", {})
    root = Path(__file__).resolve().parents[2]
    example = load_settings(root / ".env.example")
    for name in ("position_size_pct", "max_position_notional",
                 "max_portfolio_risk_pct", "backtest_bars"):
        assert getattr(example, name) == Settings.model_fields[name].default, name


def _waves(count=2000):
    import math

    return [3600.0 + 60 * math.sin(i / 40) for i in range(count)]


def test_backtest_trades_in_lots_and_closes_on_sells(settings, terminal, monkeypatch):
    results = []
    run = app.BacktestEngine.run
    monkeypatch.setattr(
        app.BacktestEngine, "run",
        lambda self, *a: results.append(run(self, *a)) or results[-1],
    )
    terminal.closes = _waves()
    assert app._run_backtest(settings) == 0
    result = results[0]
    assert len(result.trades) > 5
    assert {t.exit_reason for t in result.trades} >= {"sell_signal"}
    trade = result.trades[0]
    # Risk-based size (see test_buy_is_sized_in_lots_and_accepted).
    assert trade.quantity == 0.05
    direction = 1.0 if trade.side == "buy" else -1.0
    assert trade.pnl == pytest.approx(
        direction * (trade.exit_price - trade.entry_price) * trade.quantity * 100,
        abs=0.01,
    )
    # Cash, positions and trade results must agree.
    assert result.final_equity - 100_000 == pytest.approx(
        sum(t.pnl for t in result.trades),
    )
    assert terminal.requests == []


def test_backtest_without_data_fails(settings, terminal, monkeypatch):
    monkeypatch.setattr(terminal, "copy_rates_from_pos", lambda *a: None)
    assert app._run_backtest(settings) == 1


def test_backtest_ignores_the_live_halt(bot, settings, terminal):
    bot.parts["risk_engine"].record_loss(10_000.0)
    terminal.closes = _waves()
    before = open(settings.risk_state_file).read()
    assert app._run_backtest(settings) == 0
    assert open(settings.risk_state_file).read() == before


# ---------------------------------------------------------------------------
# Flips, missed bars and commission
# ---------------------------------------------------------------------------
def test_flip_is_sized_after_the_loss_it_just_realized(bot, terminal):
    bot.buy()  # 0.05 lots at 3650.23
    terminal.bid = 3630.0
    summary = bot.step(CROSS_DOWN)  # about -$101 of the $250 daily budget
    assert summary["exits"] == 1
    short = terminal.positions[-1]
    assert short.type == terminal.POSITION_TYPE_SELL
    # $149 left / ((3500 * 1.2% + 0.23) * 100) = 0.035 lots, not 0.05.
    assert short.volume == 0.03


def test_flip_reserves_the_loss_when_the_deal_is_published_late(
    bot, terminal, monkeypatch,
):
    position = bot.buy()
    terminal.bid = 3630.0
    position.profit = -101.15
    real = terminal.history_deals_get
    monkeypatch.setattr(terminal, "history_deals_get", lambda *a, **k: tuple(
        d for d in real(*a, **k) if d.entry == terminal.DEAL_ENTRY_IN
    ))
    bot.step(CROSS_DOWN)
    assert terminal.positions[-1].volume == 0.03


def test_cross_missed_while_disconnected_closes_the_position(
    bot, terminal, monkeypatch,
):
    bot.buy()
    now = terminal.server_time()
    # An hour later the cross down is several bars old, so no signal fires.
    monkeypatch.setattr(terminal, "server_time", lambda: now + 3600)
    monkeypatch.setattr(bot.parts["data_provider"], "is_data_fresh", lambda _s: True)
    clock = bot.parts["data_provider"]
    later = datetime.now(timezone.utc) + timedelta(hours=1)
    monkeypatch.setattr(clock, "_clock", lambda: later)
    falling = [*[3650.0 + i * 0.1 for i in range(45)], *[3600.0 - i for i in range(15)]]
    summary = bot.step(falling)
    assert summary["exits"] == 1, summary
    assert terminal.positions == []


def test_no_review_while_bars_are_seen_one_by_one(bot, terminal, monkeypatch):
    bot.step(FLAT)
    monkeypatch.setattr(
        bot.engine, "_review_positions",
        lambda *_a: pytest.fail("no bar was missed"),
    )
    bot.step(FLAT)


def test_backtest_charges_the_configured_commission(settings, terminal, monkeypatch):
    results = []
    real_run = app.BacktestEngine.run

    def run(self, *args, **kwargs):
        results.append(real_run(self, *args, **kwargs))
        return results[-1]

    monkeypatch.setattr(app.BacktestEngine, "run", run)
    terminal.closes = _waves()
    for commission in (None, 3.5):
        app._run_backtest(settings.model_copy(
            update={"backtest_commission_per_lot": commission},
        ))
    free, charged = results
    assert free.trades and all(t.entry_commission == 0 for t in free.trades)
    first = charged.trades[0]
    assert first.entry_commission == pytest.approx(3.5 * first.quantity)


def test_exit_only_signal_closes_without_opening_the_other_side(bot, terminal):
    bot.buy()
    strategy = bot.parts["strategy"]
    strategy.htf_timeframe = "1 hour"  # no trend bars: every entry is refused
    bot.engine._load_htf_bars = lambda _symbol: None
    terminal.bid = 3640.0
    summary = bot.step(CROSS_DOWN)
    assert summary["exits"] == 1
    assert terminal.positions == []


def test_news_sentiment_refuses_the_entry_but_keeps_the_exit(bot, terminal):
    """Headlines veto the new side of a flip, never the close of the old one."""
    class Bullish:
        def score(self):
            return 0.9

    bot.buy()
    bot.engine.news_sentiment_provider = Bullish()
    terminal.bid = 3640.0
    summary = bot.step(CROSS_DOWN)
    assert (summary["exits"], summary["entries_blocked"]) == (1, 1)
    assert terminal.positions == []


def test_news_sentiment_keeps_a_waiting_exit(bot, terminal):
    """An exit queued by a position review is not an entry to veto."""
    class Bullish:
        def score(self):
            return 0.9

    bot.buy()
    bot.engine.news_sentiment_provider = Bullish()
    bot.engine._add_pending_exit("XAUUSD", "sell")
    summary = bot.step(FLAT)
    assert (summary["exits"], summary["entries_blocked"]) == (1, 0)
    assert terminal.positions == []
