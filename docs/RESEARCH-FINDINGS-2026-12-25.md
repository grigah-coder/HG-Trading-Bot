# Research Harness & Exit-Parity Follow-Up — 2026-12-25

Scope: make research backtests trustworthy enough to reason about win rate,
expectancy and failure risk, fix concrete defects found while reproducing the
baseline, and report what the evidence actually supports. Demo-only boundaries
and live-trading defaults are unchanged.

## 1. Defects fixed

| Area | Problem before | Change |
|---|---|---|
| `scripts/research.py` instrument defaults | The CLI defaulted to a 100-value / 0.01-min-lot / 2-decimal gold spec while the default symbol and shipped data are `BTCUSDT` (value 1, 0.001 step, 1 decimal). Default runs rejected every entry as below minimum lot and produced 0 trades. | Per-symbol defaults resolve from `--symbol`: `BTCUSDT` → contract 1.0, min/step 0.001, digits 1, taker fee 0.05%; `XAUUSD` keeps its legacy defaults; unknown symbols fall back to BTCUSDT. CLI overrides (`--contract-size`, `--volume-min`, `--volume-step`, `--digits`, `--commission-pct`) always win. |
| Research fees | `commission_pct` was accepted by the backtest engine but not wired from the research CLI, so Binance's ~0.05%/side taker fee could not be modelled. | Added `commission_pct` to `run_once` and `--commission-pct`; BTCUSDT defaults to 0.0005 per fill, XAUUSD to 0. Existing `--commission-per-lot` is unchanged. |
| Trade Supervisor parity | The backtest simulated only bracket stop/target and signals, while live defaults run `SUPERVISOR_ENABLED=true` (early-exit losers, breakeven, trailing stop, no fixed TP in the supervisor). Research therefore measured a different exit system from Demo Trading. | `BacktestEngine.run(..., supervisor=...)` now simulates the supervisor: close-based early-exit/trailing decisions at each bar close, with tightened stops checked intrabar (low/high) from the next bar onward and stops set at bar close, mirroring exchange-side stop synchronization. Research enables the live default supervisor unless `--disable-supervisor` (the `--baseline` preset disables it). `run_once` exposes `supervisor_config`. |
| Supervisor `early_exit_stop_fraction=0` | The documented "0 disables" case was not guarded: with a 0 threshold, any trade in the red on the first tick was closed as early exit. | Guarded on `> 0`; added a regression test. |
| Supervisor `drop()` | A pending entry stop for a trade that closed before registration could linger and attach to a later position. | `drop()` now clears both tracked position and pending entry stop. |
| Signal-quality score | `alignment` and `slope` could be negative internally and were fed un-clamped into the weighted score while the reported breakdown clamped them to 0, so the breakdown could not reproduce the score. | Both factors are clamped to `[0, 1]` before weighting, matching the breakdown; added a weighted-sum consistency test. |
| RSI overextension | The overextension penalty was only effective for longs (RSI above 80); deeply oversold shorts were never penalized. | Symmetric penalty: longs above 80, shorts below 20. Added a test. |
| Docs / examples | README and `research.py` examples referenced CSVs that are not in the repo (`USD_high_impact_events.csv`, `btcusdt_h4_train.csv`, `xauusd_h1_train.csv`). | Examples now use the shipped `data/btcusdt_h1_full.csv`; optional events/HTF inputs are described as optional placeholders. README documents symbol defaults, fees and supervisor parity/approximation. |

## 2. Verification

- `python -m pytest -q` → **528 passed** (baseline was 518; 10 new tests cover
  quality arithmetic/symmetry, supervisor zero-threshold and pending-stop
  cleanup, intrabar trailing-stop fills, early-exit fills, planned-stop
  registration, research symbol defaults, supervisor reporting, and CLI spec
  resolution).
- `ruff check src tests` → clean.
- `mypy src` → clean.
- No real orders; no live-trading path changed.

## 3. What the corrected research shows

Setup: `data/btcusdt_h1_full.csv` (2022-06-02 → 2026-12-25 UTC), capital
$10,000, spread $0.25, slippage 0.005%, BTCUSDT taker fee 0.05% per fill,
risk 0.25% of equity per trade, daily loss limit 0.25% of equity, regime filter
on for non-baselines, supervisor defaults (early exit at 0.5R, breakeven 1R,
trail after 0.5R with 0.5% trail, no fixed TP in supervisor). Train = bars
before 2025-01-01 (with pre-2025 warmup only for the test run); test = bars
from 2025-01-01 onward. The test period was inspected after the harness fixes;
no default parameters were tuned on it.

| Variant | Split | Trades | Win % | Profit factor | Net % | Max DD % | Sharpe |
|---|---|---:|---:|---:|---:|---:|---:|
| Baseline: MA 10/30 long-only, bracket only | train | 348 | 22.4 | 0.58 | −20.43 | 20.7 | −1.57 |
| Baseline | test | 232 | 24.1 | 0.67 | −12.14 | 13.7 | −1.28 |
| MA 10/30 + regime + supervisor | train | 2 | 0.0 | 0.00 | −0.54 | 0.5 | −0.74 |
| MA 10/30 + regime + supervisor | test | 13 | 46.2 | 1.44 | +0.61 | 1.2 | +0.31 |
| MA 10/30 + regime, no supervisor | test | 13 | 38.5 | 1.24 | +0.50 | 1.4 | +0.18 |
| Donchian + regime + supervisor | train | 29 | 65.5 | 1.98 | +2.12 | 1.0 | +0.75 |
| Donchian + regime + supervisor | test | 110 | 42.7 | 0.90 | −1.21 | 3.6 | −0.24 |
| Donchian + regime, no supervisor | train | 24 | 41.7 | 1.83 | +2.96 | 1.5 | +0.72 |
| Donchian + regime, no supervisor | test | 89 | 28.1 | 1.07 | +1.11 | 3.6 | +0.18 |
| Donchian + regime, supervisor early-exit disabled | test | 99 | 49.5 | 0.92 | −1.04 | 4.7 | −0.19 |

Full-period (2022-06 → 2026-12-25) for reference; buy-and-hold was +63.12% on
the same capital and costs (entry only):

| Variant | Trades | Win % | Profit factor | Net % | Max DD % | Sharpe |
|---|---:|---:|---:|---:|---:|---:|
| Baseline MA long-only | 579 | 23.1 | 0.61 | −29.98 | 31.2 | −1.45 |
| MA + regime + supervisor | 15 | 40.0 | 1.04 | +0.07 | 1.2 | +0.03 |
| MA + regime, no supervisor | 15 | 33.3 | 0.98 | −0.06 | 1.6 | −0.01 |
| Donchian + regime + supervisor | 139 | 47.5 | 1.06 | +0.86 | 3.6 | +0.11 |
| Donchian + regime, no supervisor | 113 | 31.0 | 1.20 | +4.01 | 3.6 | +0.35 |
| Donchian + regime, early-exit disabled | 126 | 54.0 | 1.03 | +0.51 | 4.7 | +0.06 |

### Honest interpretation

- **Win rate and expectancy pull in opposite directions here.** Enabling the
  supervisor raises the win rate substantially (Donchian train 41.7% → 65.5%,
  test 28.1% → 42.7%) by cutting losers at ~0.5R and trailing winners at a
  tight 0.5%. On the out-of-sample window that same mechanism lowers profit
  factor (1.07 → 0.90) and turns net +1.11% into −1.21%. A higher win rate is
  therefore not evidence of a higher success rate in P&L terms.
- **No statistically credible edge is demonstrated.** Sample sizes are 2–29
  trades on train and 13–110 on test; returns are tiny versus buy-and-hold and
  versus noise. The default MA 10/30 + regime configuration trades too rarely
  to validate at all on this history.
- **Do not change live defaults on this evidence.** Switching the default
  strategy, supervisor parameters, or quality threshold using these samples
  would be parameter mining. Defaults stay unchanged; the research defaults now
  include realistic costs and exit parity so future tuning sees the same system
  Demo Trading runs.
- **Next evidence to collect:** more history and multiple symbols/timeframes
  (the shipped CSV is one BTCUSDT hourly series), then pre-registered
  walk-forward evaluation; and forward Demo Trading with the exact intended
  config before considering a default change. The harness still cannot model
  intrabar path ordering or pass cadence exactly; tightened stops are checked
  intrabar from the bar after they are set and close-based supervisor actions
  fill at the close.

### Risk-budget interaction worth a product decision

With shipped defaults, per-trade risk (`MAX_PORTFOLIO_RISK_PCT=0.0025`) and the
daily loss limit (`DAILY_LOSS_LIMIT_PCT=0.0025`, capped by
`DAILY_LOSS_LIMIT_USD=250`) are the same 0.25% of equity up to $100k (and the
absolute cap is lower above it). Because open positions' planned risk is
reserved against the daily budget, **one full stop-out exhausts the day's
budget and the circuit breaker blocks all further entries until the next UTC
market day**. This is deliberate fail-closed behavior, not a calculation bug,
and it explains the many `Circuit breaker tripped` run logs and the low trade
counts in the tables above. Whether a 0.25% daily budget is too tight for the
intended trade frequency is a risk-appetite choice; it was left unchanged.
Tuning it would need more history and a pre-registered test, not this sample.

## 4. Reproduce

```powershell
python scripts/research.py --data data/btcusdt_h1_full.csv --baseline --per-year
python scripts/research.py --data data/btcusdt_h1_full.csv --per-year
python scripts/research.py --data data/btcusdt_h1_full.csv --strategy donchian --per-year
python scripts/research.py --data data/btcusdt_h1_full.csv --strategy donchian --disable-supervisor --per-year
```
