"""Base contract shared by every analyst."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional, Protocol, runtime_checkable


class Bias(str, Enum):
    """Directional read an analyst can produce."""

    BULLISH = "bullish"
    BEARISH = "bearish"
    NEUTRAL = "neutral"

    @property
    def signed(self) -> float:
        """+1 bullish, -1 bearish, 0 neutral (handy for vote tallying)."""
        return {"bullish": 1.0, "bearish": -1.0, "neutral": 0.0}[self.value]


@dataclass
class Analysis:
    """One analyst's structured read of a symbol at a point in time."""

    analyst_name: str
    symbol: str
    bias: Bias
    confidence: float  # 0..1
    rationale: str
    metrics: Dict[str, Any] = field(default_factory=dict)
    suggested_side: Optional[str] = None  # "buy" / "sell" / None
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        """Normalize confidence and infer the suggested side."""
        try:
            confidence = float(self.confidence)
        except (TypeError, ValueError):
            confidence = 0.0
        self.confidence = max(0.0, min(1.0, confidence)) if math.isfinite(confidence) else 0.0
        if self.bias == Bias.BULLISH:
            self.suggested_side = self.suggested_side or "buy"
        elif self.bias == Bias.BEARISH:
            self.suggested_side = self.suggested_side or "sell"

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serializable view of this analysis."""
        return {
            "analyst_name": self.analyst_name,
            "symbol": self.symbol,
            "bias": self.bias.value,
            "confidence": round(self.confidence, 4),
            "rationale": self.rationale,
            "metrics": self.metrics,
            "suggested_side": self.suggested_side,
            "timestamp": self.timestamp.isoformat(),
        }


@runtime_checkable
class Analyst(Protocol):
    """A team member that contributes one analysis per decision."""

    name: str

    def analyze(
        self,
        symbol: str,
        bars: List[Dict[str, Any]],
        context: Dict[str, Any],
    ) -> Analysis:
        """Return this analyst's read of ``symbol`` given the latest ``bars``."""
        ...
