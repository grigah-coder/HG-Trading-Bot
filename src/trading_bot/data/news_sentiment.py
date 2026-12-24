"""Headline news-sentiment scoring for gold/USD.

Fetches an RSS/Atom feed (``NEWS_FEED_URL``), scores the recent headlines
with a small keyword lexicon, and returns a score in ``[-1, 1]`` where
positive means gold-supportive headlines and negative means
gold-hostile ones. Returns ``None`` when no feed is configured or the
feed cannot be read; the engine decides whether that fails open (the
default: trade as usual) or closed (block new entries).

This is a blunt keyword counter, not journalism: it can miss context
and invert sarcasm or negations. It only ever *blocks* entries that run
strongly against the headlines; it never creates signals and cannot
make a trade profitable by itself.
"""

from __future__ import annotations

import logging
import math
import time
import urllib.request
import xml.etree.ElementTree as ET
from typing import Callable, List, Optional, Sequence

logger = logging.getLogger(__name__)

_MAX_BYTES = 512 * 1024
_FAILURE_BACKOFF_SECONDS = 60.0

# Gold-supportive phrasing (safe-haven demand, dovish Fed, weak USD...).
_BULLISH = {
    "safe haven": 2.0,
    "rate cut": 2.0,
    "dovish": 2.0,
    "central bank buying": 2.0,
    "bullish gold": 2.0,
    "weak dollar": 1.5,
    "gold rises": 1.5,
    "gold rallies": 1.5,
    "inflation": 1.0,
    "geopolitical": 1.0,
    "recession": 1.0,
    "tariff": 1.0,
    "war": 1.0,
    "dollar falls": 1.0,
    "uncertainty": 0.5,
}
# Gold-hostile phrasing (hawkish Fed, strong USD, risk-on mood...).
_BEARISH = {
    "rate hike": 2.0,
    "hawkish": 2.0,
    "higher for longer": 2.0,
    "bearish gold": 2.0,
    "strong dollar": 1.5,
    "dollar surges": 1.5,
    "gold falls": 1.5,
    "gold drops": 1.5,
    "inflation cools": 1.5,
    "payrolls beat": 1.5,
    "risk-on": 1.0,
    "risk on": 1.0,
    "stocks rally": 1.0,
    "strong jobs": 1.0,
}


def score_text(texts: Sequence[str]) -> float:
    """Score headlines: ``> 0`` gold-supportive, ``< 0`` gold-hostile.

    Each keyword counts once per headline. The weighted sum is squashed
    with ``tanh`` so the result always lies in ``[-1, 1]``; a single
    strong headline word lands near ±0.3, several near ±0.9.
    """
    raw = 0.0
    for text in texts:
        lowered = str(text or "").lower()
        for keyword, weight in _BULLISH.items():
            if keyword in lowered:
                raw += weight
        for keyword, weight in _BEARISH.items():
            if keyword in lowered:
                raw -= weight
    return math.tanh(raw / 6.0)


def _default_fetcher(url: str, timeout: float) -> bytes:
    """Fetch ``url`` with a plain GET, capped at ``_MAX_BYTES``."""
    request = urllib.request.Request(
        url, headers={"User-Agent": "HG-Trading-Bot/news-sentiment"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - operator-configured feed URL
        return response.read(_MAX_BYTES + 1)[:_MAX_BYTES]


def _headline_texts(raw: bytes) -> List[str]:
    """Extract title/description texts from RSS or Atom XML bytes."""
    if b"<!ENTITY" in raw.upper():
        raise ValueError("feed contains an ENTITY declaration")
    root = ET.fromstring(raw)
    texts: List[str] = []
    for element in root.iter():
        local = element.tag.rsplit("}", 1)[-1].lower()
        if local not in {"item", "entry"}:
            continue
        parts = []
        for child in element:
            child_local = child.tag.rsplit("}", 1)[-1].lower()
            if child_local in {"title", "description", "summary"}:
                parts.append("".join(child.itertext()).strip())
        joined = " ".join(p for p in parts if p)
        if joined:
            texts.append(joined)
    return texts


class NewsSentimentProvider:
    """Cached headline-sentiment scorer over a single RSS/Atom feed.

    Parameters
    ----------
    feed_url:
        RSS/Atom URL to poll. Empty disables scoring (``score()`` is
        always ``None``).
    cache_seconds:
        How long a successful score is reused between signals.
    max_items:
        Maximum number of recent headlines folded into one score.
    timeout:
        Seconds allowed per feed fetch.
    fetcher:
        ``(url, timeout) -> bytes`` callable; injectable for tests.
    clock:
        Monotonic time source; injectable for tests.

    ``score()`` never raises: network, XML and configuration problems
    all degrade to ``None`` (or the last good cached score).

    """

    def __init__(
        self,
        feed_url: str = "",
        *,
        cache_seconds: float = 900.0,
        max_items: int = 25,
        timeout: float = 5.0,
        fetcher: Optional[Callable[[str, float], bytes]] = None,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self.feed_url = str(feed_url or "").strip()
        self.cache_seconds = max(0.0, float(cache_seconds))
        self.max_items = max(1, int(max_items))
        self.timeout = max(0.1, float(timeout))
        self._fetcher = fetcher or _default_fetcher
        self._clock = clock or time.monotonic
        self._cached_score: Optional[float] = None
        self._cached_at = 0.0
        self._last_failure_at: Optional[float] = None

    def score(self) -> Optional[float]:
        """Return the current headline score in ``[-1, 1]``, or None."""
        if not self.feed_url:
            return None
        now = self._clock()
        if (
            self._cached_score is not None
            and now - self._cached_at < self.cache_seconds
        ):
            return self._cached_score
        if (
            self._cached_score is None
            and self._last_failure_at is not None
            and now - self._last_failure_at < _FAILURE_BACKOFF_SECONDS
        ):
            return None
        try:
            raw = self._fetcher(self.feed_url, self.timeout)
            texts = _headline_texts(raw)[: self.max_items]
        except Exception as exc:  # noqa: BLE001 - degrade, never raise
            # The URL may carry a token; log only the error type.
            logger.warning(
                "News sentiment fetch failed (%s)", type(exc).__name__,
            )
            self._last_failure_at = now
            return self._cached_score
        if not texts:
            self._last_failure_at = now
            return self._cached_score
        self._cached_score = score_text(texts)
        self._cached_at = now
        self._last_failure_at = None
        return self._cached_score


__all__ = ["NewsSentimentProvider", "score_text"]
