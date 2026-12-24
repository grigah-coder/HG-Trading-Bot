# HG Trading Bot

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
HG-Trading-Bot/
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
includes the full cost model: spread and slippage on every fill, commission
(per-lot and per-fill), swap including the triple-swap day, and the simulated
daily loss limit on simulated time. MT5 does not report commission: on a
commission account set `BACKTEST_COMMISSION_PER_LOT`, otherwise none is charged.

## Data export (Windows + MT5 terminal)

Bars must be exported in UTC — broker server time is converted using the
broker's timezone (with historical DST) before anything is written:

```bash
python scripts/export_xauusd_bars.py --server-tz Europe/Athens     --symbol XAUUSD --timeframes "1 hour" "4 hour" --start 2018-01-01 --end 2026-12-01
python scripts/generate_splits.py   # train / val / *_test.csv (test stays held out)
python scripts/dump_broker_specs.py # contract size, swap, commission -> docs/BROKER_SPECS.md
```

High-impact USD events come from the terminal itself (the Python MT5 package
has no calendar API): compile `mql5/ExportUSDEvents.mq5` in MetaEditor, attach
it to any chart, and it writes `USD_high_impact_events.csv`. Point
`NEWS_EVENTS_FILE` at it; entries are then blocked around those events. A
missing or stale file, or one without any upcoming event, blocks all entries
(fail closed). A new export is picked up without restarting the bot.

Optional live headline sentiment (`NEWS_SENTIMENT_ENABLED=true` plus a
`NEWS_FEED_URL` RSS/Atom feed): recent gold/USD headlines are scored with a
keyword lexicon (+1 gold-supportive, -1 gold-hostile); a buy is blocked when
the score is at or below `-NEWS_SENTIMENT_BLOCK_THRESHOLD` (default 0.35)
and a sell when at or above the threshold. Exits are never gated. If the
feed is unreachable the bot trades as usual unless
`NEWS_SENTIMENT_FAIL_CLOSED=true`. Treat this as a blunt veto on fighting
the headlines, not a loss guarantee: keyword scoring misses context, and
the scheduled-event blackout above remains the stricter news protection.

## Research harness

One command backtests exported CSVs through the *same* strategy and risk code
as live trading, with all costs and lot rounding, and compares against
buy-and-hold gold on the same capital:

```bash
# Baseline (original MA crossover, long-only, fixed % stops) — the reference
# variant only; the live bot defaults to long+short via ALLOW_SHORT (below).
python scripts/research.py --data data/xauusd_h1_train.csv --baseline     --walk-forward --events data/USD_high_impact_events.csv --log variants.jsonl

# Upgraded switches: ATR stops, H4 closed-bar trend filter, long+short
python scripts/research.py --data data/xauusd_h1_train.csv --htf-data data/xauusd_h4_train.csv     --atr-period 14 --htf "4 hour" --walk-forward --per-year
```

Walk-forward uses 2018–2024 data only and refuses later years; `*_test.csv`
(the held-out 2025–2026 set) is refused unless `--allow-test-set` is passed
for the single final evaluation. Every variant tried is appended to the
`--log` file (JSON lines). Reports include net return, max drawdown, Sharpe,
profit factor, trade count, average trade after costs, exposure, per-year
results and the buy-and-hold comparison.

## Strategy and risk (current)

* MA crossover (default 10/30) on closed bars; long **and** short
  (`ALLOW_SHORT`, default `true`), one open trade at a time, flip = close
  then open. With `ALLOW_SHORT=false` a sell cross only closes a long and
  is ignored when flat — selling to close is never a short entry.
* Donchian breakout (`STRATEGY=donchian`, optional; the default remains
  `ma_cross`): buy when a closed bar closes above the highest high of the
  prior `DONCHIAN_PERIOD` bars (default 20) **and** above the
  `DONCHIAN_EMA_PERIOD` EMA (default 200); sell on the mirror-image break
  below the lowest low while under the EMA. Breakouts against the EMA
  trend are ignored. Stops are `DONCHIAN_STOP_ATR_MULTIPLE` (default 2.0)
  x ATR(`DONCHIAN_ATR_PERIOD`, default 14) with the target
  `DONCHIAN_REWARD_RISK` (default 3.0) times the stop distance; fixed
  `STOP_LOSS_PCT`/`TAKE_PROFIT_PCT` apply until ATR is available. Give the
  EMA time to warm up (`INDICATOR_LOOKBACK` of 500 is a good start) and
  backtest on your own exported bars before trusting it — published
  Donchian-on-gold results come mostly from H4/H1 data in a strong
  uptrend. Research harness: `--strategy donchian` (see above).
* Optional higher-timeframe trend filter using **closed** HTF bars only. It
  refuses entries; an opposite cross still closes the held position.
* Stops: ATR-based when `ATR_PERIOD > 0`, otherwise fixed percentages with a
  sanity band. Take-profit likewise.
* Sizing by risk: quantity whose loss at the stop equals the risk budget,
  rounded **down** to the broker lot step. The budget is the *lower* of the
  per-trade limit (`MAX_PORTFOLIO_RISK_PCT` of equity, default 0.25%) and
  what remains of the daily loss limit after today's realized losses **and**
  the planned risk of positions already open. A single trade therefore can
  never plan to lose more than the whole daily budget (`DAILY_LOSS_LIMIT_USD`
  or `DAILY_LOSS_LIMIT_PCT` of equity, whichever is lower — $250 at $100k with
  the defaults), even if `MAX_PORTFOLIO_RISK_PCT` is configured higher in an
  existing `.env`; matching the two percentages (both 0.0025 by default)
  avoids silently smaller sizes. If the smallest tradable lot no longer fits
  the remaining daily budget, the trade is rejected with that reason.
* Entry filters: high-impact USD news blackout, wide-spread cap, daily
  rollover blackout, Friday-evening no-entry cut-off — the same data live and
  in backtests. Exits are never blocked by these filters.
* Pending exits survive restarts (persisted to `PENDING_EXITS_FILE`); at
  startup, and after bars that closed while the bot could not see prices, held
  positions are reviewed against the strategy's current state.
* A flip is sized after the loss of the position it closes, so both together
  stay inside the daily budget.

## Verification status

Unit/integration tests, `ruff check src tests` and `mypy src` are enforced in
CI (Python 3.10/3.12, Windows/Linux); the tests mock MT5 and Telegram, so no
real account or chat is needed. Not verifiable from a Linux sandbox without a
MetaTrader5 terminal: re-exporting bars from a real demo account, compiling
`ExportUSDEvents.mq5` in MetaEditor, and live fill behaviour on a real demo
account — a demo-account smoke run (start the bot, confirm the startup
Telegram, watch one signal/blocked/opened cycle in the logs) is still required
before trusting any deployment. The walk-forward and final test-set
evaluations require the exported CSVs above; no results are claimed for them
until those runs exist.

Passing tests, receiving signals and seeing fills do **not** establish that
the strategy is profitable. Treat Telegram notifications as an operations
signal, not evidence of an edge.

The engine runs until interrupted. `SIGINT`/`SIGTERM` trigger a graceful
shutdown: the scheduler stops, open work is reconciled and monitoring is
closed.

## Telegram messages

Telegram messages always describe **real, broker-confirmed events** — the bot
never invents a trade to look busy. Delivery runs on a background worker with
a bounded timeout, so a Telegram outage can neither stall trading nor cause a
duplicate order; messages queued while the internet is down are sent when it
returns. Deal notifications are idempotent: broker deal ids already reported
are persisted (`TELEGRAM_STATE_FILE`), so restarts, reconnects and history
backfills never resend an old "TRADE OPENED"/"TRADE CLOSED".

Set `BOT_LANGUAGE=ar` for Arabic **Telegram** messages (startup,
trades, blocks, failures, heartbeat, daily summary). Terminal and
log output always stays English, so one-line log layouts are never
garbled by right-to-left text. `BOT_LANGUAGE=en` (the default)
keeps Telegram in English too.

| Message | Meaning |
|---|---|
| `Bot started` / `Bot stopped` | Process started/stopped (DEMO mode, masked account, balance/equity, open positions). |
| `📊 SIGNAL` | The strategy produced a signal. **Not a trade** — no order has been confirmed. |
| `TRADE BLOCKED` | Risk/filter rejection with the exact reason; no order was sent. Rate-limited per symbol/side/reason. |
| `ORDER FAILED` | MT5 rejected the order (retcode shown); no position was opened. |
| `🟢 TRADE OPENED` / `🔴 TRADE OPENED` | MT5 confirmed the opening deal (BUY long / SELL short), with entry, stop-loss, take-profit and ticket. |
| `⚪ TRADE CLOSED` | MT5 confirmed the closing deal, with entry/exit, realized P/L from broker deal data (gross, commission, swap, net), reason (`Stop Loss`/`Take Profit`/`Manual`/`Signal exit`/`Unknown` — never guessed) and duration. `🟡 TRADE PARTIALLY CLOSED` for partial closes; cumulative P/L follows until the final close. |
| `HEARTBEAT` | Periodic health line (see below). |
| Problems / pauses | MT5 disconnected ~5 minutes, no new prices ~75 minutes (after the daily break), daily-loss-limit pause/resume. |
| `Daily summary` | Last-24-hours totals: opened (BUY/SELL) and closed positions, wins/losses, gross/commission/swap/net P/L, balance/equity, open positions, daily-limit status. |

Setup:

1. In Telegram, message `@BotFather`, send `/newbot` and copy the token into
   `TELEGRAM_TOKEN` in `.env`. Anyone with the token can control your Telegram
   bot, so never share or commit it.
2. Open your new bot's chat, press **Start** and send any message.
3. Run `python -m trading_bot --telegram-test`. It prints your chat id. Put it in
   `TELEGRAM_CHAT_ID` and set `TELEGRAM_ENABLED=true`.
4. Run the same command again. A test message should arrive.

Useful settings (all require `TELEGRAM_ENABLED=true`; startup fails fast with
a clear error if it is enabled without token/chat id):

```env
TELEGRAM_NOTIFY_SIGNALS=true          # SIGNAL messages
TELEGRAM_NOTIFY_TRADES=true           # TRADE OPENED / CLOSED (deals only)
TELEGRAM_NOTIFY_RISK_REJECTIONS=true  # TRADE BLOCKED (cooldown-limited)
TELEGRAM_NOTIFY_ORDER_FAILURES=true   # ORDER FAILED / close failures
TELEGRAM_NOTIFY_HEARTBEAT=false       # HEARTBEAT messages to Telegram
TELEGRAM_HEARTBEAT_INTERVAL_MINUTES=5
TELEGRAM_RISK_REJECTION_COOLDOWN_MINUTES=30
DAILY_SUMMARY_TIME=22:00
BOT_LANGUAGE=en                         # Telegram only: en or ar (Arabic)
```

The heartbeat is logged locally every `TELEGRAM_HEARTBEAT_INTERVAL_MINUTES`
regardless; it is sent to Telegram only when `TELEGRAM_NOTIFY_HEARTBEAT=true`.
It reports the truthful state (`HEARTBEAT — OK` only when MT5 is connected,
data is fresh and the pass had no errors; otherwise `DEGRADED`), including the
last bar, last strategy evaluation, last signal result, open-position count and
last order attempt. Persistent problems still raise their own alerts.

`DAILY_SUMMARY_TIME` is in the PC's local time (default `22:00`; empty turns it
off) and covers the 24 hours up to that time; the daily *loss-limit* day is
`MARKET_TIMEZONE` (default `America/New_York`), as shown in the summary. If the
bot was off at the summary time, it is sent when it next starts. The bot cannot
message you if the PC is off or its window is closed with the X.

## How positions are handled

* Entries are long and short when `ALLOW_SHORT=true` (the default): a buy cross
  opens/keeps a long, a sell cross opens a short, and an opposite cross closes
  the held position first, then flips. With `ALLOW_SHORT=false`, a sell cross
  only closes a long (by ticket) and is ignored while flat. A sell-to-close is
  never reported as a short entry.
* It only sees positions it opened itself (matched by magic number, which is the
  account login). Manual trades and other robots are left alone.
* Size is set by risk (see "Strategy and risk" above) with `POSITION_SIZE_PCT`
  and `MAX_POSITION_NOTIONAL` as secondary full-contract-value ceilings
  (lots x 100 oz x price), rounded down to the lot step. If even the minimum
  lot breaches the risk/daily budget, the trade is refused (`TRADE BLOCKED`)
  and the reason is logged.
* Realized losses, including stop-loss hits and manual closes, are read from MT5
  deal history. At `DAILY_LOSS_LIMIT_USD` or `DAILY_LOSS_LIMIT_PCT`, whichever is
  lower, new entries stop until the next market day. Exits keep working.
* Stopping the bot leaves open positions in place with their stop-loss and
  take-profit.

## Why didn't it trade? (diagnosing quiet periods)

A healthy bot with no crossover looks exactly like a broken one unless you read
the per-pass logs. Each scheduler pass logs its stages (set `LOG_LEVEL=DEBUG`
for the per-bar detail):

1. `Market data XAUUSD 5 minutes: N bars, latest=..., fresh=True` (DEBUG) —
   or a `stale/missing` warning with the bar count. If the broker-server clock
   cannot be learned, the warning says exactly why: MT5 returns no tick
   (terminal offline/not logged in, or symbol not subscribed in Market Watch),
   the latest tick is frozen (market closed or feed stalled), or ticks advance
   but this PC's clock differs from true UTC by over ~2 minutes (re-sync
   Windows time, or set `MT5_SERVER_UTC_OFFSET`).
2. `Strategy ma_cross XAUUSD: HOLD (no crossover) fast=... slow=...` (DEBUG),
   `insufficient bars`, or the cross itself (INFO). `Strategy evaluated: 0
   signal(s) [HOLD (no crossover)]` (INFO) summarises every pass.
3. A `📊 SIGNAL` Telegram message (when enabled) means a real cross occurred —
   it is **not** a filled trade.
4. `Risk approved/rejected ... planned_risk=$...` or a `TRADE BLOCKED` message
   with the exact rule that refused the trade (daily budget, already held,
   spread/news filter, smallest-lot sizing, …).
5. `Order request BUY XAUUSD qty=... stop=...` followed by the MT5 result
   (`retcode=... comment=...`) or an `ORDER FAILED` message.
6. `TRADE OPENED`/`TRADE CLOSED` Telegram messages arrive only when MT5 deal
   history confirms the fills — the authoritative record.

If the log stops at stage 1–2 for hours, that is usually correct behaviour:
the 10/30 MA simply has not crossed on closed M5 bars. The heartbeat line
(every 5 minutes by default) confirms MT5 connectivity, data freshness, the
last evaluation and the last signal result at a glance.

## Testing and linting

The tests run on any system: without the Windows package they use the simulated
terminal in `tests/fake_mt5.py`.

```bash
# Tests (mocked MT5/Telegram; no real account needed)
pytest -q

# Tests with coverage
pytest -q --cov=trading_bot

# Lint and type check (same commands as CI)
ruff check src tests
mypy src
```

## Operating mode

The system defaults to MetaTrader5 DEMO trading. Set `MT5_DEMO_ONLY=true` in
`.env`. The broker adapter refuses to send orders unless
`account_info().trade_mode == ACCOUNT_TRADE_MODE_DEMO`, so live accounts are
rejected and live trading is disabled by the settings validator.

All percentage settings are fractions: `0.012` means 1.2%.

## License

MIT — see [LICENSE](LICENSE).
