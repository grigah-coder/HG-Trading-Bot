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
│   ├── instrument.py         # Contract size, lot steps and rounding
│   ├── mt5_time.py           # Broker server clock to UTC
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
│   ├── monitoring/           # Health checks, messages and Telegram
│   ├── order/                # Order lifecycle and order manager
│   ├── risk/                 # Independent risk engine and rules
│   └── strategy/             # Strategy base, indicators and signals
└── tests/
    ├── unit/                 # Unit tests
    └── integration/          # End-to-end pipeline tests
```

## Requirements

* Windows with the MetaTrader 5 terminal installed and logged into a **DEMO**
  account. The bot talks to that terminal on the same PC; it is not an EA and is
  not attached to a chart.
* The **Algo Trading** button in the terminal switched on.
* Python 3.10 or newer (64-bit).

## Installation

1. Clone the repository:
   ```bash
   git clone https://github.com/grigah-coder/HG-Trading-Bot.git
   cd HG-Trading-Bot
   ```

2. Create and activate a virtual environment:
   ```bat
   python -m venv venv
   venv\Scripts\activate
   ```

3. Install dependencies:
   ```bash
   pip install -e .[dev]
   ```

4. Configure your environment:
   ```bash
   copy .env.example .env
   # Edit `.env` and set MT5_LOGIN / MT5_PASSWORD / MT5_SERVER from your
   # MetaTrader5 DEMO account. Keep MT5_DEMO_ONLY=true. Never commit `.env`.
   ```

## Running

All commands assume the virtual environment is active:

```bat
venv\Scripts\activate
```

Run the MetaTrader5 DEMO engine (requires DEMO credentials in `.env`):

```bash
python -m trading_bot
```

Run a one-off historical backtest through the same entry point:

```bash
python -m trading_bot --backtest
```

The backtest uses the last `BACKTEST_BARS` closed bars from the terminal and
includes spread and slippage. It does not simulate swap, commission or the daily
loss limit, so treat its result as optimistic.

The engine runs until interrupted. `SIGINT`/`SIGTERM` trigger a graceful
shutdown: the scheduler stops, open work is reconciled and monitoring is
closed.

## Telegram messages

The bot can message you when it buys or sells (price, size, stop-loss,
take-profit, result and reason), when an order fails or a signal is skipped, when
the daily loss limit pauses buying, when MT5 is disconnected for 5 minutes or
sends no prices for 75, and when it starts or stops. Once a day it sends a
summary of the last 24 hours.

1. In Telegram, message `@BotFather`, send `/newbot` and copy the token into
   `TELEGRAM_TOKEN` in `.env`. Anyone with the token can control your Telegram
   bot, so never share or commit it.
2. Open your new bot's chat, press **Start** and send any message.
3. Run `python -m trading_bot --telegram-test`. It prints your chat id. Put it in
   `TELEGRAM_CHAT_ID` and set `TELEGRAM_ENABLED=true`.
4. Run the same command again. A test message should arrive.

`DAILY_SUMMARY_TIME` is in the PC's local time (default `22:00`; empty turns it
off). If the bot was off at that time, the summary is sent when it next starts.
Messages written while the internet is down are sent when it returns. The bot
cannot message you if the PC is off or its window is closed with the X.

## How positions are handled

* The bot is long-only. A sell signal closes its own position by ticket; it never
  opens a short.
* It only sees positions it opened itself (matched by magic number, which is the
  account login). Manual trades and other robots are left alone.
* Size is capped by `POSITION_SIZE_PCT` and `MAX_POSITION_NOTIONAL`, both in full
  contract value (lots x 100 oz x price), then rounded down to the lot step. If
  the caps are below 0.01 lot the trade is refused and the reason is logged.
* Realized losses, including stop-loss hits and manual closes, are read from MT5
  deal history. At `DAILY_LOSS_LIMIT_USD` or `DAILY_LOSS_LIMIT_PCT`, whichever is
  lower, new entries stop until the next market day. Exits keep working.
* Stopping the bot leaves open positions in place with their stop-loss and
  take-profit.

## Testing and linting

The tests run on any system: without the Windows package they use the simulated
terminal in `tests/fake_mt5.py`.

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
