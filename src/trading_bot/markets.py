"""Canonical instrument metadata for Binance demo-market routing.

The application uses stable internal names (BTCUSDT, XAUUSD, EURUSD). Binance
uses different contract IDs for TradFi perpetuals. A production listing is not
proof that a contract exists on Binance Demo Trading or supports this bot's
protective-order workflow, so TradFi routes remain disabled until verified.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class MarketRoute:
    """Describe canonical and exchange symbols plus execution readiness."""

    symbol: str
    exchange_symbol: str
    asset_class: str
    product_type: str
    settlement_asset: str
    venue: str
    execution_ready: bool
    note: str


MARKET_ROUTES = {
    "BTCUSDT": MarketRoute(
        symbol="BTCUSDT",
        exchange_symbol="BTCUSDT",
        asset_class="crypto",
        product_type="usd_m_perpetual",
        settlement_asset="USDT",
        venue="Binance USDⓈ-M Futures Demo",
        execution_ready=True,
        note="The current adapter supports BTCUSDT only, with verified exchange-side "
        "reduce-only stop-loss and take-profit protection.",
    ),
    "XAUUSD": MarketRoute(
        symbol="XAUUSD",
        exchange_symbol="XAUUSDT",
        asset_class="gold",
        product_type="tradfi_perpetual",
        settlement_asset="USDT",
        venue="Binance TradFi Perpetual",
        execution_ready=False,
        note="Binance lists XAUUSDT for gold exposure. Availability and protective-order "
        "behavior on Demo Trading are not yet verified; execution remains disabled.",
    ),
    "EURUSD": MarketRoute(
        symbol="EURUSD",
        exchange_symbol="EURUSDUSDC",
        asset_class="forex",
        product_type="tradfi_perpetual",
        settlement_asset="USDC",
        venue="Binance TradFi Perpetual",
        execution_ready=False,
        note="Binance launched EURUSDUSDC as a USDC-settled EUR/USD perpetual. "
        "Availability and protective-order behavior on Demo Trading are not yet "
        "verified; execution remains disabled.",
    ),
}

# Exchange IDs are accepted as aliases for data lookups and UI/API responses.
_EXCHANGE_SYMBOLS = {
    route.exchange_symbol: route for route in MARKET_ROUTES.values()
}


def market_route(symbol: str) -> MarketRoute | None:
    """Return routing metadata for a canonical or exact Binance exchange symbol."""
    key = str(symbol or "").strip().upper()
    return MARKET_ROUTES.get(key) or _EXCHANGE_SYMBOLS.get(key)


def requires_demo_validation(symbols: Iterable[str]) -> list[str]:
    """Return markets whose Binance Demo execution path is not verified."""
    blocked = []
    for symbol in symbols:
        route = market_route(symbol)
        if route is None:
            blocked.append(str(symbol).strip().upper())
        elif not route.execution_ready:
            blocked.append(route.symbol)
    return sorted(set(item for item in blocked if item))
