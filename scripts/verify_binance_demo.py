"""Read-only smoke check for Binance Demo Trading connectivity.

This script never submits, cancels, or modifies an order. It checks the
configured Demo API, account read permissions, position mode, market catalogue,
and a BTCUSDT quote before any trading session is started.
"""
from __future__ import annotations

import sys

from trading_bot.broker.binance_adapter import BinanceBrokerAdapter
from trading_bot.config.settings import load_settings
from trading_bot.data.binance_provider import BinanceDataProvider
from trading_bot.markets import MARKET_ROUTES


def main() -> int:
    """Verify Demo API connectivity without sending trading instructions."""
    settings = load_settings()
    if not settings.is_paper():
        print("ERROR: live/mainnet mode is disabled by this project.")
        return 2

    config = settings.binance_config()
    broker = BinanceBrokerAdapter(**config)
    provider = BinanceDataProvider(
        symbol=config["symbol"],
        futures=config["futures"],
        demo_trading=config["demo_trading"],
        timeframe=settings.indicator_timeframe,
    )
    try:
        broker.verify_connection()
        account = broker.get_account()
        if account is None:
            raise RuntimeError("Binance Demo account balance could not be read")
        if account.get("trading_blocked"):
            raise RuntimeError(
                "Binance Demo API did not confirm trading permission; check API key permissions"
            )
        positions = broker.get_positions()
        if positions is None:
            raise RuntimeError("Binance Demo position snapshot could not be read")
        broker._ensure_one_way_mode()

        quote = provider.get_latest_quote(config["symbol"])
        if quote is None:
            raise RuntimeError(
                f"Could not fetch a Demo quote for {config['symbol']}"
            )

        markets = broker._get_client().markets or {}
        by_id = {
            str(market.get("id") or "").upper()
            for market in markets.values()
            if isinstance(market, dict)
        }
        print("Binance Demo Trading connection: OK")
        print(f"Account equity: {account.get('equity')} {account.get('currency')}")
        print(f"Open positions: {len(positions)}")
        print(f"{config['symbol']} quote: {quote.get('last')}")
        for route in MARKET_ROUTES.values():
            status = "listed" if route.exchange_symbol in by_id else "not listed"
            print(
                f"{route.symbol} -> {route.exchange_symbol}: {status}; "
                f"bot execution enabled={route.execution_ready}"
            )
        print("No orders were submitted or modified.")
        return 0
    except Exception as exc:  # noqa: BLE001 - CLI reports connection failures
        print(f"Binance Demo verification failed: {exc}")
        return 1
    finally:
        broker.close()


if __name__ == "__main__":
    sys.exit(main())
