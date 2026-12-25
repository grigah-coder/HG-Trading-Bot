"""Binance snapshot, sizing and market-data safeguards."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from trading_bot.broker.binance_adapter import BinanceBrokerAdapter
from trading_bot.data.binance_provider import BinanceDataProvider
from trading_bot.engine import TradingEngine
from trading_bot.exceptions import OrderRejectedError, RiskDataUnavailableError
from trading_bot.risk.rules import check_account_tradable
from trading_bot.state import AppState


class Client:
    precisionMode = 4  # noqa: N815 - CCXT's attribute name
    def __init__(self):
        self.positions = []
        self.balance = {"info": {"totalWalletBalance": "1000", "totalUnrealizedProfit": "0", "canTrade": True}, "USDT": {"free": 900}}
        self.market_data = {"active": True, "precision": {"price": 0.01, "amount": 0.001}, "limits": {"amount": {"min": 0.001, "max": 50}}, "contractSize": 1}
        self.calls = []
        self.can_trade = True
    def fapiPrivateGetAccountConfig(self):  # noqa: N802 - CCXT's method name
        return {"canTrade": self.can_trade}
    def load_markets(self):
        return {}
    def fetch_positions(self, *args):
        self.calls.append(args)
        if isinstance(self.positions, Exception):
            raise self.positions
        return self.positions
    def fetch_balance(self):
        return self.balance
    def market(self, symbol):
        return self.market_data
    def create_order(self, *args, **kwargs):
        raise AssertionError("invalid orders must not reach the broker")


def adapter(client):
    return BinanceBrokerAdapter(api_key="test", secret="test", testnet=True, symbol="BTCUSDT", client=client)


def test_client_enables_binance_server_time_adjustment(monkeypatch):
    import trading_bot.broker.binance_adapter as module

    captured = {}

    class DemoClient:
        def enable_demo_trading(self, enabled):
            captured["demo"] = enabled

    def factory(config):
        captured["config"] = config
        return DemoClient()

    monkeypatch.setattr(module, "ccxt", SimpleNamespace(binanceusdm=factory))
    broker = BinanceBrokerAdapter(api_key="test", secret="test", demo_trading=True)
    broker._get_client()

    assert captured["demo"] is True
    assert captured["config"]["options"]["adjustForTimeDifference"] is True
    assert captured["config"]["options"]["recvWindow"] == 10000


def test_broker_unavailable_is_not_an_empty_portfolio():
    client = Client()
    client.positions = RuntimeError("network down")
    assert adapter(client).get_positions() is None


def test_positions_include_all_symbols_and_correct_short_side():
    client = Client()
    client.positions = [
        {"symbol": "BTC/USDT:USDT", "side": "short", "contracts": 0.5, "entryPrice": 100, "markPrice": 90, "unrealizedPnl": 5, "leverage": 1},
        {"symbol": "XAU/USDT:USDT", "side": "long", "contracts": 2, "entryPrice": 100, "markPrice": 101, "unrealizedPnl": 2, "leverage": 1},
    ]
    positions = adapter(client).get_positions()
    assert client.calls == [()]  # no single-symbol filter
    assert [(p["symbol"], p["side"]) for p in positions] == [("BTCUSDT", "short"), ("XAUUSDT", "long")]


def test_ambiguous_or_non_finite_position_fails_closed():
    client = Client()
    client.positions = [{"symbol": "BTC/USDT:USDT", "contracts": 1}]
    assert adapter(client).get_positions() is None
    client.positions = [{"symbol": "BTC/USDT:USDT", "side": "long", "contracts": float("nan")}]
    assert adapter(client).get_positions() is None


def test_get_orders_fetches_managed_symbol_and_normalizes_it():
    class OrdersClient(Client):
        def fetch_open_orders(self, symbol=None):
            # CCXT raises when symbol is omitted; the adapter must scope it.
            if symbol is None:
                raise RuntimeError("symbol required")
            self.calls.append(("fetch_open_orders", symbol))
            return [
                {"id": "1", "symbol": "BTC/USDT:USDT", "side": "buy",
                 "amount": 0.01, "status": "open"},
                {"id": "2", "symbol": "ETH/USDT:USDT", "side": "sell",
                 "amount": 0.1, "status": "open"},
            ]

    client = OrdersClient()
    orders = adapter(client).get_orders()
    assert client.calls == [("fetch_open_orders", "BTCUSDT")]
    assert [order["order_id"] for order in orders] == ["1"]
    assert orders[0]["symbol"] == "BTCUSDT"


def test_account_permissions_are_exposed_to_risk_gate():
    client = Client()
    account = adapter(client).get_account()
    assert check_account_tradable(account)[0]
    client.can_trade = False
    account = adapter(client).get_account()
    assert not check_account_tradable(account)[0]


def test_tick_size_precision_and_unknown_contract_fail_closed():
    client = Client()
    spec = adapter(client).get_instrument("BTCUSDT")
    assert spec.volume_step == pytest.approx(0.001)
    assert spec.digits == 2
    assert spec.round_volume(0.0049) == pytest.approx(0.004)
    client.market_data["precision"] = {}
    with pytest.raises(RiskDataUnavailableError):
        adapter(client).get_instrument("BTCUSDT")


def test_invalid_order_quantity_never_reaches_exchange():
    broker = adapter(Client())
    with pytest.raises(OrderRejectedError):
        broker.submit_order({"side": "buy", "quantity": float("nan")})
    with pytest.raises(OrderRejectedError):
        broker.submit_order({"side": "invalid", "quantity": 1})


def test_engine_preserves_unknown_portfolio_and_does_not_prune():
    engine = object.__new__(TradingEngine)
    engine.broker_adapter = SimpleNamespace(get_positions=lambda: None)
    engine.order_manager = SimpleNamespace(reconcile=Mock())
    engine.database = SimpleNamespace(prune_positions=Mock())
    engine.state = AppState()
    summary = {"errors": []}
    assert engine._fetch_positions(summary) is None
    engine._reconcile(summary)
    engine.order_manager.reconcile.assert_not_called()
    engine.database.prune_positions.assert_not_called()
    assert engine.state.is_data_stale()


def test_provider_only_returns_valid_closed_candles():
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    ts = int(now.timestamp() * 1000)
    class MarketClient:
        def load_markets(self):
            return {}
        def fetch_ohlcv(self, symbol, timeframe, limit):
            self.limit = limit
            return [
                [ts - 900000, 100, 102, 99, 101, 3],
                [ts - 600000, 100, 99, 98, 101, 3],  # invalid high
                [ts - 300000, 101, 103, 100, 102, 4],
                [ts, 102, 104, 101, 103, 5],  # still forming
                [ts + 300000, 103, 105, 102, 104, 6],  # future
            ]
    client = MarketClient()
    provider = BinanceDataProvider("BTCUSDT", timeframe="5m", client=client, clock=lambda: now)
    bars = provider.get_historical_bars("BTCUSDT", 4, "5m")
    assert client.limit == 5
    assert [bar["timestamp"] for bar in bars] == [ts - 900000, ts - 300000]
    assert provider.is_data_fresh("BTCUSDT")


class IncomeClient(Client):
    def __init__(self, rows):
        super().__init__()
        self.income_rows = rows
        self.income_calls = []

    def fapiPrivateGetIncome(self, params):  # noqa: N802 - CCXT's method name
        self.income_calls.append(params.copy())
        matching = [r for r in self.income_rows if params["startTime"] <= r["time"] <= params["endTime"]]
        return matching[:params["limit"]]


def income_row(timestamp, transaction, symbol="BTCUSDT", kind="REALIZED_PNL", value="-1", asset="USDT"):
    return {"time": timestamp, "tranId": transaction, "symbol": symbol, "incomeType": kind, "income": value, "asset": asset}


def test_income_reads_all_symbols_and_splits_full_pages():
    from datetime import timedelta
    now = datetime.now(timezone.utc)
    beginning = int((now - timedelta(minutes=30)).timestamp() * 1000)
    rows = [income_row(beginning + i * 1000, i, "BTCUSDT" if i % 2 else "XAUUSDT") for i in range(1001)]
    # Transaction identifiers can repeat across different income types.
    rows.append(income_row(beginning + 1, 0, kind="COMMISSION", value="-0.1"))
    client = IncomeClient(rows)
    deals = adapter(client).get_deals(now - timedelta(hours=1))
    assert deals is not None and len(deals) == 1002
    assert {d["symbol"] for d in deals} == {"BTCUSDT", "XAUUSDT"}
    assert len({d["deal_id"] for d in deals}) == 1002
    assert len(client.income_calls) > 1
    assert all("symbol" not in call for call in client.income_calls)
    assert all(d["record_type"] == "income" and d["side"] == "" for d in deals)


def test_income_ambiguous_or_truncated_history_blocks_entries():
    from datetime import timedelta
    now = datetime.now(timezone.utc)
    stamp = int((now - timedelta(minutes=1)).timestamp() * 1000)
    # More than a full page at the same millisecond cannot be split safely.
    client = IncomeClient([income_row(stamp, i) for i in range(1000)])
    assert adapter(client).get_deals(now - timedelta(minutes=2)) is None
    # Non-USDT debits cannot be added to a USDT loss budget without conversion.
    client = IncomeClient([income_row(stamp, 1, value="-0.1", asset="BNB")])
    assert adapter(client).get_deals(now - timedelta(minutes=2)) is None
    client = IncomeClient([income_row(stamp, None)])
    assert adapter(client).get_deals(now - timedelta(minutes=2)) is None
    assert adapter(IncomeClient([])).get_deals(now - timedelta(days=90)) is None


def test_negative_nontrade_debits_are_conservatively_counted():
    from datetime import timedelta
    now = datetime.now(timezone.utc)
    stamp = int((now - timedelta(seconds=10)).timestamp() * 1000)
    client = IncomeClient([income_row(stamp, 1, symbol="", kind="TRANSFER", value="-2")])
    deals = adapter(client).get_deals(now - timedelta(minutes=1))
    assert deals is not None and deals[0]["net"] == -2
    assert deals[0]["symbol"] == "ACCOUNT"


def test_missing_quantity_and_hedge_mode_are_not_reported_as_flat():
    client = Client()
    client.positions = [{"symbol": "BTC/USDT:USDT", "side": "long"}]
    assert adapter(client).get_positions() is None
    client.positions = [
        {"symbol": "BTC/USDT:USDT", "side": "long", "contracts": 1},
        {"symbol": "BTC/USDT:USDT", "side": "short", "contracts": 1},
    ]
    assert adapter(client).get_positions() is None


def test_entries_fail_closed_but_reduce_only_exit_remains_available():
    from trading_bot.order.manager import OrderManager
    class CloseClient(Client):
        def create_order(self, symbol, kind, side, qty, price=None, params=None):
            self.order_call = (symbol, kind, side, qty, params)
            self.positions = []
            return {"id": "close-1", "symbol": symbol, "side": side, "amount": qty, "status": "closed"}
        def fapiPrivateGetOpenAlgoOrders(self, params):  # noqa: N802
            return []
    client = CloseClient()
    client.positions = [{"symbol": "BTC/USDT:USDT", "side": "short", "contracts": 0.5,
                         "entryPrice": 100, "markPrice": 90, "unrealizedPnl": 5}]
    broker = adapter(client)
    with pytest.raises(OrderRejectedError, match="SL and TP"):
        broker.submit_order({"symbol": "BTCUSDT", "side": "buy", "quantity": 1, "stop_price": 90})
    manager = OrderManager(broker_adapter=broker)
    assert manager.submit({"order_id": "test-entry", "symbol": "BTCUSDT", "side": "buy", "quantity": 1}) is None
    assert "SL and TP" in manager.submission_failure("test-entry")
    position = broker.get_positions()[0]
    assert broker.close_position_ticket(position["ticket"])["order_id"] == "close-1"
    assert client.order_call == ("BTCUSDT", "market", "buy", 0.5, {"reduceOnly": True, "newOrderRespType": "RESULT"})
