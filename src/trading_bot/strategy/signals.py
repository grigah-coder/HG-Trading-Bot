"""Concrete strategies and signal generation.

Provides :class:`MeanReversionStrategy`, a Bollinger-band/RSI bounce
scalper for range conditions on short timeframes, plus helpers for
building idempotent signals. It is the bot's only signal strategy:
a frequent-signal range method (see ``docs/EXPLANATION-AR.md``).

Stop/target distances come from ATR when ``atr_period > 0``
(``mr_atr_*`` settings); fixed percentages are the fallback.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from trading_bot.config.settings import Settings
from trading_bot.exceptions import StrategyError
from trading_bot.logging_config import get_logger
from trading_bot.strategy.base import Signal, Strategy
from trading_bot.strategy.indicators import atr, bollinger_bands, ema, rsi
from trading_bot.strategy.quality import mean_reversion_quality as signal_quality
from trading_bot.strategy.regime import classify_regime
from trading_bot.suppression import SuppressionReason

logger = get_logger(__name__)


def _bar_float(bar: Dict[str, Any], key: str) -> Optional[float]:
    try:
        value = float(bar.get(key) or 0)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _log_entry_suppression(symbol: str, detail: str) -> None:
    """Log one ENTRY_SUPPRESSED line for a suppressed entry (NO_SIGNAL)."""
    logger.info(
        "ENTRY_SUPPRESSED reason=NO_SIGNAL symbol=%s detail=%s",
        str(symbol or "unknown"), str(detail or "no signal"),
    )


class MeanReversionStrategy(Strategy):
    """Bollinger-band bounce with RSI confirmation (range scalping).

    This strategy trades the bounce back toward the mean after an
    excursion outside a Bollinger band, which occurs far more often on
    short timeframes in ranging conditions:

    * **Buy**: the previous close was at/below the lower band and the
      last close re-enters above it while RSI turns up (and is not
      already overbought).
    * **Sell**: mirror image at the upper band with RSI turning down.

    Requiring the band *re-entry* (instead of entering on the first
    touch) avoids buying the falling knife's first bar; requiring the
    RSI turn adds confirmation. Signals are priced at the last close
    and keyed by ``(symbol, side, last_bar_timestamp)`` like the other
    strategies, so a bar can never emit twice.

    Regime handling differs from the trend strategies on purpose: a
    bounce signal is counter-trend by construction, so the directional
    regime gate would veto nearly every entry. When
    ``regime_filter_enabled`` is set, entries are only refused in
    UNKNOWN/ABNORMAL/HIGH_VOLATILITY states (data holes, extreme
    candles/gaps, ATR blow-outs) — RANGE and TREND both allow entries.
    The optional signal-quality filter (trend-oriented) applies the
    same way as in the other strategies when enabled.

    Stops/target follow ATR when ``atr_period > 0``:
    ``atr_stop_multiple`` x ATR for the stop and
    ``atr_take_profit_multiple`` x ATR for the target. Fixed
    percentages are used until an ATR value exists, or when
    ``atr_period`` is 0. Parameters fall back to ``settings.mr_*`` when
    not passed explicitly.
    """

    name = "mean_reversion"

    def __init__(
        self,
        settings: Optional[Settings] = None,
        *,
        rsi_period: Optional[int] = None,
        rsi_oversold: Optional[float] = None,
        rsi_overbought: Optional[float] = None,
        bb_period: Optional[int] = None,
        bb_stddev: Optional[float] = None,
        stop_loss_pct: float = 0.012,
        take_profit_pct: float = 0.04,
        quantity: float = 10.0,
        strength: float = 1.0,
        atr_period: Optional[int] = None,
        atr_stop_multiple: Optional[float] = None,
        atr_take_profit_multiple: Optional[float] = None,
        take_profit_r_multiple: Optional[float] = None,
        clock=None,
    ) -> None:
        super().__init__(settings=settings, clock=clock)

        def _setting(name: str, default):
            return getattr(settings, name, default) if settings is not None else default

        self.rsi_period = int(
            rsi_period if rsi_period is not None else _setting("mr_rsi_period", 14)
        )
        self.rsi_oversold = float(
            rsi_oversold if rsi_oversold is not None else _setting("mr_rsi_oversold", 30.0)
        )
        self.rsi_overbought = float(
            rsi_overbought
            if rsi_overbought is not None
            else _setting("mr_rsi_overbought", 70.0)
        )
        self.bb_period = int(
            bb_period if bb_period is not None else _setting("mr_bb_period", 20)
        )
        self.bb_stddev = float(
            bb_stddev if bb_stddev is not None else _setting("mr_bb_stddev", 2.0)
        )
        self.atr_period = int(
            atr_period if atr_period is not None else _setting("mr_atr_period", 14)
        )
        self.atr_stop_multiple = float(
            atr_stop_multiple
            if atr_stop_multiple is not None
            else _setting("mr_stop_atr_multiple", 1.5)
        )
        self.atr_take_profit_multiple = float(
            atr_take_profit_multiple
            if atr_take_profit_multiple is not None
            else _setting("mr_take_profit_atr_multiple", 2.0)
        )
        if self.atr_stop_multiple <= 0:
            raise StrategyError("atr_stop_multiple must be positive")
        if self.atr_take_profit_multiple <= 0:
            raise StrategyError("atr_take_profit_multiple must be positive")
        # Take profit as an R-multiple of the stop distance. When not set
        # explicitly, it is derived from atr_take_profit_multiple /
        # atr_stop_multiple so existing behaviour is unchanged.
        if take_profit_r_multiple is not None:
            self.take_profit_r_multiple = float(take_profit_r_multiple)
        else:
            r_multiple_setting = _setting("take_profit_r_multiple", None)
            if r_multiple_setting is not None:
                self.take_profit_r_multiple = float(r_multiple_setting)
            else:
                self.take_profit_r_multiple = (
                    self.atr_take_profit_multiple / self.atr_stop_multiple
                )
        if self.rsi_period < 2:
            raise StrategyError("rsi_period must be at least 2")
        if not (0 < self.rsi_oversold < 50):
            raise StrategyError("rsi_oversold must be in (0, 50)")
        if not (50 < self.rsi_overbought < 100):
            raise StrategyError("rsi_overbought must be in (50, 100)")
        if self.rsi_oversold >= self.rsi_overbought:
            raise StrategyError("rsi_oversold must be below rsi_overbought")
        if self.bb_period < 2:
            raise StrategyError("bb_period must be at least 2")
        if self.bb_stddev <= 0:
            raise StrategyError("bb_stddev must be positive")
        if self.atr_period < 0:
            raise StrategyError("atr_period must be >= 0")
        self.stop_loss_pct = stop_loss_pct
        self.take_profit_pct = take_profit_pct
        self.quantity = quantity
        self.strength = strength
        self.regime_filter_enabled = bool(
            getattr(settings, "regime_filter_enabled", False)
        )
        self.regime_lookback = int(getattr(settings, "regime_lookback", 50))
        self.regime_min_efficiency = float(
            getattr(settings, "regime_min_efficiency", 0.28)
        )
        self.regime_high_volatility_ratio = float(
            getattr(settings, "regime_high_volatility_ratio", 2.5)
        )
        self.regime_max_atr_pct = float(
            getattr(settings, "regime_max_atr_pct", 0.05)
        )
        self.signal_quality_filter_enabled = bool(
            getattr(settings, "signal_quality_filter_enabled", False)
        )
        self.min_signal_quality = float(
            getattr(settings, "min_signal_quality", 0.0) or 0.0
        )
        self.volatility_filter_enabled = bool(
            getattr(settings, "mr_volatility_filter_enabled", False)
        )
        self.min_atr_pct = float(getattr(settings, "mr_min_atr_pct", 0.0))
        self.trend_filter_enabled = bool(
            getattr(settings, "mr_trend_filter_enabled", False)
        )
        self.trend_ema_fast_period = int(
            getattr(settings, "mr_trend_ema_fast_period", 8)
        )
        self.trend_ema_slow_period = int(
            getattr(settings, "mr_trend_ema_slow_period", 21)
        )
        self.trend_slope_threshold = float(
            getattr(settings, "mr_trend_slope_threshold", 0.01)
        )

    # ------------------------------------------------------------------
    # Strategy protocol
    # ------------------------------------------------------------------
    def generate_signals(
        self, bars: Dict[str, List[Dict[str, Any]]]
    ) -> List[Dict[str, Any]]:
        signals: List[Dict[str, Any]] = []
        for symbol, symbol_bars in bars.items():
            if not symbol_bars:
                continue
            try:
                signal = self._eval_symbol(symbol, symbol_bars)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Signal eval failed for %s: %s", symbol, exc)
                continue
            if signal is not None:
                signals.append(signal.to_dict())
        return signals

    def desired_side(
        self, symbol_bars: List[Dict[str, Any]],
    ) -> Optional[str]:
        """Return the bounce bias from band/RSI state.

        Used by the live engine at startup to close or keep a position
        that was open while the bot was off: ``buy`` while price sits
        at/below the lower band with RSI still low, ``sell`` in the
        mirror image, otherwise ``None`` (no forced action — bracket
        and supervisor exits manage the position).
        """
        closes = [_bar_float(bar, "close") for bar in symbol_bars or []]
        required = max(self.bb_period, self.rsi_period + 1)
        if len(closes) < required:
            return None
        _, upper, lower = bollinger_bands(closes, self.bb_period, self.bb_stddev)
        rsi_values = rsi(closes, self.rsi_period)
        if (
            closes[-1] is None or lower[-1] is None or upper[-1] is None
            or rsi_values[-1] is None
        ):
            return None
        if closes[-1] <= lower[-1] and rsi_values[-1] < 50:
            return "buy"
        if closes[-1] >= upper[-1] and rsi_values[-1] > 50:
            return "sell"
        return None

    def _eval_symbol(
        self, symbol: str, symbol_bars: List[Dict[str, Any]]
    ) -> Optional[Signal]:
        closes = [_bar_float(bar, "close") for bar in symbol_bars]
        highs = [_bar_float(bar, "high") for bar in symbol_bars]
        lows = [_bar_float(bar, "low") for bar in symbol_bars]

        required = max(self.bb_period + 1, self.rsi_period + 2)
        if len(closes) < required:
            logger.info(
                "ENTRY_SUPPRESSED reason=%s symbol=%s detail=insufficient bars "
                "(%d < %d)",
                SuppressionReason.NO_SIGNAL, symbol, len(closes), required,
            )
            logger.debug(
                "Strategy %s %s: HOLD (insufficient bars: %d < %d)",
                self.name, symbol, len(closes), required,
            )
            _log_entry_suppression(
                symbol, "insufficient bars: %d < %d" % (len(closes), required),
            )
            return None

        price = closes[-1]
        prev_close = closes[-2]
        if price is None or price <= 0 or prev_close is None:
            logger.info(
                "ENTRY_SUPPRESSED reason=%s symbol=%s detail=no usable close "
                "on last bars",
                SuppressionReason.NO_SIGNAL, symbol,
            )
            logger.debug(
                "Strategy %s %s: HOLD (no usable close on last bars)",
                self.name, symbol,
            )
            _log_entry_suppression(symbol, "no usable close on last bars")
            return None

        mid, upper, lower = bollinger_bands(
            closes, self.bb_period, self.bb_stddev
        )
        rsi_values = rsi(closes, self.rsi_period)
        if (
            mid[-1] is None or upper[-1] is None or lower[-1] is None
            or lower[-2] is None or upper[-2] is None
            or rsi_values[-1] is None or rsi_values[-2] is None
        ):
            logger.info(
                "ENTRY_SUPPRESSED reason=%s symbol=%s detail=band/RSI not ready",
                SuppressionReason.NO_SIGNAL, symbol,
            )
            logger.debug(
                "Strategy %s %s: HOLD (band/RSI not ready)",
                self.name, symbol,
            )
            _log_entry_suppression(symbol, "band/RSI not ready")
            return None
        rsi_now = rsi_values[-1]
        rsi_prev = rsi_values[-2]

        # Band re-entry trigger: previous close outside the band, last
        # close back inside, RSI turning away from the extreme.
        buy_trigger = (
            prev_close <= lower[-2]
            and price > lower[-1]
            and rsi_now > rsi_prev
            and rsi_now < 55
            and rsi_prev <= self.rsi_oversold + 15
        )
        sell_trigger = (
            prev_close >= upper[-2]
            and price < upper[-1]
            and rsi_now < rsi_prev
            and rsi_now > 45
            and rsi_prev >= self.rsi_overbought - 15
        )
        if buy_trigger:
            side = "buy"
        elif sell_trigger:
            side = "sell"
        else:
            logger.info(
                "ENTRY_SUPPRESSED reason=%s symbol=%s detail=no band re-entry "
                "close=%.4f rsi=%.2f",
                SuppressionReason.NO_SIGNAL, symbol, price, rsi_now,
            )
            logger.debug(
                "Strategy %s %s: HOLD (no band re-entry) close=%.4f "
                "lower=%s upper=%s rsi=%s",
                self.name, symbol, price,
                f"{lower[-1]:.4f}" if lower[-1] is not None else "n/a",
                f"{upper[-1]:.4f}" if upper[-1] is not None else "n/a",
                f"{rsi_now:.2f}",
            )
            _log_entry_suppression(
                symbol, "no band re-entry (close=%.4f)" % (price or 0.0),
            )
            return None

        volatility_passed = True
        atr_values = atr(highs, lows, closes, max(self.atr_period, 1))
        atr_last = atr_values[-1] if atr_values else None
        if self.volatility_filter_enabled:
            volatility_passed = (
                atr_last is not None and atr_last >= self.min_atr_pct * price
            )
        trend_passed = True
        fast_ema_last = slow_ema_last = None
        trend_gap_pct = 0.0
        if self.trend_filter_enabled:
            fast_ema_last = ema(closes, self.trend_ema_fast_period)[-1]
            slow_ema_last = ema(closes, self.trend_ema_slow_period)[-1]
            if fast_ema_last is None or slow_ema_last is None:
                trend_passed = False
            else:
                trend_gap_pct = (fast_ema_last - slow_ema_last) / price
                trend_passed = not (
                    (side == "buy" and trend_gap_pct <= -self.trend_slope_threshold)
                    or (side == "sell" and trend_gap_pct >= self.trend_slope_threshold)
                )

        # Volatility guard only (see class docstring): refuse *entries*
        # in unknown/abnormal/high-volatility regimes, keep exits.
        regime = None
        exit_only = False
        if not volatility_passed or not trend_passed:
            exit_only = True
            logger.info(
                "Mean reversion %s %s: entry blocked by %s filter",
                side, symbol,
                "volatility" if not volatility_passed else "trend",
            )
        if self.regime_filter_enabled:
            regime = classify_regime(
                symbol_bars,
                lookback=self.regime_lookback,
                min_efficiency=self.regime_min_efficiency,
                high_volatility_ratio=self.regime_high_volatility_ratio,
                max_atr_pct=self.regime_max_atr_pct,
            )
            if regime.state in {"UNKNOWN", "ABNORMAL", "HIGH_VOLATILITY"}:
                exit_only = True
                logger.info(
                    "Mean reversion %s %s: entry blocked by regime %s (%s)",
                    side, symbol, regime.state, regime.reason,
                )

        # Signal quality: recorded like the other strategies; the
        # optional filter refuses weak entries (exits preserved).
        quality = signal_quality(symbol_bars, side)
        quality_score = (
            float(quality["score"]) if quality is not None else None
        )
        if (
            self.signal_quality_filter_enabled
            and self.min_signal_quality > 0
            and (quality_score is None or quality_score < self.min_signal_quality)
        ):
            exit_only = True
            logger.info(
                "Mean reversion %s %s: entry blocked by signal quality "
                "(score=%s < %.3f; exit only)",
                side, symbol,
                "unscored" if quality_score is None else f"{quality_score:.3f}",
                self.min_signal_quality,
            )

        # Stop/target distances: ATR-based when enabled and available.
        stop_pct = self.stop_loss_pct
        take_pct = self.take_profit_pct
        stop_source = "pct"
        if self.atr_period > 0:
            if atr_last is not None and atr_last > 0:
                stop_distance = self.atr_stop_multiple * atr_last
                stop_pct = stop_distance / price
                take_pct = self.take_profit_r_multiple * stop_pct
                stop_source = "atr"

        last_ts = str(symbol_bars[-1].get("timestamp", ""))
        signal_id = f"{self.name}:{symbol.upper()}:{side}:{last_ts}"
        if not self._dedup(signal_id):
            return None

        confidence = self._confidence(
            side, price, mid[-1], upper[-1], lower[-1], rsi_prev,
            volatility_passed, trend_passed,
        )
        signal = self._make_signal(
            symbol=symbol,
            side=side,
            price=price,
            quantity=self.quantity,
            stop_loss_pct=stop_pct,
            take_profit_pct=take_pct,
            signal_id=signal_id,
            strength=confidence,
            metadata={
                "rsi": rsi_now,
                "rsi_prev": rsi_prev,
                "bb_mid": mid[-1],
                "bb_upper": upper[-1],
                "bb_lower": lower[-1],
                "prev_close": prev_close,
                "trigger_bar": last_ts,
                "stop_source": stop_source,
                "quality_score": quality_score,
                "confidence": confidence,
                "volatility_filter_passed": volatility_passed,
                "trend_filter_passed": trend_passed,
                "trend_gap_pct": trend_gap_pct,
                "trend_ema_fast": fast_ema_last,
                "trend_ema_slow": slow_ema_last,
                "atr_pct": atr_last / price if atr_last is not None else None,
                **({"quality": quality} if quality is not None else {}),
                **({"regime": regime.to_dict()} if regime is not None else {}),
            },
            exit_only=exit_only,
        )
        logger.info(
            "Mean reversion %s %s @ %.4f (rsi=%.2f band=%.4f..%.4f)",
            side.upper(), symbol, price, rsi_now, lower[-1], upper[-1],
        )
        return signal

    def _confidence(
        self,
        side: str,
        price: float,
        mid: float,
        upper: float,
        lower: float,
        rsi_value: float,
        volatility_passed: bool,
        trend_passed: bool,
    ) -> float:
        """Score a bounce in [0, 1] from band depth, RSI extremity, and filters.

        ``band_depth`` is twice the fraction of the band width traversed from
        the re-entry boundary toward the middle (capped at one).
        ``rsi_extreme`` is the prior RSI distance beyond the configured
        oversold/overbought threshold, normalized by that threshold's range.
        ``filter_agreement`` is the mean pass
        value of the enabled volatility and trend filters (one when disabled).
        Confidence is ``clamp((band_depth + rsi_extreme +
        filter_agreement) / 3, 0, 1)``.
        """
        width = max(upper - lower, 1e-12)
        band_depth = (
            (price - lower) / width if side == "buy" else (upper - price) / width
        )
        band_depth = max(0.0, min(1.0, band_depth * 2.0))
        if side == "buy":
            rsi_extreme = (self.rsi_oversold - rsi_value) / self.rsi_oversold
        else:
            rsi_extreme = (rsi_value - self.rsi_overbought) / (100.0 - self.rsi_overbought)
        rsi_extreme = max(0.0, min(1.0, rsi_extreme))
        checks = []
        if self.volatility_filter_enabled:
            checks.append(1.0 if volatility_passed else 0.0)
        if self.trend_filter_enabled:
            checks.append(1.0 if trend_passed else 0.0)
        filter_agreement = sum(checks) / len(checks) if checks else 1.0
        return max(0.0, min(1.0, (band_depth + rsi_extreme + filter_agreement) / 3.0))
