"""Unit tests for the MetaTrader5 broker adapter (DEMO accounts only).

No live MT5 terminal or credentials are used; the ``mt5`` module is mocked with
real MT5 constants plus mock functions. The DEMO-only guard
(``account_info().trade_mode == ACCOUNT_TRADE_MODE_DEMO``) is covered before
any order is sent.
"""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

import MetaTrader5 as mt5  # pyright: ignore[reportMissingImports]  # noqa: N813
import pytest

from trading_bot.broker.mt5_adapter import Mt5BrokerAdapter
from trading_bot.config.settings import Settings
from trading_bot.exceptions import OrderRejectedError


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------
def _make_settings(**overrides):
    data = dict(
        mt5_login=123456,
        mt5_password="pw",
        mt5_server="MetaQuotes-Demo",
        mt5_demo_only=True,
        mt5_symbol="XAUUSD",
        mt5_deviation=10,
        mt5_timeout_ms=60000,
        mt5_server_utc_offset=0,
    )
    data.update(overrides)
    return Settings(**data)


def _build_fake_mt(*, initialize_return=True):
    """Build a fake ``mt5`` module carrying real constants and mock functions."""
    fake = SimpleNamespace(
        ACCOUNT_TRADE_MODE_DEMO=mt5.ACCOUNT_TRADE_MODE_DEMO,
        ACCOUNT_TRADE_MODE_REAL=mt5.ACCOUNT_TRADE_MODE_REAL,
        POSITION_TYPE_BUY=mt5.POSITION_TYPE_BUY,
        POSITION_TYPE_SELL=mt5.POSITION_TYPE_SELL,
        ORDER_TYPE_BUY=mt5.ORDER_TYPE_BUY,
        ORDER_TYPE_SELL=mt5.ORDER_TYPE_SELL,
        ORDER_TYPE_BUY_LIMIT=mt5.ORDER_TYPE_BUY_LIMIT,
        ORDER_TYPE_SELL_LIMIT=mt5.ORDER_TYPE_SELL_LIMIT,
        ORDER_TYPE_BUY_STOP=mt5.ORDER_TYPE_BUY_STOP,
        ORDER_TYPE_SELL_STOP=mt5.ORDER_TYPE_SELL_STOP,
        TRADE_ACTION_DEAL=mt5.TRADE_ACTION_DEAL,
        TRADE_ACTION_PENDING=mt5.TRADE_ACTION_PENDING,
        TRADE_ACTION_REMOVE=mt5.TRADE_ACTION_REMOVE,
        TRADE_ACTION_MODIFY=mt5.TRADE_ACTION_MODIFY,
        TRADE_RETCODE_DONE=mt5.TRADE_RETCODE_DONE,
        TRADE_RETCODE_DONE_PARTIAL=mt5.TRADE_RETCODE_DONE_PARTIAL,
        TRADE_RETCODE_PLACED=mt5.TRADE_RETCODE_PLACED,
        TRADE_RETCODE_REJECT=mt5.TRADE_RETCODE_REJECT,
        ORDER_STATE_FILLED=mt5.ORDER_STATE_FILLED,
        ORDER_STATE_CANCELED=mt5.ORDER_STATE_CANCELED,
        ORDER_STATE_REJECTED=mt5.ORDER_STATE_REJECTED,
        ORDER_STATE_EXPIRED=mt5.ORDER_STATE_EXPIRED,
        ORDER_STATE_STARTED=mt5.ORDER_STATE_STARTED,
        ORDER_STATE_PLACED=mt5.ORDER_STATE_PLACED,
        ORDER_STATE_PARTIAL=mt5.ORDER_STATE_PARTIAL,
        ORDER_TIME_GTC=mt5.ORDER_TIME_GTC,
        ORDER_FILLING_RETURN=mt5.ORDER_FILLING_RETURN,
        ORDER_FILLING_FOK=mt5.ORDER_FILLING_FOK,
        ORDER_FILLING_IOC=mt5.ORDER_FILLING_IOC,
        initialize=Mock(return_value=initialize_return),
        terminal_info=Mock(),
        account_info=Mock(),
        symbol_select=Mock(return_value=True),
        symbol_info=Mock(return_value=SimpleNamespace(
            trade_contract_size=100.0, currency_profit="USD", volume_min=0.01,
            volume_step=0.01, volume_max=100.0, digits=2, point=0.01,
            spread=23, filling_mode=3,
        )),
        positions_get=Mock(return_value=()),
        orders_get=Mock(),
        symbol_info_tick=Mock(),
        order_send=Mock(),
        last_error=Mock(return_value=(10031, "no connection")),
    )
    return fake


def _account(trade_mode=mt5.ACCOUNT_TRADE_MODE_DEMO, login=123456, equity=10000.0, balance=10000.0, margin_free=5000.0):
    return SimpleNamespace(
        login=login,
        trade_mode=trade_mode,
        currency="USD",
        balance=balance,
        equity=equity,
        margin_free=margin_free,
        margin=1000.0,
        margin_level=1000.0,
        margin_maintenance=0.0,
        assets=0.0,
        liabilities=0.0,
        net=equity,
        trade_allowed=True,
        trade_expert=True,
        limit_orders=0,
    )


def _position(ticket=1, symbol="XAUUSD", position_type=mt5.POSITION_TYPE_BUY, volume=0.1, price_open=2000.0, price_current=2010.0):
    return SimpleNamespace(
        ticket=ticket,
        symbol=symbol,
        type=position_type,
        volume=volume,
        price_open=price_open,
        price_current=price_current,
        sl=1990.0,
        tp=2020.0,
        profit=10.0,
        swap=0.0,
        magic=123456,
        identifier=0,
        reason=0,
        time=int(datetime.now(timezone.utc).timestamp()),
        time_update=int(datetime.now(timezone.utc).timestamp()),
        comment="tb",
        external_id="",
    )


def _order(ticket=10, symbol="XAUUSD", order_type=mt5.ORDER_TYPE_BUY, state=mt5.ORDER_STATE_FILLED, volume=0.1, price_open=2000.0):
    return SimpleNamespace(
        ticket=ticket,
        symbol=symbol,
        type=order_type,
        state=state,
        volume=volume,
        price_open=price_open,
        sl=1990.0,
        tp=2020.0,
        time_setup=int(datetime.now(timezone.utc).timestamp()),
        time_expiration=0,
        comment="tb",
        magic=123456,
    )


def _tick(bid=1999.5, ask=2000.5):
    return SimpleNamespace(bid=bid, ask=ask)


def _order_send_result(retcode=mt5.TRADE_RETCODE_DONE, order=100, deal=200, volume=0.1, price=2000.5):
    return SimpleNamespace(retcode=retcode, order=order, deal=deal, volume=volume, price=price, comment="tb", request_id=1)


def _enter_demo(fake):
    """Configure the fake mt5 for a DEMO account and successful initialize."""
    fake.initialize.return_value = True
    fake.account_info.return_value = _account(trade_mode=mt5.ACCOUNT_TRADE_MODE_DEMO)


def _enter_live(fake):
    """Configure the fake mt5 for a LIVE (non-DEMO) account."""
    fake.initialize.return_value = True
    fake.account_info.return_value = _account(trade_mode=mt5.ACCOUNT_TRADE_MODE_REAL)


# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------
def test_constructor_requires_demo_only():
    fake = _build_fake_mt()
    with patch("trading_bot.broker.mt5_adapter.mt5", new=fake):
        with pytest.raises(ValueError, match="DEMO accounts only"):
            Mt5BrokerAdapter(_make_settings(mt5_demo_only=False))


def test_constructor_requires_credentials():
    fake = _build_fake_mt()
    with patch("trading_bot.broker.mt5_adapter.mt5", new=fake):
        with pytest.raises(ValueError, match="MT5_LOGIN"):
            Mt5BrokerAdapter(_make_settings(mt5_login=0, mt5_password="", mt5_server=""))


def test_constructor_calls_initialize_with_credentials():
    fake = _build_fake_mt()
    with patch("trading_bot.broker.mt5_adapter.mt5", new=fake):
        Mt5BrokerAdapter(_make_settings())
        fake.initialize.assert_called_once_with(
            login=123456, password="pw", server="MetaQuotes-Demo",
            timeout=60000,
        )


def test_constructor_initialize_failure_raises():
    fake = _build_fake_mt(initialize_return=False)
    with patch("trading_bot.broker.mt5_adapter.mt5", new=fake):
        with pytest.raises(Exception, match="MT5 initialize failed"):
            Mt5BrokerAdapter(_make_settings())


# ---------------------------------------------------------------------------
# Connection / account
# ---------------------------------------------------------------------------
def test_is_connected_true_when_terminal_info_present():
    fake = _build_fake_mt()
    fake.terminal_info.return_value = SimpleNamespace()
    with patch("trading_bot.broker.mt5_adapter.mt5", new=fake):
        adapter = Mt5BrokerAdapter(_make_settings())
        assert adapter.is_connected() is True


def test_is_connected_false_when_terminal_info_none():
    fake = _build_fake_mt()
    fake.terminal_info.return_value = None
    with patch("trading_bot.broker.mt5_adapter.mt5", new=fake):
        adapter = Mt5BrokerAdapter(_make_settings())
        assert adapter.is_connected() is False


def test_get_account_normalizes_demo_account():
    fake = _build_fake_mt()
    _enter_demo(fake)
    with patch("trading_bot.broker.mt5_adapter.mt5", new=fake):
        adapter = Mt5BrokerAdapter(_make_settings())
        acct = adapter.get_account()
        assert acct is not None
        assert acct["account_id"] == "123456"
        assert acct["trade_mode"] == mt5.ACCOUNT_TRADE_MODE_DEMO
        assert acct["trade_mode_demo"] is True
        assert acct["status"] == "demo"
        assert acct["currency"] == "USD"
        assert acct["equity"] == 10000.0
        assert acct["balance"] == 10000.0


def test_get_account_none_when_no_info():
    fake = _build_fake_mt()
    fake.account_info.return_value = None
    with patch("trading_bot.broker.mt5_adapter.mt5", new=fake):
        adapter = Mt5BrokerAdapter(_make_settings())
        assert adapter.get_account() is None


# ---------------------------------------------------------------------------
# Positions / orders
# ---------------------------------------------------------------------------
def test_get_positions_normalizes():
    fake = _build_fake_mt()
    _enter_demo(fake)
    fake.positions_get.return_value = (_position(),)
    with patch("trading_bot.broker.mt5_adapter.mt5", new=fake):
        adapter = Mt5BrokerAdapter(_make_settings())
        positions = adapter.get_positions()
        assert len(positions) == 1
        assert positions[0]["symbol"] == "XAUUSD"
        assert positions[0]["side"] == "long"
        assert positions[0]["qty"] == 0.1
        fake.positions_get.assert_called_once_with(symbol="XAUUSD")


def test_get_position_by_symbol():
    fake = _build_fake_mt()
    _enter_demo(fake)
    fake.positions_get.return_value = (_position(),)
    with patch("trading_bot.broker.mt5_adapter.mt5", new=fake):
        adapter = Mt5BrokerAdapter(_make_settings())
        pos = adapter.get_position("xauusd")
        assert pos is not None
        assert pos["symbol"] == "XAUUSD"


def test_get_position_none_when_flat():
    fake = _build_fake_mt()
    _enter_demo(fake)
    fake.positions_get.return_value = ()
    with patch("trading_bot.broker.mt5_adapter.mt5", new=fake):
        adapter = Mt5BrokerAdapter(_make_settings())
        assert adapter.get_position("XAUUSD") is None


def test_get_orders_normalizes():
    fake = _build_fake_mt()
    _enter_demo(fake)
    fake.orders_get.return_value = (_order(state=mt5.ORDER_STATE_FILLED),)
    with patch("trading_bot.broker.mt5_adapter.mt5", new=fake):
        adapter = Mt5BrokerAdapter(_make_settings())
        orders = adapter.get_orders()
        assert len(orders) == 1
        assert orders[0]["order_id"] == "10"
        assert orders[0]["side"] == "buy"
        assert orders[0]["status"] == "filled"
        assert orders[0]["is_filled"] is True


# ---------------------------------------------------------------------------
# DEMO guard before sending orders
# ---------------------------------------------------------------------------
def test_submit_order_refuses_live_account():
    fake = _build_fake_mt()
    _enter_live(fake)
    with patch("trading_bot.broker.mt5_adapter.mt5", new=fake):
        adapter = Mt5BrokerAdapter(_make_settings())
        with pytest.raises(OrderRejectedError, match="not ACCOUNT_TRADE_MODE_DEMO"):
            adapter.submit_order({"symbol": "XAUUSD", "side": "buy", "quantity": 0.1})
        fake.order_send.assert_not_called()


def test_submit_market_buy_sends_when_demo():
    fake = _build_fake_mt()
    _enter_demo(fake)
    fake.symbol_info_tick.return_value = _tick()
    fake.order_send.return_value = _order_send_result()
    with patch("trading_bot.broker.mt5_adapter.mt5", new=fake):
        adapter = Mt5BrokerAdapter(_make_settings())
        result = adapter.submit_market_order("XAUUSD", 0.1, "buy")
        assert result is not None
        assert result["symbol"] == "XAUUSD"
        assert result["side"] == "buy"
        assert result["qty"] == 0.1
        assert result["is_filled"] is True
        fake.order_send.assert_called_once()
        req = fake.order_send.call_args.args[0]
        assert req["action"] == mt5.TRADE_ACTION_DEAL
        assert req["symbol"] == "XAUUSD"
        assert req["type"] == mt5.ORDER_TYPE_BUY
        assert req["volume"] == 0.1


def test_submit_market_sell_sends_when_demo():
    fake = _build_fake_mt()
    _enter_demo(fake)
    fake.symbol_info_tick.return_value = _tick()
    fake.order_send.return_value = _order_send_result()
    with patch("trading_bot.broker.mt5_adapter.mt5", new=fake):
        adapter = Mt5BrokerAdapter(_make_settings())
        result = adapter.submit_market_order("XAUUSD", 0.1, "sell")
        assert result["side"] == "sell"
        req = fake.order_send.call_args.args[0]
        assert req["type"] == mt5.ORDER_TYPE_SELL


def test_submit_order_routes_to_market_when_demo():
    fake = _build_fake_mt()
    _enter_demo(fake)
    fake.symbol_info_tick.return_value = _tick()
    fake.order_send.return_value = _order_send_result()
    with patch("trading_bot.broker.mt5_adapter.mt5", new=fake):
        adapter = Mt5BrokerAdapter(_make_settings())
        result = adapter.submit_order({"symbol": "XAUUSD", "side": "buy", "quantity": 0.1})
        assert result["is_filled"] is True
        fake.order_send.assert_called_once()


def test_submit_order_rejected_retcode_raises():
    fake = _build_fake_mt()
    _enter_demo(fake)
    fake.symbol_info_tick.return_value = _tick()
    fake.order_send.return_value = _order_send_result(retcode=mt5.TRADE_RETCODE_REJECT)
    with patch("trading_bot.broker.mt5_adapter.mt5", new=fake):
        adapter = Mt5BrokerAdapter(_make_settings())
        with pytest.raises(OrderRejectedError, match="rejected"):
            adapter.submit_market_order("XAUUSD", 0.1, "buy")


def test_submit_order_attaches_stop_and_limit_when_demo():
    fake = _build_fake_mt()
    _enter_demo(fake)
    fake.order_send.return_value = _order_send_result()
    fake.symbol_info_tick.return_value = _tick()
    with patch("trading_bot.broker.mt5_adapter.mt5", new=fake):
        adapter = Mt5BrokerAdapter(_make_settings())
        result = adapter.submit_order({
            "symbol": "XAUUSD", "side": "buy", "qty": 0.1, "order_type": "market",
            "stop_price": 1975.0, "limit_price": 2010.0,
        })
        assert result is not None
        req = fake.order_send.call_args.args[0]
        assert req["action"] == mt5.TRADE_ACTION_DEAL
        assert req["sl"] == 1975.0
        assert req["tp"] == 2010.0


def test_cancel_order_refuses_live_account():
    fake = _build_fake_mt()
    _enter_live(fake)
    with patch("trading_bot.broker.mt5_adapter.mt5", new=fake):
        adapter = Mt5BrokerAdapter(_make_settings())
        with pytest.raises(OrderRejectedError):
            adapter.cancel_order(10)
        fake.order_send.assert_not_called()


def test_cancel_order_sends_when_demo():
    fake = _build_fake_mt()
    _enter_demo(fake)
    fake.order_send.return_value = _order_send_result(retcode=mt5.TRADE_RETCODE_DONE)
    with patch("trading_bot.broker.mt5_adapter.mt5", new=fake):
        adapter = Mt5BrokerAdapter(_make_settings())
        assert adapter.cancel_order(10) is True
        fake.order_send.assert_called_once_with(
            {"action": mt5.TRADE_ACTION_REMOVE, "order": 10}
        )


def test_submit_closing_order_refuses_live_account():
    fake = _build_fake_mt()
    _enter_live(fake)
    fake.positions_get.return_value = (_position(),)
    with patch("trading_bot.broker.mt5_adapter.mt5", new=fake):
        adapter = Mt5BrokerAdapter(_make_settings())
        with pytest.raises(OrderRejectedError):
            adapter.submit_order({
                "symbol": "XAUUSD", "side": "sell", "qty": 0.1,
                "order_type": "market", "position": 10,
            })
        fake.order_send.assert_not_called()
