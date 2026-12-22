"""Broker integration package.

Provides the Alpaca and MetaTrader5 broker adapters: account information, buying
power, equity, positions, orders (market/limit/cancel/replace), status monitoring,
partial-fill handling, broker error handling, idempotency and state reconciliation.

Implemented in Phase 4 (Broker Integration). The MetaTrader5 adapter targets DEMO
accounts only and refuses to send orders unless
``account_info().trade_mode == ACCOUNT_TRADE_MODE_DEMO``.
"""

from trading_bot.broker.adapter import AlpacaBrokerAdapter
from trading_bot.broker.mt5_adapter import Mt5BrokerAdapter

__all__ = ["AlpacaBrokerAdapter", "Mt5BrokerAdapter", "adapter"]
