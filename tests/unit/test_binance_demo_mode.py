"""Verify the runtime uses Binance Demo Trading, never sandbox/testnet or mainnet."""
from __future__ import annotations

from typing import Any

import pytest

from trading_bot import broker as broker_package
from trading_bot.broker import binance_adapter
from trading_bot.data import binance_provider
from trading_bot.broker.binance_adapter import BinanceBrokerAdapter
from trading_bot.data.binance_provider import BinanceDataProvider


class DemoClient:
    def __init__(self) -> None:
        self.demo_enabled = False
        self.sandbox_called = False

    def enable_demo_trading(self, enabled: bool) -> None:
        self.demo_enabled = enabled

    def set_sandbox_mode(self, enabled: bool) -> None:
        self.sandbox_called = True
        raise AssertionError("legacy sandbox mode must never be used")


class FakeCCXT:
    def __init__(self, client: DemoClient) -> None:
        self.client = client

    def binanceusdm(self, config: dict[str, Any]) -> DemoClient:
        return self.client

    def binance(self, config: dict[str, Any]) -> DemoClient:
        return self.client


def test_broker_enables_binance_demo_trading(monkeypatch: pytest.MonkeyPatch) -> None:
    client = DemoClient()
    monkeypatch.setattr(binance_adapter, "ccxt", FakeCCXT(client))
    broker = BinanceBrokerAdapter(api_key="demo", secret="demo")
    assert broker._get_client() is client
    assert client.demo_enabled is True
    assert client.sandbox_called is False


def test_data_provider_enables_binance_demo_trading(monkeypatch: pytest.MonkeyPatch) -> None:
    client = DemoClient()
    monkeypatch.setattr(binance_provider, "ccxt", FakeCCXT(client))
    provider = BinanceDataProvider("BTCUSDT")
    assert provider._get_client() is client
    assert client.demo_enabled is True
    assert client.sandbox_called is False


def test_missing_demo_api_support_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    class UnsupportedClient:
        def set_sandbox_mode(self, enabled: bool) -> None:
            raise AssertionError("must not fall back to sandbox")

    class UnsupportedCCXT:
        def binanceusdm(self, config: dict[str, Any]) -> UnsupportedClient:
            return UnsupportedClient()

    monkeypatch.setattr(binance_adapter, "ccxt", UnsupportedCCXT())
    with pytest.raises(RuntimeError, match="Demo Trading"):
        BinanceBrokerAdapter(api_key="demo", secret="demo")._get_client()


def test_live_adapter_construction_is_rejected() -> None:
    with pytest.raises(ValueError, match="live/mainnet trading is disabled"):
        BinanceBrokerAdapter(demo_trading=False)
