"""Market routing must fail closed for instruments without an adapter."""
import pytest

from trading_bot.config.settings import Settings
from trading_bot.engine import TradingEngine
from trading_bot.exceptions import ConfigurationError
from trading_bot.markets import market_route, requires_external_broker
from trading_bot.state import AppState


def test_requested_markets_are_classified_without_symbol_aliasing():
    assert market_route("btcusdt").venue == "Binance USD-M Futures testnet"
    assert market_route("EURUSD").asset_class == "forex"
    assert market_route("XAUUSD").asset_class == "precious_metal_cfd"
    assert market_route("XAUUSDT") is None


def test_fx_and_gold_cfd_require_external_broker():
    assert requires_external_broker(["BTCUSDT", "EURUSD", "XAUUSD"]) == [
        "EURUSD", "XAUUSD"
    ]


@pytest.mark.parametrize("symbol", ["EURUSD", "XAUUSD"])
def test_engine_refuses_to_route_non_binance_markets_to_binance(symbol):
    engine = TradingEngine(
        settings=Settings(watchlist=[symbol]),
        state=AppState(),
    )
    with pytest.raises(ConfigurationError, match="require a separate MT5/CFD broker"):
        engine.validate()
