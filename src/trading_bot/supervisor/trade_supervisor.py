"""Phase B: Trade Supervisor — active exit management for open trades.

Runs once per engine pass over the broker's open positions and decides which
positions to close *before* the next signal arrives. Three behaviours, in
priority order:

* **Early-exit losers** — a position that has lost ``early_exit_stop_fraction``
  of its planned risk is closed before the full stop, limiting damage.
* **Trailing winners** — once a trade is profitable beyond ``min_profit_r``,
  the stop is pulled up behind the peak (by ``trail_pct`` or ``trail_r``),
  locking in gains as the trade runs.
* **Let runners run** — there is *no* fixed take-profit enforced here; winners
  keep going until the software trail triggers or they close independently.

The supervisor reads positions + current price and returns :class:`ExitAction`
objects. The engine attempts a market close through its normal exit path.
These checks run only while the bot is operating; they are not exchange-side
stop orders and cannot guarantee an exit.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from trading_bot.logging_config import get_logger

logger = get_logger(__name__)


@dataclass
class ExitAction:
    """A decision to close one open position this pass."""

    symbol: str
    side: str  # the side of the *closing* order ("buy" to close a short)
    ticket: Optional[Any]
    reason: str  # "early_exit" | "trailing_stop" | "stop_loss"
    entry_price: float
    current_price: float
    qty: float
    pnl_pct: float
    state: Dict[str, Any] = field(default_factory=dict)


@dataclass
class _TrackedPosition:
    """In-memory state for one open position the supervisor is watching."""

    symbol: str
    side: str
    qty: float
    ticket: Optional[Any]
    entry_price: float
    initial_stop: float
    current_stop: float
    breakeven_done: bool = False
    peak_price: float = 0.0  # highest favorable price seen (long)
    trough_price: float = 0.0  # lowest favorable price seen (short)
    opened_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    reason: str = ""

    @property
    def risk_per_unit(self) -> float:
        """Absolute distance from entry to the initial stop."""
        return abs(self.entry_price - self.initial_stop)

    def favorable_extreme(self, current: float) -> float:
        """Track and return the best price seen so far for this side."""
        if self.side == "long":
            self.peak_price = max(self.peak_price, current)
            return self.peak_price
        self.trough_price = min(
            self.trough_price or current, current
        )
        return self.trough_price


class TradeSupervisor:
    """Active exit manager for open trades."""

    def __init__(
        self,
        *,
        early_exit_stop_fraction: float = 0.5,
        breakeven_r: float = 1.0,
        min_profit_r: float = 0.5,
        trail_pct: float = 0.005,
        trail_r: float = 0.0,
        default_stop_pct: float = 0.012,
        state_file: str = "",
    ) -> None:
        self.early_exit_stop_fraction = max(0.0, min(1.0, float(early_exit_stop_fraction)))
        self.breakeven_r = max(0.0, float(breakeven_r))
        self.min_profit_r = max(0.0, float(min_profit_r))
        self.trail_pct = max(0.0, float(trail_pct))
        self.trail_r = max(0.0, float(trail_r))
        self.default_stop_pct = max(0.0, float(default_stop_pct))
        self.state_file = str(state_file or "").strip()
        # symbol -> _TrackedPosition
        self._positions: Dict[str, _TrackedPosition] = {}
        # symbol -> planned entry stop, set when an entry is submitted and
        # consumed when the fill appears in the next update().
        self._pending_stops: Dict[str, float] = {}
        self._load_state()

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------
    def _load_state(self) -> None:
        """Restore tracked stops and pending entry stops after a restart."""
        if not self.state_file:
            return
        path = Path(self.state_file)
        if not path.is_file():
            return
        try:
            with path.open("r", encoding="utf-8") as handle:
                payload = json.load(handle)
            if not isinstance(payload, dict) or payload.get("version") != 1:
                raise ValueError("unsupported supervisor state version")
            pending = payload.get("pending_stops", {})
            tracked = payload.get("positions", {})
            if not isinstance(pending, dict) or not isinstance(tracked, dict):
                raise ValueError("invalid supervisor state structure")
            for symbol, stop in pending.items():
                value = float(stop)
                if symbol and math.isfinite(value) and value > 0:
                    self._pending_stops[str(symbol).upper()] = value
            for symbol, raw in tracked.items():
                if not isinstance(raw, dict):
                    continue
                side = str(raw.get("side", "")).lower()
                values = [float(raw.get(key, 0)) for key in (
                    "qty", "entry_price", "initial_stop", "current_stop",
                    "peak_price", "trough_price",
                )]
                qty, entry, initial, current, peak, trough = values
                if (not symbol or side not in {"long", "short"}
                        or not all(math.isfinite(v) for v in values)
                        or qty <= 0 or entry <= 0 or initial <= 0 or current <= 0):
                    continue
                self._positions[str(symbol).upper()] = _TrackedPosition(
                    symbol=str(symbol).upper(), side=side, qty=qty,
                    ticket=raw.get("ticket"), entry_price=entry,
                    initial_stop=initial, current_stop=current,
                    breakeven_done=bool(raw.get("breakeven_done", False)),
                    peak_price=peak, trough_price=trough,
                    opened_at=str(raw.get("opened_at") or ""),
                    reason=str(raw.get("reason") or ""),
                )
            logger.info(
                "supervisor: restored %d tracked positions and %d pending stops",
                len(self._positions), len(self._pending_stops),
            )
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            logger.warning("supervisor: could not restore state from %s: %s", path, exc)

    def _save_state(self) -> None:
        """Atomically persist the supervisor state; an empty path disables it."""
        if not self.state_file:
            return
        path = Path(self.state_file)
        temporary = path.with_name(path.name + ".tmp")
        positions = {}
        for symbol, pos in self._positions.items():
            ticket = pos.ticket if isinstance(pos.ticket, (str, int, float)) else None
            positions[symbol] = {
                "symbol": pos.symbol, "side": pos.side, "qty": pos.qty,
                "ticket": ticket, "entry_price": pos.entry_price,
                "initial_stop": pos.initial_stop, "current_stop": pos.current_stop,
                "breakeven_done": pos.breakeven_done,
                "peak_price": pos.peak_price, "trough_price": pos.trough_price,
                "opened_at": pos.opened_at, "reason": pos.reason,
            }
        payload = {
            "version": 1, "pending_stops": self._pending_stops,
            "positions": positions,
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with temporary.open("w", encoding="utf-8") as handle:
                json.dump(payload, handle, separators=(",", ":"), allow_nan=False)
            os.replace(temporary, path)
        except (OSError, TypeError, ValueError) as exc:
            logger.warning("supervisor: could not persist state to %s: %s", path, exc)
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    # ------------------------------------------------------------------
    # Entry hook
    # ------------------------------------------------------------------
    def note_entry(self, symbol: str, stop_price: Optional[float]) -> None:
        """Record the planned stop for a position about to open.

        The supervisor uses this as the initial stop when the position's fill
        shows up in :meth:`update`. Without it, it falls back to
        ``default_stop_pct``.
        """
        symbol = str(symbol).upper()
        if stop_price is not None:
            try:
                self._pending_stops[symbol] = float(stop_price)
                self._save_state()
            except (TypeError, ValueError):
                pass

    def protective_stop_levels(self) -> Dict[str, float]:
        """Return current supervisor stops for exchange-side synchronization."""
        return {
            symbol: float(position.current_stop)
            for symbol, position in self._positions.items()
            if math.isfinite(float(position.current_stop))
            and float(position.current_stop) > 0
        }

    # ------------------------------------------------------------------
    # Main pass
    # ------------------------------------------------------------------
    def update(
        self,
        positions: List[Dict[str, Any]],
        bars: Dict[str, List[Dict[str, Any]]],
    ) -> List[ExitAction]:
        """Evaluate open positions and return the exits to execute.

        ``positions`` are the broker's currently-open positions; ``bars`` is
        the engine's latest-bar map (used only to derive a current price when
        the broker position does not carry one).
        """
        open_symbols = {
            str(p.get("symbol", "")).upper()
            for p in (positions or [])
            if str(p.get("symbol", "")).upper()
        }
        actions: List[ExitAction] = []

        # 1. Reconcile: drop tracked positions the broker no longer reports.
        for symbol in list(self._positions):
            if symbol not in open_symbols:
                del self._positions[symbol]

        for position in positions or []:
            symbol = str(position.get("symbol", "")).upper()
            qty = float(position.get("qty") or position.get("quantity") or 0)
            if not symbol or qty <= 0:
                continue

            tracked = self._positions.get(symbol)
            broker_side = str(position.get("side", "long")).lower()
            broker_entry = _first_float(
                position, "entry_price", "avg_entry_price", "price_open"
            )
            # A symbol can be closed and reopened while the process was offline.
            # Never carry an old trade's trailing state into a new entry.
            if tracked is not None and (
                broker_side != tracked.side
                or (broker_entry > 0 and not math.isclose(
                    broker_entry, tracked.entry_price, rel_tol=1e-9, abs_tol=1e-8
                ))
            ):
                self._positions.pop(symbol, None)
                tracked = None
            if tracked is None:
                tracked = self._register(symbol, position)
            if tracked is None:
                continue

            current = _current_price(position, bars.get(symbol))
            if current <= 0:
                continue

            action = self._evaluate(tracked, current)
            if action is not None:
                actions.append(action)

        self._save_state()
        return actions

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _register(
        self, symbol: str, position: Dict[str, Any]
    ) -> Optional[_TrackedPosition]:
        side = str(position.get("side", "long")).lower()
        if side not in {"long", "short"}:
            side = "long"
        entry = _first_float(
            position, "entry_price", "avg_entry_price", "price_open"
        )
        if entry <= 0:
            logger.warning(
                "supervisor: cannot register %s: no entry price", symbol
            )
            return None
        qty = float(position.get("qty") or position.get("quantity") or 0)
        ticket = position.get("ticket")

        # Initial stop: pending entry stop if we noted it, else a default
        # distance below/above entry.
        pending = self._pending_stops.pop(symbol, None)
        if pending is not None and pending > 0:
            initial_stop = float(pending)
        else:
            if side == "long":
                initial_stop = entry * (1.0 - self.default_stop_pct)
            else:
                initial_stop = entry * (1.0 + self.default_stop_pct)

        # Seed the extreme so the first favorable move is captured.
        tracked = _TrackedPosition(
            symbol=symbol,
            side=side,
            qty=qty,
            ticket=ticket,
            entry_price=entry,
            initial_stop=initial_stop,
            current_stop=initial_stop,
            peak_price=entry if side == "long" else 0.0,
            trough_price=entry if side == "short" else 0.0,
        )
        self._positions[symbol] = tracked
        logger.info(
            "supervisor: watching %s %s entry=%.5f stop=%.5f",
            symbol, side, entry, initial_stop,
        )
        return tracked

    def _evaluate(
        self, pos: _TrackedPosition, current: float
    ) -> Optional[ExitAction]:
        risk = pos.risk_per_unit
        if risk <= 0:
            return None

        is_long = pos.side == "long"
        # Signed return in "R" units: +R is a profit of one full stop.
        if is_long:
            r_multiple = (current - pos.entry_price) / risk
        else:
            r_multiple = (pos.entry_price - current) / risk
        pnl_pct = (
            (current - pos.entry_price) / pos.entry_price
            if is_long
            else (pos.entry_price - current) / pos.entry_price
        )
        close_side = "sell" if is_long else "buy"

        # 1. Early-exit loser: loss has reached the early-exit fraction of
        #    the planned risk. Only applies while the trade is a loser, and
        #    0 disables the rule (otherwise a zero threshold would exit on
        #    the first tick in the red).
        if self.early_exit_stop_fraction > 0:
            early_exit_threshold = self.early_exit_stop_fraction * risk
            loss = -r_multiple * risk  # positive when losing
            if r_multiple < 0 and loss >= early_exit_threshold:
                return self._action(pos, close_side, current, "early_exit", r_multiple, pnl_pct)

        # 2. Breakeven: once profit reaches breakeven_r R, pull the stop to
        #    entry so the trade exits at worst breakeven.
        if (
            self.breakeven_r > 0
            and not pos.breakeven_done
            and r_multiple >= self.breakeven_r
        ):
            pos.breakeven_done = True
            pos.current_stop = pos.entry_price
            logger.info(
                "supervisor: %s %s breakeven stop @ %.5f (R=%.2f)",
                pos.symbol, pos.side, pos.entry_price, r_multiple,
            )

        # 3. Trailing winner: only after min_profit_r, pull the stop up behind
        #    the peak. "Let runners run" — no fixed profit target here.
        if r_multiple >= self.min_profit_r:
            extreme = pos.favorable_extreme(current)
            if self.trail_r > 0:
                trail_offset = self.trail_r * risk
            else:
                trail_offset = self.trail_pct * extreme
            if is_long:
                trail_stop = extreme - trail_offset
                pos.current_stop = max(pos.current_stop, trail_stop)
            else:
                trail_stop = extreme + trail_offset
                pos.current_stop = min(pos.current_stop, trail_stop)

        # 4. Stop hit: close at the (possibly trailed) stop.
        if is_long:
            hit = current <= pos.current_stop
        else:
            hit = current >= pos.current_stop
        if hit:
            reason = "trailing_stop" if r_multiple >= self.min_profit_r else "stop_loss"
            return self._action(pos, close_side, current, reason, r_multiple, pnl_pct)

        return None

    @staticmethod
    def _action(
        pos: _TrackedPosition,
        close_side: str,
        current: float,
        reason: str,
        r_multiple: float,
        pnl_pct: float,
    ) -> ExitAction:
        # Remove the position so it is not re-evaluated after the close is
        # submitted; the next update() reconcile will re-add it if the close
        # did not actually fill.
        return ExitAction(
            symbol=pos.symbol,
            side=close_side,
            ticket=pos.ticket,
            reason=reason,
            entry_price=pos.entry_price,
            current_price=current,
            qty=pos.qty,
            pnl_pct=pnl_pct,
            state={"r_multiple": r_multiple, "initial_stop": pos.initial_stop,
                   "current_stop": pos.current_stop, "side": pos.side},
        )

    # ------------------------------------------------------------------
    # Reconciliation helpers
    # ------------------------------------------------------------------
    def drop(self, symbol: str) -> None:
        """Forget a tracked position (e.g. after its exit is confirmed)."""
        key = str(symbol).upper()
        self._positions.pop(key, None)
        # A planned stop for a trade that closed before it was ever registered
        # is stale and must never attach to a later position.
        self._pending_stops.pop(key, None)
        self._save_state()

    @property
    def tracked_count(self) -> int:
        return len(self._positions)


def _first_float(position: Dict[str, Any], *keys: str) -> float:
    for key in keys:
        value = position.get(key)
        if value not in (None, ""):
            try:
                return float(value)
            except (TypeError, ValueError):
                continue
    return 0.0


def _current_price(
    position: Dict[str, Any], bars: Optional[List[Dict[str, Any]]]
) -> float:
    """Prefer the broker's mark/current price, fall back to the last bar."""
    price = _first_float(position, "mark_price", "current_price", "price_current")
    if price > 0:
        return price
    if bars:
        return _first_float(bars[-1], "close", "price")
    return 0.0
