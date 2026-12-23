# MetaTrader5 Symbol Specs — XAUUSD

Generated: 2026-12-22 (account details redacted; re-run scripts/dump_broker_specs.py to regenerate safely)

## Contract
- **Symbol**: XAUUSD
- **Contract size (oz per lot)**: 100.0
- **Currency base**: XAU
- **Currency profit**: USD
- **Currency deposit**: None
- **Digits**: 2

## Ticks
- **Tick size**: 0.01
- **Tick value**: 1.0
- **Tick bid**: 3592.16
- **Tick ask**: 3592.39
- **Tick time**: 1797978673

## Lots (volume)
- **volume_min**: 0.01
- **volume_step**: 0.01
- **volume_max**: 100.0

## Spread
- **spread (points)**: 23
- **spread_float**: True
- **spread_ticks**: None

## Swap
- **swap_long**: -12.6
- **swap_short**: -4.6
- **swap_type**: None
- **swap_rollover3days**: 3

## Commission
- **trade_commission**: None
- **trade_commission_type**: None

## Trading modes
- **symbol trade_mode**: 4
- **expiration**: None
- **filling_mode**: 3
- **execution_mode**: None

## Timezone / DST
- **Terminal time**: None
- **Local time (host)**: 2026-12-22T20:31:29.698280
- **UTC now**: 2026-12-22T20:31:29.698270+00:00
- **Host DST active**: False

## Notes
- Values are read live from the connected DEMO terminal; they may differ between brokers and between demo/live servers. Re-run this script after any broker/server change.
- `swap_long`/`swap_short` are quoted in the deposit currency per lot per night (negative = charge). `swap_rollover3days` is the day of week (0=Mon) when triple swap is applied.
- Commission type: 0 = none, 1 = per lot, 2 = per lot per side, 3 = per lot per min volume, 4 = per symbol (see MT5 docs).
- Use `volume_step` to round order volumes and `volume_min`/`volume_max` to clamp before sending any order to MT5.
- Server timezone is derived from `terminal_info().time` compared against UTC; confirm the broker's server time (often EET/EET+DST or GMT+2/+3).
