# Mathematical Formulas

Citations point to `file:line` in `src/trading_bot/`.

## Bollinger Bands

**Formula:** Middle band = SMA(close, period); Upper/Lower = middle ± stddev_multiple × std(close, period)

**Std:** sample standard deviation with `ddof=1` (divisor = period − 1).

**Source:** `src/trading_bot/strategy/indicators.py:200-236`
**Config:** `BB_PERIOD` / `MR_BB_PERIOD`, `BB_STDDEV` / `MR_BB_STDDEV` (`.env.example`)

## Wilder RSI

**Formula:**

1. change_t = close_t − close_(t−1)
2. gain_t = max(change_t, 0); loss_t = max(−change_t, 0)
3. Seed: avg_gain = SMA(gain, period) over first `period` changes;
   avg_loss = SMA(loss, period) over first `period` changes
4. Wilder smoothing: avg_gain = (avg_gain × (period − 1) + gain_t) / period;
   avg_loss = (avg_loss × (period − 1) + loss_t) / period
5. RS = avg_gain / avg_loss; RSI = 100 − 100 / (1 + RS)

**Source:** `src/trading_bot/strategy/indicators.py:136-197`
**Config:** `RSI_PERIOD` / `MR_RSI_PERIOD`, `RSI_OVERSOLD` / `MR_RSI_OVERSOLD`, `RSI_OVERBOUGHT` / `MR_RSI_OVERBOUGHT`

**Reference series** (tests/unit/test_strategy.py:199-206):
- Prices: `[44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61, 46.28, 46.28, 46.00, 46.03, 46.41, 46.22, 45.64]`
- Expected RSI: `[70.4641350211, 66.2496185536, 66.4809418347, 69.3468531629, 66.2947126589, 57.9150206701, ...]`

## Confidence Score

**Formula:** `confidence = clamp(band_depth × rsi_extremity × filter_agreement, 0, 1)`

- band_depth: how far price is inside the band toward the entry side
- rsi_extremity: distance of RSI from 50 toward oversold/overbought
- filter_agreement: 1.0 when volatility and trend filters pass, 0.5 when one fails

**Source:** `src/trading_bot/strategy/signals.py:_confidence` (~line 426-466)
**Fed as:** `signal["strength"] = confidence` → risk engine primary score

## Position Sizing

**Formula:** `size = (equity × risk_per_trade) / |entry − stop|`

Where `risk_per_trade` = `MAX_PORTFOLIO_RISK_PCT`.

Then:
1. Round **down** to `volume_step` via `InstrumentSpec.round_volume()`
2. Clamp to `[min_notional, max_position_notional, available_margin]`
3. Scale by confidence (can only reduce)

**Invalid/missing inputs:** return `0.0` and log `ENTRY_SUPPRESSED reason=MIN_SIZE`

**Source:** `src/trading_bot/risk/rules.py:compute_position_size` (~line 169-301)
**Instrument rounding:** `src/trading_bot/instrument.py:round_volume` (~line 43-51)

## Stop / Target Formulas

**Stop distance:** `stop_distance = ATR(atr_period) × atr_stop_multiple`

**Take profit:** `take_profit_distance = take_profit_r_multiple × stop_distance`
- `take_profit_r_multiple` defaults to `atr_take_profit_multiple / atr_stop_multiple` (backward compatible)

**Server-side SL/TP:** Binance adapter sends `STOP_MARKET` + `TAKE_PROFIT_MARKET` reduce-only algo orders immediately after the market fill. Verified via `reconcile_protection()`.

**Source:**
- Stops/TP in strategy: `src/trading_bot/strategy/signals.py:390-398`
- Server-side SL/TP: `src/trading_bot/broker/binance_adapter.py:submit_market_order` (~line 781)
- Reconciliation: `src/trading_bot/broker/binance_adapter.py:reconcile_protection` (~line 588)

## Suppression Enums

All `ENTRY_SUPPRESSED` reasons in `src/trading_bot/suppression.py:SuppressionReason`:

`NO_SIGNAL`, `COMMITTEE_LOW_CONFIDENCE`, `COMMITTEE_CONSENSUS`, `RISK_HALTED`,
`DAILY_LOSS_LIMIT`, `DAILY_PROFIT_TARGET`, `MAX_TRADES_PER_DAY`, `COOLDOWN`,
`MIN_SIZE`, `SYMBOL_ALREADY_HELD`, `BROKER_UNREACHABLE`, `STALE_DATA`,
`NEWS_BLACKOUT`, `SPREAD_TOO_WIDE`, `SESSION_CLOSED`,
`PROTECTIVE_ORDERS_MISSING`, `CIRCUIT_BREAKER_TRIPPED`, `OTHER`
