"""Deterministic market-regime classification and entry-gate tests."""
from datetime import datetime, timedelta, timezone

from trading_bot.config.settings import Settings
from trading_bot.strategy.regime import classify_regime
from trading_bot.strategy.signals import MeanReversionStrategy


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
    # Mean reversion on a dip-and-recovery bounce the strategy would
    # normally enter, but a forced high-volatility regime (tiny ATR cap)
    # blocks the entry while keeping the exit-only signal.
    closes = [100.0] * 54 + [98.0, 96.0, 94.0, 92.0, 90.0, 93.0]
    settings = Settings(
        regime_filter_enabled=True,
        regime_lookback=50,
        regime_max_atr_pct=0.0001,
    )
    strategy = MeanReversionStrategy(
        settings=settings, rsi_period=14, rsi_oversold=30.0,
        rsi_overbought=70.0, bb_period=20, bb_stddev=2.0, atr_period=14,
    )
    signals = strategy.generate_signals({"BTCUSDT": _bars(closes)})
    assert len(signals) == 1
    assert signals[0]["side"] == "buy"
    assert signals[0]["exit_only"] is True
    assert signals[0]["metadata"]["regime"]["state"] == "HIGH_VOLATILITY"
