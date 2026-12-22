# Trading-Bot Audit: Alpaca / Equity / Long-Only Specifics vs Reusable

This audit classifies every component of the repo as either **Alpaca-specific**, **equity-specific**, **long-only-specific**, or **reusable** (broker/asset-class agnostic). It is intended to guide the Alpaca -> MetaTrader5 migration and any future asset-class expansion.

## Summary

| Layer | Status | Notes |
|-------|--------|-------|
| Data provider | Alpaca + equity-specific | `AlpacaDataProvider` binds to alpaca-py `StockHistoricalDataClient`, IEX/SIP feeds, NYSE session |
| Broker adapter | Alpaca-specific | `AlpacaBrokerAdapter` binds to alpaca-py `TradingClient`, equity order model, `asset_class` |
| Risk engine/rules | Mostly reusable | `check_portfolio_risk` uses per-share risk (equity-style); easily parameterizable |
| Order manager/lifecycle | Reusable | Broker-agnostic via the `BrokerAdapter` protocol |
| Strategy base/indicators | Reusable | Asset-class agnostic signal contract |
| Backtest engine | Equity assumptions | 390-min US equity session, 252 trading days/year, commission per fill |
| Market calendar | Equity-specific | `America/New_York`, 09:30-16:00 ET, Mon-Fri |
| Settings | Mixed | Alpaca fields + MT5 fields coexist; validators still enforce Alpaca paper mode |
| DB/cache/retry/logging/state/scheduler/monitoring | Reusable | Fully broker/asset-class agnostic |

---

## Alpaca-specific (must be replaced for MT5)

### `src/trading_bot/broker/adapter.py` — `AlpacaBrokerAdapter`

Alpaca bindings:
- Constructor calls `TradingClient(api_key, secret_key, paper=...)` (alpaca-py).
- `submit_bracket_order` uses `OrderClass.BRACKET`, `TakeProfitRequest`, `StopLossRequest` (alpaca-py types).
- `submit_market_order`/`submit_limit_order` use `OrderSide`, `OrderType`, `TimeInForce`, `QueryOrderStatus` enums from alpaca-py.
- `get_account` normalizes alpaca `Account` (cash, buying_power, portfolio_value, equity, last_equity, multiplier, etc.).
- `get_positions` normalizes alpaca `Position` with equity fields: `asset_class`, `exchange`, `asset_id`, `current_price`, `cost_basis`, `unrealized_pl`, `unrealized_plpc`, `unrealized_intraday_pl`, `unrealized_intraday_plpc`, `long_market_value`, `short_market_value`, `today_change`, `today_change_pct`, `daytrade_count`.
- `get_orders` normalizes alpaca `Order` (filled_avg_price, filled_qty, submitted_at, filled_at, expired_at, canceled_at, failed_at, client_order_id, replaced_by, replaces, legs).
- Order states: `OPEN_STATES`/`TERMINAL_STATES` mapped from alpaca `OrderStatus` strings (`new`, `partially_filled`, `filled`, `canceled`, `rejected`, `expired`, `accepted_for_bidding`, `held`).
- `_translate_error` matches alpaca `APIError` status codes (422 duplicate client_order_id, 403, etc.).
- `close_all_positions` / `close_position` / `replace_order_by_id` are alpaca `TradingClient` calls.

Verdict: **Replace entirely** with `Mt5BrokerAdapter` (already written). Nothing reusable here except the `BrokerAdapter` protocol shape (order dict fields: symbol, side, qty, price, stop_loss_pct, take_profit_pct, client_order_id, order_type, time_in_force).

### `src/trading_bot/data/provider.py` — `AlpacaDataProvider`

Alpaca bindings:
- `StockHistoricalDataClient`, `DataFeed`, `StockBarsRequest`, `StockLatestQuoteRequest`, `StockLatestTradeRequest`, `TimeFrame`, `TimeFrameUnit`.
- `get_stock_bars`, `get_stock_latest_quote`, `get_stock_latest_trade` calls.
- `_normalize_barset` parses alpaca-py `DataFrame` with `(symbol, timestamp)` MultiIndex.
- `RECENT_DATA_LAG_MINUTES`, `MARKET_TZ = ZoneInfo("America/New_York")`.
- `get_historical_bars`/`get_latest_bar`/`get_latest_quote`/`get_latest_trade` protocol implementations.

Verdict: **Replace entirely** with `Mt5DataProvider` (already written). Reusable: cache TTL pattern, look-ahead-bias prevention (clamp forming bar), validation via `data/validation.py`.

### `src/trading_bot/config/settings.py`

Alpaca fields still present and validated:
- `alpaca_api_key`, `alpaca_api_secret`, `alpaca_paper`, `alpaca_data_feed`, `alpaca_config()`.
- `_enforce_paper_mode` validator rejects `live_trading_enabled`, `TradingMode.LIVE`, `alpaca_paper=False`.
- `is_paper()` requires `alpaca_paper`.
- `load_settings` reads all `ALPACA_*` env vars.
- `.env.example` still documents Alpaca credentials first.

Verdict: **Alpaca fields should be deprecated/removed** once the Alpaca adapter and provider are deleted. MT5 fields (`mt5_*`) are already present.

### `src/trading_bot/__main__.py`

- Backtest `BacktestConfig(commission_per_trade=1.0)` — flat $1 equity-style commission per fill (not appropriate for XAUUSD lot-based commissions).
- `_run_backtest` builds `Mt5DataProvider` already (migrated in step 4).
- Credential placeholder check references MT5 fields already (migrated).

Verdict: Mostly migrated; update backtest commission defaults for XAUUSD (see gaps).

---

## Equity-specific (not appropriate for FX/XAUUSD)

### `src/trading_bot/risk/rules.py` — `check_portfolio_risk`

- `risk_per_share = abs(price - stop_price)`; `risk_usd = risk_per_share * qty`.
- For XAUUSD, qty is in **lots**, not shares/oz, and `contract_size` (typically 100 oz per lot for XAUUSD) must multiply to convert lots -> ounces -> USD risk. Currently `qty` is treated as a raw unit count, so USD risk is understated by ~100x for XAUUSD.

Verdict: **Parameterize** `check_portfolio_risk` with `contract_size` (from broker specs) so `risk_usd = price_diff * qty * contract_size`. Reusable once parameterized.

### `src/trading_bot/backtest/engine.py`

Equity assumptions:
- `_MINUTES_PER_SESSION = 390.0` (09:30-16:00 NYSE), `_TRADING_DAYS_PER_YEAR = 252`, `_TRADING_WEEKS_PER_YEAR = 52`.
- `periods_per_year_for_timeframe` derives annualized metrics from a 6.5-hour US equity session (wrong for XAUUSD, which trades ~24/5).
- `commission_per_trade` flat fee per fill (equity-style); XAUUSD is usually commission-per-lot or spread-only.
- `_market_fill_price` applies `slippage_pct` and `spread_pct` as fractions of close — usable for XAUUSD but values tuned for equities (0.05% slippage, 0.02% spread).
- `_realised_pl = (exit - entry) * qty` — for XAUUSD must be `(exit - entry) * qty * contract_size`.
- Backtest is long-only (see below).

Verdict: **Reusable structure**, but `periods_per_year`, `commission`, `realised_pl`, and fill slippage need XAUUSD parameters.

### `src/trading_bot/data/market_calendar.py`

- Hardcodes `America/New_York`, 09:30-16:00 ET, Mon-Fri (NYSE/NASDAQ).
- XAUUSD trades near 24/5 (Sunday evening - Friday evening NY time), with a daily close around 17:00 ET and a 1-hour break.

Verdict: **Not reusable as-is** for XAUUSD; replace session logic with MT5 server time / 24-5 FX session.

### `src/trading_bot/config/settings.py` (equity defaults)

- `market_open_time="09:30"`, `market_timezone="America/New_York"`, `opening_blackout_minutes=30` — equity open assumptions.

Verdict: Override via env for XAUUSD (e.g. `MARKET_TIMEZONE` UTC/server time, wider or no blackout).

---

## Long-only-specific

### `src/trading_bot/backtest/engine.py` — lines 374-375, 323-324

- "Long-only: a sell signal exits an existing long, it never opens a short."
- `if side != "buy": continue  # long-only: sells are exits, not entries`
- `_handle_sell` / exit path only closes longs; no short entries ever opened.
- `positions` stores `side` but only `"buy"` entries are created.

Verdict: **Backtest is long-only**. To support XAUUSD shorting (allowed on MT5), remove the long-only gate and add short-entry logic. Not a blocker for data export/splits.

### `src/trading_bot/strategy/signals.py` — `MovingAverageCrossStrategy`

- Emits both `buy` (fast > slow crossover) and `sell` (crossunder) signals.
- In the long-only backtest, `sell` is treated as an exit only.
- Default `quantity=10.0` (share-like unit).

Verdict: **Reusable** as-is; the strategy is neutral on direction. The long-only interpretation lives in the backtest engine, not the strategy. **No strategy changes** per user instruction.

### `src/trading_bot/broker/adapter.py` — position side

- `_normalize_position`: `"long" if qty >= 0 else "short"` — supports short positions structurally.

Verdict: Reusable; `Mt5BrokerAdapter` already normalizes `POSITION_TYPE_BUY/SELL` to long/short.

---

## Reusable (broker / asset-class agnostic)

| File | Why reusable |
|------|-------------|
| `src/trading_bot/engine.py` (`TradingEngine`) | Protocol-driven; takes data provider, broker adapter, risk engine, strategy, order manager, database, monitoring. No Alpaca references. |
| `src/trading_bot/risk/engine.py` | Mutable state (circuit breaker, daily loss), fail-closed, no Alpaca references. |
| `src/trading_bot/risk/rules.py` | Pure functions; only `check_portfolio_risk` needs `contract_size` parameterization. |
| `src/trading_bot/order/manager.py` + `order/lifecycle.py` | Calls broker adapter via protocol; dedup, fill tracking, reconciliation all broker-agnostic. |
| `src/trading_bot/strategy/base.py` + `strategy/indicators.py` | Signal/Strategy contract; SMA/EMA/crossover helpers asset-class agnostic. |
| `src/trading_bot/data/validation.py` | Bar validation (OHLCV, future timestamps, duplicates) — reusable. |
| `src/trading_bot/cache.py`, `retry.py`, `exceptions.py`, `logging_config.py`, `state.py`, `scheduler.py`, `lifecycle.py` | Generic utilities. |
| `src/trading_bot/db/` | Repository abstraction — reusable. |
| `src/trading_bot/monitoring/` | Health/notifier — reusable. |

---

## Duplicates

1. **Broker credential validation** — `__main__.py` checks MT5 placeholder credentials AND `Mt5BrokerAdapter.__init__` validates credentials again AND `engine.validate()` checks MT5 credentials. Triple-check is redundant but harmless (fail-fast at different layers). Could consolidate into `Settings` or a single helper.
2. **Demo-only enforcement** — `Settings._enforce_mt5_demo_only`, `Mt5BrokerAdapter.__init__` (checks `settings.is_demo()`), `Mt5BrokerAdapter._require_demo()` (checks `account_info().trade_mode == ACCOUNT_TRADE_MODE_DEMO` per order). The first two are config-level; the third is the runtime guard required by the user. All three serve different layers; keep all three.
3. **MT5 config dict** — `Settings.mt5_config()` returns `{login, password, server}` and `Mt5BrokerAdapter.__init__` reads the three fields directly. Minor duplication; adapter could call `settings.mt5_config()`.
4. **`alpaca_*` fields vs `mt5_*` fields** — `settings.py` still holds both. Alpaca fields are dead weight once `AlpacaDataProvider`/`AlpacaBrokerAdapter` are removed.
5. **Position sizing count label** — `risk/rules.py` `compute_position_size` labels `max_by_count` as "lots" or "shares" based on `max_lots_per_trade` presence. Callers hardcode "lots" in `check_position_size` reason string regardless. Minor inconsistency.

---

## Gaps

| Gap | Impact |
|-----|--------|
| No `contract_size` in settings/risk | `check_portfolio_risk` understates XAUUSD USD risk by ~100x (1 lot XAUUSD = 100 oz). Must read `SYMBOL_TRADE_CONTRACT_SIZE` from MT5 `SymbolInfo`. |
| No lot step/min/volume constraints in order flow | `Mt5BrokerAdapter` sends `volume` raw; MT5 rejects volumes outside `VOLUME_MIN`/`VOLUME_MAX`/`VOLUME_STEP`. Need rounding to `VOLUME_STEP` and clamping. |
| No spread/swap/commission modeling in backtest | XAUUSD P&L and cost estimates inaccurate. |
| Equity market calendar (09:30-16:00 NY) wrong for XAUUSD | Session/freshness filters will incorrectly block most XAUUSD hours. |
| Backtest `periods_per_year` assumes 252 equity days | Annualized Sharpe/drawdown wrong for XAUUSD (~24/5). |
| No broker specs persisted | `contract_size`, `tick_size`, `tick_value`, `lot_min/step/max`, `spread`, `swap_long/short`, `commission`, `server_timezone` not stored anywhere; needed for risk sizing and backtest costs. |
| Alpaca fields still in `settings.py` + `.env.example` | Dead config; confusing but not broken. |
| Test data not yet generated | No H1/H4 CSVs exist; split cannot run until export script is executed against a connected MT5 terminal. |
