"""Telegram trade notifications: broker-confirmed events only.

Covers the Reporter message formats (SIGNAL vs TRADE OPENED/CLOSED),
partial closes, realized P/L breakdowns, rate-limited blocks, order
failures with retcodes, heartbeat gating/health, deal-notification
idempotency across restarts/backfills, ALLOW_SHORT behavior in the
engine, and Telegram startup validation. The broker and Telegram are mocked.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from trading_bot.config.settings import Settings, load_settings
from trading_bot.engine import TradingEngine
from trading_bot.exceptions import ConfigurationError, OrderRejectedError
from trading_bot.instrument import InstrumentSpec
from trading_bot.monitoring.reports import Reporter
from trading_bot.state import AppState

GOLD = InstrumentSpec(
    symbol="XAUUSD", value_per_lot=100.0, volume_min=0.01,
    volume_step=0.01, volume_max=100.0, digits=2, spread=0.0,
)


def _settings(**overrides: Any) -> Settings:
    overrides.setdefault("risk_state_file", "")
    overrides.setdefault("telegram_state_file", "")
    overrides.setdefault("pending_exits_file", "")
    overrides.setdefault("daily_summary_time", "")
    overrides.setdefault("indicator_timeframe", "5 minutes")
    return Settings(**overrides)


class RecordingMonitoring:
    """Captures alerts instead of sending them to Telegram."""

    def __init__(self) -> None:
        self.alerts: List[Any] = []

    def alert(
        self,
        message: str,
        level: str = "error",
        telegram_message: Optional[str] = None,
    ) -> None:
        self.alerts.append((message, level, telegram_message))

    def health_check(self) -> Dict[str, Any]:
        return {"ok": True}

    def record_metric(self, name: str, value: float) -> None:
        pass

    def set_circuit_breaker(self, tripped: bool, reason: str = "") -> None:
        pass

    @property
    def messages(self) -> List[str]:
        return [a[0] for a in self.alerts]

    @property
    def telegram_messages(self) -> List[str]:
        """Texts routed to Telegram (logged text when no twin was given)."""
        return [
            a[2] if len(a) > 2 and a[2] is not None else a[0]
            for a in self.alerts
        ]

    def find(self, needle: str) -> List[str]:
        return [m for m in self.messages if needle in m]

    def find_telegram(self, needle: str) -> List[str]:
        return [m for m in self.telegram_messages if needle in m]


class FakeBroker:
    def __init__(self, positions=None, account=None):
        self.positions = positions or []
        self.account = account or {
            "login": 12345678, "server": "binance-testnet",
            "balance": 100000.0, "equity": 100001.0, "currency": "USDT",
            "status": "testnet",
        }

    def get_positions(self):
        return list(self.positions)

    def get_account(self):
        return dict(self.account)

    def get_instrument(self, symbol):
        return GOLD

    def is_connected(self):
        return True


def _deal(**overrides: Any) -> Dict[str, Any]:
    deal = {
        "deal_id": "9001", "order_id": "8001", "position_id": 7001,
        "symbol": "XAUUSD", "side": "buy", "is_exit": False,
        "quantity": 0.05, "price": 3650.23, "profit": 0.0,
        "commission": -0.25, "swap": 0.0, "fee": 0.0, "net": -0.25,
        "reason": "", "time": datetime.now(timezone.utc),
    }
    deal.update(overrides)
    return deal


def _position(ticket: int = 7001, qty: float = 0.05) -> Dict[str, Any]:
    return {
        "ticket": ticket, "symbol": "XAUUSD", "qty": qty, "side": "long",
        "sl": 3606.20, "tp": 3796.00, "avg_entry_price": 3650.23,
        "current_price": 3650.23, "unrealized_pl": 0.0,
    }


def _reporter(broker=None, settings=None, monitoring=None, clock=None):
    monitoring = monitoring or RecordingMonitoring()
    reporter = Reporter(
        settings=settings or _settings(),
        monitoring=monitoring,
        broker=broker or FakeBroker(),
        clock=clock,
    )
    return reporter, monitoring


# ---------------------------------------------------------------------------
# SIGNAL notifications (never a trade)
# ---------------------------------------------------------------------------

def test_buy_signal_format_is_not_a_trade():
    reporter, mon = _reporter()
    reporter.signal_detected({
        "symbol": "XAUUSD", "side": "buy", "price": 3650.23,
        "metadata": {"fast": 3651.0, "slow": 3649.5,
                     "trigger_bar": "2026-12-22T12:00:00+00:00"},
    })
    (message,) = mon.messages
    assert message.startswith("📊 SIGNAL — XAUUSD")
    assert "Direction: BUY" in message
    assert "Timeframe: 5 minutes" in message
    assert "Fast MA: 3,651.00" in message
    assert "Slow MA: 3,649.50" in message
    assert "not an executed trade" in message
    assert "TRADE OPENED" not in message
    assert "Mode: TESTNET" in message


def test_sell_signal_format():
    reporter, mon = _reporter()
    reporter.signal_detected({"symbol": "XAUUSD", "side": "sell", "price": 3500.0})
    (message,) = mon.messages
    assert "SIGNAL — XAUUSD" in message
    assert "Direction: SELL" in message


def test_signal_notification_can_be_disabled():
    reporter, mon = _reporter(
        settings=_settings(telegram_notify_signals=False))
    reporter.signal_detected({"symbol": "XAUUSD", "side": "buy", "price": 1.0})
    assert mon.messages == []


# ---------------------------------------------------------------------------
# TRADE OPENED / CLOSED (broker-confirmed deals only)
# ---------------------------------------------------------------------------

def test_buy_opened_format():
    broker = FakeBroker(positions=[_position()])
    reporter, mon = _reporter(broker=broker)
    reporter.deal(_deal())
    (message,) = mon.messages
    assert message.startswith("🟢 TRADE OPENED — XAUUSD")
    assert "Side: BUY (long)" in message
    assert "Volume: 0.05 lots" in message
    assert "Entry: 3,650.23" in message
    assert "Stop-loss: 3,606.20 (about -$220.15)" in message
    assert "Take-profit: 3,796.00 (about +$728.85)" in message
    assert "Ticket: 7001" in message
    assert "Mode: TESTNET" in message


def test_sell_opened_format_for_short_entry():
    short = _position()
    short["side"] = "short"
    broker = FakeBroker(positions=[short])
    reporter, mon = _reporter(broker=broker)
    reporter.deal(_deal(side="sell", price=3500.0))
    (message,) = mon.messages
    assert message.startswith("🔴 TRADE OPENED — XAUUSD")
    assert "Side: SELL (short)" in message
    assert "Entry: 3,500.00" in message


def test_closed_shows_broker_pl_breakdown_and_reason():
    reporter, mon = _reporter(broker=FakeBroker(positions=[]))
    entered = datetime.now(timezone.utc) - timedelta(hours=2)
    reporter.remember_entries([_deal(time=entered)])
    reporter.deal(_deal(
        deal_id="9002", side="sell", is_exit=True, price=3606.20,
        profit=-220.15, commission=-0.25, swap=-1.50, fee=0.0,
        net=-221.90, reason="stop-loss hit",
        time=entered + timedelta(hours=2, minutes=14),
    ))
    (message,) = mon.messages
    assert message.startswith("⚪ TRADE CLOSED — XAUUSD")
    assert "Original side: BUY" in message
    assert "Entry: 3,650.23" in message
    assert "Exit: 3,606.20" in message
    assert "Gross P/L: -$220.15" in message
    assert "Commission: -$0.25" in message
    assert "Swap: -$1.50" in message
    assert "Realized P/L: -$221.90" in message
    assert "Reason: Stop Loss" in message
    assert "Duration: 2h 14m" in message


def test_closed_unknown_reason_is_not_guessed():
    reporter, mon = _reporter(broker=FakeBroker(positions=[]))
    reporter.deal(_deal(
        deal_id="9003", side="sell", is_exit=True, reason="",
        profit=10.0, commission=0.0, swap=0.0, net=10.0,
    ))
    (message,) = mon.messages
    assert "Reason: Unknown" in message
    assert "Realized P/L: +$10.00" in message


def test_partial_close_then_final_close_accounting():
    broker = FakeBroker(positions=[_position(qty=0.03)])
    reporter, mon = _reporter(broker=broker)
    reporter.deal(_deal(
        deal_id="9010", side="sell", is_exit=True, quantity=0.02,
        price=3700.0, profit=99.54, commission=0.0, swap=0.0, net=99.54,
        reason="closed by hand",
    ))
    (partial,) = mon.messages
    assert "TRADE PARTIALLY CLOSED" in partial
    assert "Still open: 0.03 lots" in partial
    assert "Realized P/L so far: +$99.54" in partial
    assert "Reason: Manual" in partial

    broker.positions = []
    mon.alerts.clear()
    reporter.deal(_deal(
        deal_id="9011", side="sell", is_exit=True, quantity=0.03,
        price=3710.0, profit=179.23, commission=0.0, swap=-2.0, net=177.23,
        reason="closed by hand",
    ))
    (final,) = mon.messages
    assert "⚪ TRADE CLOSED" in final
    assert "TRADE PARTIALLY CLOSED" not in final
    # Cumulative across both closing deals: 99.54 + 177.23.
    assert "Realized P/L: +$276.77" in final


def test_partial_fill_entry_deals_send_one_trade_opened():
    reporter, mon = _reporter(broker=FakeBroker(positions=[_position()]))
    reporter.deal(_deal(deal_id="9101"))
    reporter.deal(_deal(deal_id="9102", price=3651.0))  # same position
    (message,) = mon.find("TRADE OPENED")
    assert "TRADE PARTIALLY CLOSED" not in message


def test_trade_notifications_can_be_disabled():
    reporter, mon = _reporter(
        settings=_settings(telegram_notify_trades=False),
        broker=FakeBroker(positions=[_position()]),
    )
    reporter.deal(_deal())
    assert mon.messages == []


# ---------------------------------------------------------------------------
# TRADE BLOCKED / ORDER FAILED
# ---------------------------------------------------------------------------

def test_trade_blocked_format_and_rate_limit():
    now = [datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)]
    reporter, mon = _reporter(
        settings=_settings(telegram_risk_rejection_cooldown_minutes=30),
        clock=lambda: now[0],
    )
    reporter.trade_blocked("XAUUSD", "buy", "Daily loss limit reached")
    (message,) = mon.messages
    assert message.startswith("⚠️ TRADE BLOCKED — XAUUSD")
    assert "Signal: BUY" in message
    assert "Reason: Daily loss limit reached" in message
    assert "No order was sent." in message

    reporter.trade_blocked("XAUUSD", "buy", "Daily loss limit reached")
    assert len(mon.messages) == 1  # suppressed by the cooldown

    reporter.trade_blocked("XAUUSD", "buy", "Spread too wide")
    assert len(mon.messages) == 2  # a new reason is not suppressed

    now[0] += timedelta(minutes=31)
    reporter.trade_blocked("XAUUSD", "buy", "Daily loss limit reached")
    assert len(mon.messages) == 3  # cooldown expired


def test_order_failed_includes_retcode_and_no_open_claim():
    reporter, mon = _reporter()
    reporter.order_failed(
        "XAUUSD", "sell", "submit rejected (retcode=10027)", retcode=10027,
    )
    (message,) = mon.messages
    assert "ORDER FAILED — XAUUSD" in message
    assert "Side: SELL" in message
    assert "broker code 10027" in message
    assert "No position was opened." in message
    assert "TRADE OPENED" not in message


def test_buy_failed_parses_retcode_from_message():
    reporter, mon = _reporter()
    reporter.buy_failed("XAUUSD", "order rejected (retcode=10014: invalid volume)")
    (message,) = mon.messages
    assert "broker code 10014" in message


# ---------------------------------------------------------------------------
# Started / heartbeat
# ---------------------------------------------------------------------------

def test_started_masks_login_and_states_demo_only():
    reporter, mon = _reporter()
    reporter.started()
    (message,) = mon.messages
    assert "****5678" in message
    assert "12345678" not in message
    assert "binance-testnet" in message
    assert "live trading is disabled" in message
    assert "Watching: XAUUSDT" in message
    assert "Balance: 100,000.00 USDT" in message


def test_heartbeat_lines_truthful_and_gated():
    snapshot = {
        "ok": True, "broker_connected": True, "data_fresh": True,
        "symbol": "XAUUSD", "timeframe": "5 minutes",
        "last_bar": "2026-12-22T12:00:00+00:00",
        "last_evaluation": "2026-12-22T12:01:00+00:00",
        "last_signal": "HOLD (no crossover)", "open_positions": 0,
        "last_order_attempt": "none", "iteration": 42, "errors": [],
    }
    reporter, mon = _reporter()  # heartbeat Telegram off by default
    lines = reporter.heartbeat(snapshot)
    assert lines[0] == "HEARTBEAT — OK"
    assert any("Last signal: HOLD (no crossover)" == line for line in lines)
    assert mon.messages == []  # returned for local logging, not sent

    reporter2, mon2 = _reporter(
        settings=_settings(telegram_notify_heartbeat=True))
    bad = dict(snapshot, ok=False, data_fresh=False,
               errors=["stale/missing data for XAUUSD"])
    reporter2.heartbeat(bad)
    (message, level, _telegram) = mon2.alerts[0]
    assert "DEGRADED" in message
    assert "STALE" in message
    assert level == "warning"


# ---------------------------------------------------------------------------
# Daily summary deduplication
# ---------------------------------------------------------------------------

def test_daily_summary_does_not_double_count_deals():
    now = datetime(2026, 12, 22, 22, 5, tzinfo=timezone.utc)
    deal_time = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
    entry = _deal(deal_id="d1", time=deal_time, net=0.0, profit=0.0)
    exit_deal = _deal(
        deal_id="d2", side="sell", is_exit=True, time=deal_time,
        profit=-10.0, commission=0.0, swap=0.0, net=-10.0,
    )
    broker = FakeBroker(positions=[])
    broker.get_deals = lambda since: [entry, exit_deal, dict(exit_deal)]  # noqa: B023 - intentional duplicate
    broker.is_connected = lambda: True
    database = SimpleNamespace(
        last_system_event=lambda event_type: "2000-01-01",
        save_system_event=lambda event: None,
    )
    mon = RecordingMonitoring()
    reporter = Reporter(
        settings=_settings(daily_summary_time="22:00"),
        monitoring=mon, broker=broker, database=database,
        clock=lambda: now,
    )
    reporter.daily_summary()
    (message,) = mon.find("Daily summary")
    assert "Result: -$10.00" in message
    assert "Opened: 1 (BUY 1, SELL 0), closed: 1" in message
    assert "Won: 0, lost: 1" in message


# ---------------------------------------------------------------------------
# Engine integration: idempotent deal notifications, failed orders,
# heartbeat cadence, ALLOW_SHORT, Telegram failure isolation
# ---------------------------------------------------------------------------

class _StubRisk:
    def __init__(self, approve: bool = True):
        self.approve = approve
        self.losses: List[float] = []

    def is_halted(self) -> bool:
        return False

    def record_loss(self, usd, when=None, ref=None, equity=None) -> None:
        self.losses.append(usd)

    def assess(self, signal, account, positions):
        return {
            "approved": self.approve, "qty": 0.05,
            "stop_price": 3606.20, "limit_price": 3796.00,
            "planned_risk_usd": 219.0,
        }


class _StubStrategy:
    def __init__(self, signals=None):
        self.signals = signals or []

    def generate_signals(self, bars):
        return list(self.signals)


class _StubData:
    def __init__(self, fresh: bool = True):
        self.fresh = fresh

    def get_historical_bars(self, symbol, limit, timeframe):
        return [
            {"timestamp": "2026-12-22T12:00:00+00:00", "close": 3650.0}
        ] * limit

    def is_data_fresh(self, symbol):
        return self.fresh

    def is_market_open(self):
        return True


class _StubOrderManager:
    def __init__(self, mode: str = "ok"):
        self.mode = mode
        self.submissions: List[Dict[str, Any]] = []
        self._failure = ""

    def submit(self, order):
        self.submissions.append(order)
        if self.mode == "raise":
            raise OrderRejectedError(
                "submit rejected (retcode=10006: request rejected by the broker)"
            )
        if self.mode == "none":
            self._failure = (
                "submit_market_order[XAUUSD] rejected (retcode=10018: "
                "the market is closed)"
            )
            return None
        return {
            "order_id": "broker-1", "status": "filled",
            "retcode": 10009, "comment": "Done",
        }

    def submission_failure(self, order_id):
        return self._failure or None

    def on_fill(self, fill) -> None:
        pass

    def reconcile(self, positions, orders) -> None:
        pass

    def get_active_orders(self):
        return []


class _StubDatabase:
    def __init__(self) -> None:
        self.fills: List[Dict[str, Any]] = []
        self._seen: set = set()

    def save_fill(self, fill):
        if fill["fill_id"] in self._seen:
            return None
        self._seen.add(fill["fill_id"])
        self.fills.append(fill)
        return {"side": fill.get("side")}

    def ensure_order(self, fill) -> None:
        pass

    def save_order(self, order) -> None:
        pass

    def save_position(self, position) -> None:
        pass

    def save_signal(self, signal) -> None:
        pass

    def save_risk_event(self, event) -> None:
        pass

    def save_account_snapshot(self, snapshot) -> None:
        pass

    def save_system_event(self, event) -> None:
        pass

    def last_system_event(self, event_type):
        return None

    def prune_positions(self, symbols) -> None:
        pass


class _DealsBroker:
    def __init__(self, deals):
        self.deals = deals

    def get_account(self):
        return {"equity": 100000.0, "status": "demo", "currency": "USD"}

    def get_positions(self):
        return []

    def get_orders(self):
        return []

    def get_deals(self, since):
        return list(self.deals)

    def is_connected(self):
        return True


def _engine(settings=None, *, broker=None, strategy=None, risk=None,
            order_mgr=None, db=None, mon=None, data=None,
            news_sentiment_provider=None):
    state = AppState()
    state.start("test")
    engine = TradingEngine(
        settings=settings or _settings(),
        state=state,
        data_provider=data or _StubData(),
        broker_adapter=broker or _DealsBroker([]),
        risk_engine=risk or _StubRisk(),
        strategy=strategy or _StubStrategy(),
        order_manager=order_mgr,
        database=db,
        monitoring=mon,
        news_sentiment_provider=news_sentiment_provider,
    )
    return engine, state


def test_duplicate_deal_notified_once_across_restarts(tmp_path):
    state_file = str(tmp_path / "notified.json")
    settings = _settings(telegram_state_file=state_file)
    deal = _deal(time=datetime.now(timezone.utc))
    mon = RecordingMonitoring()
    db = _StubDatabase()
    first, _ = _engine(settings, broker=_DealsBroker([deal]), db=db, mon=mon)
    assert first._sync_deals({"errors": []}) is True
    assert first._sync_deals({"errors": []}) is True
    assert len(mon.find("TRADE OPENED")) == 1

    # A brand-new engine (restart) with a fresh DB still must not resend:
    # the persisted notified-deals file carries the id.
    mon2 = RecordingMonitoring()
    second, _ = _engine(
        settings, broker=_DealsBroker([deal]),
        db=_StubDatabase(), mon=mon2,
    )
    assert second._sync_deals({"errors": []}) is True
    assert mon2.find("TRADE OPENED") == []


def test_backfill_seeds_old_deals_without_notifying(tmp_path):
    state_file = str(tmp_path / "notified.json")
    settings = _settings(telegram_state_file=state_file)
    old = _deal(time=datetime.now(timezone.utc) - timedelta(days=10))
    mon = RecordingMonitoring()
    db = _StubDatabase()
    engine, _ = _engine(settings, broker=_DealsBroker([old]), db=db, mon=mon)
    assert engine._sync_deals({"errors": []}) is True
    assert mon.find("TRADE OPENED") == []  # seeded silently
    assert len(db.fills) == 1  # ...but recorded


def test_failed_broker_order_never_notifies_trade_opened():
    mon = RecordingMonitoring()
    order_mgr = _StubOrderManager(mode="raise")
    strategy = _StubStrategy(signals=[
        {"symbol": "XAUUSD", "side": "buy", "price": 3650.0}])
    engine, _ = _engine(
        strategy=strategy, order_mgr=order_mgr, mon=mon,
        broker=_DealsBroker([]),
    )
    summary = engine.run_iteration()
    assert summary["failed"] == 1
    assert mon.find("TRADE OPENED") == []
    (failed,) = mon.find("ORDER FAILED")
    assert "10006" in failed


def test_order_manager_none_failure_reports_retcode():
    mon = RecordingMonitoring()
    order_mgr = _StubOrderManager(mode="none")
    strategy = _StubStrategy(signals=[
        {"symbol": "XAUUSD", "side": "sell", "price": 3500.0}])
    engine, _ = _engine(
        _settings(allow_short=True), strategy=strategy,
        order_mgr=order_mgr, mon=mon, broker=_DealsBroker([]),
    )
    summary = engine.run_iteration()
    assert summary["failed"] == 1
    (failed,) = mon.find("ORDER FAILED")
    assert "Side: SELL" in failed
    assert "broker code 10018" in failed
    assert "No position was opened." in failed


def test_telegram_failure_neither_crashes_nor_duplicates_orders():
    class ExplodingMonitoring(RecordingMonitoring):
        def alert(self, message, level="error", telegram_message=None):
            raise RuntimeError("telegram down")

    strategy = _StubStrategy(signals=[
        {"symbol": "XAUUSD", "side": "buy", "price": 3650.0}])
    order_mgr = _StubOrderManager(mode="ok")
    engine, _ = _engine(
        strategy=strategy, order_mgr=order_mgr,
        mon=ExplodingMonitoring(), broker=_DealsBroker([]),
    )
    summary = engine.run_iteration()
    assert summary["orders"] == 1
    assert len(order_mgr.submissions) == 1  # submitted exactly once


def test_engine_heartbeat_interval_and_degraded_state():
    settings = _settings(
        telegram_notify_heartbeat=True,
        telegram_heartbeat_interval_minutes=5,
    )
    mon = RecordingMonitoring()
    engine, _ = _engine(
        settings, data=_StubData(fresh=False), mon=mon,
        broker=_DealsBroker([]),
    )
    engine._heartbeat_last_mono = time.monotonic() - 301
    engine.run_iteration()
    beats = mon.find("HEARTBEAT")
    assert len(beats) == 1
    assert "DEGRADED" in beats[0]
    assert "STALE" in beats[0]

    engine.run_iteration()  # interval not elapsed: no second heartbeat
    assert len(mon.find("HEARTBEAT")) == 1

    engine._heartbeat_last_mono = time.monotonic() - 301
    engine.run_iteration()
    assert len(mon.find("HEARTBEAT")) == 2


def test_allow_short_true_opens_short_on_sell_signal():
    order_mgr = _StubOrderManager(mode="ok")
    strategy = _StubStrategy(signals=[
        {"symbol": "XAUUSD", "side": "sell", "price": 3500.0}])
    engine, _ = _engine(
        _settings(allow_short=True), strategy=strategy,
        order_mgr=order_mgr, broker=_DealsBroker([]),
    )
    summary = engine.run_iteration()
    assert summary["orders"] == 1
    assert order_mgr.submissions[0]["side"] == "sell"


def test_allow_short_false_ignores_sell_when_flat():
    order_mgr = _StubOrderManager(mode="ok")
    strategy = _StubStrategy(signals=[
        {"symbol": "XAUUSD", "side": "sell", "price": 3500.0}])
    engine, _ = _engine(
        _settings(allow_short=False), strategy=strategy,
        order_mgr=order_mgr, broker=_DealsBroker([]),
    )
    summary = engine.run_iteration()
    assert summary["ignored_sells"] == 1
    assert summary["orders"] == 0
    assert order_mgr.submissions == []


def test_engine_rejects_telegram_enabled_without_credentials():
    settings = _settings(
        binance_api_key="key", binance_api_secret="secret", binance_testnet=True,
        telegram_enabled=True, telegram_token="", telegram_chat_id="",
    )
    engine = TradingEngine(
        settings=settings, state=AppState(), risk_engine=_StubRisk(),
    )
    with pytest.raises(ConfigurationError, match="TELEGRAM_ENABLED"):
        engine.validate()


def test_telegram_env_flags_load(monkeypatch):
    monkeypatch.setenv("TELEGRAM_NOTIFY_HEARTBEAT", "true")
    monkeypatch.setenv("TELEGRAM_HEARTBEAT_INTERVAL_MINUTES", "15")
    monkeypatch.setenv("TELEGRAM_NOTIFY_SIGNALS", "false")
    monkeypatch.setenv("TELEGRAM_RISK_REJECTION_COOLDOWN_MINUTES", "45")
    settings = load_settings()
    assert settings.telegram_notify_heartbeat is True
    assert settings.telegram_heartbeat_interval_minutes == 15
    assert settings.telegram_notify_signals is False
    assert settings.telegram_risk_rejection_cooldown_minutes == 45


def test_default_per_trade_risk_fits_daily_limit():
    settings = Settings()
    assert settings.max_portfolio_risk_pct <= settings.daily_loss_limit_pct
    assert settings.telegram_notify_heartbeat is False
    assert settings.telegram_notify_signals is True


def test_heartbeat_interval_must_be_positive():
    with pytest.raises(ValueError):
        _settings(telegram_heartbeat_interval_minutes=0)

# ---------------------------------------------------------------------------
# Arabic messages (BOT_LANGUAGE=ar)
# ---------------------------------------------------------------------------

def test_reporter_arabic_trade_opened_and_closed():
    broker = FakeBroker(positions=[_position()])
    reporter, mon = _reporter(
        broker=broker, settings=_settings(bot_language="ar"),
    )
    reporter.deal(_deal())
    # Terminal/log stays English; Arabic goes to Telegram only.
    assert mon.find("TRADE OPENED —")
    assert mon.find("تم فتح صفقة") == []
    assert mon.find_telegram("تم فتح صفقة")
    assert mon.find_telegram("شراء (طويل)")
    assert mon.find_telegram("وقف الخسارة")
    assert not mon.find_telegram("TRADE OPENED —")

    mon.alerts.clear()
    broker.positions = []
    reporter.deal(_deal(
        side="sell", is_exit=True, price=3700.0, quantity=0.05,
        profit=2.5, commission=-0.25, swap=0.0, fee=0.0, net=2.25,
        reason="take-profit",
    ))
    assert mon.find("TRADE CLOSED")
    assert mon.find("أُغلقت الصفقة") == []
    assert mon.find_telegram("أُغلقت الصفقة")
    assert mon.find_telegram("جني الأرباح")
    assert mon.find_telegram("الربح/الخسارة المحقق")
    assert not mon.find_telegram("TRADE CLOSED")


def test_reporter_arabic_signal_and_startup():
    reporter, mon = _reporter(settings=_settings(bot_language="ar"))
    reporter.signal_detected({
        "symbol": "XAUUSD", "side": "buy", "price": 3650.23,
    })
    assert mon.find("SIGNAL — XAUUSD")
    assert mon.find("إشارة") == []
    assert mon.find_telegram("إشارة — XAUUSD")
    assert mon.find_telegram("ليست صفقة منفذة")
    assert not mon.find_telegram("SIGNAL —")

    reporter.started()
    assert mon.find("HG Trading Bot started")
    assert mon.find_telegram("بدأ بوت HG")
    assert mon.find_telegram("المراكز المفتوحة")


def test_reporter_language_resolution():
    reporter_en, _ = _reporter(settings=_settings())
    assert reporter_en.language == "en"
    reporter_ar, _ = _reporter(settings=_settings(bot_language="ar"))
    assert reporter_ar.language == "ar"


def test_reporter_english_mode_has_no_separate_telegram_text():
    reporter, mon = _reporter()
    reporter.signal_detected({
        "symbol": "XAUUSD", "side": "buy", "price": 3650.23,
    })
    assert mon.alerts and all(a[2] is None for a in mon.alerts)
    assert mon.find("SIGNAL — XAUUSD")
    assert mon.telegram_messages == mon.messages


def test_health_monitor_logs_english_forwards_telegram_text(caplog):
    from trading_bot.monitoring.health import HealthMonitor

    class _Notifier:
        def __init__(self) -> None:
            self.sent: List[str] = []

        def notify(self, message: str, level: str = "error") -> None:
            self.sent.append(message)

    notifier = _Notifier()
    monitor = HealthMonitor(notifier=notifier)
    with caplog.at_level(
        logging.INFO, logger="trading_bot.monitoring.health",
    ):
        monitor.alert(
            "TRADE OPENED — XAUUSD",
            level="info",
            telegram_message="تم فتح صفقة — XAUUSD",
        )
    assert notifier.sent == ["تم فتح صفقة — XAUUSD"]
    assert "TRADE OPENED — XAUUSD" in caplog.text
    assert "تم فتح صفقة" not in caplog.text


# ---------------------------------------------------------------------------
# News sentiment gate (opt-in)
# ---------------------------------------------------------------------------

class _StubSentiment:
    def __init__(self, value):
        self._value = value
        self.calls = 0

    def score(self):
        self.calls += 1
        return self._value


def _sentiment_engine(provider, side="buy", **overrides):
    strategy = _StubStrategy(signals=[
        {"symbol": "XAUUSD", "side": side, "price": 3650.0}])
    order_mgr = _StubOrderManager(mode="ok")
    engine, _ = _engine(
        settings=_settings(**overrides),
        strategy=strategy, order_mgr=order_mgr,
        broker=_DealsBroker([]), news_sentiment_provider=provider,
    )
    return engine, order_mgr


def test_sentiment_bearish_blocks_buy():
    engine, order_mgr = _sentiment_engine(_StubSentiment(-0.9))
    summary = engine.run_iteration()
    assert order_mgr.submissions == []
    assert summary["entries_blocked"] >= 1


def test_sentiment_bullish_blocks_sell_short():
    engine, order_mgr = _sentiment_engine(_StubSentiment(0.9), side="sell")
    summary = engine.run_iteration()
    assert order_mgr.submissions == []
    assert summary["entries_blocked"] >= 1


def test_sentiment_neutral_allows_buy():
    engine, order_mgr = _sentiment_engine(_StubSentiment(0.0))
    engine.run_iteration()
    assert len(order_mgr.submissions) == 1


def test_sentiment_unavailable_fails_open_by_default():
    engine, order_mgr = _sentiment_engine(_StubSentiment(None))
    engine.run_iteration()
    assert len(order_mgr.submissions) == 1


def test_sentiment_unavailable_fail_closed_blocks():
    engine, order_mgr = _sentiment_engine(
        _StubSentiment(None), news_sentiment_fail_closed=True,
    )
    summary = engine.run_iteration()
    assert order_mgr.submissions == []
    assert summary["entries_blocked"] >= 1


def test_income_events_count_loss_without_fake_fills_and_retry_publication():
    deal = {
        "deal_id": "binance:COMMISSION:123", "order_id": "123", "symbol": "BTCUSDT",
        "side": "", "quantity": 0.0, "price": 0.0, "time": datetime.now(timezone.utc),
        "net": -2.5, "is_exit": False, "position_id": 0,
        "record_type": "income", "income_type": "COMMISSION",
    }
    risk, mon, db = _StubRisk(), RecordingMonitoring(), _StubDatabase()
    engine, _ = _engine(broker=_DealsBroker([deal]), risk=risk, db=db, mon=mon)
    class Publisher:
        configured = True
        publish_trades = True
        def __init__(self):
            self.calls = 0
        def publish_trade(self, event):
            self.calls += 1
            return self.calls > 1
    engine.state_publisher = Publisher()
    assert engine._sync_deals({"errors": []})
    assert engine._sync_deals({"errors": []})
    assert engine._sync_deals({"errors": []})
    assert risk.losses == [2.5]
    assert db.fills == []
    assert mon.find("TRADE OPENED") == []
    assert mon.find("TRADE CLOSED") == []
    assert engine.state_publisher.calls == 2


def test_flip_does_not_reopen_if_loss_history_fails_and_reserves_binance_pnl():
    engine, state = _engine(broker=_DealsBroker([]))
    engine.broker_adapter.get_deals = lambda since: None
    assert engine._account_after_close({}, [{"unrealized_pnl": -12}], "buy", {"errors": []}) is None
    assert state.is_data_stale()
    engine.broker_adapter.get_deals = lambda since: []
    result = engine._account_after_close({}, [{"unrealized_pnl": -12}], "buy", {"errors": []})
    assert result == {"unrecorded_loss_usd": 12}


def test_income_summary_uses_recent_events_without_inventing_trade_counts():
    now = datetime(2026, 12, 22, 22, 5, tzinfo=timezone.utc)
    broker = FakeBroker(positions=[{"symbol": "BTCUSDT", "qty": 0.5, "entry_price": 100, "unrealized_pnl": 5}])
    broker.income_history_only = True
    requested = []
    def get_income(since):
        requested.append(since)
        return [{"deal_id": "income-1", "time": now - timedelta(hours=1), "net": -2.0}]
    broker.get_deals = get_income
    broker.is_connected = lambda: True
    database = SimpleNamespace(last_system_event=lambda event_type: "2000-01-01", save_system_event=lambda event: None)
    mon = RecordingMonitoring()
    reporter = Reporter(settings=_settings(daily_summary_time="22:00"), monitoring=mon,
                        broker=broker, database=database, clock=lambda: now)
    reporter.daily_summary()
    (message,) = mon.find("Daily income summary")
    assert requested[0] == datetime(2026, 12, 21, 22, 0, tzinfo=timezone.utc)
    assert "Tracked income/debits: -2.00 USDT (1 events)" in message
    assert "Income events are not complete trades" in message
    assert "Open: 0.50 lots BTCUSDT" in message
    assert "Opened:" not in message


def test_supervisor_can_close_on_broker_mark_when_market_data_is_missing():
    from trading_bot.supervisor.trade_supervisor import TradeSupervisor
    manager = _StubOrderManager()
    engine, _ = _engine(order_mgr=manager)
    engine.data_provider = None
    engine.supervisor = TradeSupervisor()
    engine.broker_adapter.get_positions = lambda: [{
        "symbol": "BTCUSDT", "side": "long", "qty": 1, "ticket": 7,
        "entry_price": 100, "mark_price": 90,
    }]
    result = engine.run_iteration()
    assert result["approved"] == 0
    assert result["exits"] == 1
    assert manager.submissions[0]["position_ticket"] == 7
    assert manager.submissions[0]["side"] == "sell"
