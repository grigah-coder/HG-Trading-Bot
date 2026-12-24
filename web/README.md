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

- **Normalized schemas** for `trades`, `training_runs`, and `evaluations`
  (see `src/lib/types.ts`). The API layer (`src/lib/api.ts`) is the single
  seam between UI and backend — it ships with mock data so the app is fully
  functional standalone.
- **Mock endpoints first** — when live backend hooks (the bot's HTTP state API
  or Supabase tables) are unavailable, the app uses stubbed data. Each function
  maps to a real `fetch` once those endpoints exist; signatures stay the same.
- **Simulated metrics labeled** — all backtest/simulated figures carry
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
│       ├── api.ts           # API contract + mock endpoints + guards
│       ├── store.tsx        # shared app state (activeAsset, tabs)
│       └── format.ts        # formatting helpers
├── package.json
├── tsconfig.json
└── next.config.js
```

## Connecting to the live bot

The API layer is the integration seam. To wire real data, replace the mock
bodies in `src/lib/api.ts` with `fetch` calls to:

- **Bot state API** — `GET /api/state`, `/api/positions` (when
  `STATE_API_ENABLED=true` on the bot).
- **Supabase** — the `trades`, `training_runs`, `evaluations` tables.

The function signatures and return types are already normalized, so the UI
components do not need to change.
