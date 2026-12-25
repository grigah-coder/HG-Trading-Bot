"""Exchange-hosted Binance USD-M Futures protective-order tests."""
from trading_bot.broker.binance_adapter import BinanceBrokerAdapter
from trading_bot.exceptions import OrderRejectedError


class AlgoClient:
    precisionMode = 4  # noqa: N815

    def __init__(self, *, hedge=False, fail_target=False):
        self.positions = []
        self.open_algo = []
        self.calls = []
        self.hedge = hedge
        self.fail_target = fail_target
        self.next_id = 100

    def load_markets(self):
        return {}

    def fapiPrivateGetPositionSideDual(self, params):  # noqa: N802
        return {"dualSidePosition": self.hedge}

    def fetch_positions(self):
        return list(self.positions)

    def fetch_open_orders(self):
        return []

    def amount_to_precision(self, symbol, amount):
        return str(amount)

    def price_to_precision(self, symbol, price):
        return str(price)

    def create_order(self, symbol, kind, side, qty, price=None, params=None):
        params = params or {}
        self.calls.append((symbol, kind, side, qty, dict(params)))
        if kind == "market" and not params.get("reduceOnly"):
            self.positions = [{
                "symbol": "BTC/USDT:USDT",
                "side": "long" if side == "buy" else "short",
                "contracts": qty,
                "entryPrice": 100,
                "markPrice": 100,
                "unrealizedPnl": 0,
                "leverage": 1,
            }]
            return {
                "id": "entry-1", "symbol": symbol, "side": side,
                "amount": qty, "filled": qty, "average": 100,
                "status": "closed", "clientOrderId": params.get("newClientOrderId"),
            }
        if kind == "market" and params.get("reduceOnly"):
            self.positions = []
            return {
                "id": "emergency-close", "symbol": symbol, "side": side,
                "amount": qty, "filled": qty, "average": 100, "status": "closed",
            }
        raise AssertionError("unexpected order")

    def fapiPrivatePostAlgoOrder(self, params):  # noqa: N802
        if self.fail_target and params["type"] == "TAKE_PROFIT_MARKET":
            raise RuntimeError("test target failure")
        self.next_id += 1
        row = {
            **params,
            "algoId": self.next_id,
            "algoStatus": "NEW",
            "orderType": params["type"],
            "reduceOnly": params["reduceOnly"],
        }
        self.open_algo.append(row)
        return row

    def fapiPrivateGetOpenAlgoOrders(self, params):  # noqa: N802
        return list(self.open_algo)

    def fapiPrivateDeleteAlgoOrder(self, params):  # noqa: N802
        self.open_algo = [
            row for row in self.open_algo
            if str(row["algoId"]) != str(params["algoId"])
        ]
        return {"code": 200}


def _adapter(client):
    return BinanceBrokerAdapter(
        api_key="demo", secret="demo", testnet=True,
        symbol="BTCUSDT", futures=True, client=client,
    )


def test_entry_installs_and_verifies_exchange_stop_and_target():
    client = AlgoClient()
    broker = _adapter(client)
    result = broker.submit_market_order(
        symbol="BTCUSDT", side="buy", qty=0.01,
        client_order_id="entry-demo-1", stop_price=95, limit_price=110,
    )
    assert result["protection_verified"] is True
    assert len(client.open_algo) == 2
    assert {row["type"] for row in client.open_algo} == {
        "STOP_MARKET", "TAKE_PROFIT_MARKET",
    }
    assert all(row["reduceOnly"] == "true" for row in client.open_algo)
    assert all(row["workingType"] == "MARK_PRICE" for row in client.open_algo)
    assert client.calls[0][4]["newOrderRespType"] == "RESULT"


def test_hedge_mode_blocks_entry_before_market_order():
    client = AlgoClient(hedge=True)
    broker = _adapter(client)
    try:
        broker.submit_market_order(
            symbol="BTCUSDT", side="buy", qty=0.01,
            stop_price=95, limit_price=110,
        )
    except OrderRejectedError as exc:
        assert "One-way Mode" in str(exc)
    else:
        raise AssertionError("hedge mode must reject entries")
    assert client.calls == []


def test_protection_failure_attempts_emergency_reduce_only_close():
    client = AlgoClient(fail_target=True)
    broker = _adapter(client)
    try:
        broker.submit_market_order(
            symbol="BTCUSDT", side="buy", qty=0.01,
            stop_price=95, limit_price=110,
        )
    except OrderRejectedError as exc:
        assert "emergency close confirmed" in str(exc)
    else:
        raise AssertionError("incomplete bracket must reject the entry")
    assert client.positions == []
    assert client.open_algo == []
    assert any(call[4].get("reduceOnly") is True for call in client.calls)


def test_restart_reconciliation_does_not_close_unrecognized_manual_position():
    client = AlgoClient()
    client.positions = [{
        "symbol": "BTC/USDT:USDT", "side": "long", "contracts": 0.01,
        "entryPrice": 100, "markPrice": 100, "unrealizedPnl": 0, "leverage": 1,
    }]
    broker = _adapter(client)
    positions = broker.get_positions()
    assert positions and len(positions) == 1
    assert broker.reconcile_protection(positions) is False
    # No bot-tagged algo order means ownership is unknown; do not close a
    # possible manual position. The engine still trips its entry circuit breaker.
    assert len(client.positions) == 1
    assert client.calls == []


def test_restart_reconciliation_closes_bot_position_with_missing_protection_leg():
    client = AlgoClient()
    client.positions = [{
        "symbol": "BTC/USDT:USDT", "side": "long", "contracts": 0.01,
        "entryPrice": 100, "markPrice": 100, "unrealizedPnl": 0, "leverage": 1,
    }]
    client.open_algo = [{
        "algoId": 1, "symbol": "BTCUSDT", "clientAlgoId": "hgtb-existing-sl",
        "algoStatus": "NEW", "orderType": "STOP_MARKET", "side": "SELL",
        "quantity": "0.01", "reduceOnly": True,
    }]
    broker = _adapter(client)
    positions = broker.get_positions()
    assert positions and len(positions) == 1
    assert broker.reconcile_protection(positions) is False
    assert client.positions == []
    assert client.open_algo == []
    assert any(call[4].get("reduceOnly") is True for call in client.calls)


def test_reconciliation_accepts_matching_stop_and_target():
    client = AlgoClient()
    broker = _adapter(client)
    client.open_algo = [
        {
            "algoId": 1, "symbol": "BTCUSDT", "clientAlgoId": "hgtb-test-sl",
            "algoStatus": "NEW", "algoType": "CONDITIONAL",
            "orderType": "STOP_MARKET", "side": "SELL",
            "quantity": "0.01", "triggerPrice": "95",
            "workingType": "MARK_PRICE", "positionSide": "BOTH",
            "reduceOnly": True, "closePosition": False,
        },
        {
            "algoId": 2, "symbol": "BTCUSDT", "clientAlgoId": "hgtb-test-tp",
            "algoStatus": "NEW", "algoType": "CONDITIONAL",
            "orderType": "TAKE_PROFIT_MARKET", "side": "SELL",
            "quantity": "0.01", "triggerPrice": "110",
            "workingType": "MARK_PRICE", "positionSide": "BOTH",
            "reduceOnly": True, "closePosition": False,
        },
    ]
    positions = [{
        "symbol": "BTCUSDT", "side": "long", "qty": 0.01,
        "entry_price": 100,
    }]
    assert broker.reconcile_protection(positions) is True



def test_supervisor_stop_update_replaces_exchange_stop_without_loosen():
    client = AlgoClient()
    broker = _adapter(client)
    broker.submit_market_order(
        symbol="BTCUSDT", side="buy", qty=0.01,
        stop_price=95, limit_price=110,
    )
    assert broker.update_stop_loss("BTCUSDT", 96) is True
    stops = [row for row in client.open_algo if row["type"] == "STOP_MARKET"]
    targets = [row for row in client.open_algo if row["type"] == "TAKE_PROFIT_MARKET"]
    assert len(stops) == 1 and len(targets) == 1
    assert stops[0]["triggerPrice"] == "96"
    # A lower stop would loosen the long position's protection and is ignored.
    assert broker.update_stop_loss("BTCUSDT", 94) is True
    stops = [row for row in client.open_algo if row["type"] == "STOP_MARKET"]
    assert len(stops) == 1 and stops[0]["triggerPrice"] == "96"
