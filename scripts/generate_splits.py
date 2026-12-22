"""Split XAUUSD H1/H4 bars into train / validation / test.

Boundaries (UTC, from the exported MT5 bars):
  train     : 2018-01-01 00:00  <= ts < 2023-01-01 00:00
  validation: 2023-01-01 00:00  <= ts < 2025-01-01 00:00
  test      : 2025-01-01 00:00  <= ts <= 2026-11-30 23:59

Test data is written to a separate *_test.csv file and is NOT analyzed — no
metrics, no indicators, no backtest are computed on it. It is held out for
final evaluation only.

Reads:  data/xauusd_h1.csv, data/xauusd_h4.csv  (from scripts/export_xauusd_bars.py)
Writes: data/xauusd_{h1,h4}_{train,val,test}.csv
"""

from __future__ import annotations

import csv
import os
import sys
from datetime import datetime, timezone

UTC = timezone.utc

# Split boundaries (inclusive start, exclusive end unless noted).
TRAIN_START = datetime(2018, 1, 1, tzinfo=UTC)
VAL_START = datetime(2023, 1, 1, tzinfo=UTC)
TEST_START = datetime(2025, 1, 1, tzinfo=UTC)
TEST_END = datetime(2026, 11, 30, 23, 59, 59, tzinfo=UTC)  # inclusive

INPUTS = ["data/xauusd_h1.csv", "data/xauusd_h4.csv"]
HEADER = ["timestamp", "open", "high", "low", "close", "volume"]


def _parse_ts(value: str) -> datetime:
    """Parse an ISO-8601 timestamp to a tz-aware UTC datetime."""
    value = value.strip()
    # Handle trailing 'Z' or offset; fromisoformat handles most forms.
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _bucket(ts: datetime) -> str:
    if ts < VAL_START:
        return "train"
    if ts < TEST_START:
        return "val"
    if ts <= TEST_END:
        return "test"
    return "out_of_range"


def _split_file(path: str) -> dict[str, int]:
    """Split one CSV into train/val/test. Returns per-bucket row counts."""
    base = os.path.splitext(os.path.basename(path))[0]  # xauusd_h1 / xauusd_h4
    out_dir = os.path.dirname(path) or "data"
    os.makedirs(out_dir, exist_ok=True)

    counts = {"train": 0, "val": 0, "test": 0, "out_of_range": 0}
    handles: dict[str, object] = {}
    writers: dict[str, object] = {}

    try:
        with open(path, newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            for row in reader:
                ts = _parse_ts(row["timestamp"])
                bucket = _bucket(ts)
                counts[bucket] += 1
                if bucket == "out_of_range":
                    continue
                if bucket not in handles:
                    out_path = os.path.join(out_dir, f"{base}_{bucket}.csv")
                    handles[bucket] = open(out_path, "w", newline="", encoding="utf-8")
                    writers[bucket] = csv.writer(handles[bucket])
                    writers[bucket].writerow(HEADER)
                writers[bucket].writerow([
                    row["timestamp"],
                    row["open"],
                    row["high"],
                    row["low"],
                    row["close"],
                    row["volume"],
                ])
    finally:
        for h in handles.values():
            h.close()

    # Report counts only (no analysis of test contents).
    print(f"{path}: train={counts['train']} val={counts['val']} "
          f"test={counts['test']} out_of_range={counts['out_of_range']}")
    for bucket in ("train", "val", "test"):
        out_path = os.path.join(out_dir, f"{base}_{bucket}.csv")
        if counts[bucket] > 0:
            print(f"  wrote {counts[bucket]} rows -> {out_path}")
    return counts


def main() -> int:
    """Split exported XAUUSD CSVs into train/val/test (test held out, unanalyzed)."""
    total = {"train": 0, "val": 0, "test": 0}
    for path in INPUTS:
        if not os.path.exists(path):
            print(f"SKIP (not found): {path}", file=sys.stderr)
            continue
        counts = _split_file(path)
        for b in total:
            total[b] += counts[b]

    print(f"\nSplit complete: train={total['train']} val={total['val']} test={total['test']}")
    print("Test data is in *_test.csv and has NOT been analyzed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
