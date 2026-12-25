"""Regression tests for multi-page Binance historical candle retrieval."""
from __future__ import annotations

from datetime import datetime, timezone

from trading_bot.data.binance_provider import BinanceDataProvider


class PaginatedOHLCVClient:
    def __init__(self, rows: list[list[float | int]]) -> None:
        self.rows = rows
        self.calls: list[tuple[int | None, int]] = []
        self.markets = None

    def load_markets(self) -> None:
        return None

    def fetch_ohlcv(
        self,
        symbol: str,
        timeframe: str,
        since: int | None = None,
        limit: int = 1000,
    ) -> list[list[float | int]]:
        self.calls.append((since, limit))
        eligible = [
            row for row in self.rows
            if since is None or int(row[0]) >= since
        ]
        # CCXT's no-since form returns the newest candles; since pagination
        # returns candles forward from the requested timestamp.
        return eligible[-limit:] if since is None else eligible[:limit]


def test_historical_bars_paginates_beyond_binance_page_limit() -> None:
    interval_ms = 5 * 60 * 1000
    first_ms = 1_766_620_800_000
    rows = [
        [
            first_ms + index * interval_ms,
            100.0 + index,
            101.0 + index,
            99.0 + index,
            100.5 + index,
            10.0,
        ]
        for index in range(1601)
    ]
    now = datetime.fromtimestamp(
        (rows[-1][0] + 2 * interval_ms) / 1000,
        tz=timezone.utc,
    )
    client = PaginatedOHLCVClient(rows)
    provider = BinanceDataProvider(
        "BTCUSDT",
        timeframe="5m",
        client=client,
        clock=lambda: now,
    )

    bars = provider.get_historical_bars("BTCUSDT", 1601, "5m")

    assert bars is not None
    assert len(bars) == 1601
    assert bars[0]["timestamp"] == first_ms
    assert bars[-1]["timestamp"] == rows[-1][0]
    assert len(client.calls) == 2
    assert all(limit == 1000 for _, limit in client.calls)


def test_historical_bars_keeps_latest_limit_after_pagination() -> None:
    interval_ms = 60_000
    first_ms = 1_766_620_800_000
    rows = [
        [
            first_ms + index * interval_ms,
            100.0,
            101.0,
            99.0,
            100.5,
            10.0,
        ]
        for index in range(1601)
    ]
    now = datetime.fromtimestamp(
        (rows[-1][0] + 2 * interval_ms) / 1000,
        tz=timezone.utc,
    )
    provider = BinanceDataProvider(
        "BTCUSDT",
        timeframe="1m",
        client=PaginatedOHLCVClient(rows),
        clock=lambda: now,
    )

    bars = provider.get_historical_bars("BTCUSDT", 100, "1m")

    assert bars is not None
    assert len(bars) == 100
    assert bars[0]["timestamp"] == rows[-100][0]
    assert bars[-1]["timestamp"] == rows[-1][0]
