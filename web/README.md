# HG Trading Bot — Web App

Arabic RTL trading dashboard for the [HG-Trading-Bot](../README.md) project.
Built with **Next.js 14 (App Router)**, **TypeScript**, and a dark theme.

## Features

- **RTL & Arabic localization** — `dir="rtl"`, Arabic UI throughout, clean
  dark theme.
- **Shared asset state** — `activeAsset` (`All`, `Gold`, `EUR`, `BTC`) is
  global via a React context store; switching it on one view filters every
  other view instantly.
- **Bottom navigation (5 tabs)** — Home, Trades, Chart, Bot, Panels.
- **Trades tab** — KPI strip (Net PnL, Win Rate %, Trade Count) filtered by
  asset + time window; `Results` / `History` sub-tabs; trade rows with asset,
  side, lot size, source badge (`Bot`/`Manual`), `entry → exit` price and
  realized PnL.
- **Panels tab** — `Performance`, `Training`, `Manager`, `Members`, `Patterns`
  sub-tabs. The Training card shows a maturity/cooldown verdict, objective
  selector (`High Accuracy`, `Balanced`, `Higher Profit`), accuracy bars with
  a breakeven reference line, a `Train Team Now` action, pause/resume notices
  on manual trades/exits, and counters (learned hours, pending-outcome hours,
  included user trades).

## Data & guardrails

- **Real data from Supabase** — the API layer (`src/lib/api.ts`) reads live
  rows from the Supabase instance the bot already publishes to:
  - `trades` → Trades tab (realized PnL, win rate, trade count).
  - `bot_state` → Bot tab (running, mode, broker, equity, balance, free
    margin, open positions, last iteration, last signal/decision, circuit
    breaker, data staleness).
  - `positions` / `signals` are available for future views.
- **Graceful mock fallback** — when Supabase is unconfigured
  (`NEXT_PUBLIC_SUPABASE_URL` / `NEXT_PUBLIC_SUPABASE_ANON_KEY` missing) or a
  query returns nothing, the app falls back to representative mock data so the
  UI remains usable during development. Real trades are marked `verified: true`;
  mock ones carry `simulated: true`.
- **Normalized schemas** for `trades`, `training_runs`, and `evaluations`
  (see `src/lib/types.ts`). The API layer is the single seam between UI and
  backend — UI components never touch Supabase directly.
- **Simulated metrics labeled** — backtest/simulated figures carry
  `simulated: true` and are rendered with a "غير موثّق" (non-verified) tag
  until backed by broker execution.
- **Auth + rate-limiting on training triggers** — `triggerTraining` requires
  an auth token and enforces a 30s cooldown per objective.

## Getting started

```bash
cd web
npm install
npm run dev      # http://localhost:3000
```

## Build & lint

```bash
npm run build    # type-check + production build
npm run lint     # ESLint
```

## Structure

```text
web/
├── src/
│   ├── app/
│   │   ├── layout.tsx       # RTL, dark theme root
│   │   ├── page.tsx         # app shell + tab routing
│   │   └── globals.css      # dark theme styles
│   ├── components/
│   │   ├── BottomNav.tsx    # 5-tab bottom navigation
│   │   ├── AssetPicker.tsx  # shared activeAsset control
│   │   ├── HomeView.tsx
│   │   ├── TradesView.tsx   # KPIs + Results/History + trade rows
│   │   ├── ChartView.tsx
│   │   ├── BotView.tsx
│   │   ├── PanelsView.tsx   # 5 sub-tabs + training card
│   │   └── icons.tsx
│   └── lib/
│       ├── types.ts         # canonical schemas (trades/training/evals)
│       ├── api.ts           # API contract + Supabase-backed data + guards
│       ├── supabase.ts      # lightweight PostgREST client
│       ├── store.tsx        # shared app state (activeAsset, tabs)
│       └── format.ts        # formatting helpers
├── package.json
├── tsconfig.json
└── next.config.js
```

## Connecting to the live bot

Real data wiring is **done**. The app reads directly from the bot's Supabase
instance via a lightweight PostgREST client (`src/lib/supabase.ts`) — no
`@supabase/supabase-js` dependency.

The bot already writes to these tables (`src/trading_bot/api/publisher.py` +
`src/trading_bot/db/migrations.py`):

| Supabase table | Written by bot | Read by web app |
| --- | --- | --- |
| `trades` | realized deals (symbol, side, qty, price, realized_pl, reason) | Trades tab |
| `bot_state` | 1-row snapshot (running, equity, positions, last signal/decision) | Bot tab |
| `positions` | open positions | (available for future views) |
| `signals` | committee signals | (available for future views) |

To go fully live:

1. **Supabase env vars** — set `NEXT_PUBLIC_SUPABASE_URL` and
   `NEXT_PUBLIC_SUPABASE_ANON_KEY` on the Vercel project (both already
   configured for `hg-trading-bot-web`). RLS allows anonymous `SELECT`, so
   the anon key is enough for reads.
2. **Run the bot** so it publishes rows — see the root
   [README](../README.md) for bot setup. The bot's
   `PUBLISH_TRADES=true` and `STATE_API_ENABLED` settings control what it
   writes.
3. **Bot control API** (start/stop/pause, committee toggle) — the UI reserves
   the control buttons; wire them to the bot's HTTP control endpoints when
   `STATE_API_ENABLED=true` is set.

The function signatures and return types are normalized, so the UI components
do not need to change when data sources evolve.
