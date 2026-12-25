"""Deterministic market-regime classification and entry-gate tests."""
from datetime import datetime, timedelta, timezone

import pytest

from trading_bot.config.settings import Settings
from trading_bot.strategy.regime import classify_regime
from trading_bot.strategy.signals import MovingAverageCrossStrategy


def _bars(closes, *, width=0.5):
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return [
        {
            "timestamp": (start + timedelta(minutes=5 * i)).isoformat(),
            "open": close,
            "high": close + width,
            "low": close - width,
            "close": close,
            "volume": 100.0,
        }
        for i, close in enumerate(closes)
    ]


def test_classifies_clean_directional_market_as_trend():
    result = classify_regime(_bars([100.0 + i * 0.5 for i in range(80)]))
    assert result.state == "TREND"
    assert result.direction == "buy"
    assert result.allows("buy")
    assert not result.allows("sell")


def test_classifies_choppy_market_as_range():
    closes = [100.0 + (0.4 if i % 2 else -0.4) for i in range(80)]
    result = classify_regime(_bars(closes))
    assert result.state == "RANGE"
    assert not result.allows("buy")


def test_classifies_extreme_candle_as_abnormal():
    bars = _bars([100.0 + i * 0.05 for i in range(80)])
    bars[-1]["high"] = bars[-1]["close"] * 1.2
    result = classify_regime(bars)
    assert result.state == "ABNORMAL"
    assert not result.allows("buy")


def test_high_volatility_filter_is_separate_from_direction():
    result = classify_regime(
        _bars([100.0 + i * 0.5 for i in range(80)]),
        high_volatility_ratio=0.99,
    )
    assert result.state == "HIGH_VOLATILITY"
    assert not result.allows("buy")


def test_insufficient_or_invalid_bars_fail_closed():
    assert classify_regime(_bars([100.0] * 10)).state == "UNKNOWN"
    invalid = _bars([100.0 + i * 0.5 for i in range(80)])
    invalid[-1]["close"] = float("nan")
    assert classify_regime(invalid).state == "UNKNOWN"


def test_strategy_regime_filter_blocks_entries_but_emits_exit_only_signal():
    # This produces a fresh MA bullish cross, but a deliberately forced range
    # regime. The signal is retained as exit-only for an opposite held position.
    closes = [100.0] * 49 + [110.0]
    settings = Settings(
        regime_filter_enabled=True,
        regime_lookback=50,
        regime_max_atr_pct=0.0001,
    )
    strategy = MovingAverageCrossStrategy(
        settings=settings, fast_period=3, slow_period=5,
    )
    signals = strategy.generate_signals({"BTCUSDT": _bars(closes)})
    assert len(signals) == 1
    assert signals[0]["side"] == "buy"
    assert signals[0]["exit_only"] is True
    assert signals[0]["metadata"]["regime"]["state"] in {
        "RANGE", "UNKNOWN", "HIGH_VOLATILITY", "ABNORMAL",
    }
