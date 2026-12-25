# HG Trading — web dashboard

A responsive Arabic/RTL dashboard for the [HG Trading Bot](../README.md), built
with Next.js 15 and TypeScript. The bot itself remains **Binance testnet only**.

## What is real and what is an example?

- The chart, market cards, technical summary and pattern library use clearly
  labelled **illustrative data** unless a matching, recent candle snapshot is
  published by the bot. Example prices are not live quotes or recommendations.
- The practice-order panel and its example positions exist only in browser
  memory. Creating or closing one never calls the bot or Binance. They reset
  on reload, use example prices, and omit fees and slippage.
- When configured, `bot_state`, `positions` and `trades` are read from
  Supabase. Bot state is polled every 30 seconds. A position snapshot is shown
  only when its rows match a recent bot-state snapshot; otherwise it is marked
  unavailable. The bot's `trades` table contains individual income records,
  which can include fees and funding, not necessarily completed trades. The
  screen shows at most the last 100 published records for the displayed
  assets and does not calculate a live trade win rate, account return or
  drawdown from those records. New records use broker event time; legacy
  records fall back to publication time and may contain duplicates.
- Without Supabase configuration, the trades screen shows labelled examples.
  If Supabase is configured but returns an error or an empty result, the app
  does **not** replace it with fake trades.
- Training, bot start/stop, and placing or closing broker orders are not wired
  to a control API. The interface does not claim those actions occurred.
- Binance entries require exchange-hosted reduce-only stop-loss and take-profit
  orders. The bot verifies protection on startup and every reconciliation and
  attempts an emergency reduce-only close if coverage is missing. This remains
  testnet-only and requires end-to-end validation before use.

## Run locally

```bash
cd web
npm ci
npm run dev          # http://localhost:3000
npm test
npm run lint
npm run build
```

## Connect the bot's read-only data

Set `NEXT_PUBLIC_SUPABASE_URL` and `NEXT_PUBLIC_SUPABASE_ANON_KEY` in
`web/.env.local`, or in your deployment environment. The key can be the public
anon key or publishable key; never use the service-role or secret key in the
browser. The login page supports account creation, password recovery, and
**Remember me** (which persists only the session, never the password).

For confirmation and recovery emails, set **Supabase Dashboard → Authentication
→ URL Configuration → Site URL** to the deployed app URL and add that URL to
**Redirect URLs**. Also allow `http://localhost:3000` for local development.
Request a new reset email after changing these settings. New accounts do not
automatically receive access to bot data; the row must belong to the authorized
`SUPABASE_OWNER_ID` user.

Create a user in Supabase
Dashboard → Authentication → Users. Run the bot with Supabase publishing enabled and set `SUPABASE_OWNER_ID` to that Auth user UUID. Use the current bot version: it updates
`bot_state`, publishes current positions, prunes closed position rows after a
successful broker snapshot, and includes bounded candle data in the existing
`bot_state.raw` field. The bot service key belongs **only** on the bot/server;
never put it in a `NEXT_PUBLIC_` variable. Before publishing income events,
apply the additive SQL migration
[`supabase/migrations/20261224000000_broker_income_identity.sql`](../supabase/migrations/20261224000000_broker_income_identity.sql)
to the existing Supabase database. It adds broker-event IDs and timestamps and
a unique index for idempotent writes; it does not repair old duplicate rows.
No exchange or Supabase credentials were used to test this change.

The browser client requires email/password Supabase Auth and sends the user access token on every read. Apply `supabase/migrations/20261225000000_private_owner_rls.sql`; it removes existing policies on `bot_state`, `positions`, `signals` and `trades`, revokes anon access, and grants authenticated SELECT only where `owner_id = auth.uid()`. The bot service key stays server-side and bypasses RLS. Rows published before `SUPABASE_OWNER_ID` was configured remain hidden until republished. Do not create permissive anon policies for these tables.

The optional Python state API has no authentication and is not used by the web
app. Keep it on a trusted network or behind an authenticated proxy.
