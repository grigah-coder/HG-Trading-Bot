#!/usr/bin/env python3
"""Export Binance demo-market OHLCV bars to a CSV for scripts/research.py.

Read-only market-data export (demo endpoints, no API keys, no orders).
Produces the ``timestamp,open,high,low,close,volume`` CSV that
``scripts/research.py`` expects, with UTC ISO timestamps, oldest-first.

Examples:
    python scripts/export_bars.py --symbol BTCUSDT --timeframe 1h \
        --bars 9000 --out data/btcusdt_h1_train.csv
    python scripts/export_bars.py --symbol BTCUSDT --timeframe 15m \
        --bars 20000 --out data/btcusdt_15m_train.csv

Keep the held-out ``*_test.csv`` convention for final evaluation only.

"""

from __future__ import annotations

import argparse
import csv
import os
import sys
from typing import Any, Dict, List

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from trading_bot.data.binance_provider import BinanceDataProvider  # noqa: E402


def write_bars_csv(bars: List[Dict[str, Any]], path: str) -> int:
    """Write provider bars as research.py-compatible CSV; return row count."""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    written = 0
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["timestamp", "open", "high", "low", "close", "volume"])
        for bar in bars:
            time_value = bar.get("time")
            if not time_value:
                continue
            try:
                writer.writerow([
                    time_value,
                    float(bar["open"]),
                    float(bar["high"]),
                    float(bar["low"]),
                    float(bar["close"]),
                    float(bar.get("volume") or 0.0),
                ])
                written += 1
            except (KeyError, TypeError, ValueError):
                continue
    return written


def main() -> int:
    """Parse CLI args, fetch bars from demo market data, write CSV."""
    parser = argparse.ArgumentParser(
        description="Export Binance demo-market OHLCV bars to CSV (read-only)."
    )
    parser.add_argument("--symbol", default="BTCUSDT")
    parser.add_argument("--timeframe", default="1h", help="e.g. 15m, 1h, 4h")
    parser.add_argument(
        "--bars", type=int, default=9000, help="How many closed bars to fetch"
    )
    parser.add_argument(
        "--out", default="data/btcusdt_h1_train.csv", help="Output CSV path"
    )
    args = parser.parse_args()

    provider = BinanceDataProvider(
        args.symbol, timeframe=args.timeframe, futures=True, demo_trading=True
    )
    print(f"Fetching {args.bars} {args.timeframe} bars for {args.symbol} ...")
    bars = provider.get_historical_bars(args.symbol, limit=int(args.bars))
    if not bars:
        print("No bars returned; check connectivity and symbol.", file=sys.stderr)
        return 1
    written = write_bars_csv(bars, args.out)
    if written == 0:
        print("Fetched bars could not be written; nothing saved.", file=sys.stderr)
        return 1
    first = bars[0].get("time")
    last = bars[-1].get("time")
    print(f"Wrote {written} rows to {args.out} ({first} .. {last})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
