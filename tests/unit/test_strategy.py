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
from trading_bot.strategy.signals import (
    DonchianBreakoutStrategy,
    MeanReversionStrategy,
    MovingAverageCrossStrategy,
)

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


# ---------------------------------------------------------------------------
# MovingAverageCrossStrategy
# ---------------------------------------------------------------------------

class TestMovingAverageCrossStrategy:
    def test_insufficient_bars_no_signal(self):
        strat = MovingAverageCrossStrategy(fast_period=3, slow_period=5)
        signals = strat.generate_signals({"AAPL": _bars([10, 11, 12])})
        assert signals == []

    def test_uptrend_emits_buy(self):
        # Crossover occurs exactly on the last bar (fast crosses above slow).
        closes = [10, 10, 10, 10, 10, 10, 10, 10, 10, 15]
        strat = MovingAverageCrossStrategy(fast_period=3, slow_period=5)
        signals = strat.generate_signals({"AAPL": _bars(closes)})
        assert len(signals) == 1
        buys = [s for s in signals if s["side"] == "buy"]
        assert len(buys) == 1
        assert buys[0]["symbol"] == "AAPL"
        assert buys[0]["price"] == pytest.approx(closes[-1])
        assert buys[0]["signal_id"].startswith("ma_cross:AAPL:buy:")

    def test_downtrend_emits_sell(self):
        # Crossunder occurs exactly on the last bar (fast crosses below slow).
        closes = [15, 15, 15, 15, 15, 15, 15, 15, 15, 10]
        strat = MovingAverageCrossStrategy(fast_period=3, slow_period=5)
        signals = strat.generate_signals({"AAPL": _bars(closes)})
        sells = [s for s in signals if s["side"] == "sell"]
        assert len(sells) == 1

    def test_dedup_same_bars(self):
        closes = [10, 10, 10, 10, 10, 10, 10, 10, 10, 15]
        strat = MovingAverageCrossStrategy(fast_period=3, slow_period=5)
        bars = _bars(closes)
        first = strat.generate_signals({"AAPL": bars})
        second = strat.generate_signals({"AAPL": bars})
        # Same strategy instance: second call dedupes.
        assert len(first) == 1
        assert len(second) == 0

    def test_new_instance_rededups(self):
        closes = [10, 10, 10, 10, 10, 10, 10, 10, 10, 15]
        bars = _bars(closes)
        s1 = MovingAverageCrossStrategy(fast_period=3, slow_period=5)
        s2 = MovingAverageCrossStrategy(fast_period=3, slow_period=5)
        assert len(s1.generate_signals({"AAPL": bars})) == 1
        assert len(s2.generate_signals({"AAPL": bars})) == 1

    def test_signal_shape(self):
        closes = [10, 10, 10, 10, 10, 10, 10, 10, 10, 15]
        strat = MovingAverageCrossStrategy(fast_period=3, slow_period=5)
        signals = strat.generate_signals({"AAPL": _bars(closes)})
        s = signals[0]
        for key in ("symbol", "side", "price", "quantity", "stop_loss_pct",
                    "take_profit_pct", "signal_id", "timestamp",
                    "strategy_name", "strength", "metadata"):
            assert key in s, f"missing key {key}"
        assert s["strategy_name"] == "ma_cross"
        assert s["metadata"]["trigger_bar"] is not None

    def test_slow_not_greater_than_fast_raises(self):
        with pytest.raises(StrategyError):
            MovingAverageCrossStrategy(fast_period=30, slow_period=10)

    def test_multiple_symbols_independent(self):
        strat = MovingAverageCrossStrategy(fast_period=3, slow_period=5)
        bars = {
            "AAPL": _bars([10, 10, 10, 10, 10, 10, 10, 10, 10, 15]),
            "MSFT": _bars([15, 15, 15, 15, 15, 15, 15, 15, 15, 10]),
        }
        signals = strat.generate_signals(bars)
        symbols = {s["symbol"] for s in signals}
        assert "AAPL" in symbols and "MSFT" in symbols


class TestStrategyBase:
    def test_base_raises_not_implemented(self):
        strat = Strategy()
        with pytest.raises(NotImplementedError):
            strat.generate_signals({"AAPL": []})


def test_trend_filter_blocks_the_entry_but_keeps_the_exit():
    """A cross against the higher timeframe is emitted as exit-only."""
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    closes = [*[100.0 + i * 0.1 for i in range(59)], 60.0]
    bars = [
        {"timestamp": (start + timedelta(minutes=5 * i)).isoformat(), "close": c}
        for i, c in enumerate(closes)
    ]
    up = [
        {"timestamp": (start - timedelta(hours=40 - i)).isoformat(), "close": 50.0 + i}
        for i in range(40)
    ]
    down = [{**bar, "close": 200.0 - bar["close"]} for bar in up]
    for trend, exit_only in ((up, True), (down, False)):
        strategy = MovingAverageCrossStrategy(
            htf_timeframe="1 hour", htf_bars={"XAUUSD": trend},
        )
        (signal,) = strategy.generate_signals({"XAUUSD": bars})
        assert (signal["side"], signal["exit_only"]) == ("sell", exit_only)


# ---------------------------------------------------------------------------
# Donchian breakout strategy
# ---------------------------------------------------------------------------

_DONCHIAN_EPOCH = datetime(2024, 1, 1, tzinfo=timezone.utc)


def _ohlc_bar(index: int, close: float, high=None, low=None):
    return {
        "timestamp": (
            _DONCHIAN_EPOCH + timedelta(minutes=5 * index)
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


class TestDonchianBreakoutStrategy:
    def _strat(self, **kwargs):
        kwargs.setdefault("channel_period", 5)
        kwargs.setdefault("ema_period", 10)
        return DonchianBreakoutStrategy(**kwargs)

    def _buy_bars(self):
        closes = [100.0 + i for i in range(10)] + [115.0]
        return {"XAUUSD": _ohlc_bars(closes)}

    def test_buy_breakout_with_trend(self):
        signals = self._strat().generate_signals(self._buy_bars())
        assert len(signals) == 1
        signal = signals[0]
        assert signal["side"] == "buy"
        assert signal["strategy_name"] == "donchian"
        assert signal["metadata"]["donchian_high"] == pytest.approx(109.5)

    def test_sell_breakout_with_trend(self):
        closes = [109.0 - i for i in range(10)] + [85.0]
        signals = self._strat().generate_signals({"XAUUSD": _ohlc_bars(closes)})
        assert len(signals) == 1
        assert signals[0]["side"] == "sell"
        assert signals[0]["metadata"]["donchian_low"] == pytest.approx(99.5)

    def test_countertrend_breakout_blocked_by_ema(self):
        closes = [200.0 - 2 * i for i in range(25)] + [165.0]
        bars = _ohlc_bars(closes)
        highs = [b["high"] for b in bars]
        channel_high = max(highs[-6:-1])
        ema_values = ema([float(c) for c in closes], 20)
        # Preconditions: a real up-breakout, but still below the EMA trend.
        assert closes[-1] > channel_high
        assert closes[-1] < ema_values[-1]
        strat = self._strat(channel_period=5, ema_period=20)
        assert strat.generate_signals({"XAUUSD": bars}) == []

    def test_inside_channel_no_signal(self):
        strat = self._strat()
        assert strat.generate_signals(
            {"XAUUSD": _ohlc_bars([100.0] * 15)}
        ) == []

    def test_insufficient_bars_no_signal(self):
        strat = self._strat()
        assert strat.generate_signals(
            {"XAUUSD": _ohlc_bars([100.0, 101.0, 102.0, 103.0, 120.0])}
        ) == []

    def test_same_bar_does_not_emit_twice(self):
        strat = self._strat()
        bars = self._buy_bars()
        assert len(strat.generate_signals(bars)) == 1
        assert strat.generate_signals(bars) == []

    def test_desired_side_follows_ema(self):
        strat = self._strat()
        rising = _ohlc_bars([100.0 + i for i in range(15)])
        falling = _ohlc_bars([115.0 - i for i in range(15)])
        assert strat.desired_side(rising) == "buy"
        assert strat.desired_side(falling) == "sell"
        assert strat.desired_side(_ohlc_bars([1.0, 2.0])) is None

    def test_atr_stops_use_reward_risk_multiple(self):
        closes = [100.0 + i for i in range(30)] + [131.0]
        bars = _ohlc_bars(closes, high_off=1.0, low_off=1.0)
        strat = self._strat(
            atr_period=2, atr_stop_multiple=2.0, reward_risk=3.0,
        )
        (signal,) = strat.generate_signals({"XAUUSD": bars})
        assert signal["metadata"]["stop_source"] == "atr"
        assert signal["take_profit_pct"] / signal["stop_loss_pct"] == pytest.approx(3.0)

    def test_fixed_stops_when_atr_disabled(self):
        (signal,) = self._strat(atr_period=0).generate_signals(self._buy_bars())
        assert signal["metadata"]["stop_source"] == "pct"
        assert signal["stop_loss_pct"] == pytest.approx(0.012)
        assert signal["take_profit_pct"] == pytest.approx(0.04)

    def test_invalid_parameters_raise(self):
        with pytest.raises(StrategyError):
            DonchianBreakoutStrategy(channel_period=1)
        with pytest.raises(StrategyError):
            DonchianBreakoutStrategy(ema_period=1)
        with pytest.raises(StrategyError):
            DonchianBreakoutStrategy(atr_stop_multiple=0)
        with pytest.raises(StrategyError):
            DonchianBreakoutStrategy(reward_risk=0)

    def test_settings_supply_atr_defaults(self):
        from trading_bot.config.settings import Settings

        strat = DonchianBreakoutStrategy(
            settings=Settings(
                donchian_atr_period=7,
                donchian_stop_atr_multiple=2.5,
                donchian_reward_risk=2.0,
            )
        )
        assert strat.atr_period == 7
        assert strat.atr_stop_multiple == pytest.approx(2.5)
        assert strat.reward_risk == pytest.approx(2.0)


# ---------------------------------------------------------------------------
# RSI / Bollinger indicators and the mean-reversion strategy
# ---------------------------------------------------------------------------

class TestRSIAndBollinger:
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

    def test_bollinger_invalid_args_raise(self):
        with pytest.raises(ValueError):
            bollinger_bands([1.0], period=0)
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


class TestQualityFilterIntegration:
    def test_ma_cross_records_quality_score_without_filtering(self):
        bars = _trend_bars(260)
        strategy = MovingAverageCrossStrategy(fast_period=10, slow_period=30)
        signals = strategy.generate_signals({"BTCUSDT": bars})
        if signals:
            assert signals[0]["metadata"]["quality_score"] is not None

    @staticmethod
    def _crossing_bars() -> list:
        """Rally, deep dip, recovery, ending exactly on the 10/30 buy cross."""
        bars = (
            _trend_bars(160, start=100.0, step=0.5)
            + _trend_bars(30, start=180.0, step=-1.0)
            + _trend_bars(90, start=150.0, step=0.5)
        )
        # The buy cross fires at bar 205; the strategy evaluates the last bar.
        return bars[:206]

    def test_ma_cross_filter_blocks_low_quality_entries_but_exits(self):
        bars = self._crossing_bars()
        settings = Settings(
            signal_quality_filter_enabled=True,
            min_signal_quality=1.0,  # impossible to reach -> always blocked
        )
        strategy = MovingAverageCrossStrategy(settings=settings,
                                              fast_period=10, slow_period=30)
        signals = strategy.generate_signals({"BTCUSDT": bars})
        assert signals, "the recovery cross must produce a signal"
        assert signals[-1]["side"] == "buy"
        assert signals[-1]["exit_only"] is True
        assert signals[-1]["metadata"]["quality_score"] is not None
        assert signals[-1]["metadata"]["quality_score"] < 1.0

    def test_ma_cross_filter_off_by_default(self):
        bars = self._crossing_bars()
        strategy = MovingAverageCrossStrategy(fast_period=10, slow_period=30)
        signals = strategy.generate_signals({"BTCUSDT": bars})
        assert signals
        assert signals[-1]["exit_only"] is False

    def test_donchian_records_quality_score(self):
        from trading_bot.strategy.signals import DonchianBreakoutStrategy

        bars = _trend_bars(260)
        strategy = DonchianBreakoutStrategy(ema_period=50, channel_period=20)
        signals = strategy.generate_signals({"BTCUSDT": bars})
        assert signals, "a steady trend breaks the 20-bar channel"
        assert "quality_score" in signals[0]["metadata"]
