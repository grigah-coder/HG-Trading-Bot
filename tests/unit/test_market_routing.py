"""Binance symbol mapping and demo execution gates fail closed."""
import pytest

from trading_bot.config.settings import Settings
from trading_bot.engine import TradingEngine
from trading_bot.exceptions import ConfigurationError
from trading_bot.data.binance_provider import BinanceDataProvider
from trading_bot.markets import market_route, requires_demo_validation
from trading_bot.state import AppState


def test_canonical_symbols_map_to_exact_binance_contract_ids():
    btc = market_route("btcusdt")
    gold = market_route("XAUUSD")
    forex = market_route("EURUSD")

    assert btc is not None and btc.exchange_symbol == "BTCUSDT"
    assert btc.execution_ready is True
    assert gold is not None
    assert (gold.exchange_symbol, gold.settlement_asset) == ("XAUUSDT", "USDT")
    assert gold.execution_ready is False
    assert forex is not None
    assert (forex.exchange_symbol, forex.settlement_asset) == ("EURUSDUSDC", "USDC")
    assert forex.execution_ready is False


def test_exchange_symbol_aliases_resolve_without_symbol_guessing():
    assert market_route("XAUUSDT").symbol == "XAUUSD"
    assert market_route("EURUSDUSDC").symbol == "EURUSD"
    assert market_route("XAUUSD").exchange_symbol != "XAUUSD"


def test_only_verified_demo_contract_is_execution_ready():
    assert requires_demo_validation(["BTCUSDT"]) == []
    assert requires_demo_validation(["BTCUSDT", "EURUSD", "XAUUSD"]) == [
        "EURUSD", "XAUUSD"
    ]


@pytest.mark.parametrize("symbol", ["EURUSD", "XAUUSD", "EURUSDUSDC", "XAUUSDT"])
def test_engine_blocks_unverified_tradfi_demo_contracts(symbol):
    engine = TradingEngine(settings=Settings(watchlist=[symbol]), state=AppState())
    with pytest.raises(ConfigurationError, match="not enabled for Binance Demo"):
        engine.validate()


def test_engine_allows_btc_market_routing_to_reach_credential_validation():
    engine = TradingEngine(settings=Settings(watchlist=["BTCUSDT"]), state=AppState())
    with pytest.raises(ConfigurationError, match="BINANCE_API_KEY"):
        engine.validate()


def test_data_provider_resolves_canonical_names_to_ccxt_market_symbols():
    class MarketClient:
        markets = {
            "XAU/USDT:USDT": {"id": "XAUUSDT", "symbol": "XAU/USDT:USDT"},
            "EUR/USD:USDC": {"id": "EURUSDUSDC", "symbol": "EUR/USD:USDC"},
        }

    provider = BinanceDataProvider("BTCUSDT", client=MarketClient())
    provider._markets_loaded = True

    assert provider._resolve_symbol("XAUUSD") == "XAU/USDT:USDT"
    assert provider._resolve_symbol("EURUSD") == "EUR/USD:USDC"


def test_data_provider_refuses_missing_market_instead_of_guessing():
    class MarketClient:
        markets = {"BTC/USDT:USDT": {"id": "BTCUSDT", "symbol": "BTC/USDT:USDT"}}

    provider = BinanceDataProvider("BTCUSDT", client=MarketClient())
    provider._markets_loaded = True

    with pytest.raises(ValueError, match="EURUSDUSDC is not listed"):
        provider._resolve_symbol("EURUSD")



def test_data_provider_rejects_empty_demo_market_catalogue():
    class EmptyMarketClient:
        markets = {}

    provider = BinanceDataProvider("BTCUSDT", client=EmptyMarketClient())
    provider._markets_loaded = True

    with pytest.raises(ValueError, match="empty or invalid market catalogue"):
        provider._resolve_symbol("BTCUSDT")
