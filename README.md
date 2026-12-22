# Trading Bot

A reliable, maintainable, risk-controlled algorithmic trading system built for
**MetaTrader5 DEMO accounts only (XAUUSD)**.

Default configuration: `MT5_DEMO_ONLY=true`. Live trading is never activated by
this repository; the broker adapter refuses to send orders unless
`account_info().trade_mode == ACCOUNT_TRADE_MODE_DEMO`.

## Design principles

* **Risk first** — an independent risk engine approves or rejects every trade.
  Risk controls can never be bypassed by strategy code.
* **DEMO trading only** — the broker adapter targets MetaTrader5 DEMO accounts.
  Real-money trades are never executed.
* **Clean architecture** — separated concerns: market data, broker, risk,
  strategy, order management, persistence, backtesting and monitoring.
* **No look-ahead bias** — data validation, freshness checks and timezone
  normalization prevent leakage; backtesting uses realistic execution,
  slippage, spreads and transaction costs.
* **Observable** — structured logging, health checks and non-blocking alerts; no
  API credentials are ever written to logs.

## Project structure

```text
Trading-Bot/
├── .env.example              # Copy to `.env` and fill in your own values
├── .gitignore
├── LICENSE                   # MIT
├── README.md
├── pyproject.toml            # Packaging, lint and coverage configuration
├── requirements.txt          # Runtime dependencies
├── requirements-dev.txt      # Dev / test dependencies
├── data/                     # Runtime SQLite database (gitignored)
├── logs/                     # Rotating logs and state files (gitignored)
├── src/trading_bot/
│   ├── __init__.py
│   ├── __main__.py           # Entry point: live loop and --backtest mode
│   ├── exceptions.py         # Custom exception hierarchy
│   ├── cache.py              # Thread-safe TTL cache
│   ├── logging_config.py     # Structured rotating logger
│   ├── retry.py              # Retry / backoff with rate-limit handling
│   ├── trade_ledger.py       # Persistent FIFO trade ledger
│   ├── engine.py             # Central trading engine
│   ├── lifecycle.py          # Start-up / graceful shutdown / signals
│   ├── scheduler.py          # Trading-loop cadence
│   ├── state.py              # Shared application state
│   ├── backtest/             # Backtesting engine and metrics
│   ├── broker/               # MetaTrader5 broker adapter (DEMO only)
│   ├── config/               # Validated settings (paper-only)
│   ├── data/                 # Market data, calendar and validation
│   ├── db/                   # SQLite models, migrations and repository
│   ├── monitoring/           # Health checks and alert notifiers
│   ├── order/                # Order lifecycle and order manager
│   ├── risk/                 # Independent risk engine and rules
│   └── strategy/             # Strategy base, indicators and signals
└── tests/
    ├── unit/                 # Unit tests
    └── integration/          # End-to-end pipeline tests
```

## Installation

1. Clone the repository:
   ```bash
   git clone https://github.com/grigah-coder/Trading-Bot.git
   cd Trading-Bot
   ```

2. Create and activate a virtual environment:
   ```bash
   python -m venv venv
   source venv/bin/activate
   ```

3. Install dependencies:
   ```bash
   pip install -r requirements-dev.txt
   ```

4. Configure your environment:
   ```bash
   cp .env.example .env
   # Edit `.env` and set MT5_LOGIN / MT5_PASSWORD / MT5_SERVER from your
   # MetaTrader5 DEMO account. Keep MT5_DEMO_ONLY=true. Never commit `.env`.
   ```

## Running

All commands assume the virtual environment is active:

```bash
source venv/bin/activate
```

Run the MetaTrader5 DEMO engine (requires DEMO credentials in `.env`):

```bash
python -m trading_bot
```

Run a one-off historical backtest through the same entry point:

```bash
python -m trading_bot --backtest
```

The engine runs until interrupted. `SIGINT`/`SIGTERM` trigger a graceful
shutdown: the scheduler stops, open work is reconciled and monitoring is
closed.

## Testing and linting

```bash
# Tests
pytest -q

# Tests with coverage
pytest -q --cov=trading_bot

# Lint
ruff check src tests
```

## Operating mode

The system defaults to MetaTrader5 DEMO trading. Set `MT5_DEMO_ONLY=true` in
`.env`. The broker adapter refuses to send orders unless
`account_info().trade_mode == ACCOUNT_TRADE_MODE_DEMO`, so live accounts are
rejected and live trading is disabled by the settings validator.

All percentage settings are fractions: `0.012` means 1.2%.

## License

MIT — see [LICENSE](LICENSE).
