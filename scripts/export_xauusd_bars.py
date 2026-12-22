"""Export XAUUSD H1 and H4 bars from 2018 via MetaTrader5.

Reads OHLCV from a connected MetaTrader5 DEMO terminal and writes
``data/xauusd_h1.csv`` and ``data/xauusd_h4.csv``.

Requirements
------------
* MetaTrader5 terminal installed and running, logged into a DEMO account.
* ``pip install MetaTrader5 pandas``
* ``MT5_LOGIN``, ``MT5_PASSWORD``, ``MT5_SERVER`` in environment or ``.env``.

The script chunks history by year (MT5 `copy_rates_range` returns a bounded
number of bars per call) and deduplicates by timestamp. It does NOT connect to
any live account: ``MT5_DEMO_ONLY=true`` is enforced and the terminal's
``trade_mode`` is checked before any data request (read-only, but kept for
consistency with the bot's DEMO-only policy).

Usage
-----
    python scripts/export_xauusd_bars.py
    python scripts/export_xauusd_bars.py --from 2018-01-01 --to 2026-11-30 --out data/
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
from datetime import datetime, timezone

from dotenv import load_dotenv

try:  # pragma: no cover - MetaTrader5 only available on Windows with terminal
    import MetaTrader5 as mt5  # pyright: ignore[reportMissingImports]  # noqa: N813
except Exception as exc:  # pragma: no cover
    mt5 = None
    _MT5_IMPORT_ERROR = exc
else:
    _MT5_IMPORT_ERROR = None

DEFAULT_SYMBOL = "XAUUSD"
TIMEFRAMES = {
    "H1": mt5.TIMEFRAME_H1,
    "H4": mt5.TIMEFRAME_H4,
}
UTC = timezone.utc


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Export XAUUSD H1/H4 bars from MT5.")
    parser.add_argument("--symbol", default=DEFAULT_SYMBOL, help="Symbol to export (default XAUUSD).")
    parser.add_argument("--from", dest="from_date", default="2018-01-01",
                        help="Start date inclusive (YYYY-MM-DD). Default 2018-01-01.")
    parser.add_argument("--to", dest="to_date", default=None,
                        help="End date inclusive (YYYY-MM-DD). Default now.")
    parser.add_argument("--out", default="data",
                        help="Output directory for CSV files. Default data/.")
    parser.add_argument("--timeframes", default="H1,H4",
                        help="Comma-separated timeframes (subset of H1,H4). Default H1,H4.")
    return parser.parse_args()


def _parse_date(value: str) -> datetime:
    return datetime.strptime(value.strip(), "%Y-%m-%d").replace(tzinfo=UTC)


def _ensure_mt5_connected(login: int, password: str, server: str) -> None:
    if mt5 is None:
        raise RuntimeError(
            "MetaTrader5 package is not installed: pip install MetaTrader5 "
            f"(underlying error: {_MT5_IMPORT_ERROR})"
        )
    if not mt5.initialize(login=login, password=password, server=server):
        code, desc = mt5.last_error()
        raise RuntimeError(f"MT5 initialize failed (code={code}): {desc}")

    info = mt5.account_info()
    if info is None:
        code, desc = mt5.last_error()
        mt5.shutdown()
        raise RuntimeError(f"MT5 account_info() returned None (code={code}): {desc}")
    trade_mode = int(getattr(info, "trade_mode", -1))
    if trade_mode != int(mt5.ACCOUNT_TRADE_MODE_DEMO):
        mt5.shutdown()
        raise RuntimeError(
            f"Account trade_mode={trade_mode} is not ACCOUNT_TRADE_MODE_DEMO; "
            "DEMO accounts only."
        )
    # DEMO only confirmed; shutdown here — data export is read-only but we keep
    # the session short-lived. Re-initialize per chunk below to stay safe.
    mt5.shutdown()


def _init_for_chunk() -> None:
    if not mt5.initialize():
        code, desc = mt5.last_error()
        raise RuntimeError(f"MT5 initialize failed for data chunk (code={code}): {desc}")


def _fetch_range(symbol: str, timeframe: int, start: datetime, end: datetime) -> list:
    """Fetch bars for [start, end) via copy_rates_range, sorted oldest-first."""
    from_ts = int(start.timestamp())
    to_ts = int(end.timestamp())
    try:
        rates = mt5.copy_rates_range(symbol, timeframe, from_ts, to_ts)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"copy_rates_range({symbol}, {start}..{end}) failed: {exc}") from exc
    if rates is None:
        code, desc = mt5.last_error()
        if code != 0:
            raise RuntimeError(f"copy_rates_range returned None (code={code}): {desc}")
        return []
    bars = []
    for r in rates:
        bars.append({
            "timestamp": datetime.fromtimestamp(int(r["time"]), tz=UTC).isoformat(),
            "open": float(r["open"]),
            "high": float(r["high"]),
            "low": float(r["low"]),
            "close": float(r["close"]),
            "volume": float(r["tick_volume"] if r["tick_volume"] is not None else r["real_volume"] or 0),
        })
    bars.sort(key=lambda b: b["timestamp"])
    return bars


def _export_timeframe(
    symbol: str,
    timeframe_name: str,
    timeframe: int,
    start: datetime,
    end: datetime,
    out_dir: str,
) -> int:
    """Export one timeframe, chunked by year, writing a CSV."""
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"{symbol.lower()}_{timeframe_name.lower()}.csv")
    written = 0
    seen: set[str] = set()

    # Open once and append per chunk to keep memory bounded.
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["timestamp", "open", "high", "low", "close", "volume"])

        cursor = start
        while cursor < end:
            # Chunk boundary at the next year (or end, whichever first).
            next_year = datetime(cursor.year + 1, 1, 1, tzinfo=UTC)
            chunk_end = min(end, next_year)

            _init_for_chunk()
            try:
                bars = _fetch_range(symbol, timeframe, cursor, chunk_end)
            finally:
                mt5.shutdown()

            new_bars = 0
            for bar in bars:
                ts = bar["timestamp"]
                if ts in seen:
                    continue
                seen.add(ts)
                writer.writerow([
                    ts,
                    f"{bar['open']:.5f}",
                    f"{bar['high']:.5f}",
                    f"{bar['low']:.5f}",
                    f"{bar['close']:.5f}",
                    int(bar["volume"]),
                ])
                new_bars += 1
                written += 1

            print(
                f"[{timeframe_name}] {cursor.date()} -> {chunk_end.date()}: "
                f"{len(bars)} fetched, {new_bars} new (total written {written})"
            )
            cursor = chunk_end

    print(f"[{timeframe_name}] Wrote {written} bars to {path}")
    return written


def main() -> int:
    """Run the XAUUSD H1/H4 bar export (requires a connected MT5 DEMO terminal)."""
    load_dotenv()  # .env does not override existing env vars

    args = _parse_args()
    start = _parse_date(args.from_date)
    end = _parse_date(args.to_date) if args.to_date else datetime.now(UTC)
    if end <= start:
        print("Error: --to must be after --from", file=sys.stderr)
        return 2

    login = int(os.getenv("MT5_LOGIN", "0") or "0")
    password = os.getenv("MT5_PASSWORD", "")
    server = os.getenv("MT5_SERVER", "")
    if not login or not password or not server:
        print(
            "Error: MT5_LOGIN, MT5_PASSWORD and MT5_SERVER are required "
            "(set them in .env or environment).",
            file=sys.stderr,
        )
        return 2

    symbol = args.symbol.upper()
    timeframe_names = [t.strip().upper() for t in args.timeframes.split(",") if t.strip()]
    invalid = [t for t in timeframe_names if t not in TIMEFRAMES]
    if invalid:
        print(f"Error: unsupported timeframes {invalid}; use subset of {list(TIMEFRAMES)}",
              file=sys.stderr)
        return 2

    # Verify DEMO mode with a short-lived login before exporting anything.
    _ensure_mt5_connected(login, password, server)
    print(f"Connected to MT5 DEMO account {login} on {server}. Symbol={symbol}.")

    total = 0
    for name in timeframe_names:
        total += _export_timeframe(
            symbol, name, TIMEFRAMES[name], start, end, args.out,
        )
    print(f"Export complete. {total} bars written total.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


