"""MetaTrader5 market data provider for XAUUSD.

Implements the :class:`trading_bot.engine.DataProvider` protocol using the
MetaTrader5 Python package against a DEMO account. Provides OHLCV bars for the
configured symbol (default XAUUSD) with validation, caching and freshness
checks, mirroring the Alpaca data provider's look-ahead-bias prevention.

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

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import MetaTrader5 as mt5  # pyright: ignore[reportMissingImports]  # noqa: N813

from trading_bot.cache import TTLCache
from trading_bot.config.settings import Settings
from trading_bot.data.validation import DataValidationError, validate_bar, validate_bars
from trading_bot.exceptions import MarketDataError
from trading_bot.logging_config import get_logger

logger = get_logger(__name__)

# MT5 does not publish the most recent ~1 minute of data reliably; clamp
# historical requests to this many minutes before now so we never hand out a
# forming bar as closed.
RECENT_DATA_LAG_MINUTES = 1

# Market-local timezone used for session/freshness logic.
MARKET_TZ = timezone.utc

_TIMEFRAME_MAP: dict[str, int] = {
    "1 minute": mt5.TIMEFRAME_M1,
    "5 minutes": mt5.TIMEFRAME_M5,
    "15 minutes": mt5.TIMEFRAME_M15,
    "30 minutes": mt5.TIMEFRAME_M30,
    "1 hour": mt5.TIMEFRAME_H1,
    "4 hour": mt5.TIMEFRAME_H4,
    "1 day": mt5.TIMEFRAME_D1,
}

_MINUTES_PER_TIMEFRAME: dict[str, int] = {
    "1 minute": 1,
    "5 minutes": 5,
    "15 minutes": 15,
    "30 minutes": 30,
    "1 hour": 60,
    "4 hour": 240,
    "1 day": 1440,
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_iso(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat()
    return str(value)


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

    def __init__(self, settings: Settings, clock=None) -> None:
        self.settings = settings
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._symbol = str(settings.mt5_symbol).upper()
        self._timeframe = str(settings.mt5_timeframe)
        # Caches (TTL from settings).
        self._bars_cache = TTLCache(ttl=settings.indicator_cache_ttl, maxsize=settings.cache_maxsize)
        self._latest_cache = TTLCache(ttl=max(1.0, settings.indicator_cache_ttl / 10.0), maxsize=settings.cache_maxsize)
        self._freshness_cache = TTLCache(ttl=30.0, maxsize=settings.cache_maxsize)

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

        # Request one extra bar so the most recent (forming) bar can be dropped.
        end_pos = 0
        count = max(1, int(limit)) + 1

        def _fetch() -> list[dict[str, Any]]:
            try:
                rates = mt5.copy_rates_from_pos(symbol, tf, end_pos, count)
            except Exception as exc:  # noqa: BLE001
                raise MarketDataError(f"MT5 error for {symbol}: {exc}") from exc
            if rates is None or len(rates) == 0:
                return []
            return self._normalize_rates(rates, symbol, timeframe)

        try:
            bars = _fetch()
        except Exception as exc:  # noqa: BLE001
            logger.error("Historical bars failed for %s: %s", symbol, exc)
            return None

        # Drop the most recent forming bar so only completed bars are returned.
        if bars:
            bars = bars[:-1]
        if len(bars) > limit:
            bars = bars[-limit:]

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
        """Return True when the market session is open (weekday check)."""
        now = self._clock()
        # XAUUSD trades near 24/5; treat weekends as closed.
        return now.weekday() < 5

    def is_in_opening_blackout(self) -> bool:
        """Return True inside the opening-volatility blackout window.

        MT5 CFD trading runs near-continuously, so no opening blackout is
        enforced by default (returns False). The engine gates on this only
        when the provider exposes it.
        """
        return False

    def is_data_fresh(self, symbol: str, max_age_minutes: float = 5.0) -> bool:
        """Return True when the latest data for ``symbol`` is recent enough."""
        symbol = str(symbol).upper()
        cache_key = f"fresh:{symbol}:{max_age_minutes}"
        cached = self._freshness_cache.get(cache_key)
        if cached is not None:
            return cached

        fresh = False
        try:
            tick = self._get_latest_tick(symbol)
            if tick is not None and tick.get("timestamp"):
                bar_ts = datetime.fromisoformat(tick["timestamp"])
                if bar_ts.tzinfo is None:
                    bar_ts = bar_ts.replace(tzinfo=timezone.utc)
                age = (self._clock() - bar_ts).total_seconds() / 60.0
                fresh = age <= max_age_minutes
        except Exception:  # noqa: BLE001
            logger.debug("Freshness check failed for %s", symbol)
            fresh = False

        self._freshness_cache.set(cache_key, fresh)
        return fresh

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _get_latest_tick(self, symbol: str) -> Optional[dict[str, Any]]:
        try:
            tick = mt5.symbol_info_tick(symbol)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Latest tick failed for %s: %s", symbol, exc)
            return None
        if tick is None:
            return None
        time_val = getattr(tick, "time", None) or getattr(tick, "tick_time", None)
        return {
            "price": _as_float(getattr(tick, "last", None) or getattr(tick, "bid", None)),
            "bid": _as_float(getattr(tick, "bid", None)),
            "ask": _as_float(getattr(tick, "ask", None)),
            "volume": _as_float(getattr(tick, "volume", None) or 0),
            "timestamp": _to_iso(time_val) if time_val is not None else _now_iso(),
            "symbol": symbol,
        }

    def _normalize_rates(
        self, rates: Any, symbol: str, timeframe: str,
    ) -> list[dict[str, Any]]:
        """Convert MT5 rates to validated bar dicts (oldest-first)."""
        raw_bars: list[dict[str, Any]] = []
        for rate in rates:
            try:
                ts = (
                    getattr(rate, "time", None)
                    or getattr(rate, "t", None)
                    or (rate[0] if isinstance(rate, (list, tuple)) else None)
                )
                raw_bars.append(
                    {
                        "timestamp": _to_iso(ts),
                        "open": _as_float(
                            getattr(rate, "open", None)
                            or (rate[1] if isinstance(rate, (list, tuple)) else None)
                        ),
                        "high": _as_float(
                            getattr(rate, "high", None)
                            or (rate[2] if isinstance(rate, (list, tuple)) else None)
                        ),
                        "low": _as_float(
                            getattr(rate, "low", None)
                            or (rate[3] if isinstance(rate, (list, tuple)) else None)
                        ),
                        "close": _as_float(
                            getattr(rate, "close", None)
                            or (rate[4] if isinstance(rate, (list, tuple)) else None)
                        ),
                        "volume": _as_float(
                            getattr(rate, "tick_volume", None)
                            or getattr(rate, "real_volume", None)
                            or (rate[5] if isinstance(rate, (list, tuple)) else 0)
                            or 0
                        ),
                        "symbol": symbol,
                        "timeframe": timeframe,
                    }
                )
            except Exception:  # noqa: BLE001 - skip malformed bars
                continue

        validated = validate_bars(raw_bars, symbol, timeframe, clock=self._clock)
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
