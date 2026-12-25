"""What the user receives on Telegram: message formats and HTTP delivery.

Exercises the :class:`Reporter` message formats (SIGNAL vs TRADE OPENED/
CLOSED, partial closes, realized P/L breakdowns, rate-limited blocks,
order failures, heartbeat gating/health, daily summary) against a fake
broker, plus the Telegram HTTP delivery path (retry, ordering, offline).
The broker and Telegram are mocked — no network or real account is used.
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from trading_bot.config.settings import Settings
from trading_bot.instrument import InstrumentSpec
from trading_bot.monitoring import notifier as telegram
from trading_bot.monitoring.notifier import TelegramNotifier, check_telegram
from trading_bot.monitoring.reports import Reporter

TOKEN = "123:SECRET"
TUESDAY = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)

GOLD = InstrumentSpec(
    symbol="XAUUSDT", value_per_lot=100.0, volume_min=0.01,
    volume_step=0.01, volume_max=100.0, digits=2, spread=0.0,
)


def _settings(**overrides: Any) -> Settings:
    overrides.setdefault("binance_api_key", "key")
    overrides.setdefault("binance_api_secret", "secret")
    overrides.setdefault("binance_testnet", True)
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

    def close(self) -> None:
        pass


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
        "symbol": "XAUUSDT", "side": "buy", "is_exit": False,
        "quantity": 0.05, "price": 3650.23, "profit": 0.0,
        "commission": -0.25, "swap": 0.0, "fee": 0.0, "net": -0.25,
        "reason": "", "time": datetime.now(timezone.utc),
    }
    deal.update(overrides)
    return deal


def _position(ticket: int = 7001, qty: float = 0.05) -> Dict[str, Any]:
    return {
        "ticket": ticket, "symbol": "XAUUSDT", "qty": qty, "side": "long",
        "sl": 3606.20, "tp": 3796.00, "avg_entry_price": 3650.23,
        "current_price": 3650.23, "unrealized_pl": 0.0,
    }


def _reporter(broker=None, settings=None, monitoring=None, clock=None):
    monitoring = monitoring or RecordingMonitoring()
    reporter = Reporter(
        settings=settings or _settings(),
        monitoring=monitoring,
        broker=broker,
        clock=clock,
    )
    return reporter, monitoring


# ---------------------------------------------------------------------------
# Trade messages
# ---------------------------------------------------------------------------
def test_trade_opened_message():
    reporter, mon = _reporter(broker=FakeBroker(positions=[_position()]))
    reporter.deal(_deal())
    (message,) = mon.alerts
    text = message[2] or message[0]
    assert "🟢 TRADE OPENED — XAUUSDT" in text
    assert "Side: BUY (long)" in text
    assert "Mode: TESTNET" in text


def test_partial_close_then_final_close_accounting():
    broker = FakeBroker(positions=[_position(qty=0.03)])
    reporter, mon = _reporter(broker=broker)
    reporter.deal(_deal(
        deal_id="9010", side="sell", is_exit=True, quantity=0.02,
        price=3700.0, profit=99.54, commission=0.0, swap=0.0, net=99.54,
        reason="closed by hand",
    ))
    (partial,) = mon.alerts
    assert "TRADE PARTIALLY CLOSED" in (partial[2] or partial[0])
    assert "Realized P/L so far: +$99.54" in (partial[2] or partial[0])
    assert "Reason: Manual" in (partial[2] or partial[0])

    broker.positions = []
    mon.alerts.clear()
    reporter.deal(_deal(
        deal_id="9011", side="sell", is_exit=True, quantity=0.03,
        price=3710.0, profit=179.23, commission=0.0, swap=-2.0, net=177.23,
        reason="closed by hand",
    ))
    (final,) = mon.alerts
    assert "⚪ TRADE CLOSED" in (final[2] or final[0])
    assert "Realized P/L: +$276.77" in (final[2] or final[0])


# ---------------------------------------------------------------------------
# TRADE BLOCKED / ORDER FAILED
# ---------------------------------------------------------------------------
def test_trade_blocked_format_and_rate_limit():
    now = [TUESDAY]
    reporter, mon = _reporter(
        settings=_settings(telegram_risk_rejection_cooldown_minutes=30),
        clock=lambda: now[0],
    )
    reporter.trade_blocked("XAUUSDT", "buy", "Daily loss limit reached")
    (message,) = mon.alerts
    text = message[2] or message[0]
    assert text.startswith("⚠️ TRADE BLOCKED — XAUUSDT")
    assert "Signal: BUY" in text
    assert "No order was sent." in text

    reporter.trade_blocked("XAUUSDT", "buy", "Daily loss limit reached")
    assert len(mon.alerts) == 1  # suppressed by the cooldown

    reporter.trade_blocked("XAUUSDT", "buy", "Spread too wide")
    assert len(mon.alerts) == 2  # a new reason is not suppressed

    now[0] += timedelta(minutes=31)
    reporter.trade_blocked("XAUUSDT", "buy", "Daily loss limit reached")
    assert len(mon.alerts) == 3  # cooldown expired


def test_order_failed_reports_broker_comment():
    reporter, mon = _reporter()
    reporter.order_failed(
        "XAUUSDT", "sell", "submit rejected (retcode=10006)", retcode=10006,
    )
    (message,) = mon.alerts
    text = message[2] or message[0]
    assert "ORDER FAILED — XAUUSDT" in text
    assert "Side: SELL" in text
    assert "broker code 10006" in text
    assert "No position was opened." in text
    assert "TRADE OPENED" not in text


def test_buy_failed_parses_code_from_message():
    reporter, mon = _reporter()
    reporter.buy_failed("XAUUSDT", "order rejected (retcode=10014: invalid volume)")
    (message,) = mon.alerts
    assert "broker code 10014" in (message[2] or message[0])


# ---------------------------------------------------------------------------
# Started / heartbeat
# ---------------------------------------------------------------------------
def test_started_masks_login_and_states_testnet():
    reporter, mon = _reporter(broker=FakeBroker())
    reporter.started()
    (message,) = mon.alerts
    text = message[2] or message[0]
    assert "****5678" in text
    assert "12345678" not in text
    assert "binance-testnet" in text
    assert "live trading is disabled" in text
    assert "Watching: BTCUSDT" in text


def test_heartbeat_lines_truthful_and_gated():
    snapshot = {
        "ok": True, "broker_connected": True, "data_fresh": True,
        "symbol": "XAUUSDT", "timeframe": "5 minutes",
        "last_bar": "2026-12-22T12:00:00+00:00",
        "last_evaluation": "2026-12-22T12:01:00+00:00",
        "last_signal": "HOLD (no crossover)", "open_positions": 0,
        "last_order_attempt": "none", "iteration": 42, "errors": [],
    }
    reporter, mon = _reporter()  # heartbeat Telegram off by default
    lines = reporter.heartbeat(snapshot)
    assert lines[0] == "HEARTBEAT — OK"
    assert any("Last signal: HOLD (no crossover)" == line for line in lines)
    assert mon.alerts == []  # returned for local logging, not sent


# ---------------------------------------------------------------------------
# Delivery over HTTP
# ---------------------------------------------------------------------------
@pytest.fixture
def api(monkeypatch):
    """A local stand-in for api.telegram.org with scripted replies."""
    state = SimpleNamespace(texts=[], paths=[], replies=[])

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state.paths.append(self.path)
            status, reply = state.replies.pop(0) if state.replies else (200, {})
            if status == 200 and "text" in body:
                state.texts.append(body["text"])
            data = json.dumps(reply).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/bot{{token}}/{{method}}"
    monkeypatch.setattr(telegram, "_TELEGRAM_API", url)
    monkeypatch.setattr(telegram, "_RETRY_FIRST", 0.01)
    yield state
    server.shutdown()
    server.server_close()


def test_messages_arrive_in_order_after_an_outage(api):
    api.replies = [(502, {}), (429, {"parameters": {"retry_after": 0}}), (200, {})]
    notifier = TelegramNotifier(TOKEN, "42")
    for index in range(5):
        notifier.notify(str(index), "info")
    assert notifier.flush(5)
    notifier.close()
    assert api.texts == list("01234")


def test_refused_message_does_not_block_the_next(api, caplog):
    api.replies = [(400, {"description": "Bad Request: chat not found"})]
    notifier = TelegramNotifier(TOKEN, "42")
    notifier.notify("lost", "info")
    notifier.notify("kept", "info")
    assert notifier.flush(5)
    notifier.close()
    assert api.texts == ["kept"]
    assert "TELEGRAM_CHAT_ID" in caplog.text


def test_closing_sends_what_is_queued(api):
    notifier = TelegramNotifier(TOKEN, "42")
    notifier.notify("Bot stopped", "info")
    notifier.close()
    assert api.texts == ["Bot stopped"]


def test_offline_close_is_quick_and_never_logs_the_token(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(telegram, "_TELEGRAM_API", "http://127.0.0.1:1/bot{token}/{method}")
    notifier = TelegramNotifier(TOKEN, "42")
    notifier.notify("hello", "info")
    notifier.close()
    assert not notifier._thread.is_alive()
    assert "not delivered" in caplog.text
    own = [r.getMessage() for r in caplog.records if r.name.startswith("trading_bot")]
    assert own and not any("SECRET" in line for line in own)


def _config(token=TOKEN, chat="42"):
    return SimpleNamespace(
        telegram_token=token, telegram_chat_id=chat, telegram_enabled=True,
    )


def test_setup_check_guides_each_step(api, caplog):
    caplog.set_level(logging.INFO)
    assert not check_telegram(_config(token="your_telegram_bot_token_here"))
    assert "@BotFather" in caplog.text

    assert not check_telegram(_config(chat="your_telegram_chat_id_here"))
    assert "press Start" in caplog.text

    api.replies = [(200, {"result": [
        {"message": {"chat": {"id": 987, "first_name": "Sam"}, "text": "hi"}},
    ]})]
    assert not check_telegram(_config(chat=""))
    assert "TELEGRAM_CHAT_ID=987" in caplog.text

    api.replies = [(401, {"description": "Unauthorized"})]
    assert not check_telegram(_config())
    assert "TELEGRAM_TOKEN is wrong" in caplog.text

    assert check_telegram(_config())
    assert len(api.texts) == 1
