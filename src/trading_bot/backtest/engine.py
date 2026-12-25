"""Backtesting engine with realistic execution simulation.

Runs a strategy over historical bars bar-by-bar, applying the risk engine as
the sole gatekeeper, simulating order execution with slippage/spread/commission
and stop-loss / take-profit fills, and producing an equity curve plus
performance metrics.

Execution model (deliberately conservative, bars are **bid** prices):

* A signal is generated from bars up to and including the current close
  (the same closed bars the live strategy sees) and fills at the **next
  bar's open** — never at the close that produced it.
* On each bar, stop-loss/take-profit checks run **before** any new signal
  is generated from that bar, so a bar that breaks the stop exits at the
  stop (adjusted for spread/slippage, or the open when it gaps through),
  not at a later signal price. When stop and target are both touched in
  one bar the stop fills first.
* Every fill pays the full round-trip spread and slippage: buys fill at
  the ask side, sells at the bid side, including protective exits.
* Commission (flat, %-of-notional and/or per-lot from the instrument spec)
  and overnight swap (with triple swap on the rollover weekday) are
  charged on every trade.
* Realised losses are fed to the risk engine on **simulated time**, so the
  daily loss limit trips in backtests exactly as it does live. The
  long/short, one-position, news/spread/rollover/weekend entry filters are
  the same switches the live engine uses (via ``Settings``/config).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional
from zoneinfo import ZoneInfo

from trading_bot.backtest.metrics import (
    daily_performance_metrics,
    streak_metrics,
    summary_metrics,
)
from trading_bot.config.settings import Settings
from trading_bot.data.events import is_entry_session_open
from trading_bot.instrument import UNIT_INSTRUMENT, InstrumentSpec
from trading_bot.logging_config import get_logger

logger = get_logger(__name__)

# Regular US equity session: 09:30-16:00 = 390 minutes per trading day.
_MINUTES_PER_SESSION = 390.0
# Spot gold trades about 23 hours per weekday.
GOLD_MINUTES_PER_SESSION = 1380.0
_TRADING_DAYS_PER_YEAR = 252.0
_TRADING_WEEKS_PER_YEAR = 52.0
_TIMEFRAME_RE = re.compile(
    r"^\s*([0-9]*\.?[0-9]+)?\s*"
    r"(minutes?|mins?|m|hours?|hrs?|h|days?|d|weeks?|wks?|w)\s*$"
)


def periods_per_year_for_timeframe(
    timeframe: Optional[str], minutes_per_session: float = _MINUTES_PER_SESSION,
) -> float:
    """Return the number of bars in a trading year for ``timeframe``.

    By default bar counts assume the 6.5-hour US equity session, so e.g. a
    ``"5 minutes"`` bar yields ``78 * 252 = 19656`` periods per year. Hourly
    bars use 6.5 bars/session, daily bars 252/year and weekly bars 52/year.
    Unrecognised formats fall back to 252 (daily).
    """
    text = str(timeframe or "").strip().lower()
    if not text:
        return _TRADING_DAYS_PER_YEAR
    match = _TIMEFRAME_RE.match(text)
    if not match:
        return _TRADING_DAYS_PER_YEAR
    amount = float(match.group(1) or 1.0)
    if amount <= 0:
        return _TRADING_DAYS_PER_YEAR
    unit = match.group(2)
    if unit.startswith("w"):
        return _TRADING_WEEKS_PER_YEAR / amount
    if unit.startswith("d"):
        return _TRADING_DAYS_PER_YEAR / amount
    minutes = amount * (60.0 if unit.startswith("h") else 1.0)
    return (minutes_per_session / minutes) * _TRADING_DAYS_PER_YEAR


def parse_bar_time(value: Any) -> Optional[datetime]:
    """Parse an ISO-8601 or Unix epoch timestamp to aware UTC.

    Numeric epochs are accepted in seconds, milliseconds, microseconds, or
    nanoseconds. Invalid, non-finite, and out-of-range values return None.
    """
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, (int, float)):
        timestamp = float(value)
        if not math.isfinite(timestamp):
            return None
        magnitude = abs(timestamp)
        if magnitude >= 1e17:  # nanoseconds
            timestamp /= 1e9
        elif magnitude >= 1e14:  # microseconds
            timestamp /= 1e6
        elif magnitude >= 1e11:  # milliseconds (e.g. CCXT OHLCV)
            timestamp /= 1e3
        try:
            moment = datetime.fromtimestamp(timestamp, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            moment = datetime.fromisoformat(text)
        except ValueError:
            # Numeric epochs often arrive as strings (JSON/CSV rows). Only
            # tried when ISO parsing fails, so real dates are never mistaken
            # for numbers.
            try:
                return parse_bar_time(float(text))
            except (TypeError, ValueError, OverflowError, OSError):
                return None
    else:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def swap_nights(
    entry_time: Optional[datetime],
    exit_time: Optional[datetime],
    rollover_weekday: int = 2,
) -> int:
    """Billable overnight swaps between entry and exit.

    Counts one swap per weekday rollover crossed; the rollover *out of*
    ``rollover_weekday`` (Python Mon=0, default Wednesday) counts triple.
    Weekend dates in between are skipped (the Wednesday triple already
    covers the weekend for most gold brokers).
    """
    if entry_time is None or exit_time is None or exit_time <= entry_time:
        return 0
    nights = 0
    day = entry_time.date() + timedelta(days=1)
    while day <= exit_time.date():
        if day.weekday() < 5:
            previous = day - timedelta(days=1)
            nights += 3 if previous.weekday() == rollover_weekday else 1
        day += timedelta(days=1)
    return nights


def _parse_hhmm(value: Any, default_hour: int, default_minute: int):
    from datetime import time as _time

    try:
        hour_text, minute_text = str(value or "").strip().split(":")[:2]
        return _time(int(hour_text), int(minute_text))
    except Exception:  # noqa: BLE001
        return _time(default_hour, default_minute)


@dataclass
class BacktestConfig:
    """Configuration for a backtest run."""

    initial_capital: float = 100_000.0
    commission_per_trade: float = 0.0          # flat fee per fill
    commission_pct: float = 0.0                # fraction of notional per fill
    # Per-lot commission override (USD per lot per fill); ``None`` uses the
    # instrument spec's ``commission_per_lot``.
    commission_per_lot: Optional[float] = None
    slippage_pct: float = 0.0005               # 0.05% conservative slippage
    # Half-spread as a fraction of price: buys pay +spread_pct over the bid
    # bar price and sells pay -spread_pct, so a round trip pays the full
    # spread (2 * spread_pct) plus slippage on both sides.
    spread_pct: float = 0.0002
    # Full spread in price units (e.g. 0.25 USD on gold). When set it replaces
    # ``spread_pct``: brokers quote gold's spread in money, so a percentage
    # fixed at one price misstates it once the price has moved.
    spread_usd: Optional[float] = None
    # Swap overrides (signed USD per contract per night);
    # ``None`` uses the instrument spec. Rollover weekday is Python
    # Mon=0..Sun=6; ``None`` uses the instrument spec.
    swap_long_per_lot: Optional[float] = None
    swap_short_per_lot: Optional[float] = None
    swap_rollover_weekday: Optional[int] = None
    # Bars per year for annualised metrics. ``None`` derives it from the
    # configured timeframe (see ``periods_per_year_for_timeframe``).
    periods_per_year: Optional[float] = None
    max_concurrent_positions: Optional[int] = None  # override settings
    stop_loss_pct: Optional[float] = None      # override signal stop
    take_profit_pct: Optional[float] = None    # override signal take-profit
    # Long+short trading with flip-on-opposite-cross. False reproduces the
    # original long-only baseline (sell = exit a long only).
    allow_short: bool = True
    # USD high-impact events calendar (``UsdEventCalendar``) or ``None``.
    events: Any = None
    # Refuse entries whose round-trip spread exceeds this fraction.
    # 0 disables; falls back to ``Settings.max_spread_pct`` when set.
    max_spread_pct: float = 0.0
    # Cash margin required per unit of short notional (1.0 = fully funded).
    short_margin_pct: float = 1.0


@dataclass
class BacktestTrade:
    """A completed (round-trip) trade."""

    symbol: str
    side: str
    entry_price: float
    exit_price: float
    quantity: float
    realised_pl: float
    entry_index: int
    exit_index: int
    entry_bar: Dict[str, Any] = field(default_factory=dict)
    exit_bar: Dict[str, Any] = field(default_factory=dict)
    exit_reason: str = ""
    entry_commission: float = 0.0
    exit_commission: float = 0.0
    swap_pl: float = 0.0
    # ISO timestamps of the entry and exit bars, for daily aggregation.
    entry_time: str = ""
    exit_time: str = ""
    # Market regime at entry (state + direction), for per-regime attribution.
    regime_state: str = ""
    regime_direction: str = ""
    # Signal-quality score at entry (None when not scored), for attribution.
    quality_score: Optional[float] = None

    @property
    def pnl(self) -> float:
        """Return the net realised profit/loss after all costs."""
        return self.realised_pl

    @property
    def is_win(self) -> bool:
        """Return True when the trade made money after all costs."""
        return self.realised_pl > 0

    def to_dict(self) -> Dict[str, Any]:
        """Return the trade as a plain dictionary."""
        return {
            "symbol": self.symbol,
            "side": self.side,
            "entry_price": self.entry_price,
            "exit_price": self.exit_price,
            "quantity": self.quantity,
            "realized_pl": self.realised_pl,
            "pnl": self.realised_pl,
            "entry_index": self.entry_index,
            "exit_index": self.exit_index,
            "exit_reason": self.exit_reason,
            "entry_commission": self.entry_commission,
            "exit_commission": self.exit_commission,
            "swap_pl": self.swap_pl,
            "entry_time": self.entry_time,
            "exit_time": self.exit_time,
            "regime_state": self.regime_state,
            "regime_direction": self.regime_direction,
            "quality_score": self.quality_score,
        }


@dataclass
class BacktestResult:
    """Outcome of a backtest run."""

    config: BacktestConfig
    equity_curve: List[Dict[str, Any]] = field(default_factory=list)  # per bar
    trades: List[BacktestTrade] = field(default_factory=list)
    signals_generated: int = 0
    signals_approved: int = 0
    signals_rejected: int = 0
    signals_ignored: int = 0  # sells while flat (long-only) / already positioned
    orders_submitted: int = 0
    orders_filled: int = 0
    # Entries the daily performance rules refused (profit target reached,
    # trade cap, consecutive-loss cooldown) — a subset of signals_rejected.
    entries_blocked_by_daily_rules: int = 0
    periods_per_year: float = _TRADING_DAYS_PER_YEAR
    metrics: Dict[str, float] = field(default_factory=dict)
    total_bars: int = 0
    bars_with_open_position: int = 0
    entries_blocked_by_filter: int = 0

    @property
    def final_equity(self) -> float:
        """Return the final marked equity (initial capital when empty)."""
        return (
            self.equity_curve[-1]["equity"]
            if self.equity_curve
            else self.config.initial_capital
        )

    @property
    def total_return(self) -> float:
        """Return the total return as a fraction of initial capital."""
        if self.config.initial_capital <= 0:
            return 0.0
        return self.final_equity / self.config.initial_capital - 1.0

    @property
    def exposure(self) -> float:
        """Fraction of bars that ended with an open position."""
        if self.total_bars <= 0:
            return 0.0
        return self.bars_with_open_position / self.total_bars


class BacktestEngine:
    """Simulates the trading loop over historical bars.

    Parameters
    ----------
    config:
        Execution parameters (capital, costs, slippage).
    settings:
        Optional :class:`Settings` for risk-control defaults and the
        session/news entry filters.
    clock:
        Optional callable returning the current time (unused by backtest but
        kept for interface symmetry).
    instruments:
        Returns the contract specification for a symbol. Without it one unit
        is worth its price (shares).

    """

    def __init__(
        self,
        config: Optional[BacktestConfig] = None,
        settings: Optional[Settings] = None,
        clock=None,
        instruments: Optional[Callable[[str], InstrumentSpec]] = None,
    ) -> None:
        self._instruments = instruments
        self.config = config or BacktestConfig()
        self.settings = settings
        self._clock = clock
        self._instrument_cache: Dict[str, InstrumentSpec] = {}

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------
    def run(
        self,
        bars: Dict[str, List[Dict[str, Any]]],
        strategy: Any,
        risk_engine: Any,
        *,
        higher_timeframe_bars: Optional[Dict[str, List[Dict[str, Any]]]] = None,
        warmup_bars: Optional[Dict[str, List[Dict[str, Any]]]] = None,
        supervisor: Optional[Any] = None,
    ) -> BacktestResult:
        """Run the backtest.

        ``bars`` maps symbol -> list of validated bar dicts (oldest-first).
        Each bar must have ``timestamp``, ``open``, ``high``, ``low``, ``close``,
        ``volume``. ``higher_timeframe_bars`` optionally supplies closed
        H1/H4 bars per symbol for strategies with a trend filter; only bars
        that have closed by the current bar are handed to the strategy.

        Returns a :class:`BacktestResult` with the equity curve, trades and
        metrics. Never raises — failures are recorded as errors.

        ``supervisor`` optionally enables the live Trade Supervisor's exit
        management (early-exit of losers, breakeven, trailing stop) in the
        simulation. It is evaluated on each bar's close after the
        protective stop/target checks, mirroring an engine pass that sees
        the closed bar; exits fill at that close with normal costs. When
        omitted, exits are only the bracket stop/target and signals, like
        the original baseline.
        """
        config = self.config
        result = BacktestResult(config=config)
        periods_per_year = config.periods_per_year
        if periods_per_year is None:
            periods_per_year = periods_per_year_for_timeframe(
                getattr(self.settings, "indicator_timeframe", None)
                if self.settings is not None
                else None
            )
        result.periods_per_year = float(periods_per_year)
        periods_per_year = result.periods_per_year

        # Normalise and sort bars per symbol (oldest-first).
        symbol_bars: Dict[str, List[Dict[str, Any]]] = {}
        for symbol, symbol_bar_list in (bars or {}).items():
            valid = [
                b for b in (symbol_bar_list or [])
                if self._valid_bar(b)
            ]
            valid.sort(key=lambda b: str(b.get("timestamp", "")))
            if valid:
                symbol_bars[str(symbol).upper()] = valid

        if not symbol_bars:
            logger.warning("Backtest received no usable bars")
            result.metrics = summary_metrics([], [], periods_per_year)
            return result

        max_len = max(len(v) for v in symbol_bars.values())
        result.total_bars = max_len
        lookback = int(getattr(self.settings, "indicator_lookback", 0) or max_len)
        # Warm-up data is context only. Keep bars strictly earlier than each
        # symbol's first test bar to prevent look-ahead leakage.
        symbol_warmup: Dict[str, List[Dict[str, Any]]] = {}
        for symbol, raw_bars in (warmup_bars or {}).items():
            key = str(symbol).upper()
            test_series = symbol_bars.get(key) or []
            first_test_time = (
                parse_bar_time(test_series[0].get("timestamp"))
                if test_series else None
            )
            if first_test_time is None:
                continue
            valid = []
            for bar in raw_bars or []:
                if not self._valid_bar(bar):
                    continue
                moment = parse_bar_time(bar.get("timestamp"))
                if moment is not None and moment < first_test_time:
                    valid.append(bar)
            valid.sort(key=lambda b: str(b.get("timestamp", "")))
            if valid:
                symbol_warmup[key] = valid[-lookback:]
        max_concurrent = config.max_concurrent_positions
        if max_concurrent is None:
            max_concurrent = getattr(
                self.settings, "max_concurrent_positions", None,
            )

        allow_short = bool(getattr(self.settings, "allow_short", config.allow_short)) \
            if self.settings is not None else config.allow_short
        # An explicit config False (baseline runs) always wins over settings.
        allow_short = config.allow_short and allow_short if self.settings is not None \
            else config.allow_short

        self._active_risk = risk_engine
        self._active_supervisor = supervisor
        # Simulated clock for the risk engine's daily-loss rollover.
        sim_now: List[Optional[datetime]] = [None]
        set_clock = getattr(risk_engine, "set_clock", None)
        if callable(set_clock):
            set_clock(lambda: sim_now[0] or datetime.now(timezone.utc))

        cash = config.initial_capital
        positions: Dict[str, Dict[str, Any]] = {}
        pending: List[Dict[str, Any]] = []  # signal actions filling next open
        equity_curve: List[Dict[str, Any]] = []

        for i in range(max_len):
            current: Dict[str, Dict[str, Any]] = {}
            for symbol, sb in symbol_bars.items():
                if i < len(sb):
                    current[symbol] = sb[i]
            sim_now[0] = parse_bar_time(
                self._current_timestamp(current)
            ) or sim_now[0]

            # 1. Fill actions queued at the previous close, at this open.
            if pending:
                still_pending: List[Dict[str, Any]] = []
                for action in pending:
                    symbol = action["symbol"]
                    current_bar = current.get(symbol)
                    if current_bar is None:
                        still_pending.append(action)
                        continue
                    cash = self._execute_action(
                        action, result, positions, current_bar, i, cash,
                        allow_short=allow_short,
                        max_concurrent=max_concurrent,
                    )
                pending = still_pending

            # 2. Stop-loss / take-profit on this bar, before any signal
            #    generated from this bar's close can exit the position.
            #    A stop the supervisor tightened on an earlier close
            #    (breakeven/trailing) is live on the exchange too, so it is
            #    checked intrabar ahead of the original bracket levels.
            supervisor_stops = (
                self._supervisor_stops(supervisor)
                if supervisor is not None else {}
            )
            for symbol in list(positions):
                pos = positions.get(symbol)
                current_bar = current.get(symbol)
                if pos is None or current_bar is None:
                    continue
                fill = self._supervisor_stop_exit(
                    supervisor_stops, pos, current_bar, symbol,
                )
                if fill is None:
                    fill = self._protective_exit(pos, current_bar)
                if fill is None:
                    continue
                exit_price, reason = fill
                cash = self._close_position(
                    result, positions, symbol, exit_price, i, current_bar, cash,
                    reason=reason,
                )
                self._drop_supervisor(symbol)
                self._record_daily_loss(
                    risk_engine, result, cash, positions, current,
                )

            # 2b. Trade Supervisor exit management on this bar's close
            #     (optional parity with the live engine; exits never blocked).
            if supervisor is not None and positions:
                cash = self._supervise(
                    supervisor, result, positions, risk_engine, current, i,
                    cash,
                )

            # 3. Mark-to-market equity at this bar's close.
            port_value = self._position_value(positions, current)
            if positions:
                result.bars_with_open_position += 1
            equity_curve.append({
                "index": i,
                "timestamp": self._current_timestamp(current),
                "cash": cash,
                "positions_value": port_value,
                "equity": cash + port_value,
            })

            # 4. Strategy -> signals from bars up to this close (closed bars
            #    only; fills happen at the next bar's open).
            history: Dict[str, List[Dict[str, Any]]] = {}
            for symbol, sb in symbol_bars.items():
                prefix = symbol_warmup.get(symbol, [])
                combined = prefix + sb[:i + 1]
                history[symbol] = combined[-lookback:]
                if (
                    higher_timeframe_bars is not None
                    and strategy is not None
                    and hasattr(strategy, "set_higher_timeframe_bars")
                ):
                    now_ts = parse_bar_time(sb[i].get("timestamp")) if i < len(sb) else None
                    htf = higher_timeframe_bars.get(symbol) or []
                    closed_htf = [
                        b for b in htf
                        if now_ts is None
                        or (parse_bar_time(b.get("timestamp")) or now_ts) <= now_ts
                    ]
                    strategy.set_higher_timeframe_bars(symbol, closed_htf)

            signals: List[Dict[str, Any]] = []
            if strategy is not None:
                try:
                    signals = strategy.generate_signals(history) or []
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Strategy failed at bar %d: %s", i, exc)
            result.signals_generated += len(signals)

            account = {
                "equity": cash + port_value,
                "cash": cash,
                "status": "active",
                "account_blocked": False,
                "trading_blocked": False,
            }
            for signal in signals:
                pending.extend(self._queue_signal(
                    signal, result, risk_engine, account,
                    positions, allow_short=allow_short,
                ))

        # Close any remaining open positions at the last available close.
        last_bar: Dict[str, Dict[str, Any]] = {}
        for symbol, sb in symbol_bars.items():
            if sb:
                last_bar[symbol] = sb[-1]
        for symbol in list(positions):
            pos = positions[symbol]
            final_bar = last_bar.get(symbol)
            if final_bar is None:
                continue
            base = float(final_bar.get("close", pos["entry_price"]))
            exit_price = self._protective_fill(
                base, "sell" if pos["side"] == "buy" else "buy",
            )
            cash = self._close_position(
                result, positions, symbol, exit_price, max_len - 1, final_bar, cash,
                reason="end_of_data",
            )
            self._drop_supervisor(symbol)
            self._record_daily_loss(
                risk_engine, result, cash, positions, last_bar,
            )
            equity_curve.append({
                "index": max_len,
                "timestamp": self._current_timestamp(last_bar),
                "cash": cash,
                "positions_value": 0.0,
                "equity": cash,
            })

        result.equity_curve = equity_curve
        result.trades = [t for t in result.trades]
        trade_dicts = [t.to_dict() for t in result.trades]
        result.metrics = summary_metrics(
            [e["equity"] for e in equity_curve],
            trade_dicts,
            periods_per_year,
        )
        # Daily consistency and streaks: the headline KPIs for a system
        # judged on daily net P&L rather than trade count.
        result.metrics.update(daily_performance_metrics(trade_dicts))
        result.metrics.update(streak_metrics(trade_dicts))
        return result

    # ------------------------------------------------------------------
    # Signal queueing (generation-time risk approval, next-open fills)
    # ------------------------------------------------------------------
    def _queue_signal(
        self,
        signal: Dict[str, Any],
        result: BacktestResult,
        risk_engine: Any,
        account: Dict[str, Any],
        positions: Dict[str, Dict[str, Any]],
        *,
        allow_short: bool,
    ) -> List[Dict[str, Any]]:
        """Return pending actions for one signal (usually 0 or 1)."""
        side = str(signal.get("side", "buy")).strip().lower()
        symbol = str(signal.get("symbol", "")).upper()
        if not symbol or side not in {"buy", "sell"}:
            return []
        pos = positions.get(symbol)
        pos_side = pos["side"] if pos else None  # "buy" long, "sell" short
        signal_dir = "buy" if side == "buy" else "sell"

        def _exit_action(kind: str) -> Dict[str, Any]:
            return {
                "symbol": symbol, "side": side, "kind": kind,
                "decision": {}, "signal": signal,
            }

        # Already positioned in the signal's direction: nothing to do.
        if pos_side is not None and pos_side == signal_dir:
            result.signals_ignored += 1
            return []

        if signal.get("exit_only"):
            # Trend filter refused the entry; the exit is still honoured.
            if pos is None:
                result.signals_ignored += 1
                return []
            return [_exit_action("exit")]

        opens_new = pos is None or pos_side != signal_dir
        if side == "sell" and not allow_short and pos is None:
            # Long-only baseline: a sell while flat is ignored.
            result.signals_ignored += 1
            return []

        # Assess entries through the risk engine. When a flip would first
        # close the opposite position, assess against a flat book for this
        # symbol — exactly like the live engine after the closing fill.
        assess_positions = [
            p for sym, p in positions.items() if sym != symbol
        ] if pos is not None else list(positions.values())
        # Same-direction positions still block via the real book.
        if pos_side is not None and pos_side == signal_dir:
            assess_positions = list(positions.values())
        if opens_new:
            try:
                decision = risk_engine.assess(signal, account, assess_positions)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Risk assessment failed: %s", exc)
                result.signals_rejected += 1
                decision = {"approved": False}
            if decision.get("approved"):
                result.signals_approved += 1
                kind = "flip" if pos is not None else "entry"
                return [{
                    "symbol": symbol, "side": side, "kind": kind,
                    "decision": decision, "signal": signal,
                }]
            result.signals_rejected += 1
            if any(
                rule.get("name") == "daily_performance" and not rule.get("passed")
                for rule in decision.get("rules") or ()
            ):
                result.entries_blocked_by_daily_rules += 1
            if pos is not None:
                # Rejected flip: the exit still happens (no approval needed
                # to close), mirroring the live engine.
                result.signals_approved += 1
                return [_exit_action("exit")]
            return []
        return [_exit_action("exit")]

    def _execute_action(
        self,
        action: Dict[str, Any],
        result: BacktestResult,
        positions: Dict[str, Dict[str, Any]],
        bar: Dict[str, Any],
        index: int,
        cash: float,
        *,
        allow_short: bool,
        max_concurrent: Optional[int],
    ) -> float:
        """Fill one queued action at ``bar``'s open; return new cash."""
        config = self.config
        symbol = action["symbol"]
        side = action["side"]
        kind = action["kind"]
        pos = positions.get(symbol)
        signal_dir = "buy" if side == "buy" else "sell"

        # Close an opposite position first (exit-only or flip).
        if pos is not None and pos["side"] != signal_dir:
            exit_is_buy = pos["side"] == "sell"  # buying back a short
            exit_price = self._market_fill_price(bar, "buy" if exit_is_buy else "sell")
            if exit_price is None:
                return cash
            cash = self._close_position(
                result, positions, symbol, exit_price, index, bar, cash,
                reason=f"{side}_signal",
            )
            self._drop_supervisor(symbol)
            self._record_daily_loss(getattr(self, '_active_risk', None), result, cash, positions, {symbol: bar}, bar=bar)
            pos = None
            if kind != "exit" and result.trades[-1].realised_pl < 0:
                # The loss just taken uses up daily budget: size the new
                # side again, as the live engine does after its close.
                action = self._resized(action, result, positions, bar, cash)
                kind = action["kind"]
        if kind == "exit" or pos is not None:
            return cash
        if side == "sell" and not allow_short:
            return cash

        # New entry: entry filters and concurrency are judged at the fill.
        if max_concurrent is not None and len(positions) >= int(max_concurrent):
            result.entries_blocked_by_filter += 1
            return cash
        if self._entry_filter_blocks(bar):
            result.entries_blocked_by_filter += 1
            logger.info(
                "Backtest %s entry blocked by filter at %s",
                symbol, bar.get("timestamp"),
            )
            return cash

        decision = action.get("decision") or {}
        signal = action.get("signal") or {}
        metadata = signal.get("metadata") or {}
        regime = metadata.get("regime") or {}
        qty = float(decision.get("qty") or signal.get("quantity") or 0)
        if qty <= 0:
            return cash
        fill_price = self._market_fill_price(bar, signal_dir)
        if fill_price is None:
            return cash
        spec = self._spec(symbol)
        entry_commission = self.commission_for(
            fill_price, qty, spec.value_per_lot, per_lot=spec.commission_per_lot,
        ) + float(getattr(spec, "commission_per_fill", 0.0) or 0.0)
        notional = qty * fill_price * spec.value_per_lot
        if signal_dir == "buy":
            if cash + 1e-9 < notional + entry_commission:
                return cash  # not enough cash for a fully funded long
        else:
            equity_now = cash + self._position_value(positions, {symbol: bar})
            if equity_now + 1e-9 < notional * config.short_margin_pct:
                return cash
        result.orders_submitted += 1
        result.orders_filled += 1
        # Daily performance: count the filled entry toward today's trade
        # cap (simulated time keeps the day rollover in sync).
        note_entry = getattr(self._active_risk, "note_entry", None)
        if callable(note_entry):
            try:
                note_entry(when=parse_bar_time(bar.get("timestamp")))
            except Exception:  # noqa: BLE001
                pass
        positions[symbol] = {
            "symbol": symbol,
            "side": signal_dir,
            "quantity": qty,
            "qty": qty,
            "point_value": spec.value_per_lot,
            "entry_price": fill_price,
            "stop_price": decision.get("stop_price"),
            "limit_price": decision.get("limit_price"),
            "entry_index": index,
            "entry_bar": dict(bar),
            "entry_time": bar.get("timestamp"),
            "entry_commission": entry_commission,
            "swap_long": self._swap_value(spec, "long"),
            "swap_short": self._swap_value(spec, "short"),
            "swap_rollover_weekday": self._rollover_weekday(spec),
            "commission_per_lot": spec.commission_per_lot,
            "commission_per_fill": float(getattr(spec, "commission_per_fill", 0.0) or 0.0),
            "regime_state": str(regime.get("state") or ""),
            "regime_direction": str(regime.get("direction") or ""),
            "quality_score": (
                float(metadata["quality_score"])
                if isinstance(metadata.get("quality_score"), (int, float))
                else None
            ),
        }
        note_supervisor = getattr(self._active_supervisor, "note_entry", None)
        if callable(note_supervisor):
            try:
                note_supervisor(symbol, decision.get("stop_price"))
            except Exception as exc:  # noqa: BLE001 - never break the fill
                logger.warning("Supervisor note_entry failed for %s: %s", symbol, exc)
        if signal_dir == "buy":
            cash -= notional + entry_commission
        else:
            cash += notional - entry_commission
        logger.info(
            "Backtest %s %s entry @ %.4f qty=%.4f comm=%.2f",
            symbol, signal_dir, fill_price, qty, entry_commission,
        )
        return cash

    def _resized(
        self,
        action: Dict[str, Any],
        result: BacktestResult,
        positions: Dict[str, Dict[str, Any]],
        bar: Dict[str, Any],
        cash: float,
    ) -> Dict[str, Any]:
        """Re-assess a flip's entry after its losing exit was recorded."""
        equity = cash + self._position_value(positions, {action["symbol"]: bar})
        account = {
            "equity": equity, "cash": cash, "status": "active",
            "account_blocked": False, "trading_blocked": False,
        }
        try:
            decision = self._active_risk.assess(
                action["signal"], account, list(positions.values()),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Risk assessment failed: %s", exc)
            decision = {"approved": False}
        if decision.get("approved"):
            return {**action, "decision": decision}
        result.signals_rejected += 1
        return {**action, "kind": "exit"}

    def _drop_supervisor(self, symbol: str) -> None:
        """Forget a closed position in the active supervisor, if any."""
        supervisor = getattr(self, "_active_supervisor", None)
        drop = getattr(supervisor, "drop", None)
        if not callable(drop):
            return
        try:
            drop(symbol)
        except Exception as exc:  # noqa: BLE001 - supervisor state is advisory
            logger.warning("Supervisor drop failed for %s: %s", symbol, exc)

    def _supervisor_stops(self, supervisor: Any) -> Dict[str, float]:
        """Return the supervisor's active stop levels, safely."""
        getter = getattr(supervisor, "protective_stop_levels", None)
        if not callable(getter):
            return {}
        try:
            raw = getter() or {}
            return {
                str(symbol).upper(): float(level)
                for symbol, level in raw.items()
                if _as_positive_float(level) is not None
            }
        except Exception as exc:  # noqa: BLE001 - supervisor state is advisory
            logger.warning("Supervisor stop levels unavailable: %s", exc)
            return {}

    def _supervisor_stop_exit(
        self,
        stops: Dict[str, float],
        pos: Dict[str, Any],
        bar: Dict[str, Any],
        symbol: str,
    ) -> Optional[tuple[float, str]]:
        """Return a fill when the supervisor's tightened stop was hit intrabar.

        Only stops strictly tighter than the position's original bracket stop
        are handled here; the original bracket is checked by
        :meth:`_protective_exit`. Fills at the stop price, or at the bar open
        on a gap through it, with normal spread and slippage.
        """
        stop = stops.get(symbol.upper())
        if stop is None or stop <= 0:
            return None
        bracket = pos.get("stop_price")
        try:
            bracket_value = float(bracket) if bracket is not None else None
        except (TypeError, ValueError):
            bracket_value = None
        try:
            high = float(bar.get("high", bar.get("close")) or 0)
            low = float(bar.get("low", bar.get("close")) or 0)
            open_price = float(bar.get("open", bar.get("close")) or 0)
        except (TypeError, ValueError):
            return None
        entry = float(pos.get("entry_price") or 0)
        if pos["side"] == "buy":
            if bracket_value is not None and stop <= bracket_value + 1e-12:
                return None
            if low > stop:
                return None
            base = open_price if open_price > 0 and open_price <= stop else stop
            reason = (
                "supervisor_trailing_stop" if entry > 0 and stop > entry
                else "supervisor_stop_loss"
            )
            return self._protective_fill(base, "sell"), reason
        if bracket_value is not None and stop >= bracket_value - 1e-12:
            return None
        if high < stop:
            return None
        base = open_price if open_price > 0 and open_price >= stop else stop
        reason = (
            "supervisor_trailing_stop" if entry > 0 and stop < entry
            else "supervisor_stop_loss"
        )
        return self._protective_fill(base, "buy"), reason

    def _supervise(
        self,
        supervisor: Any,
        result: BacktestResult,
        positions: Dict[str, Dict[str, Any]],
        risk_engine: Any,
        current: Dict[str, Dict[str, Any]],
        index: int,
        cash: float,
    ) -> float:
        """Apply the live supervisor's exit decisions at this bar's close.

        Positions are marked at the bar close (the newest closed price an
        engine pass sees). Early-exit and close-triggered exits fill at that
        close with normal slippage and spread, after the bracket stop/target
        and any tightened supervisor stop have already had their chance
        intrabar. Stops set here are checked intrabar from the next bar on,
        mirroring the exchange-side stop synchronization of the live engine.
        """
        snapshot: List[Dict[str, Any]] = []
        for symbol, pos in positions.items():
            bar = current.get(symbol)
            mark = _as_positive_float(bar.get("close")) if bar else None
            snapshot.append({
                "symbol": symbol,
                "side": "long" if pos["side"] == "buy" else "short",
                "qty": float(pos["quantity"]),
                "entry_price": float(pos["entry_price"]),
                "mark_price": mark or float(pos["entry_price"]),
            })
        marked_bars = {sym: [bar] for sym, bar in current.items() if bar}
        try:
            actions = supervisor.update(snapshot, marked_bars) or []
        except Exception as exc:  # noqa: BLE001 - simulation must continue
            logger.warning("Supervisor update failed at bar %d: %s", index, exc)
            return cash
        for action in actions:
            symbol = str(getattr(action, "symbol", "") or "").upper()
            exit_pos = positions.get(symbol)
            exit_bar = current.get(symbol)
            if exit_pos is None or exit_bar is None:
                continue
            base = _as_positive_float(getattr(action, "current_price", None)) \
                or _as_positive_float(exit_bar.get("close"))
            if base is None:
                continue
            exit_price = self._protective_fill(
                base, "sell" if exit_pos["side"] == "buy" else "buy",
            )
            reason = getattr(action, "reason", "exit") or "exit"
            cash = self._close_position(
                result, positions, symbol, exit_price, index, exit_bar, cash,
                reason=f"supervisor_{reason}",
            )
            self._drop_supervisor(symbol)
            self._record_daily_loss(
                risk_engine, result, cash, positions, current,
            )
        return cash

    def _entry_filter_blocks(self, bar: Dict[str, Any]) -> bool:
        """Return True when news/spread/rollover/weekend filters block an entry."""
        config = self.config
        events = config.events
        moment = parse_bar_time(bar.get("timestamp"))
        if events is not None and moment is not None and events.in_blackout(moment):
            return True
        # Spread: per-bar spread when present, else the constant assumption.
        max_spread = config.max_spread_pct or float(
            getattr(self.settings, "max_spread_pct", 0.0) or 0.0
        )
        if max_spread > 0:
            bar_spread = bar.get("spread")
            close = _as_positive_float(bar.get("close"))
            if bar_spread is not None and close:
                try:
                    if float(bar_spread) / close > max_spread:
                        return True
                except (TypeError, ValueError):
                    pass
            elif 2.0 * self._half_spread(close or 0.0) > max_spread:
                return True
        settings = self.settings
        if settings is None or not getattr(settings, "time_filter_enabled", True):
            return False
        if moment is None:
            return False
        tz_name = str(getattr(settings, "market_timezone", "UTC") or "UTC")
        try:
            tz: Any = ZoneInfo(tz_name)
        except Exception:  # noqa: BLE001
            tz = timezone.utc
        local = moment.astimezone(tz)
        return not is_entry_session_open(
            local,
            friday_cutoff=_parse_hhmm(getattr(settings, "friday_no_entry_time", "17:00"), 17, 0),
            rollover=_parse_hhmm(getattr(settings, "rollover_time", "17:00"), 17, 0),
            blackout_minutes=int(getattr(settings, "rollover_blackout_minutes", 0) or 0),
        )

    def _record_daily_loss(
        self,
        risk_engine: Any,
        result: BacktestResult,
        cash: float,
        positions: Dict[str, Dict[str, Any]],
        current: Dict[str, Dict[str, Any]],
        bar: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Feed the just-closed trade's result to the risk engine.

        Profits **and** losses are recorded on simulated time when the
        engine supports ``record_trade_result`` (daily performance state:
        profit target, trade streaks); losses also use the daily loss
        budget there, exactly as ``record_loss`` did. Engines that only
        implement ``record_loss`` keep receiving losses only.
        """
        if not result.trades:
            return
        trade = result.trades[-1]
        equity = cash + self._position_value(positions, current)
        when = parse_bar_time((bar or {}).get("timestamp")) if bar else None
        if when is None and trade.exit_bar:
            when = parse_bar_time(trade.exit_bar.get("timestamp"))
        ref = (
            f"bt:{trade.symbol}:{trade.entry_index}:{trade.exit_index}:"
            f"{len(result.trades)}"
        )
        result_recorder = getattr(risk_engine, "record_trade_result", None)
        if callable(result_recorder):
            try:
                try:
                    result_recorder(
                        trade.realised_pl, when=when, ref=ref, equity=equity,
                    )
                except TypeError:
                    # Older signature without ``equity``.
                    result_recorder(trade.realised_pl, when=when, ref=ref)
            except Exception:  # noqa: BLE001
                # The engine refused the result; never retry it through the
                # loss path (that would count it twice).
                pass
            return
        loss_recorder = getattr(risk_engine, "record_loss", None)
        if not callable(loss_recorder) or trade.realised_pl >= 0:
            return
        try:
            loss_recorder(-trade.realised_pl, when=when, ref=ref, equity=equity)
        except TypeError:
            try:
                loss_recorder(-trade.realised_pl, when=when, ref=ref)
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _valid_bar(bar: Any) -> bool:
        if not isinstance(bar, dict):
            return False
        try:
            float(bar.get("close", 0))
            float(bar.get("high", 0))
            float(bar.get("low", 0))
            float(bar.get("open", 0))
        except (TypeError, ValueError):
            return False
        return bool(bar.get("timestamp") or bar.get("symbol"))

    def _spec(self, symbol: str) -> InstrumentSpec:
        if symbol not in self._instrument_cache:
            spec = (
                self._instruments(symbol) if self._instruments else UNIT_INSTRUMENT
            )
            self._instrument_cache[symbol] = spec or UNIT_INSTRUMENT
        return self._instrument_cache[symbol]

    def _point_value(self, symbol: str) -> float:
        """Money made by one unit (share or lot) when the price rises by 1."""
        return self._spec(symbol).value_per_lot

    def _swap_value(self, spec: InstrumentSpec, side: str) -> float:
        config = self.config
        if side == "long":
            return config.swap_long_per_lot if config.swap_long_per_lot is not None \
                else spec.swap_long
        return config.swap_short_per_lot if config.swap_short_per_lot is not None \
            else spec.swap_short

    def _rollover_weekday(self, spec: InstrumentSpec) -> int:
        if self.config.swap_rollover_weekday is not None:
            return int(self.config.swap_rollover_weekday)
        return int(spec.swap_rollover_weekday)

    def commission_for(
        self, price: float, qty: float, point_value: float = 1.0,
        per_lot: float = 0.0,
    ) -> float:
        """Return the total commission for one fill (flat + % + per-lot)."""
        config = self.config
        notional = abs(price * qty * point_value)
        per_lot_fee = (
            config.commission_per_lot if config.commission_per_lot is not None
            else per_lot
        )
        return (
            config.commission_per_trade
            + config.commission_pct * notional
            + float(per_lot_fee or 0.0) * abs(qty)
        )

    def _market_fill_price(
        self, bar: Dict[str, Any], side: str, field_name: str = "open",
    ) -> Optional[float]:
        """Return an open-price fill with conservative slippage/spread.

        Buys fill higher and sells lower (bars are bid prices). Returns
        ``None`` when the bar has no usable price.
        """
        raw = bar.get(field_name)
        if raw is None:
            raw = bar.get("close")
        try:
            base = float(raw or 0)
        except (TypeError, ValueError):
            return None
        if base <= 0:
            return None
        return self._protective_fill(base, side)

    def _half_spread(self, base: float) -> float:
        """Half of the spread as a fraction of ``base``."""
        spread_usd = self.config.spread_usd
        if spread_usd is None:
            return self.config.spread_pct
        return spread_usd / 2.0 / base if base > 0 else 0.0

    def _protective_fill(self, base: float, exit_side: str) -> float:
        """Adjust a protective level/open for spread and slippage."""
        slippage = self.config.slippage_pct
        half_spread = self._half_spread(base)
        if exit_side == "buy":  # covering a short
            return base * (1.0 + slippage) * (1.0 + half_spread)
        return base * (1.0 - slippage) * (1.0 - half_spread)

    def _protective_exit(
        self, pos: Dict[str, Any], bar: Dict[str, Any],
    ) -> Optional[tuple[float, str]]:
        """Return ``(fill_price, reason)`` for a stop or take-profit hit.

        Fills at the protective price (adjusted for spread/slippage), or at
        the bar's open when the bar gaps through it. When both the stop and
        the target are touched in the same bar, the stop is assumed to fill
        first (conservative).
        """
        try:
            high = float(bar.get("high", bar.get("close")) or 0)
            low = float(bar.get("low", bar.get("close")) or 0)
            open_price = float(bar.get("open", bar.get("close")) or 0)
        except (TypeError, ValueError):
            return None
        stop = pos.get("stop_price")
        target = pos.get("limit_price")
        if pos["side"] == "buy":
            if stop is not None and low <= float(stop):
                gap = open_price > 0 and open_price <= float(stop)
                base = open_price if gap else float(stop)
                return self._protective_fill(base, "sell"), "stop_loss"
            if target is not None and high >= float(target):
                gap = open_price > 0 and open_price >= float(target)
                base = open_price if gap else float(target)
                return self._protective_fill(base, "sell"), "take_profit"
            return None
        # Short position.
        if stop is not None and high >= float(stop):
            gap = open_price > 0 and open_price >= float(stop)
            base = open_price if gap else float(stop)
            return self._protective_fill(base, "buy"), "stop_loss"
        if target is not None and low <= float(target):
            gap = open_price > 0 and open_price <= float(target)
            base = open_price if gap else float(target)
            return self._protective_fill(base, "buy"), "take_profit"
        return None

    def _close_position(
        self,
        result: BacktestResult,
        positions: Dict[str, Dict[str, Any]],
        symbol: str,
        exit_price: float,
        exit_index: int,
        bar: Dict[str, Any],
        cash: float,
        reason: str,
    ) -> float:
        """Close ``symbol``, record the trade and return the new cash balance."""
        pos = positions.pop(symbol, None)
        if pos is None:
            return cash
        qty = float(pos["quantity"])
        point_value = pos["point_value"]
        gross_pl = self._realised_pl(pos, exit_price)
        exit_commission = self.commission_for(
            exit_price, qty, point_value,
            per_lot=pos.get("commission_per_lot", 0.0),
        ) + float(pos.get("commission_per_fill", 0.0) or 0.0)
        entry_commission = float(pos.get("entry_commission", 0.0))
        nights = swap_nights(
            parse_bar_time(pos.get("entry_time")),
            parse_bar_time(bar.get("timestamp")) if bar else None,
            int(pos.get("swap_rollover_weekday", 2)),
        )
        swap_per_lot = (
            pos.get("swap_long", 0.0) if pos["side"] == "buy"
            else pos.get("swap_short", 0.0)
        )
        swap_pl = float(swap_per_lot or 0.0) * qty * nights
        net_pl = gross_pl - entry_commission - exit_commission + swap_pl
        result.trades.append(
            BacktestTrade(
                symbol=symbol,
                side=pos["side"],
                entry_price=pos["entry_price"],
                exit_price=exit_price,
                quantity=qty,
                realised_pl=net_pl,
                entry_index=pos["entry_index"],
                exit_index=exit_index,
                entry_bar=pos.get("entry_bar", {}),
                # Use the exited symbol's own bar, never the loop's last bar.
                exit_bar=dict(bar) if bar else {},
                exit_reason=reason,
                entry_commission=entry_commission,
                exit_commission=exit_commission,
                swap_pl=swap_pl,
                entry_time=str(pos.get("entry_time") or ""),
                exit_time=str(bar.get("timestamp") or "") if bar else "",
                regime_state=str(pos.get("regime_state") or ""),
                regime_direction=str(pos.get("regime_direction") or ""),
                quality_score=(
                    float(pos["quality_score"])
                    if pos.get("quality_score") is not None
                    else None
                ),
            )
        )
        result.orders_filled += 1
        direction = 1.0 if pos["side"] == "buy" else -1.0
        cash += direction * qty * exit_price * point_value \
            - exit_commission + swap_pl
        logger.info(
            "Backtest %s %s exit @ %.4f pl=%.2f reason=%s",
            symbol, pos["side"], exit_price, net_pl, reason,
        )
        return cash

    @staticmethod
    def _position_value(
        positions: Dict[str, Dict[str, Any]], current: Dict[str, Dict[str, Any]],
    ) -> float:
        total = 0.0
        for symbol, pos in positions.items():
            bar = current.get(symbol)
            price = (
                float(bar.get("close", pos["entry_price"]))
                if bar
                else pos["entry_price"]
            )
            qty = float(pos["quantity"])
            sign = 1.0 if pos["side"] == "buy" else -1.0
            total += sign * qty * price * pos["point_value"]
        return total

    def _realised_pl(self, pos: Dict[str, Any], exit_price: float) -> float:
        qty = float(pos["quantity"]) * pos["point_value"]
        entry = float(pos["entry_price"])
        if pos["side"] == "buy":
            return (exit_price - entry) * qty
        return (entry - exit_price) * qty

    @staticmethod
    def _current_timestamp(current: Dict[str, Dict[str, Any]]) -> Optional[str]:
        for bar in current.values():
            ts = bar.get("timestamp")
            if ts:
                return str(ts)
        return None


def _as_positive_float(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None
