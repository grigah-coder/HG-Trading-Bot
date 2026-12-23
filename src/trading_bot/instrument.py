"""Contract specification used for sizing and P/L.

MT5 volumes are in **lots**. One XAUUSD lot is 100 oz, so a $1 move is worth
$100 per lot. Sizing without that multiplier overstates the allowed volume by
100x, which is why every sizing function takes an :class:`InstrumentSpec`.

The spec also carries the broker's overnight swap and commission so the
backtest can charge the same costs the broker charges live.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class InstrumentSpec:
    """Trading properties of one symbol, as reported by the broker."""

    symbol: str = ""
    # Account-currency value of a 1.00 price move for one lot.
    value_per_lot: float = 1.0
    volume_min: float = 0.0
    volume_step: float = 0.0
    volume_max: float = math.inf
    digits: int = 4
    # Current bid/ask spread in price units.
    spread: float = 0.0
    # Overnight swap in account currency per lot per night (signed: negative
    # is a charge, as MT5 reports it, e.g. swap_long=-12.6).
    swap_long: float = 0.0
    swap_short: float = 0.0
    # Python weekday (Mon=0 .. Sun=6) on whose rollover triple swap is
    # charged. MT5's SYMBOL_SWAP_ROLLOVER3DAYS counts 0=Sunday; the adapter
    # converts it. Wednesday (2) is the usual gold convention.
    swap_rollover_weekday: int = 2
    # Commission in account currency per lot per fill (one side).
    commission_per_lot: float = 0.0
    # Flat commission per fill/symbol (commission type 4), when applicable.
    commission_per_fill: float = 0.0

    def round_volume(self, volume: float) -> float:
        """Round *down* to a tradable volume; 0.0 when below the minimum."""
        value = min(float(volume), self.volume_max)
        if self.volume_step > 0:
            steps = math.floor(value / self.volume_step + 1e-9)
            value = round(steps * self.volume_step, 8)
        if value <= 0 or value < self.volume_min - 1e-9:
            return 0.0
        return value


# One unit is worth its price, any fraction tradable (shares / unit tests).
UNIT_INSTRUMENT = InstrumentSpec()
