# HG Trading Bot

A risk-controlled algorithmic trading system built on a **clean-architecture**
codebase. A team of analyst components produce structured market analyses that a
**Gemini** "director" turns into a final `EXECUTE / HOLD / CLOSE` direction.
An independent **risk engine** remains the gatekeeper for new entries.
A **Trade Supervisor** actively manages exits on open trades, and a
**State/API layer** publishes the bot's live state to **Supabase** for a
responsive web dashboard.

**Testnet only.** Mainnet trading is rejected by configuration and by the
adapter. Binance entries now require a verified one-way account mode and two
exchange-hosted conditional orders (reduce-only stop-market and take-profit
market). Startup/loop reconciliation checks their quantity and side; if
protection is missing or mismatched, the bot attempts an emergency reduce-only
close and halts new entries. The supervisor's breakeven/trailing stop is also
synchronized to the exchange. This execution path still requires end-to-end
validation on Binance Futures Demo Trading before use. It is not a guarantee against
exchange outages, gaps or slippage.

> **Current instrument routing:** this project uses Binance Demo Trading only.
> `BTCUSDT` is the only execution-enabled contract. Binance production lists
> `XAUUSDT` for gold and `EURUSDUSDC` for EUR/USD exposure. The bot maps the
> internal names `XAUUSD` and `EURUSD` to those exact exchange IDs, but blocks
> entries until both contracts are confirmed on the configured Demo API and
> their exchange-hosted protective-order behavior is tested. A production
> listing is not proof of Demo availability. No MT5 or third-party CFD broker
> is required for these Binance contracts.

---

## Morocco: regional and regulatory checks

This repository is simulation-only and does not determine whether a product is
legally available to a Morocco resident. Binance states that TradFi Perps are
subject to regional restrictions and that eligibility depends on the verified
account location. Confirm that the specific contracts appear in your own
Binance Demo account before testing them.

The Moroccan Office des Changes published a warning on 21 December 2026 stating
that transactions using virtual currencies may violate exchange-control
regulations. That notice does not specifically classify every Binance
TradFi derivative contract. Its application to USDT/USDC-settled derivatives
requires clarification from the relevant Moroccan authority or qualified
local counsel. Do not treat Binance website access as legal authorization.

Official references:
- [Binance TradFi Perpetuals: regional availability and API support](https://www.binance.com/en/support/faq/detail/1b88e951ee42414396b0c3a86ba4be4f)
- [Binance EUR/USD contract launch notice](https://www.binance.com/en/support/announcement/detail/fb1d142e0ac148b29bfde744e5f50928)
- [Moroccan Office des Changes notice, 21 December 2026](https://www.oc.gov.ma/en/actualites/nouvelle-mise-en-garde-des-autorites-financieres-contre-lutilisation-des-monnaies)

## Design principles

* **Risk first** — an independent risk engine approves or rejects new entries;
  exit-only paths remain available when entries are blocked.
* **Paper/Demo Trading only** — the broker adapter refuses to send orders unless it
  is connected to the Binance Demo Trading. Live trading is never activated by this
  repository.
* **AI directs, risk decides** — Gemini gives direction (`EXECUTE / HOLD /
  CLOSE`); the risk engine still sizes, caps and approves every order.
* **Clean architecture** — market data, broker, risk, strategy, order
  management, persistence, backtesting and monitoring are separated and
  injected into the engine. The engine owns no trading logic — it orchestrates.
* **Closed-candle data** — validation and freshness checks exclude malformed
  or still-forming bars; backtests model costs but do not guarantee live results.
* **Observable** — structured logging, health checks, Telegram alerts and
  optional Supabase state publication. Keep API credentials in server-side
  environment variables, never in the web client.

---

## Architecture overview

The project was built in four phases. Each phase is independently wired into
the same `TradingEngine`.

| Phase | Component | What it does |
|-------|-----------|--------------|
| **A** | Analyst committee + Gemini director | Four analysts (MA, momentum, volatility, sentiment) each emit a bias + confidence + rationale. A **Gemini** director packages them, the live position and the risk budget, and returns the final `EXECUTE / HOLD / CLOSE` decision. The risk engine still gates every order. |
| **B** | Trade Supervisor | Actively watches open trades every engine pass — trails winners, early-exits losers, lets runners run. Broker-agnostic: it submits market closes against positions still reported open and reconciles each pass. |
| **C** | State/API layer | Publishes live state, positions, signals and trades to **Supabase** (real-time). Also exposes a built-in HTTP state API (`/api/state`, `/api/positions`, `/api/health`) as a fallback/polling channel. |
| **D** | Web dashboard | A responsive **Next.js** dashboard that polls published Supabase state and positions, shows matching bot candles when available, and offers a clearly labelled browser-only practice simulator. |

### The trading loop (one engine pass)

```
                ┌─────────────────────────────────────────────────────────┐
                │                    TradingEngine.run_iteration()          │
                └─────────────────────────────────────────────────────────┘
   1  Market data        fetch fresh bars per symbol (watchlist)
   2  Deal sync          read broker deal history → realized losses → risk engine
   3  HALT check         if the risk engine is halted, block new entries (exits still run)
   4  Strategy           generate signals from bars (mean reversion: Bollinger bounce + RSI)
   5  Committee gate     (Phase A) Gemini director → EXECUTE / HOLD / CLOSE
   6  Position review    re-evaluate positions after missed/stale bars
   7  Risk approval      (gatekeeper) size, cap, approve/reject each signal
   8  Entry filters      news blackout, wide spread, session rules (entries only)
   9  Order management   approved entries are sent only with verified exchange-side SL/TP protection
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
├── scripts/
│   ├── research.py           # Walk-forward research harness over CSVs
│   └── verify_binance_demo.py # Read-only Demo API smoke check
├── src/trading_bot/
│   ├── __main__.py           # Entry point: Demo Trading loop, --backtest, --telegram-test
│   ├── engine.py             # Central trading engine (orchestrates the loop)
│   ├── lifecycle.py          # Start-up / graceful shutdown / signal handlers
│   ├── scheduler.py          # Trading-loop cadence (SLEEPTIME)
│   ├── state.py              # Shared application state
│   ├── cache.py              # Thread-safe TTL cache
│   ├── logging_config.py     # Structured rotating logger
│   ├── instrument.py         # Contract size, lot steps and rounding
│   ├── trade_ledger.py       # Persistent FIFO trade ledger
│   ├── exceptions.py         # Custom exception hierarchy
│   ├── analysts/             # Phase A: MA, momentum, volatility, sentiment analysts
│   ├── committee/            # Phase A: Committee engine, decision contract, prompts
│   ├── llm/                  # Phase A: Gemini client (+ base)
│   ├── supervisor/           # Phase B: TradeSupervisor + ExitAction
│   ├── api/                  # Phase C: StatePublisher + StateAPIServer
│   ├── backtest/             # Backtesting engine and metrics
│   ├── broker/               # Binance broker adapter (Demo Trading only)
│   ├── config/               # Validated settings (paper/Demo Trading only)
│   ├── data/                 # Market data, calendar, validation, news sentiment
│   ├── db/                   # SQLite models, migrations and repository
│   ├── monitoring/           # Health checks, notifier, reports
│   ├── order/                # Order lifecycle and order manager
│   ├── risk/                 # Independent risk engine and rules
│   └── strategy/            # Strategy base, indicators, signals
└── tests/
    ├── unit/                 # Unit tests
    └── integration/          # End-to-end pipeline tests
```

---

## Requirements

* **Python 3.14** (64-bit, Windows).
* A **Binance USD-M Futures Demo Trading** account — create a key pair at
  <https://demo.binance.com/en/my/settings/api-management>.
* The project is developed and CI-tested on Windows with Python 3.14.
* Optional: a **Gemini** free API key from
  <https://aistudio.google.com/app/apikey> (for the analyst committee).
* Optional: a **Telegram** bot + chat id (for alerts, incl. Arabic messages).
* Optional: a **Supabase** project + service key (for the web dashboard).

---

## Installation

1. Clone the repository:
   ```powershell
   git clone https://github.com/grigah-coder/HG-Trading-Bot.git
   cd HG-Trading-Bot
   ```

2. Create and activate a virtual environment:
   ```powershell
   python -m venv venv
   .\venv\Scripts\Activate.ps1
   ```

3. Install dependencies:
   ```powershell
   python -m pip install -e ".[dev]"
   ```

4. Configure your environment:
   ```powershell
   Copy-Item .env.example .env
   # Edit .env. See "Configuration" below. Never commit .env.
   ```

5. Verify the Binance Demo API before starting the bot:
   ```powershell
   python scripts/verify_binance_demo.py
   ```
   This is a read-only check. It does not submit, cancel, or modify orders.

---

## Configuration

All operational values are environment variables (loaded from a `.env` file).
Every value is validated on startup. **Live / mainnet trading is disabled by
design** — the validator rejects `LIVE_TRADING_ENABLED=true`,
`TRADING_MODE=live`, or `BINANCE_DEMO_TRADING=false`.

### Broker (Binance only)

| Variable | Default | Meaning |
|---|---|---|
| `BROKER` | `binance` | Always `binance` (MetaTrader5/Alpaca removed) |
| `BINANCE_API_KEY` / `BINANCE_API_SECRET` | — | Binance **Demo Trading** key pair |
| `BINANCE_DEMO_TRADING` | `true` | Must stay `true` (mainnet refused) |
| `BINANCE_SYMBOL` | `BTCUSDT` | Bitcoin against USDT |
| `BINANCE_FUTURES` | `true` | USD-M Futures (spot Demo Trading if `false`) |

### Phase A — Analyst committee + Gemini

| Variable | Default | Meaning |
|---|---|---|
| `COMMITTEE_ENABLED` | `false` | Turn on the analyst committee + Gemini director |
| `GEMINI_API_KEY` | — | Gemini free API key. **Default path.** |
| `GEMINI_MODEL` | `gemini-2.0-flash` | Director model |
| `COMMITTEE_MIN_CONFIDENCE` | `0.5` | `EXECUTE` below this confidence → `HOLD` |
| `COMMITTEE_GATE_ENTRIES` | `false` | `true`: committee `HOLD` can suppress a strategy entry; risk checks still gate every order |
| `COMMITTEE_REQUIRE_CONSENSUS` | `false` | `true`: an entry needs a strict majority of all configured analysts in its direction, with no directional opposition (neutral analysts abstain) |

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
| `SUPABASE_OWNER_ID` | — | UUID of the single Supabase Auth user allowed to read the bot's rows |
| `SUPABASE_PUBLISH_STATE` | `true` | Upsert `bot_state` + `positions` |
| `SUPABASE_PUBLISH_SIGNALS` | `true` | Insert committee decisions to `signals` |
| `SUPABASE_PUBLISH_TRADES` | `true` | Publish deduplicated broker income events to `trades` (requires the migration below) |
| `STATE_API_ENABLED` | `false` | Built-in HTTP state API (fallback/polling) |
| `STATE_API_HOST` / `STATE_API_PORT` | `127.0.0.1` / `8787` | Local-only HTTP state API bind; expose remotely only behind authenticated proxy |

**Supabase schema**: `bot_state` (singleton, id=1), `positions` (PK symbol),
`signals`, and `trades`. The bot writes with the service key and the dashboard
polls with the anon key. Review RLS before deployment: anonymous `SELECT`
exposes account information. Publish failures are logged and never affect the
trading loop; unavailable snapshots are not published as flat accounts. Apply
[`supabase/migrations/20261224000000_broker_income_identity.sql`](supabase/migrations/20261224000000_broker_income_identity.sql)
to the existing Supabase database before enabling income publication. Older
rows without broker IDs cannot be automatically deduplicated.

**Website shows "no connection" / old data while the bot keeps trading?**
Publishing is read-only telemetry and never blocks trading, so a broken
bot↔website link fails silently in the UI. Usual causes, in order:
(1) the bot was *started* with `SUPABASE_ENABLED=false` or incomplete
`SUPABASE_*` values — fix `.env` and, with current code, the publisher
hot-reloads it within ~15s **without restarting the bot**; for a bot already
running older code, use the sidecar below instead of stopping it;
(2) `SUPABASE_URL` pasted with a trailing `/rest/v1` (now auto-stripped) or
`SUPABASE_SERVICE_KEY` set to a publishable (`sb_publishable_...`) key —
writes need the secret (`sb_secret_...`, sent via the `apikey` header only)
or legacy `service_role` JWT; (3) `SUPABASE_OWNER_ID` differs from the
website login user — RLS then hides every row; (4) the website was built
before `NEXT_PUBLIC_SUPABASE_*` were set (redeploy the site only).

```powershell
# Sidecar: reconnects the dashboard next to the ALREADY-RUNNING bot.
# Read-only (account/positions/closed candles), never touches the bot
# process or its positions. Separate terminal, same venv/.env:
.\venv\Scripts\python.exe scripts\publish_state.py --once   # diagnose + one publish
.\venv\Scripts\python.exe scripts\publish_state.py          # loop; Ctrl+C stops only the sidecar
```

Stop the sidecar before restarting the bot on fixed code (the bot then
publishes itself). If the broker drops out after a good snapshot, the
publisher now re-sends the last complete state marked `data_stale=true`
instead of letting the dashboard freeze on an ancient timestamp.

### Strategy, risk, scheduling, alerting

See `.env.example` for the full annotated list (the only strategy is mean
reversion, `MR_*` parameters,
entry filters, risk limits,
`SLEEPTIME`, `WATCHLIST`, Telegram settings, `BOT_LANGUAGE=en|ar` for Arabic
Telegram messages, persistence paths, logging).

---

## Running

All commands below assume the PowerShell virtual environment is active:

```powershell
.\venv\Scripts\Activate.ps1
```

**Demo Trading engine:**

```powershell
python -m trading_bot
```

**One-off backtest** over the last `BACKTEST_BARS` closed bars, through the
*same* strategy and risk code as Demo Trading (full cost model: spread,
slippage, commission, swap, simulated daily loss limit):

```powershell
python -m trading_bot --backtest
```

**Check Telegram settings** (prints your chat id, sends a test message):

```powershell
python -m trading_bot --telegram-test
```

The engine runs until interrupted. `SIGINT`/`SIGTERM` trigger a graceful
shutdown: the scheduler stops, open work is reconciled and monitoring closes.

### Running the full stack

1. **Start the bot** with your Binance Demo Trading keys,
   `COMMITTEE_ENABLED=true`, `GEMINI_API_KEY`, and `SUPABASE_ENABLED=true` +
   `SUPABASE_URL` / `SUPABASE_SERVICE_KEY` / `SUPABASE_OWNER_ID`.
2. **Open the dashboard** (Next.js + Supabase) to view the latest published
   Demo Trading state, matching position snapshots and available bot candles. State
   is polled every 30 seconds. Market cards and the practice simulator use
   labelled example prices; browser practice orders never reach the broker.
   See [web/README.md](web/README.md) for setup and data limitations.

---

## Phase A — Analyst committee + Gemini director

When `COMMITTEE_ENABLED=true`, four analysts each produce a structured view of
the market for the symbol:

* **BollingerAnalyst** — band extremes confirmed by RSI (bounce/fade setups).
* **MomentumAnalyst** — direction and strength of recent price action.
* **ATRAnalyst** — volatility regime (compressed / normal / stretched).
* **SentimentAnalyst** — headline sentiment from the optional news feed.

Each returns a **bias + confidence + rationale**. The **Gemini** director
packages every analysis, the current live position and the risk budget, and
returns a single structured decision:

```
EXECUTE  → open (or flip) in the given side, subject to risk approval
HOLD     → suppress the new entry (exits still run)
CLOSE    → close the held position (can fire without a strategy signal)
```

An `EXECUTE` below `COMMITTEE_MIN_CONFIDENCE`, with an invalid confidence or
without an explicit side, is downgraded to `HOLD`. Optional consensus and the
short-selling setting are enforced for both Gemini and fallback voting. The
fallback averages directional confidence rather than adding weak votes into a
false high-confidence result. If an analyst or the enabled committee fails,
new entries are suppressed while exit-only signals remain available; an LLM
failure still falls back to the deterministic vote. The independent risk
engine remains the final gatekeeper.

## Phase B — Trade Supervisor

`TradeSupervisor` watches open trades every engine pass (after reconciliation,
so positions and fills are current). It manages exits actively instead of
leaving them to fixed stops:

* **Early-exit loser** — close once the loss reaches
  `early_exit_stop_fraction` of the planned stop distance.
* **Breakeven** — move the stop to breakeven once profit reaches `breakeven_r` R.
* **Trail winners** — after `min_profit_r` R, pull the stop up
  (`trail_pct` or `trail_r`) so winners can run.
* **Stop hit** — attempt a market close when the software stop is reached
  (`trailing_stop` or `stop_loss`).

Breakeven and trailing changes are synchronized to a replacement exchange
STOP_MARKET order before the old stop is cancelled. The exchange SL/TP orders
remain active while the process is offline. If stop replacement or protection
reconciliation cannot be verified, the risk circuit breaker blocks new entries.
A close action uses the reduce-only market path; failed closes are retried when
broker data is available. Hedge-mode portfolios are rejected rather than
managed ambiguously.

## Phase C — State/API layer

Built-in HTTP state API (`STATE_API_ENABLED`): `GET /api/state` includes
`halt_reason` when the risk circuit breaker is tripped. Manual recovery
without restarting the process:

* `POST /api/reset-circuit-breaker` — clear a tripped breaker
* `POST /api/reset-daily-state` — clear day-scoped profit-target / trade-cap /
  consecutive-loss pauses
* CLI: `python -m trading_bot --reset-circuit-breaker` and
  `python -m trading_bot --reset-daily-state`

`StatePublisher` builds a live snapshot each iteration and upserts it to
Supabase over REST:

* **`bot_state`** — equity, balance, open-position count, circuit-breaker,
  data-stale, last signal, last committee decision, iteration.
* **`positions`** — open positions, upserted by symbol; closed rows are pruned
  only after a successful, complete broker snapshot and position upsert.
* **`signals`** — committee decisions, inserted with their symbol.
* **`trades`** — income records with broker IDs and event timestamps, not
  necessarily complete entry/exit trades. Publication is idempotent after the
  migration; previously published legacy rows may still be duplicated.
* **`bot_state.raw.market_bars`** — up to 100 validated candles per symbol from
  the latest bot pass, for a read-only chart when its timeframe matches.

If account or positions are unavailable the publisher skips the snapshot
rather than reporting a fresh flat account. Binance income history is checked
account-wide, splitting capped pages; incomplete history or non-USDT income
blocks entries. Negative income events, including transfers, are conservatively
reserved against the daily loss budget rather than netted against profits.
`StateAPIServer` serves
`/api/state`, `/api/positions` and `/api/health`; it has **no authentication**,
so keep it on a trusted network or behind an authenticated proxy.

## Phase D — Web dashboard

The **Next.js 15** Arabic/RTL dashboard works on desktop and mobile. It polls
published state every 30 seconds, shows only fresh, matching broker-position
snapshots, and uses matching bot candles when available. Other chart data,
market cards, educational patterns and browser-only practice positions are
labelled as examples. The web app cannot place broker orders, control the bot,
or start training. It does not derive a win rate from income records.

See [web/README.md](web/README.md) for setup and data limitations. The anon
key is public; permissive Supabase `SELECT` policies expose account and trading
information. Configure suitable RLS/authentication before sharing a deployment.

---

## Strategy and risk (current)

* **Daily performance management** (entry-only; exits are never blocked):
  once the day's realized net P&L reaches `DAILY_PROFIT_TARGET_USD` /
  `DAILY_PROFIT_TARGET_PCT` (lower of the two, disabled by default), no new
  positions are opened for the rest of the market day while existing
  positions keep being managed. `MAX_TRADES_PER_DAY` caps new positions per
  market day; `MAX_CONSECUTIVE_LOSSES` arms a time-based pause
  (`CONSECUTIVE_LOSS_COOLDOWN_MINUTES`, 0 = until the next market day) after
  that many consecutive losing trades — a win resets the streak but does not
  lift an armed cooldown. Position size is never increased after losses (no
  martingale, no loss-recovery multipliers). All state is persisted in
  `RISK_STATE_FILE`, is restart-safe, and follows the market timezone;
  results are fed from broker-confirmed Binance `REALIZED_PNL` income events
  (fees/funding keep the existing conservative loss-only path) and, in
  backtests, from simulated trade closes on simulated time. There is no
  daily return target by default — set one only with quantitative
  justification. A no-trade day is preferable to a forced trade.
* **Signal quality score** (`strategy/quality.py`): every entry signal
  carries a deterministic [0, 1] score of the independent evidence behind
  it — EMA(200) alignment and slope, ADX/DI agreement, RSI momentum band
  (overextension penalized), and ATR% sanity. The score is always recorded
  in signal metadata and per-trade in backtests; `by_quality_bucket` reports
  let you validate a threshold before enabling it. The *entry filter*
  (`SIGNAL_QUALITY_FILTER_ENABLED` + `MIN_SIGNAL_QUALITY`) is off by default:
  enabled, it turns weak (or unscored) signals into exit-only ones. Raise
  `INDICATOR_LOOKBACK` to ≥ 240 bars so signals can be scored.

* **Regime gate** (enabled by default): the strategy refuses new entries in
  UNKNOWN (insufficient history), ABNORMAL (extreme candle/gap) and
  HIGH_VOLATILITY states; RANGE and TREND regimes are allowed. Opposite-side
  exits are never blocked. This is a deterministic filter, not a
  profitability guarantee; thresholds require instrument/timeframe-specific
  out-of-sample validation.
* **Mean reversion** (the only signal strategy): enter on the bounce back
  inside a Bollinger band after a close outside it, with RSI turning away
  from the extreme (`MR_*` parameters, ATR stops by default; long
  **and** short via `ALLOW_SHORT`, default `true`). Designed for frequent
  range/scalp signals on short timeframes — on the execution-ready
  `BTCUSDT`, use a short timeframe (e.g. `INDICATOR_TIMEFRAME=1m`) with a
  fast `SLEEPTIME`. Spread/fee are paid on every trade, so validate with
  `scripts/research.py` before Demo use, and note the strict committee
  consensus (`COMMITTEE_REQUIRE_CONSENSUS=true`) will veto most
  counter-trend bounces.
* **Sizing by risk** — `size = (equity * risk_per_trade) / abs(entry - stop)`,
  rounded **down** to the broker lot/step, then clamped to min-notional,
  `MAX_POSITION_NOTIONAL` / `POSITION_SIZE_PCT`, per-trade count caps, and
  available margin. `risk_per_trade` is `MAX_PORTFOLIO_RISK_PCT` (alias
  `RISK_PER_TRADE`, default 0.5% of equity), further capped by the remaining
  daily loss budget after today's realized losses and open planned risk.
  Missing/invalid inputs or a zero stop distance return size `0` and log
  `ENTRY_SUPPRESSED reason=MIN_SIZE` (no crash, no silent skip).
* **Stops and targets** — stop distance is `ATR(atr_period) * atr_stop_mult`
  when ATR stops are enabled (`MR_ATR_PERIOD` > 0); take-profit is the
  configured R-multiple (`MR_TAKE_PROFIT_ATR_MULTIPLE`) times that stop
  distance. Fixed `STOP_LOSS_PCT` / `TAKE_PROFIT_PCT` are the fallback when
  ATR is off. The **Binance USD-M Futures adapter installs and verifies
  exchange-hosted (server-side) reduce-only SL/TP** on every entry; if the
  adapter did not support server-side protection, stops would be tracked
  only locally by the supervisor (they are not — Demo Futures requires
  verified exchange SL/TP or the entry is emergency-closed).
* **Entry filters** (entries only; exits never blocked): high-impact USD news
  blackout, wide-spread cap, daily rollover blackout, Friday-evening no-entry
  cut-off. A missing/stale news calendar blocks all entries (fail closed).
* **Pending exits survive restarts** (persisted to `PENDING_EXITS_FILE`);
  at startup and after missed bars, held positions are reviewed against the
  strategy's current state.

### Troubleshooting HOLD

The mean-reversion entry requires a Bollinger-band re-entry and an RSI turn.
These defaults widen the setup and execution budgets for the 1-minute Demo
strategy while the independent daily risk stop remains active:

| Environment variable | New default | Effect |
|---|---:|---|
| `MR_RSI_OVERSOLD` | `40` | Accepts a bounce whose prior RSI is up to 55 (`oversold + 15`). |
| `MR_RSI_OVERBOUGHT` | `60` | Accepts a sell setup whose prior RSI is down to 45 (`overbought - 15`). |
| `MR_BB_STDDEV` | `1.5` | Moves the bands inward so more excursions can re-enter. |
| `MAX_SPREAD_PCT` | `0.001` | Allows spreads up to 0.1% of mid-price. |
| `MAX_PORTFOLIO_RISK_PCT` | `0.005` | Sets the planned per-trade risk budget to 0.5% of equity. |
| `DAILY_LOSS_LIMIT_USD` | `500` | Absolute daily loss ceiling; the lower USD/percentage ceiling binds. |
| `DAILY_LOSS_LIMIT_PCT` | `0.005` | Sets the percentage daily loss ceiling to 0.5% of equity. |

### Mean-reversion signal quality

`MR_BB_PERIOD` and `MR_BB_STDDEV` configure the Bollinger window and band width;
bands use the sample standard deviation (`ddof=1`). `MR_RSI_PERIOD`,
`MR_RSI_OVERSOLD`, and `MR_RSI_OVERBOUGHT` configure Wilder RSI and its turn
levels. RSI seeds average gains and losses with the first period's SMA, then
updates them with alpha `1 / period`.

The optional entry filters default off. Set `MR_VOLATILITY_FILTER_ENABLED=true`
to block entries while `ATR(MR_ATR_PERIOD) / price` is below `MR_MIN_ATR_PCT`.
Set `MR_TREND_FILTER_ENABLED=true` to block longs when the fast EMA is below
the slow EMA by at least `MR_TREND_SLOPE_THRESHOLD * price`, and shorts for
the symmetric uptrend. `MR_TREND_EMA_FAST_PERIOD` and
`MR_TREND_EMA_SLOW_PERIOD` set those windows. Filtered signals remain
exit-only so they can still close an existing position.

Each mean-reversion signal carries confidence in `[0, 1]`:
`clamp((band_depth + rsi_extremity + filter_agreement) / 3, 0, 1)`. Band depth
measures twice the normalized re-entry progress from the outer band toward the middle, RSI
extremity measures the prior RSI's distance beyond the configured extreme, and filter
agreement is the average pass value of enabled optional filters (one when
both are disabled). The committee combines its conviction with this score;
the risk engine scales the maximum allowable size by the resulting confidence.

These values are defaults for a fresh `.env` copied from `.env.example`.
Existing `.env` values override them. `REGIME_FILTER_ENABLED`, risk account
validation, position caps, news/session rules, and broker-data fail-closed
behavior remain active. A HOLD with no generated signal is different from a
risk rejection; check the `ENTRY_SUPPRESSED reason=...` log line for the gate
that stopped a particular entry. Account, position, income-history, or market
data unavailability intentionally has no synthetic fallback: restore the
Demo connection/data and let the bot reassess. Position sizing intentionally
rounds down to the broker lot step; it refuses a trade when even the minimum
lot exceeds the risk budget. The spread filter blocks only when spread is
strictly greater than the configured cap. Daily profit and trade-count limits
roll over on the next market day, and a configured consecutive-loss cooldown
expires at its stored timestamp.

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
| `Bot started` / `Bot stopped` | Process started/stopped (Demo Trading mode, masked account, balance/equity, open positions). |
| `📊 SIGNAL` | The strategy produced a signal. **Not a trade.** |
| `TRADE BLOCKED` | Risk/filter rejection with the exact reason. |
| `ORDER FAILED` | The broker rejected the order (broker code shown). |
| `🟢/🔴 TRADE OPENED` / `⚪ TRADE CLOSED` | Sent for actual fill-type broker deals only; Binance income events do not prove a fill and do not trigger these messages. |
| `HEARTBEAT` | Periodic health line (`OK` only when connected, data fresh, no errors). |
| `Daily summary` | For Binance, tracked income/debits and risk status, not trade counts or win rates. |

Setup: message `@BotFather`, `/newbot`, copy the token to `TELEGRAM_TOKEN`.
Open the bot, press **Start**, send a message, then run
`python -m trading_bot --telegram-test` to discover your `TELEGRAM_CHAT_ID`.
Set `TELEGRAM_ENABLED=true`.

---

## Testing and linting

```powershell
# Tests (mocked broker/Telegram; no real account needed)
pytest -q

# Tests with coverage
pytest -q --cov=trading_bot

# Lint and type check (same commands as CI)
ruff check src tests
mypy src
```

The tests run on any system — the Binance adapter is driven by a fake ccxt
client in the tests, so no real account or network is required. CI enforces
`pytest`, `ruff` and `mypy` on Windows with Python 3.14.

## Research harness

One command backtests exported CSVs through the *same* strategy, risk and
Trade Supervisor exit logic as Demo Trading, with all costs and lot rounding
(Binance USD-M taker fee 0.05% per fill, spread, slippage, swap), and compares
against buy-and-hold on the same capital:

```powershell
# Mean-reversion strategy on the shipped 2022-2026 hourly BTCUSDT history.
python scripts/research.py --data data/btcusdt_h1_full.csv \
    --per-year --log variants.jsonl

# Walk-forward evaluation uses pre-2025 folds only (2022-2024 here).
python scripts/research.py --data data/btcusdt_h1_full.csv \
    --walk-forward
```

Pass `--events <calendar.csv>` to add an optional high-impact USD news blackout
calendar.

The research CLI applies the runtime regime filter and Trade Supervisor by
default, matching Demo Trading. `--disable-supervisor` runs bracket exits only. Instrument sizing defaults are resolved per symbol
(`BTCUSDT`: contract 1, volume min/step 0.001, 1 decimal; `XAUUSD`: contract
100, volume min/step 0.01, 2 decimals) and every default can be overridden
with `--contract-size`, `--volume-min`, `--volume-step`, `--digits`,
`--commission-pct` and `--commission-per-lot`.

The supervisor simulation evaluates early-exit/breakeven/trailing at each bar
close, checks tightened stops intrabar from the next bar (like the live
exchange-side stop sync), and fills at the bar close/stop with normal costs. It
is an approximation of the live loop cadence, not a tick-accurate replay.

Reports include daily-consistency metrics (% profitable/losing days, avg/best/
worst day, max daily loss, trades/day, win/loss streaks), performance
attribution by market regime and exit reason, and a signal-quality bucket
table — so thresholds (regime, quality) are chosen on evidence, and every
report is compared against the buy-and-hold benchmark on the same capital.
`--min-quality X` enables the quality entry filter for a run; scores are
recorded on every trade either way. `--events ...` optionally adds a
high-impact USD news blackout calendar when such a CSV is available.

Walk-forward uses 2018-2024 data only; `*_test.csv` (held-out 2025-2026) is
refused unless `--allow-test-set` is passed for the single final evaluation.
`--data data/btcusdt_h1_full.csv` contains 2025+ bars and should be used for
out-of-sample checks only after fixing any configuration on pre-2025 bars.

---

## Verification status & disclaimer

Unit/integration tests, `ruff check` and `mypy` are enforced in CI (Windows,
Python 3.14). **Passing tests, receiving signals and seeing fills
do not establish that the strategy is profitable.** Treat Telegram notifications
and the dashboard as an operations signal, not evidence of an edge.

The system is Demo Trading-only by design. Real-money trading is never activated by
this repository. Before trusting any deployment, run a Demo Trading smoke test:
start the bot, confirm the startup notification, and watch one
signal → risk-check → open → exit cycle in the logs.

## License

MIT — see [LICENSE](LICENSE).
