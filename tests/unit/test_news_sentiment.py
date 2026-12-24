"""Tests for the headline news-sentiment provider (no network)."""

from typing import List, Tuple

from trading_bot.data.news_sentiment import NewsSentimentProvider, score_text

_BULLISH_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
  <item><title>Fed signals rate cut; dovish stance lifts gold</title></item>
  <item><title>Safe haven demand grows amid geopolitical
    uncertainty, gold rises</title>
    <description>Central bank buying supports bullion.</description></item>
</channel></rss>
"""

_BEARISH_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
  <item><title>Hawkish Fed: rate hike fears grow</title></item>
  <item><title>Strong dollar surges as gold falls on risk-on rally</title></item>
</channel></rss>
"""


class _Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class _Fetcher:
    def __init__(self, payload: bytes = b"", error: Exception = None) -> None:
        self.payload = payload
        self.error = error
        self.calls: List[Tuple[str, float]] = []

    def __call__(self, url: str, timeout: float) -> bytes:
        self.calls.append((url, timeout))
        if self.error is not None:
            raise self.error
        return self.payload


def test_score_text_bullish_bearish_neutral():
    assert score_text(["Dovish Fed hints at rate cut; gold rises"]) > 0.3
    assert score_text(["Hawkish Fed, rate hike fears; strong dollar"]) < -0.3
    assert score_text(["Markets steady ahead of the data"]) == 0.0
    assert -1.0 <= score_text(["gold rises"] * 50) <= 1.0


def test_provider_scores_feed_and_caches():
    clock = _Clock()
    fetcher = _Fetcher(_BULLISH_RSS)
    provider = NewsSentimentProvider(
        "https://example.invalid/feed.xml",
        cache_seconds=900, fetcher=fetcher, clock=clock,
    )
    score = provider.score()
    assert score is not None and score > 0.3
    clock.t += 10
    assert provider.score() == score
    assert len(fetcher.calls) == 1  # served from cache
    clock.t += 1000
    assert provider.score() == score
    assert len(fetcher.calls) == 2  # refetched after the TTL


def test_provider_bearish_feed_scores_negative():
    provider = NewsSentimentProvider(
        "https://example.invalid/feed.xml",
        fetcher=_Fetcher(_BEARISH_RSS), clock=_Clock(),
    )
    score = provider.score()
    assert score is not None and score < -0.3


def test_provider_failures_return_none_and_back_off():
    clock = _Clock()
    fetcher = _Fetcher(error=OSError("network down"))
    provider = NewsSentimentProvider(
        "https://example.invalid/feed.xml", fetcher=fetcher, clock=clock,
    )
    assert provider.score() is None
    assert provider.score() is None
    assert len(fetcher.calls) == 1  # failure backoff, no hammering
    clock.t += 61
    assert provider.score() is None
    assert len(fetcher.calls) == 2


def test_provider_without_url_never_fetches():
    fetcher = _Fetcher(_BULLISH_RSS)
    provider = NewsSentimentProvider("", fetcher=fetcher, clock=_Clock())
    assert provider.score() is None
    assert fetcher.calls == []
