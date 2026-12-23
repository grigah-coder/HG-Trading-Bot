"""Export XAUUSD H1 and H4 bars from 2018 via MetaTrader5.

Reads OHLCV from a connected MetaTrader5 DEMO terminal and writes
``data/xauusd_h1.csv`` and ``data/xauusd_h4.csv`` with **UTC** timestamps.

Broker server time
------------------
MT5 bar times are epoch seconds on the *broker server's* wall clock, not
UTC. Writing them out as if they were UTC shifts every bar by the server
offset (and breaks train/val/test boundaries). This script therefore
takes the broker's timezone explicitly (``--server-tz`` or
``MT5_SERVER_TIMEZONE``, e.g. ``Europe/Kyiv`` for an EET server) and
converts each server wall-clock time to UTC using the historical DST
rules in the IANA database (``zoneinfo``), so winter (UTC+2) and summer
(UTC+3) bars are both correct. Verify the timezone against your broker's
documented server time — and against the weekly anchors printed at the
end (gold opens Sunday evening and closes Friday evening server time) —
before trusting an export, then re-run ``scripts/generate_splits.py``.

Requirements
------------
* MetaTrader5 terminal installed and running, logged into a DEMO account.
* ``pip install MetaTrader5``
* ``MT5_LOGIN``, ``MT5_PASSWORD``, ``MT5_SERVER`` in environment or ``.env``.

The script chunks history by year (MT5 ``copy_rates_range`` returns a
bounded number of bars per call) and deduplicates by timestamp. One
session is used for the whole export: the DEMO account (and that the
logged-in account is the configured one) is verified on that same
session before any data is read, and every chunk is read from it.

Usage
-----
    python scripts/export_xauusd_bars.py --server-tz Europe/Kyiv
    python scripts/export_xauusd_bars.py --from 2018-01-01 --to 2026-11-30 --out data/
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

try:  # pragma: no cover - MetaTrader5 only available on Windows with terminal
    import MetaTrader5 as mt5  # pyright: ignore[reportMissingImports]  # noqa: N813
except Exception as exc:  # pragma: no cover
    mt5 = None
    _MT5_IMPORT_ERROR = exc
else:
    _MT5_IMPORT_ERROR = None

DEFAULT_SYMBOL = "XAUUSD"
UTC = timezone.utc

# Timeframe constants are resolved lazily (see _timeframe_constant) so that
# importing this module without the MetaTrader5 package still works and
# fails with a clear message only when an export is actually attempted.
TIMEFRAME_NAMES = ("H1", "H4")


def _timeframe_constant(name: str) -> int:
    if mt5 is None:  # pragma: no cover
        raise RuntimeError(
            "MetaTrader5 package is not installed: pip install MetaTrader5 "
            f"(underlying error: {_MT5_IMPORT_ERROR})"
        )
    constants = {"H1": mt5.TIMEFRAME_H1, "H4": mt5.TIMEFRAME_H4}
    return int(constants[name])


def server_wall_clock(server_epoch: float) -> datetime:
    """Naive wall-clock datetime a server epoch denotes on the broker clock.

    MT5 epochs count seconds as if the server wall clock were UTC, so the
    UTC reading of the epoch, with tzinfo dropped, *is* the server-local
    wall time.
    """
    return datetime.fromtimestamp(float(server_epoch), tz=UTC).replace(tzinfo=None)


def server_epoch_to_utc(server_epoch: float, server_tz) -> datetime:
    """Convert an MT5 server epoch to aware UTC with historical DST."""
    wall = server_wall_clock(server_epoch)
    return wall.replace(tzinfo=server_tz).astimezone(UTC)


def utc_to_server_epoch(moment_utc: datetime, server_tz) -> int:
    """Inverse of :func:`server_epoch_to_utc` (for ``copy_rates_range``)."""
    wall = moment_utc.astimezone(server_tz).replace(tzinfo=None)
    return int(wall.replace(tzinfo=UTC).timestamp())


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Export XAUUSD H1/H4 bars from MT5.")
    parser.add_argument("--symbol", default=DEFAULT_SYMBOL, help="Symbol to export (default XAUUSD).")
    parser.add_argument("--from", dest="from_date", default="2018-01-01",
                        help="Start date inclusive (YYYY-MM-DD, UTC). Default 2018-01-01.")
    parser.add_argument("--to", dest="to_date", default=None,
                        help="End date inclusive (YYYY-MM-DD, UTC). Default now.")
    parser.add_argument("--out", default="data",
                        help="Output directory for CSV files. Default data/.")
    parser.add_argument("--timeframes", default="H1,H4",
                        help="Comma-separated timeframes (subset of H1,H4). Default H1,H4.")
    parser.add_argument(
        "--server-tz",
        default=os.getenv("MT5_SERVER_TIMEZONE", ""),
        help="Broker server timezone (IANA name, e.g. Europe/Kyiv or Etc/GMT-2). "
        "Required unless MT5_SERVER_TIMEZONE is set; historical DST is applied.",
    )
    return parser.parse_args()


def _parse_date(value: str) -> datetime:
    return datetime.strptime(value.strip(), "%Y-%m-%d").replace(tzinfo=UTC)


def _connect_and_verify_demo(login: int, password: str, server: str) -> None:
    """Open the one export session and verify it is the configured DEMO account."""
    if mt5 is None:  # pragma: no cover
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
    actual_login = int(getattr(info, "login", 0) or 0)
    if actual_login != login:
        mt5.shutdown()
        raise RuntimeError(
            f"Terminal is logged in as {actual_login}, not the configured "
            f"{login}; refusing to export from the wrong account."
        )


def _fetch_range(
    symbol: str, timeframe: int, start_utc: datetime, end_utc: datetime,
    server_tz,
) -> list:
    """Fetch bars for [start, end) UTC via copy_rates_range, oldest-first."""
    from_ts = utc_to_server_epoch(start_utc, server_tz)
    to_ts = utc_to_server_epoch(end_utc, server_tz)
    try:
        rates = mt5.copy_rates_range(symbol, timeframe, from_ts, to_ts)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"copy_rates_range({symbol}, {start_utc}..{end_utc}) failed: {exc}") from exc
    if rates is None:
        code, desc = mt5.last_error()
        if code != 0:
            raise RuntimeError(f"copy_rates_range returned None (code={code}): {desc}")
        return []
    bars = []
    for r in rates:
        bars.append({
            "timestamp": server_epoch_to_utc(int(r["time"]), server_tz).isoformat(),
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
    start: datetime,
    end: datetime,
    out_dir: str,
    server_tz,
) -> int:
    """Export one timeframe, chunked by year, writing a CSV (UTC timestamps)."""
    timeframe = _timeframe_constant(timeframe_name)
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"{symbol.lower()}_{timeframe_name.lower()}.csv")
    written = 0
    seen: set[str] = set()
    first_ts: str | None = None

    # The verified session from main() stays open for every chunk.
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["timestamp", "open", "high", "low", "close", "volume"])

        cursor = start
        while cursor < end:
            next_year = datetime(cursor.year + 1, 1, 1, tzinfo=UTC)
            chunk_end = min(end, next_year)
            bars = _fetch_range(symbol, timeframe, cursor, chunk_end, server_tz)

            new_bars = 0
            for bar in bars:
                ts = bar["timestamp"]
                if ts in seen:
                    continue
                seen.add(ts)
                if first_ts is None:
                    first_ts = ts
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
    if first_ts:
        first = datetime.fromisoformat(first_ts)
        server_first = first.astimezone(server_tz)
        print(
            f"[{timeframe_name}] first bar {first_ts} UTC = "
            f"{server_first.isoformat()} server time ({server_tz}); "
            "sanity-check against the broker's weekly open (Sunday evening "
            "server time) before splitting."
        )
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

    server_tz_name = (args.server_tz or "").strip()
    if not server_tz_name:
        print(
            "Error: broker server timezone is required (--server-tz or "
            "MT5_SERVER_TIMEZONE, e.g. Europe/Kyiv). MT5 bar times are "
            "server wall-clock; without the timezone they cannot be "
            "converted to UTC correctly across DST changes.",
            file=sys.stderr,
        )
        return 2
    try:
        server_tz = ZoneInfo(server_tz_name)
    except Exception as exc:  # noqa: BLE001
        print(f"Error: unknown server timezone {server_tz_name!r}: {exc}", file=sys.stderr)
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
    invalid = [t for t in timeframe_names if t not in TIMEFRAME_NAMES]
    if invalid:
        print(f"Error: unsupported timeframes {invalid}; use subset of {list(TIMEFRAME_NAMES)}",
              file=sys.stderr)
        return 2

    # One verified DEMO session reads every chunk.
    _connect_and_verify_demo(login, password, server)
    try:
        print(f"Connected to MT5 DEMO account on {server}. Symbol={symbol}.")
        print(f"Server timezone: {server_tz_name} (historical DST applied).")
        total = 0
        for name in timeframe_names:
            total += _export_timeframe(symbol, name, start, end, args.out, server_tz)
    finally:
        if mt5 is not None:
            mt5.shutdown()
    print(f"Export complete. {total} bars written total.")
    print("Next: python scripts/generate_splits.py  (boundaries are UTC).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
