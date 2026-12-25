"""Unit tests for the Phase 6 strategy & signal engine."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

import pytest

from trading_bot.config.settings import Settings
from trading_bot.exceptions import StrategyError
from trading_bot.strategy.base import Signal, Strategy
from trading_bot.strategy.indicators import (
    atr,
    bollinger_bands,
    crossover,
    crossunder,
    ema,
    rsi,
    sma,
)
from trading_bot.strategy.signals import MeanReversionStrategy

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _bar(close: float, offset_minutes: int = 0) -> Dict[str, Any]:
    ts = (datetime.now(timezone.utc) + timedelta(minutes=offset_minutes)).isoformat()
    return {
        "timestamp": ts,
        "open": close,
        "high": close,
        "low": close,
        "close": close,
        "volume": 100.0,
        "symbol": "AAPL",
        "timeframe": "5 minutes",
    }


def _bars(closes: List[float]) -> List[Dict[str, Any]]:
    return [bar for bar in (_bar(c, i) for i, c in enumerate(closes))]


# ---------------------------------------------------------------------------
# Signal
# ---------------------------------------------------------------------------

class TestSignal:
    def test_valid_signal(self):
        s = Signal(
            symbol="aapl",
            side="BUY",
            price=100.0,
            quantity=10.0,
            stop_loss_pct=0.02,
            take_profit_pct=0.04,
            signal_id="sig-1",
            timestamp=datetime.now(timezone.utc),
        )
        assert s.symbol == "AAPL"
        assert s.side == "buy"
        assert s.to_dict()["symbol"] == "AAPL"
        assert s.to_dict()["side"] == "buy"
        assert s.to_dict()["signal_id"] == "sig-1"

    def test_invalid_side_raises(self):
        with pytest.raises(StrategyError):
            Signal(
                symbol="AAPL", side="hold", price=100.0, quantity=10.0,
                stop_loss_pct=0.02, take_profit_pct=0.04,
                signal_id="sig-1", timestamp=datetime.now(timezone.utc),
            )

    def test_nonpositive_price_raises(self):
        with pytest.raises(StrategyError):
            Signal(
                symbol="AAPL", side="buy", price=0.0, quantity=10.0,
                stop_loss_pct=0.02, take_profit_pct=0.04,
                signal_id="sig-1", timestamp=datetime.now(timezone.utc),
            )

    def test_strength_out_of_range_raises(self):
        with pytest.raises(StrategyError):
            Signal(
                symbol="AAPL", side="buy", price=100.0, quantity=10.0,
                stop_loss_pct=0.02, take_profit_pct=0.04,
                signal_id="sig-1", timestamp=datetime.now(timezone.utc),
                strength=1.5,
            )

    def test_empty_signal_id_auto_generated(self):
        s = Signal(
            symbol="AAPL", side="buy", price=100.0, quantity=10.0,
            stop_loss_pct=0.02, take_profit_pct=0.04,
            signal_id="", timestamp=datetime.now(timezone.utc),
        )
        assert s.signal_id.startswith("sig-")


# ---------------------------------------------------------------------------
# Indicators
# ---------------------------------------------------------------------------

class TestSMA:
    def test_basic(self):
        assert sma([1, 2, 3, 4, 5], 3) == [None, None, 2.0, 3.0, 4.0]

    def test_period_one_equals_input(self):
        assert sma([1, 2, 3], 1) == [1.0, 2.0, 3.0]

    def test_none_inputs_skipped(self):
        assert sma([1, None, 3, None, 5], 2) == [None, None, 2.0, None, 4.0]

    def test_invalid_period_raises(self):
        with pytest.raises(ValueError):
            sma([1, 2, 3], 0)


class TestEMA:
    def test_shape_matches_input(self):
        out = ema([1, 2, 3, 4, 5], 3)
        assert len(out) == 5
        # First period-1 entries are None until seed window full.
        assert out[0] is None and out[1] is None
        assert all(v is not None and v > 0 for v in out[2:])

    def test_invalid_period_raises(self):
        with pytest.raises(ValueError):
            ema([1, 2, 3], 0)


class TestATR:
    def test_atr_positive_on_trending_series(self):
        closes = [100.0 + i for i in range(30)]
        highs = [c + 0.5 for c in closes]
        lows = [c - 0.5 for c in closes]
        out = atr(highs, lows, closes, 14)
        assert out[-1] is not None and out[-1] > 0

    def test_atr_none_until_period(self):
        out = atr([1, 2], [1, 2], [1, 2], 14)
        assert all(v is None for v in out)


class TestCrossoverCrossunder:
    def test_crossover_detected(self):
        fast = [None, None, None, 5.0, 6.0]
        slow = [None, None, None, 6.0, 5.0]
        assert crossover(fast, slow) == [False, False, False, False, True]

    def test_no_crossover_when_both_none(self):
        assert crossover([None, None], [None, None]) == [False, False]

    def test_crossunder_detected(self):
        fast = [None, None, None, 6.0, 5.0]
        slow = [None, None, None, 5.0, 6.0]
        assert crossunder(fast, slow) == [False, False, False, False, True]


class TestStrategyBase:
    def test_base_raises_not_implemented(self):
        strat = Strategy()
        with pytest.raises(NotImplementedError):
            strat.generate_signals({"AAPL": []})


_TEST_EPOCH = datetime(2024, 1, 1, tzinfo=timezone.utc)


def _ohlc_bar(index: int, close: float, high=None, low=None):
    return {
        "timestamp": (
            _TEST_EPOCH + timedelta(minutes=5 * index)
        ).isoformat(),
        "open": close,
        "high": close if high is None else high,
        "low": close if low is None else low,
        "close": close,
        "volume": 100.0,
        "symbol": "XAUUSD",
        "timeframe": "5 minutes",
    }


def _ohlc_bars(closes, high_off: float = 0.5, low_off: float = 0.5):
    return [
        _ohlc_bar(i, c, c + high_off, c - low_off)
        for i, c in enumerate(closes)
    ]


# ---------------------------------------------------------------------------
# RSI / Bollinger indicators and the mean-reversion strategy
# ---------------------------------------------------------------------------

class TestRSIAndBollinger:
    def test_rsi_wilder_reference_series(self):
        prices = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83,
                  45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61,
                  46.28, 46.28, 46.00, 46.03, 46.41, 46.22, 45.64]
        expected = [
            70.4641350211, 66.2496185536, 66.4809418347,
            69.3468531629, 66.2947126589, 57.9150206701,
        ]
        actual = rsi(prices, period=14)
        assert [actual[i] for i in range(14, 20)] == pytest.approx(expected)

    def test_rsi_rising_series_is_100(self):
        values = rsi([100.0 + i for i in range(20)], period=14)
        assert values[-1] == pytest.approx(100.0)
        assert values[13] is None
        assert values[14] is not None

    def test_rsi_flat_series_is_50(self):
        assert rsi([100.0] * 20, period=14)[-1] == pytest.approx(50.0)

    def test_rsi_falling_series_is_0(self):
        assert rsi([200.0 - i for i in range(20)], period=7)[-1] == pytest.approx(0.0)

    def test_rsi_invalid_period_raises(self):
        with pytest.raises(ValueError):
            rsi([1.0, 2.0], period=0)

    def test_bollinger_flat_series_bands_collapse_to_mean(self):
        mid, upper, lower = bollinger_bands([100.0] * 25, period=20, stddev_multiple=2.0)
        assert mid[-1] == pytest.approx(100.0)
        assert upper[-1] == pytest.approx(100.0)
        assert lower[-1] == pytest.approx(100.0)
        assert lower[18] is None

    def test_bollinger_orders_bands(self):
        mid, upper, lower = bollinger_bands(
            [100.0 + (i % 7) for i in range(30)], period=20, stddev_multiple=2.0
        )
        assert lower[-1] <= mid[-1] <= upper[-1]

    def test_bollinger_uses_sample_standard_deviation(self):
        _, upper, lower = bollinger_bands([1.0, 2.0, 3.0], 3, 1.0)
        assert upper[-1] == pytest.approx(2.0 + 1.0)
        assert lower[-1] == pytest.approx(2.0 - 1.0)

    def test_bollinger_invalid_args_raise(self):
        with pytest.raises(ValueError):
            bollinger_bands([1.0], period=0)
        with pytest.raises(ValueError):
            bollinger_bands([1.0], period=1)
        with pytest.raises(ValueError):
            bollinger_bands([1.0, 2.0], period=2, stddev_multiple=-1.0)


class TestMeanReversionStrategy:
    def _strat(self, **kwargs):
        kwargs.setdefault("rsi_period", 7)
        kwargs.setdefault("bb_period", 20)
        kwargs.setdefault("bb_stddev", 2.0)
        kwargs.setdefault("atr_period", 14)
        return MeanReversionStrategy(**kwargs)

    def _buy_bars(self):
        closes = [100.0] * 20 + [98.0, 96.0, 94.0, 92.0, 90.0, 93.0]
        return {"BTCUSDT": _ohlc_bars(closes)}

    def _sell_bars(self):
        closes = [100.0] * 20 + [102.0, 104.0, 106.0, 108.0, 110.0, 107.0]
        return {"BTCUSDT": _ohlc_bars(closes)}

    def test_buy_on_lower_band_reentry_with_rsi_turn(self):
        (signal,) = self._strat().generate_signals(self._buy_bars())
        assert signal["side"] == "buy"
        assert signal["strategy_name"] == "mean_reversion"
        assert signal["exit_only"] is False
        assert signal["metadata"]["rsi"] < 55
        assert signal["metadata"]["bb_lower"] < signal["metadata"]["bb_mid"]
        assert 0.0 <= signal["strength"] <= 1.0
        assert signal["confidence"] == signal["strength"]

    def test_sell_on_upper_band_reentry_with_rsi_turn(self):
        (signal,) = self._strat().generate_signals(self._sell_bars())
        assert signal["side"] == "sell"
        assert signal["metadata"]["rsi"] > 45
        assert signal["metadata"]["bb_upper"] > signal["metadata"]["bb_mid"]

    def test_flat_series_no_signal(self):
        strat = self._strat()
        assert strat.generate_signals({"BTCUSDT": _ohlc_bars([100.0] * 40)}) == []

    def test_insufficient_bars_no_signal(self):
        strat = self._strat()
        assert strat.generate_signals({"BTCUSDT": _ohlc_bars([100.0, 90.0, 95.0])}) == []

    def test_same_bar_does_not_emit_twice(self):
        strat = self._strat()
        bars = self._buy_bars()
        assert len(strat.generate_signals(bars)) == 1
        assert strat.generate_signals(bars) == []

    def test_desired_side_at_band_extremes(self):
        strat = self._strat()
        stretched_down = _ohlc_bars([100.0] * 20 + [98.0, 96.0, 94.0, 92.0, 90.0])
        stretched_up = _ohlc_bars([100.0] * 20 + [102.0, 104.0, 106.0, 108.0, 110.0])
        flat = _ohlc_bars([100.0] * 30)
        assert strat.desired_side(stretched_down) == "buy"
        assert strat.desired_side(stretched_up) == "sell"
        assert strat.desired_side(flat) is None
        assert strat.desired_side(_ohlc_bars([1.0, 2.0])) is None

    def test_atr_stops_use_configured_multiples(self):
        strat = self._strat(
            rsi_period=3, bb_period=5, bb_stddev=1.0,
            atr_period=2, atr_stop_multiple=1.5, atr_take_profit_multiple=2.0,
        )
        (signal,) = strat.generate_signals(self._buy_bars())
        assert signal["metadata"]["stop_source"] == "atr"
        assert signal["take_profit_pct"] / signal["stop_loss_pct"] == pytest.approx(2.0 / 1.5)

    def test_atr_take_profit_equals_r_multiple_times_stop_distance(self):
        # take_profit_r_multiple=2.0 => take profit distance = 2 x stop distance
        strat = self._strat(
            rsi_period=3, bb_period=5, bb_stddev=1.0,
            atr_period=2, atr_stop_multiple=1.5,
            take_profit_r_multiple=2.0,
        )
        (signal,) = strat.generate_signals(self._buy_bars())
        assert signal["take_profit_pct"] / signal["stop_loss_pct"] == pytest.approx(2.0)

    def test_atr_take_profit_r_multiple_one_equals_stop_distance(self):
        # R-multiple of 1.0 => take profit distance equals stop distance
        strat = self._strat(
            rsi_period=3, bb_period=5, bb_stddev=1.0,
            atr_period=2, atr_stop_multiple=1.5,
            take_profit_r_multiple=1.0,
        )
        (signal,) = strat.generate_signals(self._buy_bars())
        assert signal["take_profit_pct"] == pytest.approx(signal["stop_loss_pct"])

    def test_fixed_stops_when_atr_disabled(self):
        (signal,) = self._strat(atr_period=0).generate_signals(self._buy_bars())
        assert signal["metadata"]["stop_source"] == "pct"
        assert signal["stop_loss_pct"] == pytest.approx(0.012)
        assert signal["take_profit_pct"] == pytest.approx(0.04)

    def test_regime_guard_blocks_entry_but_keeps_exit(self):
        # 26 bars are below the regime lookback, so the regime classifies
        # UNKNOWN and the bounce becomes exit-only rather than an entry.
        strat = MeanReversionStrategy(
            settings=Settings(regime_filter_enabled=True),
            rsi_period=7, bb_period=20, bb_stddev=2.0, atr_period=14,
        )
        (signal,) = strat.generate_signals(self._buy_bars())
        assert signal["exit_only"] is True
        assert signal["metadata"]["regime"]["state"] == "UNKNOWN"

    def test_invalid_parameters_raise(self):
        with pytest.raises(StrategyError):
            MeanReversionStrategy(rsi_period=1)
        with pytest.raises(StrategyError):
            MeanReversionStrategy(rsi_oversold=60.0)
        with pytest.raises(StrategyError):
            MeanReversionStrategy(rsi_overbought=40.0)
        with pytest.raises(StrategyError):
            MeanReversionStrategy(rsi_oversold=70.0, rsi_overbought=60.0)
        with pytest.raises(StrategyError):
            MeanReversionStrategy(bb_period=1)
        with pytest.raises(StrategyError):
            MeanReversionStrategy(bb_stddev=0.0)
        with pytest.raises(StrategyError):
            MeanReversionStrategy(atr_stop_multiple=0.0)
        with pytest.raises(StrategyError):
            MeanReversionStrategy(atr_take_profit_multiple=0.0)

    def test_settings_supply_defaults(self):
        strat = MeanReversionStrategy(
            settings=Settings(
                mr_rsi_period=7,
                mr_rsi_oversold=25.0,
                mr_rsi_overbought=75.0,
                mr_bb_period=15,
                mr_bb_stddev=2.5,
                mr_atr_period=10,
                mr_stop_atr_multiple=2.0,
                mr_take_profit_atr_multiple=3.0,
            )
        )
        assert strat.rsi_period == 7
        assert strat.rsi_oversold == pytest.approx(25.0)
        assert strat.rsi_overbought == pytest.approx(75.0)
        assert strat.bb_period == 15
        assert strat.bb_stddev == pytest.approx(2.5)
        assert strat.atr_period == 10
        assert strat.atr_stop_multiple == pytest.approx(2.0)
        assert strat.atr_take_profit_multiple == pytest.approx(3.0)

    def test_confidence_stays_bounded_across_synthetic_paths(self):
        paths = [
            [100 + i * slope + ((i % 5) - 2) * noise for i in range(80)]
            for slope, noise in ((0.0, 0.1), (0.1, 1.0), (-0.2, 2.0), (1.0, 0.5))
        ]
        for index, closes in enumerate(paths):
            strategy = self._strat()
            mid, upper, lower = bollinger_bands(closes, 20, 2.0)
            current_rsi = rsi(closes, 7)[-2]
            assert mid[-1] is not None and upper[-1] is not None and lower[-1] is not None
            assert current_rsi is not None
            side = "buy" if index % 2 == 0 else "sell"
            score = strategy._confidence(
                side, closes[-1], mid[-1], upper[-1], lower[-1],
                current_rsi, True, True,
            )
            assert 0.0 <= score <= 1.0

    def test_volatility_filter_suppresses_flat_tape(self):
        settings = Settings(
            mr_volatility_filter_enabled=True,
            mr_min_atr_pct=0.02,
        )
        strategy = self._strat(settings=settings)
        signals = strategy.generate_signals(self._buy_bars())
        assert signals and signals[0]["exit_only"] is True
        assert signals[0]["metadata"]["volatility_filter_passed"] is False

    def test_trend_filter_suppresses_fading_strong_downtrend(self):
        settings = Settings(
            mr_trend_filter_enabled=True,
            mr_trend_ema_fast_period=3,
            mr_trend_ema_slow_period=8,
            mr_trend_slope_threshold=0.001,
        )
        strategy = self._strat(settings=settings)
        signals = strategy.generate_signals(self._buy_bars())
        assert signals and signals[0]["side"] == "buy"
        assert signals[0]["exit_only"] is True
        assert signals[0]["metadata"]["trend_filter_passed"] is False


# ---------------------------------------------------------------------------
# Signal-quality scoring and the optional minimum-quality entry filter
# ---------------------------------------------------------------------------

def _quality_bar(close, open_price, i):
    from datetime import datetime, timedelta
    ts = (datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=i)).isoformat()
    return {
        "timestamp": ts,
        "open": open_price,
        "high": close + 0.4,
        "low": open_price - 0.3,
        "close": close,
        "volume": 100.0,
        "symbol": "AAPL",
        "timeframe": "5 minutes",
    }


def _trend_bars(n: int, start: float = 100.0, step: float = 0.5) -> list:
    """A steady uptrend with small pullbacks (realistic-looking bars)."""
    out = []
    price = start
    for i in range(n):
        open_price = price
        price += step + (0.2 if i % 5 == 4 else 0.0)
        out.append(_quality_bar(price, open_price, i))
    return out


def _choppy_bars(n: int, start: float = 100.0, amplitude: float = 0.6) -> list:
    out = []
    price = start
    for i in range(n):
        open_price = price
        price = start + (amplitude if i % 2 == 0 else -amplitude)
        out.append(_quality_bar(price, open_price, i))
    return out


class TestSignalQuality:
    def test_score_bounded_and_factor_breakdown(self):
        from trading_bot.strategy.quality import signal_quality

        quality = signal_quality(_trend_bars(260), "buy")
        assert quality is not None
        assert 0.0 <= quality["score"] <= 1.0
        assert set(quality["factors"]) == {
            "alignment", "slope", "adx", "rsi", "volatility",
        }
        assert set(quality["context"]) == {
            "adx", "plus_di", "minus_di", "rsi", "atr_pct",
        }

    def test_strong_uptrend_scores_high_for_buy_low_for_sell(self):
        from trading_bot.strategy.quality import signal_quality

        bars = _trend_bars(260)
        long_score = signal_quality(bars, "buy")["score"]
        short_score = signal_quality(bars, "sell")["score"]
        assert long_score >= 0.5
        # A counter-trend short gets no directional support; only the
        # non-directional volatility-sanity factor remains.
        assert short_score <= 0.15
        assert long_score - short_score >= 0.5

    def test_score_is_the_weighted_sum_of_the_reported_factors(self):
        from trading_bot.strategy import quality as quality_mod

        weights = {
            "alignment": quality_mod._WEIGHT_ALIGNMENT,
            "slope": quality_mod._WEIGHT_SLOPE,
            "adx": quality_mod._WEIGHT_ADX,
            "rsi": quality_mod._WEIGHT_RSI,
            "volatility": quality_mod._WEIGHT_VOLATILITY,
        }
        for bars, side in (
            (_trend_bars(260), "buy"),
            (_trend_bars(260), "sell"),
            (_choppy_bars(260), "buy"),
        ):
            result = quality_mod.signal_quality(bars, side)
            assert result is not None
            factors = result["factors"]
            assert all(0.0 <= value <= 1.0 for value in factors.values())
            weighted = sum(weights[key] * factors[key] for key in weights)
            assert result["score"] == pytest.approx(
                max(0.0, min(1.0, weighted)), abs=1e-5,
            )

    def test_short_overextension_penalizes_oversold_entries(self):
        from trading_bot.strategy.quality import signal_quality

        # A relentless downtrend leaves RSI deeply oversold; a short there is
        # a late entry and must receive the same overextension penalty as a
        # long after an overbought run (symmetric behavior).
        quality = signal_quality(
            _trend_bars(260, start=200.0, step=-0.5), "sell",
        )
        assert quality is not None
        assert quality["context"]["rsi"] < 20.0
        assert quality["factors"]["rsi"] == 0.0

    def test_choppy_market_scores_low(self):
        from trading_bot.strategy.quality import signal_quality

        quality = signal_quality(_choppy_bars(260), "buy")
        assert quality is not None
        assert quality["score"] <= 0.2

    def test_insufficient_history_returns_none(self):
        from trading_bot.strategy.quality import signal_quality

        assert signal_quality(_trend_bars(50), "buy") is None

    def test_invalid_side_returns_none(self):
        from trading_bot.strategy.quality import signal_quality

        assert signal_quality(_trend_bars(260), "sideways") is None


def _bounce_bars() -> list:
    """260 flat bars ending in the proven dip-and-recovery bounce pattern."""
    closes = [100.0] * 260 + [98.0, 96.0, 94.0, 92.0, 90.0, 93.0]
    out = []
    prev = closes[0]
    for i, close in enumerate(closes):
        out.append(_quality_bar(close, prev, i))
        prev = close
    return out


class TestQualityFilterIntegration:
    def _strat(self, **kwargs):
        kwargs.setdefault("rsi_period", 7)
        kwargs.setdefault("bb_period", 20)
        kwargs.setdefault("bb_stddev", 2.0)
        kwargs.setdefault("atr_period", 14)
        return MeanReversionStrategy(**kwargs)

    def test_mean_reversion_records_quality_score_without_filtering(self):
        strategy = self._strat()
        signals = strategy.generate_signals({"BTCUSDT": _bounce_bars()})
        assert signals, "the dip-and-recovery must produce a bounce signal"
        assert signals[0]["metadata"]["quality_score"] is not None

    def test_mean_reversion_filter_blocks_low_quality_entries_but_exits(self):
        settings = Settings(
            signal_quality_filter_enabled=True,
            min_signal_quality=1.0,  # impossible to reach -> always blocked
        )
        strategy = self._strat(settings=settings)
        signals = strategy.generate_signals({"BTCUSDT": _bounce_bars()})
        assert signals, "the dip-and-recovery must produce a signal"
        assert signals[-1]["side"] == "buy"
        assert signals[-1]["exit_only"] is True
        assert signals[-1]["metadata"]["quality_score"] is not None
        assert signals[-1]["metadata"]["quality_score"] < 1.0

    def test_mean_reversion_filter_off_by_default(self):
        strategy = self._strat()
        signals = strategy.generate_signals({"BTCUSDT": _bounce_bars()})
        assert signals
        assert signals[-1]["exit_only"] is False
