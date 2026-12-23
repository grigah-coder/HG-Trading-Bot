"""HG Trading Bot (import name ``trading_bot``) — risk-controlled algorithmic trading for MetaTrader5 DEMO accounts.

Package layout (clean architecture):

* ``trading_bot.engine``   — central trading engine & application lifecycle
* ``trading_bot.data``     — market data provider (MetaTrader5), validation, caching
* ``trading_bot.broker``   — broker adapter (MetaTrader5 DEMO accounts only)
* ``trading_bot.risk``     — independent risk engine (approves/rejects trades)
* ``trading_bot.strategy`` — strategy framework & signal generation
* ``trading_bot.order``    — order state machine & position lifecycle
* ``trading_bot.db``       — persistence (SQLite), migrations, repositories
* ``trading_bot.backtest`` — backtesting engine & quantitative metrics
* ``trading_bot.monitoring`` — health checks, alerts, notifications

Default operating mode: paper trading only. Live trading is disabled.
"""

__version__ = "2.0.0"

__all__ = [
    "engine",
    "data",
    "broker",
    "risk",
    "strategy",
    "order",
    "db",
    "backtest",
    "monitoring",
]
