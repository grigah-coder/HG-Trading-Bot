"""Broker-server clock handling for MetaTrader5.

MT5 reports tick, bar and deal times as epoch seconds on the *broker server's*
wall clock (often UTC+2/+3), not in UTC. Treating them as UTC makes fresh bars
look like they are in the future and stale prices look fresh, so every MT5
timestamp must pass through :class:`ServerClock`.

The offset is either configured (``MT5_SERVER_UTC_OFFSET``) or detected. A
single tick cannot reveal it: a two-hour-old tick from a UTC+2 server looks
exactly like a live tick from a UTC server. Detection therefore waits for the
tick to *advance* between two looks, which proves it is live.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from trading_bot.logging_config import get_logger

logger = get_logger(__name__)

# Real-world server offsets are multiples of 30 minutes.
_STEP_SECONDS = 1800.0
# Tolerated difference between this PC's clock and true time.
_SKEW_SECONDS = 120.0
# Two looks further apart than this cannot bound a tick's age usefully.
_MAX_GAP_SECONDS = 600.0
_MIN_OFFSET = -12 * 3600.0
_MAX_OFFSET = 14 * 3600.0


class ServerClock:
    """Converts between broker-server epochs and real UTC."""

    def __init__(
        self,
        fixed_offset_hours: Optional[float] = None,
        *,
        clock: Optional[Callable[[], datetime]] = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._sleep = sleep
        self._fixed = fixed_offset_hours is not None
        self._offset: Optional[float] = (
            float(fixed_offset_hours or 0.0) * 3600.0 if self._fixed else None
        )
        self._last_tick: Optional[float] = None
        self._last_look: Optional[float] = None
        self._saw_advancing = False

    @property
    def is_known(self) -> bool:
        """True once the server offset is configured or detected."""
        return self._offset is not None

    @property
    def tick_advancing(self) -> bool:
        """True once a tick time has been seen to increase between looks.

        Diagnostic only: a frozen tick means the market is closed or the
        feed has stalled, so no offset can be learned from it.
        """
        return self._saw_advancing

    @property
    def last_tick_epoch(self) -> Optional[float]:
        """The most recently observed tick time (broker-server epoch)."""
        return self._last_tick

    @property
    def offset(self) -> timedelta:
        """Server time minus UTC (zero while unknown)."""
        return timedelta(seconds=self._offset or 0.0)

    def observe(self, tick_epoch: Optional[float]) -> None:
        """Learn from a tick time; also picks up DST changes later on."""
        if self._fixed or not tick_epoch:
            return
        tick = float(tick_epoch)
        now = self._clock().timestamp()
        previous_tick, previous_look = self._last_tick, self._last_look
        self._last_tick, self._last_look = tick, now
        if previous_tick is None or previous_look is None:
            return
        if tick > previous_tick:
            self._saw_advancing = True
        if tick <= previous_tick:
            return
        # The tick arrived after the previous look, so its age is bounded.
        max_age = now - previous_look
        if not 0.0 <= max_age <= _MAX_GAP_SECONDS:
            return
        raw = tick - now
        offset = round(raw / _STEP_SECONDS) * _STEP_SECONDS
        residual = raw - offset
        if not -(max_age + _SKEW_SECONDS) <= residual <= _SKEW_SECONDS:
            return
        if not _MIN_OFFSET <= offset <= _MAX_OFFSET:
            return
        if offset != self._offset:
            logger.info("Broker server clock is UTC%+.1fh", offset / 3600.0)
            self._offset = offset

    def resolve(
        self, get_tick_epoch: Callable[[], Optional[float]], timeout: float = 5.0,
    ) -> bool:
        """Poll ticks briefly until the offset is known. Returns success."""
        interval = 0.25
        for attempt in range(max(1, int(timeout / interval))):
            if self.is_known:
                return True
            if attempt:
                self._sleep(interval)
            self.observe(get_tick_epoch())
        return self.is_known

    def to_utc(self, server_epoch: float) -> datetime:
        """Convert a server epoch (seconds) to an aware UTC datetime."""
        return datetime.fromtimestamp(
            float(server_epoch) - (self._offset or 0.0), tz=timezone.utc,
        )
