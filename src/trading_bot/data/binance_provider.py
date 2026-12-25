"""Binance market-data provider (public bars + ticker, no auth needed).

Implements the :class:`trading_bot.engine.DataProvider` surface so the engine
can run against Binance. On Binance gold trades as the ``XAUUSDT`` perpetual
future (or spot symbols like ``BTCUSDT``); the market is open 24/7, so
``is_market_open`` is always true for these instruments.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from trading_bot.data.validation import DataValidationError, validate_bar
from trading_bot.logging_config import get_logger
from trading_bot.markets import market_route

logger = get_logger(__name__)

try:  # ccxt is a runtime dependency but keep import soft for test collection.
    import ccxt
except Exception:  # pragma: no cover - exercised only without ccxt installed
    ccxt = None  # type: ignore[assignment]

_TF_MAP = {
    "1m": "1m",
    "5m": "5m",
    "5 minutes": "5m",
    "15m": "15m",
    "15 minutes": "15m",
    "30m": "30m",
    "30 minutes": "30m",
    "1h": "1h",
    "1 hour": "1h",
    "4h": "4h",
    "4 hours": "4h",
    "1d": "1d",
    "1 day": "1d",
}


def to_ccxt_timeframe(timeframe: str) -> str:
    """Normalize a human timeframe (``"5 minutes"``) to ccxt form (``"5m"``)."""
    tf = str(timeframe or "").strip().lower()
    return _TF_MAP.get(tf, tf or "5m")


def _interval_minutes(timeframe: str) -> float:
    tf = to_ccxt_timeframe(timeframe)
    unit = tf[-1]
    try:
        mult = float(tf[:-1])
    except ValueError:
        mult = 1.0
    return mult * {"m": 1.0, "h": 60.0, "d": 1440.0}.get(unit, 1.0)


class BinanceDataProvider:
    """Public Binance OHLCV + ticker provider."""

    def __init__(
        self,
        symbol: str,
        *,
        timeframe: str = "5m",
        futures: bool = True,
        demo_trading: bool = True,
        testnet: Optional[bool] = None,
        client: Any = None,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self.symbol = symbol.upper()
        self.timeframe = to_ccxt_timeframe(timeframe)
        self.futures = bool(futures)
        if testnet is not None:
            demo_trading = bool(testnet)
        self.demo_trading = bool(demo_trading)
        self.testnet = self.demo_trading  # deprecated compatibility alias
        self._client = client
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._markets_loaded = False

    # ------------------------------------------------------------------
    # Client
    # ------------------------------------------------------------------
    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if ccxt is None:  # pragma: no cover - only without dependency
            raise RuntimeError("ccxt is required for the Binance provider")
        exchange = ccxt.binanceusdm if self.futures else ccxt.binance
        client = exchange({"enableRateLimit": True})
        if not self.demo_trading:
            raise RuntimeError("Live Binance market-data mode is disabled")
        enable_demo = getattr(client, "enable_demo_trading", None)
        if not callable(enable_demo):
            raise RuntimeError("Installed CCXT lacks Binance Demo Trading support; upgrade CCXT. Sandbox mode is not an equivalent fallback.")
        enable_demo(True)
        self._client = client
        return client

    def _ensure_markets(self) -> None:
        client = self._get_client()
        if not self._markets_loaded:
            client.load_markets()
            self._markets_loaded = True

    def _resolve_symbol(self, symbol: str) -> str:
        """Resolve an internal/exchange ID to CCXT's unified market symbol.

        A missing contract on the configured Demo endpoint is an explicit
        data failure. Never fall back to another quote currency or venue.
        """
        client = self._get_client()
        route = market_route(symbol)
        exchange_id = route.exchange_symbol if route else str(symbol).strip().upper()
        markets = getattr(client, "markets", None)
        if markets is None:
            # Lightweight test doubles may omit the CCXT market catalogue.
            return exchange_id
        if not isinstance(markets, dict) or not markets:
            raise ValueError("Binance Demo returned an empty or invalid market catalogue")
        for market in markets.values():
            if (
                isinstance(market, dict)
                and str(market.get("id") or "").upper() == exchange_id
            ):
                unified = market.get("symbol")
                if isinstance(unified, str) and unified:
                    return unified
        if exchange_id in markets:
            return exchange_id
        raise ValueError(
            f"{exchange_id} is not listed on the configured Binance "
            f"Demo market endpoint"
        )

    # ------------------------------------------------------------------
    # DataProvider protocol
    # ------------------------------------------------------------------
    def get_historical_bars(
        self, symbol: str, limit: int, timeframe: Optional[str] = None
    ) -> Optional[List[Dict[str, Any]]]:
        """Return validated, fully closed bars in chronological order.

        CCXT includes the still-forming candle. Request one extra and discard
        candles whose interval has not ended, as well as malformed or future
        values, so the strategy never treats an incomplete candle as final.
        """
        tf = to_ccxt_timeframe(timeframe or self.timeframe)
        count = max(0, int(limit))
        if count == 0:
            return []
        interval_seconds = _interval_minutes(tf) * 60.0
        if interval_seconds <= 0:
            return None
        now = self._clock()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        try:
            self._ensure_markets()
            exchange_symbol = self._resolve_symbol(symbol)
            client = self._get_client()
            if count <= 1500:
                # Preserve the lightweight latest-candles request for normal
                # live-engine calls. Larger backtests are paginated below.
                raw = client.fetch_ohlcv(
                    exchange_symbol, tf, limit=min(count + 1, 1500)
                )
            else:
                interval_ms = int(interval_seconds * 1000)
                cursor = int((now.timestamp() * 1000) - (count + 1) * interval_ms)
                raw = []
                page_limit = 1000  # Binance USD-M Futures klines cap each request at 1,000 bars
                max_pages = min(1000, (count + page_limit - 1) // page_limit + 3)
                for _ in range(max_pages):
                    page = client.fetch_ohlcv(
                        exchange_symbol, tf, since=cursor, limit=page_limit,
                    )
                    if not page:
                        break
                    raw.extend(page)
                    try:
                        last_timestamp = int(page[-1][0])
                    except (TypeError, ValueError, IndexError, OverflowError):
                        break
                    next_cursor = last_timestamp + 1
                    if next_cursor <= cursor or next_cursor > now.timestamp() * 1000:
                        break
                    cursor = next_cursor
                    if len(page) < page_limit:
                        # A short page can mean the requested range reached the
                        # exchange's latest available candle. Do not assume a
                        # full requested history was retrieved; caller reports
                        # any shortfall against the requested count.
                        break
        except Exception as exc:  # noqa: BLE001 - data failures degrade to None
            logger.warning("Binance fetch_ohlcv failed: %s", exc)
            return None
        cutoff_ms = (now.timestamp() - interval_seconds) * 1000
        valid: Dict[int, Dict[str, Any]] = {}
        for row in raw or []:
            try:
                bar = self._normalize_bar(row)
                timestamp = bar["timestamp"]
                if timestamp > cutoff_ms:
                    continue
                validate_bar(
                    timestamp=timestamp / 1000,
                    open_price=bar["open"], high=bar["high"], low=bar["low"],
                    close=bar["close"], volume=bar["volume"],
                    symbol=symbol, timeframe=tf, clock=lambda: now,
                )
                valid[timestamp] = bar
            except (DataValidationError, TypeError, ValueError, IndexError, OverflowError):
                logger.warning("Ignoring invalid Binance candle for %s", symbol)
        return [valid[ts] for ts in sorted(valid)][-count:]

    def get_latest_bar(self, symbol: str) -> Optional[Dict[str, Any]]:
        """Return the most recent closed bar, or ``None`` on failure."""
        bars = self.get_historical_bars(symbol, limit=2)
        if not bars:
            return None
        return bars[-1]

    def get_latest_tick(self, symbol: str) -> Optional[Dict[str, Any]]:
        """Return the latest price + bid/ask spread as a tick dict."""
        quote = self.get_latest_quote(symbol)
        if quote is None:
            return None
        return {
            "symbol": symbol.upper(),
            "last": quote.get("last"),
            "bid": quote.get("bid"),
            "ask": quote.get("ask"),
            "spread": quote.get("spread"),
            "time": quote.get("time"),
        }

    def get_latest_quote(self, symbol: str) -> Optional[Dict[str, Any]]:
        """Return bid/ask/last for ``symbol``."""
        try:
            self._ensure_markets()
            ticker = self._get_client().fetch_ticker(self._resolve_symbol(symbol))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Binance fetch_ticker failed: %s", exc)
            return None
        last = ticker.get("last") or ticker.get("close")
        bid = ticker.get("bid")
        ask = ticker.get("ask")
        spread = None
        if bid is not None and ask is not None and last:
            spread = (ask - bid) / last if last else None
        return {
            "symbol": symbol.upper(),
            "last": last,
            "bid": bid,
            "ask": ask,
            "spread": spread,
            "time": ticker.get("datetime"),
        }

    def is_market_open(self) -> bool:
        """Binance spot/futures trade 24/7; treat as always open."""
        return True

    def is_data_fresh(self, symbol: str, max_age_minutes: float = 5.0) -> bool:
        """Return whether the latest bar is recent enough to trust."""
        bar = self.get_latest_bar(symbol)
        if not bar or bar.get("timestamp") is None:
            return False
        now = self._clock()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        age = (now - datetime.fromtimestamp(bar["timestamp"] / 1000, timezone.utc)).total_seconds()
        window = max(_interval_minutes(self.timeframe) * 2.0, float(max_age_minutes)) * 60.0
        return 0 <= age <= window + 60.0

    # ------------------------------------------------------------------
    # Normalization
    # ------------------------------------------------------------------
    @staticmethod
    def _normalize_bar(row: List[Any]) -> Dict[str, Any]:
        ts = int(row[0])
        return {
            "timestamp": ts,
            "time": datetime.fromtimestamp(ts / 1000, timezone.utc).isoformat(),
            "open": float(row[1]),
            "high": float(row[2]),
            "low": float(row[3]),
            "close": float(row[4]),
            "volume": float(row[5]),
        }
