"""Concrete strategies and signal generation.

Provides :class:`MovingAverageCrossStrategy`, a dual-SMA trend-following
strategy, and :class:`DonchianBreakoutStrategy`, a Donchian channel
breakout with an EMA trend filter, plus helpers for building idempotent
signals.

Optional upgrades (all off by default, so the baseline MA crossover is
unchanged unless enabled):

* **ATR stops** (``atr_period > 0``): stop/take-profit distances come from
  the Average True Range instead of fixed percentages.
* **Higher-timeframe trend filter** (``htf_timeframe`` set): a buy is only
  emitted when the last *closed* higher-timeframe bars are in an uptrend
  (close above its SMA), a sell only in a downtrend.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

from trading_bot.config.settings import Settings
from trading_bot.exceptions import StrategyError
from trading_bot.logging_config import get_logger
from trading_bot.strategy.base import Signal, Strategy
from trading_bot.strategy.indicators import atr, crossover, crossunder, ema, sma
from trading_bot.strategy.quality import signal_quality
from trading_bot.strategy.regime import Regime, classify_regime

logger = get_logger(__name__)

_HTF_MINUTES = {"1 hour": 60, "4 hour": 240, "1 day": 1440, "30 minutes": 30,
                "15 minutes": 15}


def _parse_ts(value: Any) -> Optional[datetime]:
    try:
        moment = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return moment


def _bar_float(bar: Dict[str, Any], key: str) -> Optional[float]:
    try:
        value = float(bar.get(key) or 0)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


class MovingAverageCrossStrategy(Strategy):
    """Dual-SMA trend-following strategy.

    Emits a ``buy`` signal when the fast SMA crosses above the slow SMA, and a
    ``sell`` signal when it crosses below. Signals are keyed by
    ``(symbol, side, last_bar_timestamp)`` so repeated calls with unchanged
    bars do not re-emit (idempotency).

    Parameters
    ----------
    fast_period:
        Fast SMA lookback.
    slow_period:
        Slow SMA lookback (must exceed ``fast_period``).
    stop_loss_pct:
        Fractional stop distance from the entry price (fixed-stop mode).
    take_profit_pct:
        Fractional take-profit distance from the entry price.
    quantity:
        Default order quantity (risk engine may resize).
    strength:
        Signal confidence in ``[0, 1]``.
    atr_period:
        When > 0, ATR-based stops: ``atr_stop_multiple`` x ATR for the stop
        and ``atr_take_profit_multiple`` x ATR for the target. Falls back to
        the fixed percentages until enough bars exist for an ATR value.
    htf_timeframe:
        Higher timeframe (e.g. ``"1 hour"``) for the trend filter; empty
        disables it. Bars come from ``htf_bars_provider`` when given, else
        from :meth:`set_higher_timeframe_bars` (live engine) or the
        ``htf_bars`` constructor mapping (backtests/research).
    htf_trend_period:
        SMA period of the higher-timeframe trend filter.
    settings:
        Optional :class:`Settings` (constructor params take precedence).

    """

    name = "ma_cross"

    def __init__(
        self,
        settings: Optional[Settings] = None,
        *,
        fast_period: int = 10,
        slow_period: int = 30,
        stop_loss_pct: float = 0.012,
        take_profit_pct: float = 0.04,
        quantity: float = 10.0,
        strength: float = 1.0,
        atr_period: int = 0,
        atr_stop_multiple: float = 1.5,
        atr_take_profit_multiple: float = 3.0,
        htf_timeframe: str = "",
        htf_trend_period: int = 30,
        htf_bars_provider: Optional[Callable[[str], Any]] = None,
        htf_bars: Optional[Dict[str, List[Dict[str, Any]]]] = None,
        clock=None,
    ) -> None:
        super().__init__(settings=settings, clock=clock)
        if slow_period <= fast_period:
            raise StrategyError(
                f"slow_period ({slow_period}) must exceed fast_period ({fast_period})"
            )
        self.fast_period = fast_period
        self.slow_period = slow_period
        self.stop_loss_pct = stop_loss_pct
        self.take_profit_pct = take_profit_pct
        self.quantity = quantity
        self.strength = strength
        # Settings supply the upgrade switches when not passed explicitly.
        if not atr_period and settings is not None:
            atr_period = int(getattr(settings, "atr_period", 0) or 0)
        if not htf_timeframe and settings is not None:
            htf_timeframe = str(getattr(settings, "htf_timeframe", "") or "")
        self.atr_period = atr_period
        self.atr_stop_multiple = atr_stop_multiple
        self.atr_take_profit_multiple = atr_take_profit_multiple
        self.htf_timeframe = htf_timeframe
        self.htf_trend_period = htf_trend_period
        self._htf_provider = htf_bars_provider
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
        self._htf_bars: Dict[str, List[Dict[str, Any]]] = {
            str(k).upper(): list(v) for k, v in (htf_bars or {}).items()
        }
        # Signal quality: the score is always recorded in metadata; the
        # entry filter is opt-in (settings), off by default.
        self.signal_quality_filter_enabled = bool(
            getattr(settings, "signal_quality_filter_enabled", False)
        )
        self.min_signal_quality = float(
            getattr(settings, "min_signal_quality", 0.0) or 0.0
        )

    # ------------------------------------------------------------------
    # Higher-timeframe data (live engine pushes closed bars each pass)
    # ------------------------------------------------------------------
    def set_higher_timeframe_bars(
        self, symbol: str, bars: List[Dict[str, Any]],
    ) -> None:
        """Store the latest *closed* higher-timeframe bars for ``symbol``."""
        self._htf_bars[str(symbol).upper()] = list(bars or [])

    def _htf_minutes(self) -> int:
        return _HTF_MINUTES.get(self.htf_timeframe.strip().lower(), 60)

    def _htf_allows(
        self, symbol: str, side: str, last_bar: Dict[str, Any],
    ) -> bool:
        """Return True when closed HTF bars agree with ``side`` (or off).

        Only HTF bars that have fully closed by the last entry bar are
        used, so a forming higher-timeframe bar can never leak in.
        """
        if not self.htf_timeframe:
            return True
        bars = None
        if self._htf_provider is not None:
            try:
                bars = self._htf_provider(symbol)
            except Exception as exc:  # noqa: BLE001
                logger.warning("HTF provider failed for %s: %s", symbol, exc)
                return False
        if bars is None:
            bars = self._htf_bars.get(str(symbol).upper())
        if not bars:
            logger.debug("No HTF bars for %s; trend filter blocks %s", symbol, side)
            return False
        last_ts = _parse_ts(last_bar.get("timestamp"))
        closed: List[Dict[str, Any]] = []
        for bar in bars:
            bar_ts = _parse_ts(bar.get("timestamp"))
            if bar_ts is None or last_ts is None:
                closed.append(bar)
                continue
            try:
                if bar_ts + timedelta(minutes=self._htf_minutes()) <= last_ts + timedelta(minutes=5):
                    closed.append(bar)
            except TypeError:
                closed.append(bar)
        closes = [_bar_float(bar, "close") for bar in closed]
        trend = sma(closes, self.htf_trend_period)
        if not closes or trend[-1] is None or closes[-1] is None:
            return False
        if side == "buy":
            return closes[-1] > trend[-1]
        return closes[-1] < trend[-1]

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
        """Return the trend side from MA state (``buy``/``sell``/``None``).

        Unlike :meth:`generate_signals` this is state, not a fresh cross:
        the live engine uses it at startup to close or keep a position that
        was open while the bot was off. Uses only the bars given (the live
        provider and the backtester pass closed bars only).
        """
        closes: List[Optional[float]] = []
        for bar in symbol_bars or []:
            try:
                closes.append(float(bar.get("close") or 0))
            except (TypeError, ValueError):
                closes.append(None)
        if len(closes) < self.slow_period:
            return None
        fast = sma(closes, self.fast_period)
        slow = sma(closes, self.slow_period)
        if fast[-1] is None or slow[-1] is None:
            return None
        if fast[-1] > slow[-1]:
            return "buy"
        if fast[-1] < slow[-1]:
            return "sell"
        return None

    def _classify_entry_regime(self, bars: List[Dict[str, Any]]) -> Regime:
        """Classify market conditions for a new entry; exits remain available."""
        return classify_regime(
            bars,
            lookback=self.regime_lookback,
            min_efficiency=self.regime_min_efficiency,
            high_volatility_ratio=self.regime_high_volatility_ratio,
            max_atr_pct=self.regime_max_atr_pct,
        )

    # ------------------------------------------------------------------
    # Per-symbol evaluation
    # ------------------------------------------------------------------
    def _eval_symbol(
        self, symbol: str, symbol_bars: List[Dict[str, Any]]
    ) -> Optional[Signal]:
        closes: List[Optional[float]] = []
        for bar in symbol_bars:
            try:
                closes.append(float(bar.get("close") or 0))
            except (TypeError, ValueError):
                closes.append(None)

        if len(closes) < self.slow_period:
            logger.debug(
                "Strategy %s %s: HOLD (insufficient bars: %d < %d)",
                self.name, symbol, len(closes), self.slow_period,
            )
            return None

        fast = sma(closes, self.fast_period)
        slow = sma(closes, self.slow_period)
        if fast[-1] is None or slow[-1] is None:
            logger.debug(
                "Strategy %s %s: HOLD (MA not ready: fast=%s slow=%s)",
                self.name, symbol, fast[-1] if fast else None,
                slow[-1] if slow else None,
            )
            return None

        last_bar = symbol_bars[-1]
        # Signals are priced at the last close, not at the fast SMA value.
        price = closes[-1]
        if price is None or price <= 0:
            logger.debug(
                "Strategy %s %s: HOLD (no usable close on last bar)",
                self.name, symbol,
            )
            return None

        last_ts = str(last_bar.get("timestamp", ""))
        prev_fast = fast[-2] if len(fast) >= 2 else None
        prev_slow = slow[-2] if len(slow) >= 2 else None
        # Crossover -> buy; crossunder -> sell.
        if crossover(fast, slow)[-1]:
            side = "buy"
        elif crossunder(fast, slow)[-1]:
            side = "sell"
        else:
            logger.debug(
                "Strategy %s %s: HOLD (no crossover) fast=%.4f slow=%.4f "
                "prev_fast=%s prev_slow=%s bar=%s",
                self.name, symbol, fast[-1], slow[-1],
                f"{prev_fast:.4f}" if prev_fast is not None else "n/a",
                f"{prev_slow:.4f}" if prev_slow is not None else "n/a",
                last_ts,
            )
            return None
        logger.debug(
            "Strategy %s %s: %s fast=%.4f slow=%.4f prev_fast=%s "
            "prev_slow=%s bar=%s price=%.4f",
            self.name, symbol, side.upper(), fast[-1], slow[-1],
            f"{prev_fast:.4f}" if prev_fast is not None else "n/a",
            f"{prev_slow:.4f}" if prev_slow is not None else "n/a",
            last_ts, price,
        )

        # The trend filter refuses entries only: an opposite cross must still
        # be able to close a held position.
        htf_allows = self._htf_allows(symbol, side, last_bar)
        exit_only = not htf_allows
        regime = self._classify_entry_regime(symbol_bars) if self.regime_filter_enabled else None
        if regime is not None and not regime.allows(side):
            exit_only = True
            logger.info(
                "MA cross %s %s: entry blocked by market regime %s (%s)",
                side, symbol, regime.state, regime.reason,
            )
        if not htf_allows:
            logger.info(
                "MA cross %s %s: entry blocked by %s trend filter (exit only)",
                side, symbol, self.htf_timeframe,
            )

        # Signal quality: evidence behind this cross, recorded on every
        # signal; the optional filter refuses weak entries (exits preserved).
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
                "MA cross %s %s: entry blocked by signal quality (score=%s < "
                "%.3f; exit only)",
                side, symbol,
                "unscored" if quality_score is None else f"{quality_score:.3f}",
                self.min_signal_quality,
            )

        # Stop/target distances: ATR-based when enabled and available.
        stop_pct = self.stop_loss_pct
        take_pct = self.take_profit_pct
        stop_source = "pct"
        if self.atr_period > 0:
            highs = [_bar_float(b, "high") for b in symbol_bars]
            lows = [_bar_float(b, "low") for b in symbol_bars]
            atr_values = atr(highs, lows, closes, self.atr_period)
            atr_last = atr_values[-1] if atr_values else None
            if atr_last is not None and atr_last > 0:
                stop_pct = self.atr_stop_multiple * atr_last / price
                take_pct = self.atr_take_profit_multiple * atr_last / price
                stop_source = "atr"

        signal_id = f"{self.name}:{symbol.upper()}:{side}:{last_ts}"
        if not self._dedup(signal_id):
            return None

        signal = self._make_signal(
            symbol=symbol,
            side=side,
            price=price,
            quantity=self.quantity,
            stop_loss_pct=stop_pct,
            take_profit_pct=take_pct,
            signal_id=signal_id,
            strength=self.strength,
            metadata={
                "fast": fast[-1],
                "slow": slow[-1],
                "trigger_bar": last_ts,
                "stop_source": stop_source,
                "quality_score": quality_score,
                **({"quality": quality} if quality is not None else {}),
                **({"regime": regime.to_dict()} if regime is not None else {}),
            },
            exit_only=exit_only,
        )
        logger.info(
            "MA cross signal %s %s @ %.4f (fast=%.4f slow=%.4f)",
            side, symbol, price, fast[-1], slow[-1],
        )
        return signal


class DonchianBreakoutStrategy(Strategy):
    """Donchian channel breakout with an EMA trend filter.

    Emits a ``buy`` when the last closed bar closes above the highest high
    of the previous ``channel_period`` bars **and** the close is above the
    ``ema_period`` EMA; a ``sell`` on the mirror-image break below the
    lowest low while the close is below the EMA. Breakouts against the EMA
    trend are ignored (logged), so entries only agree with the major
    trend. Signals are priced at the last close and keyed by
    ``(symbol, side, last_bar_timestamp)`` like the MA strategy.

    Stops follow the tested form: ``atr_stop_multiple`` x
    ATR(``atr_period``) for the stop and that distance times
    ``reward_risk`` for the target (default 2.0 x ATR stop, 3R target).
    Fixed ``stop_loss_pct`` / ``take_profit_pct`` are used until an ATR
    value is available, or when ``atr_period`` is 0. Exits are the
    bracket stop/target plus an opposite Donchian entry (the engine's
    flip = close then open).

    Parameters mirror :class:`MovingAverageCrossStrategy`; the Donchian
    ATR settings fall back to ``settings.donchian_*`` when not passed.
    """

    name = "donchian"

    def __init__(
        self,
        settings: Optional[Settings] = None,
        *,
        channel_period: int = 20,
        ema_period: int = 200,
        stop_loss_pct: float = 0.012,
        take_profit_pct: float = 0.04,
        quantity: float = 10.0,
        strength: float = 1.0,
        atr_period: Optional[int] = None,
        atr_stop_multiple: Optional[float] = None,
        reward_risk: Optional[float] = None,
        clock=None,
    ) -> None:
        super().__init__(settings=settings, clock=clock)
        if channel_period < 2:
            raise StrategyError("channel_period must be at least 2")
        if ema_period < 2:
            raise StrategyError("ema_period must be at least 2")
        self.channel_period = channel_period
        self.ema_period = ema_period
        self.stop_loss_pct = stop_loss_pct
        self.take_profit_pct = take_profit_pct
        self.quantity = quantity
        self.strength = strength
        if atr_period is None:
            atr_period = (
                int(getattr(settings, "donchian_atr_period", 14))
                if settings is not None else 14
            )
        if atr_stop_multiple is None:
            atr_stop_multiple = (
                float(getattr(settings, "donchian_stop_atr_multiple", 2.0))
                if settings is not None else 2.0
            )
        if reward_risk is None:
            reward_risk = (
                float(getattr(settings, "donchian_reward_risk", 3.0))
                if settings is not None else 3.0
            )
        if atr_stop_multiple <= 0:
            raise StrategyError("atr_stop_multiple must be positive")
        if reward_risk <= 0:
            raise StrategyError("reward_risk must be positive")
        self.atr_period = atr_period
        self.atr_stop_multiple = atr_stop_multiple
        self.reward_risk = reward_risk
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
        """Return the major-trend side from the EMA state.

        Used by the live engine at startup to close or keep a position
        that was open while the bot was off: ``buy`` when the last close
        is above the EMA, ``sell`` when below, else ``None``.
        """
        closes: List[Optional[float]] = []
        for bar in symbol_bars or []:
            try:
                closes.append(float(bar.get("close") or 0))
            except (TypeError, ValueError):
                closes.append(None)
        if len(closes) < self.ema_period:
            return None
        ema_values = ema(closes, self.ema_period)
        if not ema_values or ema_values[-1] is None or closes[-1] is None:
            return None
        if closes[-1] > ema_values[-1]:
            return "buy"
        if closes[-1] < ema_values[-1]:
            return "sell"
        return None

    # ------------------------------------------------------------------
    # Per-symbol evaluation
    # ------------------------------------------------------------------
    def _eval_symbol(
        self, symbol: str, symbol_bars: List[Dict[str, Any]]
    ) -> Optional[Signal]:
        closes = [_bar_float(bar, "close") for bar in symbol_bars]
        highs = [_bar_float(bar, "high") for bar in symbol_bars]
        lows = [_bar_float(bar, "low") for bar in symbol_bars]

        required = max(self.channel_period + 1, self.ema_period)
        if len(closes) < required:
            logger.debug(
                "Strategy %s %s: HOLD (insufficient bars: %d < %d)",
                self.name, symbol, len(closes), required,
            )
            return None

        last_bar = symbol_bars[-1]
        price = closes[-1]
        if price is None or price <= 0:
            logger.debug(
                "Strategy %s %s: HOLD (no usable close on last bar)",
                self.name, symbol,
            )
            return None

        prior_highs = highs[-1 - self.channel_period:-1]
        prior_lows = lows[-1 - self.channel_period:-1]
        if len(prior_highs) != self.channel_period or any(
            value is None for value in prior_highs
        ) or len(prior_lows) != self.channel_period or any(
            value is None for value in prior_lows
        ):
            logger.debug(
                "Strategy %s %s: HOLD (channel not ready: holes in prior "
                "%d bars)", self.name, symbol, self.channel_period,
            )
            return None
        channel_high = max(value for value in prior_highs if value is not None)
        channel_low = min(value for value in prior_lows if value is not None)

        ema_values = ema(closes, self.ema_period)
        ema_last = ema_values[-1] if ema_values else None
        if ema_last is None:
            logger.debug(
                "Strategy %s %s: HOLD (EMA%d not ready)",
                self.name, symbol, self.ema_period,
            )
            return None

        last_ts = str(last_bar.get("timestamp", ""))
        above = price > channel_high
        below = price < channel_low
        if above and price > ema_last:
            side = "buy"
        elif below and price < ema_last:
            side = "sell"
        elif above or below:
            logger.info(
                "Donchian breakout %s %s blocked by EMA%d trend filter "
                "(close=%.4f ema=%.4f)",
                "buy" if above else "sell", symbol, self.ema_period,
                price, ema_last,
            )
            return None
        else:
            logger.debug(
                "Strategy %s %s: HOLD (inside channel %.4f..%.4f) "
                "close=%.4f ema%d=%.4f bar=%s",
                self.name, symbol, channel_low, channel_high, price,
                self.ema_period, ema_last, last_ts,
            )
            return None

        regime = None
        exit_only = False
        if self.regime_filter_enabled:
            regime = classify_regime(
                symbol_bars,
                lookback=self.regime_lookback,
                min_efficiency=self.regime_min_efficiency,
                high_volatility_ratio=self.regime_high_volatility_ratio,
                max_atr_pct=self.regime_max_atr_pct,
            )
            exit_only = not regime.allows(side)
            if exit_only:
                logger.info(
                    "Donchian %s %s: entry blocked by market regime %s (%s)",
                    side, symbol, regime.state, regime.reason,
                )

        # Signal quality: recorded on every breakout signal; the optional
        # filter refuses weak breakouts (exits preserved).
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
                "Donchian %s %s: entry blocked by signal quality (score=%s < "
                "%.3f; exit only)",
                side, symbol,
                "unscored" if quality_score is None else f"{quality_score:.3f}",
                self.min_signal_quality,
            )

        # Stop/target distances: ATR-based when enabled and available.
        stop_pct = self.stop_loss_pct
        take_pct = self.take_profit_pct
        stop_source = "pct"
        if self.atr_period > 0:
            atr_values = atr(highs, lows, closes, self.atr_period)
            atr_last = atr_values[-1] if atr_values else None
            if atr_last is not None and atr_last > 0:
                stop_pct = self.atr_stop_multiple * atr_last / price
                take_pct = (
                    self.atr_stop_multiple * self.reward_risk * atr_last / price
                )
                stop_source = "atr"

        signal_id = f"{self.name}:{symbol.upper()}:{side}:{last_ts}"
        if not self._dedup(signal_id):
            return None

        signal = self._make_signal(
            symbol=symbol,
            side=side,
            price=price,
            quantity=self.quantity,
            stop_loss_pct=stop_pct,
            take_profit_pct=take_pct,
            signal_id=signal_id,
            strength=self.strength,
            metadata={
                "donchian_high": channel_high,
                "donchian_low": channel_low,
                "ema": ema_last,
                "trigger_bar": last_ts,
                "stop_source": stop_source,
                "quality_score": quality_score,
                **({"quality": quality} if quality is not None else {}),
                **({"regime": regime.to_dict()} if regime is not None else {}),
            },
            exit_only=exit_only,
        )
        logger.info(
            "Donchian breakout %s %s @ %.4f (channel=%.4f..%.4f ema%d=%.4f)",
            side, symbol, price, channel_low, channel_high,
            self.ema_period, ema_last,
        )
        return signal
