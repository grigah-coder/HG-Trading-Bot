"""Explicit instrument routing metadata.

The current runtime has one Binance USD-M Futures adapter. Do not silently
interpret broker-specific CFD symbols as Binance symbols: EURUSD and XAUUSD
must be routed through a separately configured MT5/CFD adapter.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class MarketRoute:
    """Describe the venue and execution readiness for one instrument."""

    symbol: str
    asset_class: str
    venue: str
    execution_ready: bool
    note: str


MARKET_ROUTES = {
    "BTCUSDT": MarketRoute(
        symbol="BTCUSDT",
        asset_class="crypto_perpetual",
        venue="Binance USD-M Futures testnet",
        execution_ready=True,
        note="Supported by the Binance USD-M Futures testnet adapter with exchange-side "
        "reduce-only SL/TP conditional orders and runtime verification.",
    ),
    "EURUSD": MarketRoute(
        symbol="EURUSD",
        asset_class="forex",
        venue="MT5/CFD broker required",
        execution_ready=False,
        note="Not a Binance market symbol. Requires broker-specific quotes, "
        "contract specifications, demo execution and protective orders.",
    ),
    "XAUUSD": MarketRoute(
        symbol="XAUUSD",
        asset_class="precious_metal_cfd",
        venue="MT5/CFD broker required",
        execution_ready=False,
        note="Gold CFD/spot symbol; do not substitute XAUUSDT or assume "
        "Binance contract specifications are equivalent.",
    ),
}


def market_route(symbol: str) -> MarketRoute | None:
    """Return the known route for a canonical instrument symbol."""
    return MARKET_ROUTES.get(str(symbol or "").strip().upper())


def requires_external_broker(symbols: Iterable[str]) -> list[str]:
    """Return requested FX/metal symbols that cannot use the Binance adapter."""
    blocked = []
    for symbol in symbols:
        route = market_route(symbol)
        if route is not None and not route.execution_ready:
            blocked.append(route.symbol)
    return sorted(set(blocked))
