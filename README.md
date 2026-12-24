# HG Trading Bot

A risk-controlled algorithmic trading system built on a **clean-architecture**
codebase. A team of analyst components produce structured market analyses that a
**Gemini** "director" turns into a final `EXECUTE / HOLD / CLOSE` direction.
An independent **risk engine** remains the sole gatekeeper for every order.
A **Trade Supervisor** actively manages exits on open trades, and a
**State/API layer** publishes the bot's live state to **Supabase** for a
responsive web dashboard.

**Paper trading only.** The bot trades **MetaTrader5 DEMO** accounts or the
**Binance testnet**. Real-money / mainnet trading is disabled by configuration
and rejected by the settings validator.

> Default broker: **Binance** (`BROKER=binance`, USD-M Futures **testnet**,
> symbol `XAUUSDT`). The MetaTrader5 path (`BROKER=mt5`, DEMO-only `XAUUSD`)
> remains supported on Windows.

---

## Design principles

* **Risk first** — an independent risk engine approves or rejects every trade.
  Risk controls can never be bypassed by strategy or AI code.
* **Paper/testnet only** — the broker adapter refuses to send orders unless it
  is connected to a DEMO (MT5) or testnet (Binance) account. Live trading is
  never activated by this repository.
* **AI directs, risk decides** — Gemini gives direction (`EXECUTE / HOLD /
  CLOSE`); the risk engine still sizes, caps and approves every order.
* **Clean architecture** — market data, broker, risk, strategy, order
  management, persistence, backtesting and monitoring are separated and
  injected into the engine. The engine owns no trading logic — it orchestrates.
* **No look-ahead bias** — data validation, freshness checks and timezone
  normalization prevent leakage; backtesting uses realistic execution,
  slippage, spreads, commission and swap.
* **Observable** — structured logging, health checks, non-blocking Telegram
  alerts, and a live Supabase state stream. No API credentials are ever
  written to logs.

---

## Architecture overview

The project was built in four phases. Each phase is independently wired into
the same `TradingEngine`.

| Phase | Component | What it does |
|-------|-----------|--------------|
| **A** | Analyst committee + Gemini director | Four analysts (MA, momentum, volatility, sentiment) each emit a bias + confidence + rationale. A **Gemini** director packages them, the live position and the risk budget, and returns the final `EXECUTE / HOLD / CLOSE` decision. The risk engine still gates every order. |
| **B** | Trade Supervisor | Actively watches open trades every engine pass — trails winners, early-exits losers, lets runners run. Broker-agnostic: it submits market closes against positions still reported open and reconciles each pass. |
| **C** | State/API layer | Publishes live state, positions, signals and trades to **Supabase** (real-time). Also exposes a built-in HTTP state API (`/api/state`, `/api/positions`, `/api/health`) as a fallback/polling channel. |
| **D** | Web dashboard | A **Next.js** responsive (phone + desktop) dashboard on **Vercel** that subscribes to the same Supabase tables via Realtime — live equity, positions, signals and trades with no terminal babysitting. |

### The trading loop (one engine pass)

```
                ┌─────────────────────────────────────────────────────────┐
                │                    TradingEngine.run_iteration()          │
                └─────────────────────────────────────────────────────────┘
   1  Market data        fetch fresh bars per symbol (watchlist)
   2  Deal sync          read broker deal history → realized losses → risk engine
   3  HALT check         if the risk engine is halted, block new entries (exits still run)
   4  Strategy           generate signals from bars (ma_cross / donchian)
   5  Committee gate     (Phase A) Gemini director → EXECUTE / HOLD / CLOSE
   6  Position review    re-evaluate positions after missed/stale bars
   7  Risk approval      (gatekeeper) size, cap, approve/reject each signal
   8  Entry filters      news blackout, wide spread, session rules (entries only)
   9  Order management   submit approved orders → broker execution
  10  Reconcile          sync positions/orders/fills from the broker
  11  Trade Supervisor   (Phase B) trail winners / early-exit losers / let runners run
  12  Persist + monitor  database, metrics, heartbeat
  13  State publish      (Phase C) upsert live state + signals/trades to Supabase
```

A **signal is not a trade.** Orders are submitted only after risk approval, and
"trade opened/closed" notifications come only from broker-confirmed deals —
never from a submission alone.

---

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
├── docs/
│   └── BROKER_SPECS.md       # Contract size, swap, commission (generated)
├── mql5/
│   └── ExportUSDEvents.mq5   # High-impact USD calendar exporter (MT5 path)
├── scripts/
│   ├── export_xauusd_bars.py # Export bars from the MT5 terminal (UTC)
│   ├── generate_splits.py    # Split CSVs into train / val / test
│   ├── dump_broker_specs.py  # Dump broker specs → docs/BROKER_SPECS.md
│   └── research.py           # Walk-forward research harness over CSVs
├── src/trading_bot/
│   ├── __main__.py           # Entry point: live loop, --backtest, --telegram-test
│   ├── engine.py             # Central trading engine (orchestrates the loop)
│   ├── lifecycle.py          # Start-up / graceful shutdown / signal handlers
│   ├── scheduler.py          # Trading-loop cadence (SLEEPTIME)
│   ├── state.py              # Shared application state
│   ├── scheduler.py          # Loop cadence
│   ├── cache.py              # Thread-safe TTL cache
│   ├── logging_config.py     # Structured rotating logger
│   ├── instrument.py         # Contract size, lot steps and rounding
│   ├── mt5_time.py           # Broker server clock to UTC
│   ├── trade_ledger.py       # Persistent FIFO trade ledger
│   ├── exceptions.py         # Custom exception hierarchy
│   ├── analysts/             # Phase A: MA, momentum, volatility, sentiment analysts
│   ├── committee/           # Phase A: Committee engine, decision contract, prompts
│   ├── llm/                  # Phase A: Gemini client (+ base)
│   ├── supervisor/           # Phase B: TradeSupervisor + ExitAction
│   ├── api/                  # Phase C: StatePublisher + StateAPIServer
│   ├── backtest/             # Backtesting engine and metrics
│   ├── broker/               # Binance adapter + MetaTrader5 adapter (DEMO only)
│   ├── config/               # Validated settings (paper-only)
│   ├── data/                 # Market data, calendar, validation, news sentiment
│   ├── db/                   # SQLite models, migrations and repository
│   ├── monitoring/          # Health checks, notifier, reports
│   ├── order/                # Order lifecycle and order manager
│   ├── risk/                 # Independent risk engine and rules
│   └── strategy/            # Strategy base, indicators, signals
└── tests/
    ├── unit/                 # Unit tests
    └── integration/          # End-to-end pipeline tests
```

---

## Requirements

* **Python 3.10+** (64-bit).
* For **Binance** (recommended, cross-platform): a Binance **USD-M Futures
  testnet** account — create a key pair at
  <https://testnet.binancefuture.com>. No terminal needed.
* For **MetaTrader5** (Windows only): the MT5 terminal installed and logged
  into a **DEMO** account, with the **Algo Trading** button switched on.
* Optional: a **Gemini** free API key from
  <https://aistudio.google.com/app/apikey> (for the analyst committee).
* Optional: a **Telegram** bot + chat id (for alerts, incl. Arabic messages).

---

## Installation

1. Clone the repository:
   ```bash
   git clone https://github.com/grigah-coder/HG-Trading-Bot.git
   cd HG-Trading-Bot
   ```

2. Create and activate a virtual environment:
   ```bash
   python -m venv venv
   source venv/bin/activate        # Windows: venv\Scripts\activate
   ```

3. Install dependencies:
   ```bash
   pip install -e .[dev]
   ```

4. Configure your environment:
   ```bash
   cp .env.example .env
   # Edit .env. See "Configuration" below. Never commit .env.
   ```

---

## Configuration

All operational values are environment variables (loaded from a `.env` file).
Every value is validated on startup. **Live / mainnet trading is disabled by
design** — the validator rejects `LIVE_TRADING_ENABLED=true`, `TRADING_MODE=live`,
`MT5_DEMO_ONLY=false`, or `BINANCE_TESTNET=false`.

### Broker selection

| Variable | Default | Meaning |
|---|---|---|
| `BROKER` | `binance` | `binance` or `mt5` |
| `BINANCE_API_KEY` / `BINANCE_API_SECRET` | — | Binance **testnet** key pair |
| `BINANCE_TESTNET` | `true` | Must stay `true` (mainnet refused) |
| `BINANCE_SYMBOL` | `XAUUSDT` | Gold against USDT |
| `BINANCE_FUTURES` | `true` | USD-M Futures (spot testnet if `false`) |
| `MT5_LOGIN` / `MT5_PASSWORD` / `MT5_SERVER` | — | MetaTrader5 DEMO credentials |
| `MT5_DEMO_ONLY` | `true` | Must stay `true` (live MT5 refused) |

### Phase A — Analyst committee + Gemini

| Variable | Default | Meaning |
|---|---|---|
| `COMMITTEE_ENABLED` | `false` | Turn on the analyst committee + Gemini director |
| `GEMINI_API_KEY` | — | Gemini free API key. **Default path.** |
| `GEMINI_MODEL` | `gemini-2.0-flash` | Director model |
| `COMMITTEE_MIN_CONFIDENCE` | `0.5` | `EXECUTE` below this confidence → `HOLD` |
| `COMMITTEE_REQUIRE_CONSENSUS` | `false` | `true`: require analyst consensus before EXECUTE |

When `COMMITTEE_ENABLED=true` but no `GEMINI_API_KEY` is set, the committee
falls back to deterministic weighted voting so the bot keeps operating. Gemini
is the default path whenever a key is present.

### Phase B — Trade Supervisor

| Variable | Default | Meaning |
|---|---|---|
| `SUPERVISOR_ENABLED` | `true` | Actively manage exits each pass |
| `SUPERVISOR_EARLY_EXIT_STOP_FRACTION` | `0.5` | Exit a loser at this fraction of the stop distance |
| `SUPERVISOR_BREAK_EVEN_R` | `1.0` | Move stop to breakeven at this R (0 disables) |
| `SUPERVISOR_MIN_PROFIT_R` | `0.5` | Begin trailing only after this R (let runners run) |
| `SUPERVISOR_TRAIL_PCT` | `0.005` | Trail stop this fraction below the peak (long) / above trough (short) |
| `SUPERVISOR_TRAIL_R` | `0.0` | If > 0, trail by this R-multiple instead of `TRAIL_PCT` |

Exit priority: (1) early-exit loser → (2) breakeven at ≥ `breakeven_r` R →
(3) trail winner after ≥ `min_profit_r` R → (4) close on stop hit
(`trailing_stop` if ≥ `min_profit_r`, else `stop_loss`). No fixed take-profit.

### Phase C — State/API layer

| Variable | Default | Meaning |
|---|---|---|
| `SUPABASE_ENABLED` | `false` | Publish live state to Supabase |
| `SUPABASE_URL` | — | Project URL, e.g. `https://<ref>.supabase.co` |
| `SUPABASE_SERVICE_KEY` | — | Service key (writes; bypasses RLS) |
| `SUPABASE_PUBLISH_STATE` | `true` | Upsert `bot_state` + `positions` |
| `SUPABASE_PUBLISH_SIGNALS` | `true` | Insert committee decisions to `signals` |
| `SUPABASE_PUBLISH_TRADES` | `true` | Insert realized deals to `trades` |
| `STATE_API_ENABLED` | `false` | Built-in HTTP state API (fallback/polling) |
| `STATE_API_HOST` / `STATE_API_PORT` | `0.0.0.0` / `8787` | HTTP state API bind |

**Supabase schema** (provisioned in the project): `bot_state` (singleton, id=1),
`positions` (PK symbol), `signals`, `trades` — Row Level Security enabled with
permissive `SELECT` policies, all four in the Realtime publication. The bot
writes with the service key; the dashboard reads/subscribes with the anon key.
**Any publish error degrades silently** and never affects trading.

### Strategy, risk, scheduling, alerting

See `.env.example` for the full annotated list (strategy: `STRATEGY=ma_cross|
donchian`, MA/ATR/HTF/Donchian parameters, entry filters, risk limits,
`SLEEPTIME`, `WATCHLIST`, Telegram settings, `BOT_LANGUAGE=en|ar` for Arabic
Telegram messages, persistence paths, logging).

---

## Running

All commands assume the virtual environment is active:

```bash
source venv/bin/activate        # Windows: venv\Scripts\activate
```

**Live (paper/testnet) engine:**

```bash
python -m trading_bot
```

**One-off backtest** over the last `BACKTEST_BARS` closed bars, through the
*same* strategy and risk code as live trading (full cost model: spread,
slippage, commission, swap, simulated daily loss limit):

```bash
python -m trading_bot --backtest
```

**Check Telegram settings** (prints your chat id, sends a test message):

```bash
python -m trading_bot --telegram-test
```

The engine runs until interrupted. `SIGINT`/`SIGTERM` trigger a graceful
shutdown: the scheduler stops, open work is reconciled and monitoring closes.

### Running the full stack

1. **Start the bot** with `BROKER=binance`, your Binance testnet keys,
   `COMMITTEE_ENABLED=true`, `GEMINI_API_KEY`, and `SUPABASE_ENABLED=true` +
   `SUPABASE_URL` / `SUPABASE_SERVICE_KEY`.
2. **Open the dashboard** (Next.js + Vercel + Supabase) to watch it trade
   live: state cards, open positions with live PnL, the signals feed and
   realized trades — all updating via Supabase Realtime.

---

## Phase A — Analyst committee + Gemini director

When `COMMITTEE_ENABLED=true`, four analysts each produce a structured view of
the market for the symbol:

* **MovingAverageAnalyst** — trend/bias from the moving-average state.
* **MomentumAnalyst** — direction and strength of recent price action.
* **VolatilityAnalyst** — regime and stop suitability (Donchian/ATR).
* **SentimentAnalyst** — headline sentiment from the optional news feed.

Each returns a **bias + confidence + rationale**. The **Gemini** director
packages every analysis, the current live position and the risk budget, and
returns a single structured decision:

```
EXECUTE  → open (or flip) in the given side, subject to risk approval
HOLD     → suppress the new entry (exits still run)
CLOSE    → close the held position (can fire without a strategy signal)
```

An `EXECUTE` below `COMMITTEE_MIN_CONFIDENCE` is downgraded to `HOLD`. The
committee only **directs** — the risk engine still approves every order, and a
committee failure (unavailable/exception) leaves the signals untouched so a
flaky LLM can never stall trading.

## Phase B — Trade Supervisor

`TradeSupervisor` watches open trades every engine pass (after reconciliation,
so positions and fills are current). It manages exits actively instead of
leaving them to fixed stops:

* **Early-exit loser** — close once the loss reaches
  `early_exit_stop_fraction` of the planned stop distance.
* **Breakeven** — move the stop to breakeven once profit reaches `breakeven_r` R.
* **Trail winners** — after `min_profit_r` R, pull the stop up
  (`trail_pct` or `trail_r`) so winners can run.
* **Stop hit** — close on the broker stop (`trailing_stop` if already trailing,
  else `stop_loss`).

Each `ExitAction` is closed through the normal exit path; a position the broker
already closed is skipped by the supervisor's reconcile. A failed close is
retried on the next pass.

## Phase C — State/API layer

`StatePublisher` builds a live snapshot each iteration and upserts it to
Supabase over REST:

* **`bot_state`** — equity, balance, open-position count, circuit-breaker,
  data-stale, last signal, last committee decision, iteration.
* **`positions`** — open positions, upserted by symbol.
* **`signals`** — committee decisions, inserted.
* **`trades`** — realized broker deals, inserted.

`StateAPIServer` (stdlib `ThreadingHTTPServer`) serves `/api/state`,
`/api/positions` and `/api/health` on `0.0.0.0` as a fallback/polling channel.

## Phase D — Web dashboard

A **Next.js 14 (App Router)** responsive dashboard (phone + desktop) deployed
on **Vercel**, subscribing to the same Supabase tables via **Realtime**:

* State cards: equity, open positions, iteration, last signal/decision.
* Open positions table with live PnL.
* Recent signals feed (committee decisions).
* Realized trades table.

It degrades gracefully to a "not configured" state when the Supabase env vars
are missing. The bot writes with the service key; the dashboard reads and
subscribes with the anon key (RLS allows `SELECT`).

---

## Strategy and risk (current)

* **MA crossover** (`STRATEGY=ma_cross`, default 10/30) on closed bars; long
  **and** short (`ALLOW_SHORT`, default `true`), one trade at a time,
  flip = close then open. With `ALLOW_SHORT=false` a sell cross only closes a
  long and is ignored when flat.
* **Donchian breakout** (`STRATEGY=donchian`): enter on a close beyond the
  prior `DONCHIAN_PERIOD`-bar high/low **and** with the EMA trend; stops are
  `DONCHIAN_STOP_ATR_MULTIPLE` × ATR with target
  `DONCHIAN_REWARD_RISK` × stop distance.
* **Sizing by risk** — quantity whose loss at the stop equals the risk budget,
  rounded **down** to the broker lot/step. The budget is the *lower* of the
  per-trade limit (`MAX_PORTFOLIO_RISK_PCT` of equity, default 0.25%) and the
  remaining daily loss limit after today's realized losses and the planned risk
  of open positions. A single trade can never plan to lose more than the whole
  daily budget (`DAILY_LOSS_LIMIT_USD` or `DAILY_LOSS_LIMIT_PCT`, whichever is
  lower — $250 at $100k with defaults).
* **Entry filters** (entries only; exits never blocked): high-impact USD news
  blackout, wide-spread cap, daily rollover blackout, Friday-evening no-entry
  cut-off. A missing/stale news calendar blocks all entries (fail closed).
* **Pending exits survive restarts** (persisted to `PENDING_EXITS_FILE`);
  at startup and after missed bars, held positions are reviewed against the
  strategy's current state.

---

## Telegram messages

Telegram messages always describe **real, broker-confirmed events** — the bot
never invents a trade to look busy. Delivery runs on a background worker with
a bounded timeout, and deal notifications are idempotent (broker deal ids are
persisted to `TELEGRAM_STATE_FILE`, so restarts/reconnects/backfills never
resend).

Set `BOT_LANGUAGE=ar` for **Arabic** Telegram messages (startup, trades,
blocks, failures, heartbeat, daily summary). Terminal and log output always
stays English so one-line log layouts are never garbled by right-to-left text.

| Message | Meaning |
|---|---|
| `Bot started` / `Bot stopped` | Process started/stopped (demo mode, masked account, balance/equity, open positions). |
| `📊 SIGNAL` | The strategy produced a signal. **Not a trade.** |
| `TRADE BLOCKED` | Risk/filter rejection with the exact reason. |
| `ORDER FAILED` | The broker rejected the order (retcode shown). |
| `🟢/🔴 TRADE OPENED` | Broker-confirmed opening deal (BUY long / SELL short). |
| `⚪ TRADE CLOSED` | Broker-confirmed closing deal with realized P/L, reason and duration. |
| `HEARTBEAT` | Periodic health line (`OK` only when connected, data fresh, no errors). |
| `Daily summary` | Last-24-hours totals: opened/closed, wins/losses, gross/commission/swap/net P/L, open positions, daily-limit status. |

Setup: message `@BotFather`, `/newbot`, copy the token to `TELEGRAM_TOKEN`.
Open the bot, press **Start**, send a message, then run
`python -m trading_bot --telegram-test` to discover your `TELEGRAM_CHAT_ID`.
Set `TELEGRAM_ENABLED=true`.

---

## Testing and linting

```bash
# Tests (mocked broker/Telegram; no real account needed)
pytest -q

# Tests with coverage
pytest -q --cov=trading_bot

# Lint and type check (same commands as CI)
ruff check src tests
mypy src
```

The tests run on any system — without a Windows terminal they use a simulated
broker. CI enforces `pytest`, `ruff` and `mypy` on Python 3.10/3.12, Windows +
Linux.

## Research harness

One command backtests exported CSVs through the *same* strategy and risk code
as live trading, with all costs and lot rounding, and compares against
buy-and-hold gold on the same capital:

```bash
# Baseline (MA crossover, long-only, fixed % stops) — the reference variant.
python scripts/research.py --data data/xauusd_h1_train.csv --baseline \
    --walk-forward --events data/USD_high_impact_events.csv --log variants.jsonl

# Upgraded switches: ATR stops, H4 trend filter, long+short
python scripts/research.py --data data/xauusd_h1_train.csv \
    --htf-data data/xauusd_h4_train.csv --atr-period 14 --htf "4 hour" \
    --walk-forward --per-year
```

Walk-forward uses 2018–2024 data only; `*_test.csv` (held-out 2025–2026) is
refused unless `--allow-test-set` is passed for the single final evaluation.

---

## Verification status & disclaimer

Unit/integration tests, `ruff check` and `mypy` are enforced in CI (Python
3.10/3.12, Windows/Linux). **Passing tests, receiving signals and seeing fills
do not establish that the strategy is profitable.** Treat Telegram notifications
and the dashboard as an operations signal, not evidence of an edge.

The system is paper/testnet only by design. Real-money trading is never
activated by this repository. Before trusting any deployment, run a testnet
smoke test: start the bot, confirm the startup notification, and watch one
signal → risk-check → open → exit cycle in the logs.

## License

MIT — see [LICENSE](LICENSE).
