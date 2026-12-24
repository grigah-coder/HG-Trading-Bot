"""MetaTrader5 market data provider for XAUUSD.

Implements the :class:`trading_bot.engine.DataProvider` protocol using the
MetaTrader5 Python package against a DEMO account. Provides OHLCV bars for the
configured symbol (default XAUUSD) with validation, caching and freshness
checks, including look-ahead-bias prevention.

Responsibilities:
* historical bar retrieval (OHLCV) via ``mt5.copy_rates_from_pos``,
* latest bar / tick / quote synthesis,
* data freshness checks,
* timezone normalization (UTC internally),
* in-memory caching (TTL).

Look-ahead bias prevention:
* bars are never returned with timestamps after the provider clock,
* the most recent forming bar is excluded from historical results,
* ``get_latest_bar`` returns a synthesized bar anchored at the previous
  completed minute.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

try:  # MetaTrader5 is Windows-only; keep the import soft so the module (and
    # the Binance broker path) loads on other platforms.
    import MetaTrader5 as mt5  # pyright: ignore[reportMissingImports]  # noqa: N813
except Exception:  # pragma: no cover - only without the Windows package
    mt5 = None  # type: ignore[assignment]

from trading_bot.cache import TTLCache
from trading_bot.config.settings import Settings
from trading_bot.data.events import is_entry_session_open
from trading_bot.data.validation import DataValidationError, validate_bar, validate_bars
from trading_bot.exceptions import MarketDataError
from trading_bot.logging_config import get_logger
from trading_bot.mt5_time import ServerClock

logger = get_logger(__name__)

_MT5_AVAILABLE = mt5 is not None

# Tolerated disagreement between the broker clock and this PC's clock.
_MAX_CLOCK_SKEW_MINUTES = 2.0
# How long to let the terminal download recent bars before giving up.
_BAR_SYNC_ATTEMPTS = 10
_BAR_SYNC_INTERVAL = 0.5

# Market-local timezone used for session/freshness logic.
MARKET_TZ = timezone.utc

_TIMEFRAME_MAP: dict[str, int] = (
    {
        "1 minute": mt5.TIMEFRAME_M1,
        "5 minutes": mt5.TIMEFRAME_M5,
        "15 minutes": mt5.TIMEFRAME_M15,
        "30 minutes": mt5.TIMEFRAME_M30,
        "1 hour": mt5.TIMEFRAME_H1,
        "4 hour": mt5.TIMEFRAME_H4,
        "1 day": mt5.TIMEFRAME_D1,
    }
    if _MT5_AVAILABLE
    else {}
)

_MINUTES_PER_TIMEFRAME: dict[str, int] = {
    "1 minute": 1,
    "5 minutes": 5,
    "15 minutes": 15,
    "30 minutes": 30,
    "1 hour": 60,
    "4 hour": 240,
    "1 day": 1440,
}


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _rate_field(rate: Any, name: str, index: int) -> Any:
    """Read one field of an MT5 bar.

    ``copy_rates_*`` returns a NumPy structured array, whose rows support
    ``row["open"]`` but *not* ``row.open``.
    """
    names = getattr(getattr(rate, "dtype", None), "names", None)
    if names:
        return rate[name].item()
    if isinstance(rate, (list, tuple)):
        return rate[index]
    return getattr(rate, name)


def _parse_timeframe(value: str) -> int:
    key = value.strip().lower()
    if key not in _TIMEFRAME_MAP:
        raise MarketDataError(
            f"unsupported timeframe {value!r}; use one of {list(_TIMEFRAME_MAP)}"
        )
    return _TIMEFRAME_MAP[key]


def _minutes_per_timeframe(value: str) -> int:
    key = value.strip().lower()
    if key not in _MINUTES_PER_TIMEFRAME:
        raise MarketDataError(
            f"unsupported timeframe {value!r}; use one of {list(_MINUTES_PER_TIMEFRAME)}"
        )
    return _MINUTES_PER_TIMEFRAME[key]


class Mt5DataProvider:
    """MetaTrader5-backed market data provider."""

    def __init__(
        self,
        settings: Settings,
        clock=None,
        server_clock: Optional[ServerClock] = None,
    ) -> None:
        self.settings = settings
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._broker_symbol = str(settings.mt5_symbol).strip()
        self._symbol = self._broker_symbol.upper()
        self._timeframe = str(settings.mt5_timeframe)
        self.server_clock = server_clock or ServerClock(
            settings.mt5_server_utc_offset, clock=self._clock,
        )
        # Caches (TTL from settings).
        self._bars_cache = TTLCache(ttl=settings.indicator_cache_ttl, maxsize=settings.cache_maxsize)
        self._latest_cache = TTLCache(ttl=max(1.0, settings.indicator_cache_ttl / 10.0), maxsize=settings.cache_maxsize)
        self._freshness_cache = TTLCache(ttl=30.0, maxsize=settings.cache_maxsize)
        # Symbols whose newest bar is older than their live price.
        self._lagging: set[str] = set()

    # ------------------------------------------------------------------
    # DataProvider protocol
    # ------------------------------------------------------------------
    def get_historical_bars(
        self,
        symbol: str,
        limit: int,
        timeframe: Optional[str] = None,
    ) -> Optional[list[dict[str, Any]]]:
        """Return the last ``limit`` validated bars for ``symbol``.

        Bars are sorted oldest-first. The request excludes the most recent
        forming bar so it is never mistaken for a closed bar.
        """
        symbol = str(symbol).upper()
        tf = _parse_timeframe(timeframe or self._timeframe)
        cache_key = f"bars:{symbol}:{limit}:{tf}"
        cached = self._bars_cache.get(cache_key)
        if cached is not None:
            return cached

        self._resolve_server_clock(symbol)

        # Request one extra bar so the most recent (forming) bar can be dropped.
        end_pos = 0
        count = max(1, int(limit)) + 1
        minutes = _minutes_per_timeframe(timeframe or self._timeframe)

        def _fetch() -> list[dict[str, Any]]:
            try:
                rates = self._copy_synced_rates(symbol, tf, end_pos, count, minutes)
            except Exception as exc:  # noqa: BLE001
                raise MarketDataError(f"MT5 error for {symbol}: {exc}") from exc
            if rates is None or len(rates) == 0:
                logger.warning(
                    "MT5 returned no %s bars for %s: %s",
                    timeframe or self._timeframe, symbol, mt5.last_error(),
                )
                return []
            return self._normalize_rates(
                rates, symbol, timeframe or self._timeframe,
            )

        try:
            bars = _fetch()
        except Exception as exc:  # noqa: BLE001
            logger.error("Historical bars failed for %s: %s", symbol, exc)
            return None

        if len(bars) > limit:
            bars = bars[-limit:]

        # Without a known server offset the timestamps are provisional.
        if self.server_clock.is_known and symbol not in self._lagging:
            self._bars_cache.set(cache_key, bars)
        return bars

    def get_latest_bar(self, symbol: str) -> Optional[dict[str, Any]]:
        """Return the most recent *completed* bar for ``symbol``.

        Synthesizes a 1-minute bar anchored at the previous completed minute
        from the latest tick, so the forming minute is excluded.
        """
        symbol = str(symbol).upper()
        cache_key = f"latest_bar:{symbol}"
        cached = self._latest_cache.get(cache_key)
        if cached is not None:
            return cached

        tick = self._get_latest_tick(symbol)
        if tick is None:
            return None
        price = tick.get("price")
        if price is None or price <= 0:
            return None
        now = self._clock()
        ts = now.replace(second=0, microsecond=0) - timedelta(minutes=1)
        bar = {
            "timestamp": ts.isoformat(),
            "open": price,
            "high": price,
            "low": price,
            "close": price,
            "volume": tick.get("volume", 0) or 0,
            "symbol": symbol,
            "timeframe": "1 minute",
        }
        try:
            validated = validate_bar(
                timestamp=bar["timestamp"],
                open_price=bar["open"],
                high=bar["high"],
                low=bar["low"],
                close=bar["close"],
                volume=bar["volume"],
                symbol=symbol,
                timeframe=bar["timeframe"],
                clock=self._clock,
            )
            result = validated.to_dict()
        except DataValidationError as exc:
            logger.warning("Latest bar failed validation for %s: %s", symbol, exc)
            return None
        self._latest_cache.set(cache_key, result)
        return result

    def get_latest_tick(self, symbol: str) -> Optional[dict[str, Any]]:
        """Return the latest tick for ``symbol`` (or ``None``)."""
        return self._get_latest_tick(str(symbol).upper())

    def get_latest_quote(self, symbol: str) -> Optional[dict[str, Any]]:
        """Return the latest quote (bid/ask) for ``symbol`` (or ``None``)."""
        symbol = str(symbol).upper()
        tick = self._get_latest_tick(symbol)
        if tick is None:
            return None
        return {
            "bid": tick.get("bid"),
            "ask": tick.get("ask"),
            "timestamp": tick.get("timestamp"),
            "symbol": symbol,
        }

    def is_market_open(self) -> bool:
        """Return True when *new entries* are allowed by the session rules.

        XAUUSD trades near 24/5 in market-local time: closed Friday from
        ``friday_no_entry_time``, all Saturday, and Sunday before the
        evening open (18:00 market-local, broker-dependent). The daily
        rollover blackout around ``rollover_time`` also blocks entries.
        Exits are never gated by this check (the engine only applies it to
        new entries).
        """
        from datetime import time as datetime_time
        from zoneinfo import ZoneInfo

        def _hhmm(value: Any, hour: int, minute: int) -> datetime_time:
            try:
                hh, mm = str(value or "").strip().split(":")[:2]
                return datetime_time(int(hh), int(mm))
            except Exception:  # noqa: BLE001
                return datetime_time(hour, minute)

        settings = self.settings
        tz_name = str(getattr(settings, "market_timezone", "UTC") or "UTC")
        try:
            tz: Any = ZoneInfo(tz_name)
        except Exception:  # noqa: BLE001
            tz = timezone.utc
        local = self._clock().astimezone(tz)
        return is_entry_session_open(
            local,
            friday_cutoff=_hhmm(getattr(settings, "friday_no_entry_time", "17:00"), 17, 0),
            rollover=_hhmm(getattr(settings, "rollover_time", "17:00"), 17, 0),
            blackout_minutes=int(getattr(settings, "rollover_blackout_minutes", 0) or 0),
        )

    def is_data_fresh(self, symbol: str, max_age_minutes: float = 5.0) -> bool:
        """Return True when the latest data for ``symbol`` is recent enough."""
        symbol = str(symbol).upper()
        if symbol in self._lagging:
            return False
        cache_key = f"fresh:{symbol}:{max_age_minutes}"
        cached = self._freshness_cache.get(cache_key)
        if cached is not None:
            return cached

        fresh = False
        try:
            tick = self._get_latest_tick(symbol)
            if not self.server_clock.is_known:
                logger.warning("%s", self._clock_unknown_reason(symbol, tick))
            elif tick is not None and tick.get("timestamp"):
                bar_ts = datetime.fromisoformat(tick["timestamp"])
                if bar_ts.tzinfo is None:
                    bar_ts = bar_ts.replace(tzinfo=timezone.utc)
                age = (self._clock() - bar_ts).total_seconds() / 60.0
                # A price from the future means the clocks disagree: not fresh.
                fresh = -_MAX_CLOCK_SKEW_MINUTES <= age <= max_age_minutes
        except Exception:  # noqa: BLE001
            logger.debug("Freshness check failed for %s", symbol)
            fresh = False

        self._freshness_cache.set(cache_key, fresh)
        return fresh

    def _clock_unknown_reason(
        self, symbol: str, tick: Optional[dict[str, Any]],
    ) -> str:
        """Explain, precisely, why the broker-server clock is unknown.

        The three causes need three different remedies (terminal/feed,
        closed market, PC clock skew), so the log must tell them apart
        instead of always blaming a missing tick.
        """
        clock = self.server_clock
        epoch = clock.last_tick_epoch
        if tick is None:
            return (
                f"MT5 returns no tick for {symbol}: the terminal may be "
                "offline or not logged in, or the symbol is not subscribed "
                "(open Market Watch and select it). Broker clock unknown; "
                "treating data as stale"
            )
        if not epoch:
            return (
                f"The latest {symbol} tick carries no timestamp, so the "
                "broker clock cannot be learned; treating data as stale"
            )
        # The epoch is broker-server wall time; printing it naive (no UTC
        # suffix) avoids implying a UTC conversion we cannot make yet.
        shown = datetime.fromtimestamp(
            epoch, tz=timezone.utc,
        ).replace(tzinfo=None).isoformat(timespec="seconds")
        if not clock.tick_advancing:
            return (
                f"Latest {symbol} tick is frozen at broker-server time "
                f"{shown} (market closed or price feed stalled); broker "
                "clock unknown until the tick advances. Treating data as "
                "stale — no trades on a closed market"
            )
        return (
            f"{symbol} ticks are advancing (latest broker-server time "
            f"{shown}) but the broker clock offset cannot be resolved: "
            "this PC's clock likely differs from true UTC by more than "
            "2 minutes — check Windows time synchronisation, or set "
            "MT5_SERVER_UTC_OFFSET in .env. Treating data as stale"
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _mt5_name(self, symbol: str) -> str:
        """Return the broker's exact spelling (e.g. ``XAUUSDm``)."""
        return self._broker_symbol if symbol == self._symbol else symbol

    def _copy_synced_rates(
        self, symbol: str, tf: int, start: int, count: int, minutes: int,
    ) -> Any:
        """Read bars, waiting until they include the current price.

        A terminal that has not shown the symbol for a while first answers from
        its old local history and downloads the rest in the background. The
        price stream is live by then, so its age alone does not reveal this.
        """
        name = self._mt5_name(symbol)
        for attempt in range(_BAR_SYNC_ATTEMPTS):
            if attempt:
                time.sleep(_BAR_SYNC_INTERVAL)
            # Read the tick first: the bars must then be at least as recent.
            tick_time = getattr(mt5.symbol_info_tick(name), "time", None)
            rates = mt5.copy_rates_from_pos(name, tf, start, count)
            has_both = rates is not None and len(rates) > 0 and bool(tick_time)
            # Both are on the broker clock, so no conversion is needed.
            if not has_both or float(tick_time or 0) < (
                float(_rate_field(rates[-1], "time", 0)) + minutes * 60
            ):
                self._lagging.discard(symbol)
                return rates
        self._lagging.add(symbol)
        logger.warning(
            "Bars for %s are older than its live price; MT5 is still "
            "downloading history, so no new trades until it catches up", symbol,
        )
        return rates

    def _resolve_server_clock(self, symbol: str) -> None:
        def _tick_epoch() -> Optional[float]:
            tick = mt5.symbol_info_tick(self._mt5_name(symbol))
            return getattr(tick, "time", None) if tick is not None else None

        if not self.server_clock.is_known:
            self.server_clock.resolve(_tick_epoch)

    def _bar_clock(self) -> datetime:
        """Clock for the future-bar check, lenient while the offset is unknown."""
        now = self._clock()
        return now if self.server_clock.is_known else now + timedelta(hours=14)

    def _get_latest_tick(self, symbol: str) -> Optional[dict[str, Any]]:
        try:
            tick = mt5.symbol_info_tick(self._mt5_name(symbol))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Latest tick failed for %s: %s", symbol, exc)
            return None
        if tick is None:
            return None
        time_val = getattr(tick, "time", None) or getattr(tick, "tick_time", None)
        self.server_clock.observe(time_val)
        return {
            "price": _as_float(getattr(tick, "last", None) or getattr(tick, "bid", None)),
            "bid": _as_float(getattr(tick, "bid", None)),
            "ask": _as_float(getattr(tick, "ask", None)),
            "volume": _as_float(getattr(tick, "volume", None) or 0),
            # No time means unknown age: never pretend the price is current.
            "timestamp": (
                self.server_clock.to_utc(time_val).isoformat() if time_val else None
            ),
            "symbol": symbol,
        }

    def _normalize_rates(
        self, rates: Any, symbol: str, timeframe: str,
    ) -> list[dict[str, Any]]:
        """Convert MT5 rates to validated bar dicts (oldest-first)."""
        raw_bars: list[dict[str, Any]] = []
        for rate in rates:
            try:
                raw_bars.append(
                    {
                        "timestamp": self.server_clock.to_utc(
                            _rate_field(rate, "time", 0)
                        ).isoformat(),
                        "open": _as_float(_rate_field(rate, "open", 1)),
                        "high": _as_float(_rate_field(rate, "high", 2)),
                        "low": _as_float(_rate_field(rate, "low", 3)),
                        "close": _as_float(_rate_field(rate, "close", 4)),
                        "volume": _as_float(_rate_field(rate, "tick_volume", 5)),
                        "symbol": symbol,
                        "timeframe": timeframe,
                    }
                )
            except Exception as exc:  # noqa: BLE001 - skip malformed bars
                logger.debug("Skipping malformed bar for %s: %s", symbol, exc)

        # MT5's newest bar is still forming; drop it before validation so an
        # invalid bar can never cause a closed one to be dropped instead.
        raw_bars.sort(key=lambda bar: bar["timestamp"])
        raw_bars = raw_bars[:-1]

        validated = validate_bars(raw_bars, symbol, timeframe, clock=self._bar_clock)
        if len(validated) < len(raw_bars):
            logger.warning(
                "Discarded %d of %d bars for %s that failed validation",
                len(raw_bars) - len(validated), len(raw_bars), symbol,
            )
        validated.sort(key=lambda b: b.timestamp)
        seen: set[str] = set()
        unique: list[dict[str, Any]] = []
        for bar in validated:
            key = bar.timestamp.isoformat()
            if key in seen:
                continue
            seen.add(key)
            unique.append(bar.to_dict())
        return unique
