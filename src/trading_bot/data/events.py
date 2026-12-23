"""High-impact USD economic-calendar events and entry blackout windows.

The Python MetaTrader5 package has **no calendar API**. Live, future scheduled
events therefore come from the ``mql5/ExportUSDEvents.mq5`` script run inside
the terminal: it uses the MQL5 calendar API (``CalendarValueHistory``) and
writes a CSV of USD events with UTC timestamps. Re-run that script about once
a week so future releases are present; the bot then refuses *new entries*
inside a configurable window around each high-impact release. Exits are
never blocked by these filters.

The same CSV can be passed to the backtester (``--events`` in
``scripts/research.py``) so live and backtest use identical event data.
"""

from __future__ import annotations

import csv
import os
from datetime import datetime, time, timedelta, timezone
from typing import List, Optional, Sequence

from trading_bot.logging_config import get_logger

logger = get_logger(__name__)

UTC = timezone.utc


def _parse_ts(value: object) -> Optional[datetime]:
    """Parse an ISO timestamp (with optional space separator) to aware UTC."""
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    # MQL5's TimeToString writes dates as 2026.12.23, which ISO parsing rejects.
    date, separator, rest = text.partition(" ")
    if date.count(".") == 2:
        text = date.replace(".", "-") + separator + rest
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


class UsdEventCalendar:
    """High-impact USD events with a before/after entry blackout window."""

    def __init__(
        self,
        events: Optional[Sequence[datetime]] = None,
        *,
        before_minutes: int = 15,
        after_minutes: int = 30,
    ) -> None:
        self._events = sorted(events or [])
        self.before = timedelta(minutes=max(0, int(before_minutes)))
        self.after = timedelta(minutes=max(0, int(after_minutes)))

    def __len__(self) -> int:
        """Return the number of loaded events."""
        return len(self._events)

    @classmethod
    def from_csv(cls, path: str, **kwargs) -> "UsdEventCalendar":
        """Load events exported by ``ExportUSDEvents.mq5``.

        Accepts the script's ``timestamp_utc`` column (tab- or comma-
        separated). Rows whose ``impact`` column is present and not "high"
        are skipped.
        """
        events: List[datetime] = []
        with open(path, newline="", encoding="utf-8") as handle:
            sample = handle.read(4096)
            handle.seek(0)
            header = (sample.splitlines() or [""])[0]
            delimiter = "\t" if "\t" in header else ","
            reader = csv.DictReader(handle, delimiter=delimiter)
            for row in reader:
                impact = str(row.get("impact") or "high").strip().lower()
                if impact and impact != "high":
                    continue
                moment = _parse_ts(
                    row.get("timestamp_utc") or row.get("timestamp")
                    or row.get("server_time")
                )
                if moment is not None:
                    events.append(moment)
        calendar = cls(events, **kwargs)
        logger.info(
            "Loaded %d high-impact USD events from %s", len(events), path,
        )
        return calendar

    @classmethod
    def load(cls, path: str, **kwargs) -> Optional["UsdEventCalendar"]:
        """Load a calendar file.

        Returns ``None`` when configured but missing/unreadable (callers
        then fail closed on entries).
        """
        if not path:
            return None
        try:
            return cls.from_csv(path, **kwargs)
        except Exception as exc:  # noqa: BLE001 - missing file is handled by caller
            logger.warning("Could not load USD events file %s: %s", path, exc)
            return None

    def in_blackout(self, moment: datetime) -> bool:
        """Return True when ``moment`` is within the window around an event."""
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        for event in self._events:
            if event - self.before <= moment <= event + self.after:
                return True
            if event - self.before > moment:
                break
        return False

    def next_event_after(self, moment: datetime) -> Optional[datetime]:
        """Return the first event at or after ``moment`` (diagnostics)."""
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        for event in self._events:
            if event >= moment:
                return event
        return None


def is_rollover_blackout(
    moment_market_local: datetime,
    rollover: time,
    blackout_minutes: int,
) -> bool:
    """Return True within +/- ``blackout_minutes`` of the daily rollover."""
    if blackout_minutes <= 0:
        return False
    current = moment_market_local.time()
    def _to_minutes(value: time) -> int:
        return value.hour * 60 + value.minute
    diff = abs(_to_minutes(current) - _to_minutes(rollover))
    diff = min(diff, 24 * 60 - diff)
    return diff <= blackout_minutes


def is_friday_no_entry(
    moment_market_local: datetime,
    friday_cutoff: time,
) -> bool:
    """Return True on Friday at/after ``friday_cutoff`` (market-local)."""
    return (
        moment_market_local.weekday() == 4
        and moment_market_local.time() >= friday_cutoff
    )


def is_entry_session_open(
    moment_market_local: datetime,
    *,
    friday_cutoff: time,
    rollover: time,
    blackout_minutes: int,
    sunday_open: time = time(18, 0),
) -> bool:
    """Return True when the weekly session and rollover allow a new entry.

    The live data provider and the backtester both use this rule, so they
    cannot drift apart. Exits are never gated by it.
    """
    weekday = moment_market_local.weekday()
    if weekday == 5:
        return False
    if weekday == 6 and moment_market_local.time() < sunday_open:
        return False
    if is_friday_no_entry(moment_market_local, friday_cutoff):
        return False
    return not is_rollover_blackout(
        moment_market_local, rollover, blackout_minutes,
    )


def events_file_is_fresh(path: str, max_age_days: float = 10.0, now=None) -> bool:
    """Return True when the events CSV exists and is fresh enough.

    The MQL5 export must be re-run weekly; a stale file means future
    releases are unknown, so entries fail closed.
    """
    if not path or not os.path.exists(path):
        return False
    moment = now or datetime.now(UTC)
    age_days = (moment - datetime.fromtimestamp(os.path.getmtime(path), tz=UTC)).total_seconds() / 86400.0
    return age_days <= max_age_days
