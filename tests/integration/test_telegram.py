"""What the user receives on Telegram, from simulated trades to the HTTP call."""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest

from tests.integration.test_mt5_terminal import (  # noqa: F401 - fixtures
    CROSS_DOWN,
    CROSS_UP,
    Bot,
    settings,
    terminal,
)
from trading_bot.monitoring import notifier as telegram
from trading_bot.monitoring.notifier import TelegramNotifier, check_telegram

TOKEN = "123:SECRET"
TUESDAY = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)


class Phone:
    """The messages that arrive, and the time on the bot's clock."""

    def __init__(self, bot, now=None):
        self.bot, self.now, self.inbox = bot, now, []
        bot.parts["monitoring"].notifier = SimpleNamespace(
            notify=lambda message, level: self.inbox.append(message),
        )
        if now:
            bot.engine.reporter._now = lambda: self.now

    def after(self, *closes, **wait):
        """Advance the clock, run one pass, return the new messages."""
        if wait:
            self.now += timedelta(**wait)
        self.inbox.clear()
        self.bot.step(*closes)
        return list(self.inbox)


@pytest.fixture
def bot(settings, terminal):  # noqa: F811
    # Message-format tests: long-only (no flip into a short) and no daily-loss
    # halt noise; position size is risk-based (0.05 lots at these prices).
    long_only = settings.model_copy(
        update={"allow_short": False, "daily_loss_limit_enabled": False}
    )
    return Bot(long_only, terminal)


# ---------------------------------------------------------------------------
# Trades
# ---------------------------------------------------------------------------
def test_buy_message(bot, terminal):  # noqa: F811
    phone = Phone(bot)
    terminal.bid = 3650.0
    signal, message = phone.after(CROSS_UP)
    # The signal is reported as a SIGNAL first — it is not a trade yet.
    assert signal.startswith("📊 SIGNAL — XAUUSD")
    assert "Direction: BUY" in signal
    assert "not an executed trade" in signal
    # The broker-confirmed deal then reports the opened trade (0.05 lots:
    # the $250 daily risk budget over $4,380 risk per lot, floored).
    lines = message.splitlines()
    assert lines[0] == "🟢 TRADE OPENED — XAUUSD"
    assert "Side: BUY (long)" in message
    assert "Volume: 0.05 lots" in message
    assert "Entry: 3,650.23" in message
    assert "Stop-loss: 3,606.20 (about -$220.15)" in message
    assert "Take-profit: 3,796.00 (about +$728.85)" in message
    assert "Mode: DEMO" in message
    assert phone.after(CROSS_UP) == []  # reported once


@pytest.mark.parametrize(("event", "label", "result"), [
    ("stop", "Stop Loss", "-$220.15"),
    ("target", "Take Profit", "+$728.85"),
    ("hand", "Manual", "-$1.15"),
    ("signal", "Signal exit", "-$1.15"),
])
def test_sell_message(bot, terminal, event, label, result):  # noqa: F811
    phone = Phone(bot)
    position = bot.buy()
    if event == "stop":
        terminal.move_price(3600.0)
    elif event == "target":
        terminal.move_price(3800.0)
    elif event == "hand":
        terminal.close_by_hand(position)
    messages = phone.after(*([CROSS_DOWN] if event == "signal" else []))
    closed = next(m for m in messages if "TRADE CLOSED" in m)
    assert "TRADE PARTIALLY CLOSED" not in closed
    assert "⚪ TRADE CLOSED — XAUUSD" in closed
    assert "Entry: 3,650.23" in closed
    assert f"Realized P/L: {result}" in closed
    assert f"Reason: {label}" in closed
    assert "Mode: DEMO" in closed


def test_trades_while_off_are_reported_once(bot, settings, terminal):  # noqa: F811
    bot.buy()
    terminal.move_price(3600.0)
    sent = []
    quiet = settings.model_copy(
        update={"allow_short": False, "daily_loss_limit_enabled": False}
    )
    for _ in range(2):
        restarted = Bot(quiet, terminal)
        sent += [a["message"] for a in restarted.parts["monitoring"].recent_alerts()]
    assert len(sent) == 1
    assert "TRADE CLOSED" in sent[0]


def test_failed_orders(bot, terminal):  # noqa: F811
    phone = Phone(bot)
    terminal.bid, terminal.next_retcode = 3650.0, terminal.TRADE_RETCODE_REJECT
    signal, message = phone.after(CROSS_UP)
    assert signal.startswith("📊 SIGNAL")
    # A rejected order is an ORDER FAILED with the MT5 retcode — never a
    # fake TRADE OPENED.
    assert "ORDER FAILED — XAUUSD" in message
    assert "MT5 retcode: 10006" in message
    assert "No position was opened." in message
    assert "TRADE OPENED" not in message

    terminal._open({"symbol": "XAUUSD", "type": 0, "volume": 0.02,
                    "magic": terminal.login}, 3650.0)
    bot.step()
    sent = []
    for _ in range(3):  # retried on every pass, failure reported once
        terminal.next_retcode = terminal.TRADE_RETCODE_REQUOTE
        sent += phone.after(CROSS_DOWN)
    failed = [m for m in sent if "FAILED; the position is still open" in m]
    assert len(failed) == 1
    assert "SELL XAUUSD FAILED" in failed[0]
    (message,) = phone.after()
    assert "TRADE CLOSED — XAUUSD" in message


def test_skipped_buy_says_why(settings, terminal):  # noqa: F811
    small = settings.model_copy(update={"max_position_notional": 2500.0})
    phone = Phone(Bot(small, terminal))
    terminal.bid = 3650.0
    messages = phone.after(CROSS_UP)
    assert any(m.startswith("📊 SIGNAL") for m in messages)
    blocked = next(m for m in messages if "TRADE BLOCKED" in m)
    assert "Signal: BUY" in blocked
    assert "No order was sent." in blocked


def test_loss_limit_pause_and_resume(settings, terminal, monkeypatch):  # noqa: F811
    bot = Bot(settings.model_copy(update={"allow_short": False}), terminal)
    phone = Phone(bot, TUESDAY)
    risk = bot.parts["risk_engine"]
    risk.record_loss(10_000.0)
    (message,) = phone.after()
    assert "paused" in message and "daily loss limit" in message
    assert phone.after(minutes=30) == []  # not also a "problem"
    monkeypatch.setattr(risk, "_market_today", lambda: "2099-01-01")
    assert phone.after() == ["New buys are allowed again"]


# ---------------------------------------------------------------------------
# Problems
# ---------------------------------------------------------------------------
def test_lost_connection_and_recovery(bot, terminal, monkeypatch):  # noqa: F811
    phone = Phone(bot, TUESDAY)
    adapter = bot.parts["broker_adapter"]
    monkeypatch.setattr(adapter, "ensure_connected", lambda: False)
    assert phone.after() == []
    assert phone.after(minutes=4) == []  # a short dropout is not worth a message
    (message,) = phone.after(minutes=2)
    assert "Problem since 12:00" in message and "not connected" in message
    assert phone.after(minutes=30) == []
    monkeypatch.undo()
    monkeypatch.setattr("trading_bot.broker.mt5_adapter.mt5", terminal)
    monkeypatch.setattr("trading_bot.data.mt5_provider.mt5", terminal)
    (message,) = phone.after(minutes=1)
    assert message.startswith("Working again") and "12:00 to 12:37" in message


def test_old_prices_are_reported_only_after_the_daily_break(bot, terminal):  # noqa: F811
    phone = Phone(bot, TUESDAY)
    terminal.tick_age = 3600
    assert phone.after() == []
    assert phone.after(minutes=65) == []
    assert "no new prices" in phone.after(minutes=15)[0]


def test_weekend_is_quiet(bot, terminal):  # noqa: F811
    phone = Phone(bot, datetime(2026, 12, 25, 22, 5, tzinfo=timezone.utc))
    terminal.tick_age = 3600
    assert [m for _ in range(48) for m in phone.after(hours=1)] == []


# ---------------------------------------------------------------------------
# Daily summary
# ---------------------------------------------------------------------------


def test_daily_summary_adds_up_and_is_sent_once(bot, settings, terminal):  # noqa: F811
    phone = Phone(bot, datetime.now(timezone.utc))
    # Due one minute from now, so the simulated trades fall in its 24 hours.
    due = phone.now + timedelta(minutes=1)
    bot.engine.settings.daily_summary_time = f"{due:%H:%M}"
    bot.engine.reporter._summary_done = None
    bot.buy()
    terminal.move_price(3800.0)
    bot.step()
    terminal.commission_per_lot = 5.0
    terminal._open({"symbol": "XAUUSD", "type": 0, "volume": 0.02, "sl": 1.0, "tp": 9999.0,
                    "magic": terminal.login}, 3800.0)
    terminal.move_price(3700.0)
    terminal._close(terminal.positions[0], 3700.0, magic=terminal.login)
    assert not any("summary" in m for m in phone.after())

    summary = next(m for m in phone.after(minutes=2) if m.startswith("Daily"))
    # 728.85 won (0.05 lots); 200.00 lost plus two commissions of 0.10.
    assert "Result: +$528.65" in summary
    assert "Opened: 2 (BUY 2, SELL 0), closed: 2" in summary
    assert "Gross P/L: +$528.85" in summary
    assert "commission: -$0.20" in summary
    assert "Won: 1, lost: 1" in summary
    assert "Best: +$728.85, worst: -$200.10" in summary
    assert "Daily loss limit:" in summary
    assert "Open positions: none" in summary
    assert "All trades so far: 2 closed, +$528.65" in summary

    assert phone.after(minutes=1) == []
    again = Phone(Bot(bot.engine.settings, terminal), phone.now)
    assert again.after(minutes=1) == []


def test_missed_summary_is_sent_on_the_next_start(bot, settings, terminal):  # noqa: F811
    Phone(bot, TUESDAY).after()  # first run: nothing owed
    restarted = Phone(Bot(settings, terminal), TUESDAY + timedelta(hours=20))
    (message,) = restarted.after()
    assert message.startswith("Daily summary, Tue 22 Dec 2026\n24 hours up to 22:00")


def test_summary_waits_until_mt5_answers(bot, terminal, monkeypatch):  # noqa: F811
    phone = Phone(bot, TUESDAY)
    phone.after()
    adapter = bot.parts["broker_adapter"]
    with monkeypatch.context() as patch:
        patch.setattr(adapter, "is_connected", lambda: False)
        phone.after(hours=11)
        assert not any(m.startswith("Daily") for m in phone.inbox)
    assert any(m.startswith("Daily") for m in phone.after(minutes=5))


def test_no_summary_on_a_weekend_without_trades(bot):
    phone = Phone(bot, datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc))
    phone.after()
    assert phone.after(days=1) == []
    assert len(phone.after(days=1, hours=11)) == 1  # Monday


def test_summary_can_be_turned_off(bot, settings):  # noqa: F811
    bot.engine.settings.daily_summary_time = ""
    phone = Phone(bot, TUESDAY)
    assert phone.after() + phone.after(days=1) == []


# ---------------------------------------------------------------------------
# Start, stop, and safety
# ---------------------------------------------------------------------------
def test_start_and_stop_messages(bot, terminal):  # noqa: F811
    phone = Phone(bot)
    bot.engine.reporter.started()
    bot.engine.reporter.stopped()
    assert "Balance: $100,000.00" in phone.inbox[0]
    assert "No open positions" in phone.inbox[1]
    bot.buy()
    phone.inbox.clear()
    bot.engine.reporter.stopped()
    assert "Still open in MT5: 1" in phone.inbox[0]


def test_a_reporting_bug_never_stops_a_trade(bot, terminal, monkeypatch):  # noqa: F811
    def broken(*_args, **_kwargs):
        raise RuntimeError("bug")

    monkeypatch.setattr(bot.engine.reporter, "_send", broken)
    monkeypatch.setattr(bot.engine.reporter, "_now", broken)
    bot.buy()
    assert bot.step(CROSS_DOWN)["exits"] == 1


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
