"""Daily performance management.

Tracks one market day of realized net P&L, the number of trades opened, and
the consecutive-loss streak, and turns them into entry-only restrictions:

* **Daily profit target** — once today's realized net P&L reaches the
  configured target, no new positions are opened until the next market day
  (or until ``reset_daily_state()`` / cooldown expiry clears the pause —
  whichever comes first). This is never a permanent halt and never trips
  the circuit breaker. Open positions keep being managed: exchange-side
  stop-loss and take-profit orders and the supervisor's exit logic are
  never touched.
* **Maximum trades per day** — caps how many new positions may be opened in
  one market day.
* **Consecutive-loss cooldown** — after ``max_consecutive_losses`` losses in
  a row, new entries pause for ``consecutive_loss_cooldown_minutes``
  (``0`` pauses until the next market day). A winning trade resets the
  streak but does not lift an already-armed cooldown: the pause exists to
  force a break after repeated failures and stays predictable.

Nothing here can *force* a trade, and no rule ever blocks an exit. All
thresholds come from :class:`trading_bot.config.settings.Settings`; the
defaults are disabled so baseline behavior is unchanged until configured.
There is deliberately no loss-recovery sizing: position size never grows
because of prior losses (see ``risk.rules.compute_position_size``).
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Set
from zoneinfo import ZoneInfo

from trading_bot.logging_config import get_logger

logger = get_logger(__name__)

# Maximum persisted dedup refs per day; a normal day's trade count is far
# below this, and the set is cleared on the market-day rollover anyway.
_MAX_REFS = 5000


class DailyPerformanceManager:
    """Owns the mutable daily performance state and its entry restrictions.

    The manager is deliberately broker-agnostic: callers feed confirmed
    results (``record_result``) and confirmed entries (``note_entry``) and
    query ``entries_block_reason`` before opening anything new. It never
    touches exits and never interacts with the broker.

    Parameters
    ----------
    settings:
        Application settings; the daily-performance thresholds are read from
        ``daily_profit_target_*``, ``max_trades_per_day``,
        ``max_consecutive_losses`` and ``consecutive_loss_cooldown_minutes``.
    market_day_fn:
        Returns the market date (``YYYY-MM-DD``) for a moment; the risk
        engine passes its market-timezone day function so both agree on when
        a day rolls over. Defaults to the UTC calendar date.
    clock:
        Optional callable returning the current time; the backtester
        installs a simulated clock so day rollovers and cooldowns follow
        simulated time.

    """

    def __init__(
        self,
        settings: Any,
        market_day_fn: Optional[Callable[[datetime], str]] = None,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self.settings = settings
        self._clock = clock
        self._market_day_fn = market_day_fn or self._tz_market_day
        self._realized_pnl_usd = 0.0
        self._entries = 0
        self._consecutive_losses = 0
        self._cooldown_until: Optional[datetime] = None
        self._trade_refs: Set[str] = set()
        self._entry_refs: Set[str] = set()
        self._date = self._market_day_fn(self._now())

    # ------------------------------------------------------------------
    # Result / entry recording
    # ------------------------------------------------------------------
    def note_entry(
        self, when: Optional[datetime] = None, ref: Optional[str] = None,
    ) -> None:
        """Count one confirmed new position (a trade opened today).

        ``ref`` (typically the broker order id) deduplicates the count so a
        retried submission or a re-reported fill is never counted twice.
        Entries belonging to an earlier market day are ignored: they do not
        use up today's trade budget.
        """
        if not self._prepare_day(when):
            return
        if ref is not None:
            if not self._remember_ref(self._entry_refs, str(ref)):
                return
        self._entries += 1

    def record_result(
        self,
        pnl: float,
        *,
        when: Optional[datetime] = None,
        ref: Optional[str] = None,
    ) -> None:
        """Record one realized trade result and update streak/cooldown.

        ``pnl`` is the signed net result of one closed trade in account
        currency. ``ref`` identifies the result (a broker income id or deal
        id) so it can never be counted twice, even across restarts. A
        losing trade increments the consecutive-loss streak (and arms the
        cooldown at the configured limit); a winning trade resets it; a
        breakeven result changes neither.
        """
        try:
            value = float(pnl)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("realized trade result must be a number") from exc
        if not math.isfinite(value):
            raise ValueError("realized trade result must be finite")
        if not self._prepare_day(when):
            return
        if ref is not None:
            if not self._remember_ref(self._trade_refs, str(ref)):
                return
        self._realized_pnl_usd += value
        if value < 0:
            self._consecutive_losses += 1
            self._arm_cooldown_if_needed(when)
        elif value > 0:
            # A win ends the loss streak. An already-armed cooldown is not
            # lifted: the pause is a deliberate, time-based break.
            self._consecutive_losses = 0

    # ------------------------------------------------------------------
    # Entry restriction
    # ------------------------------------------------------------------
    def entries_block_reason(
        self, now: Optional[datetime] = None, equity: float = 0.0,
    ) -> Optional[str]:
        """Return why new entries are blocked today, or ``None``.

        Checks, in order: the daily profit target, the maximum trades per
        day, and an armed consecutive-loss cooldown. Exits are never
        blocked by any of these.
        """
        self._rollover_if_needed(now)
        moment = self._coerce(now) or self._now()

        target = self._effective_target_usd(equity)
        if (
            target is not None
            and bool(getattr(self.settings, "daily_profit_target_enabled", False))
            and self._realized_pnl_usd >= target
        ):
            return (
                f"daily profit target reached "
                f"(${self._realized_pnl_usd:,.2f} >= ${target:,.2f})"
            )

        max_trades = int(getattr(self.settings, "max_trades_per_day", 0) or 0)
        if max_trades > 0 and self._entries >= max_trades:
            return (
                f"max trades per day reached "
                f"({self._entries}/{max_trades})"
            )

        if self._cooldown_until is not None and moment < self._cooldown_until:
            return (
                "consecutive-loss cooldown active until "
                f"{self._cooldown_until.astimezone(timezone.utc).isoformat()} "
                f"({self._consecutive_losses} consecutive losses)"
            )
        return None

    def _effective_target_usd(self, equity: float) -> Optional[float]:
        """Today's profit target: the lower of the USD and %-of-equity forms.

        ``None`` when the target is disabled or both forms are zero.
        """
        if not bool(getattr(self.settings, "daily_profit_target_enabled", False)):
            return None
        usd = float(getattr(self.settings, "daily_profit_target_usd", 0.0) or 0.0)
        pct = float(getattr(self.settings, "daily_profit_target_pct", 0.0) or 0.0)
        candidates: List[float] = []
        if usd > 0:
            candidates.append(usd)
        if pct > 0 and equity > 0:
            candidates.append(equity * pct)
        if not candidates:
            return None
        return min(candidates)

    @staticmethod
    def _remember_ref(refs: Set[str], key: str) -> bool:
        """Add ``key`` to ``refs``; return False when it was already there.

        The set is bounded so a pathological feed cannot grow memory
        without limit; on a normal trading day the cap is never reached.
        """
        if key in refs:
            return False
        refs.add(key)
        if len(refs) > _MAX_REFS:
            for stale in list(refs)[: len(refs) - _MAX_REFS]:
                refs.discard(stale)
        return True

    def _arm_cooldown_if_needed(self, when: Optional[datetime]) -> None:
        """Arm (or extend) the cooldown once the loss streak hits the limit."""
        limit = int(getattr(self.settings, "max_consecutive_losses", 0) or 0)
        if limit <= 0 or self._consecutive_losses < limit:
            return
        minutes = int(
            getattr(self.settings, "consecutive_loss_cooldown_minutes", 0) or 0
        )
        moment = self._coerce(when) or self._now()
        if minutes > 0:
            until = moment + timedelta(minutes=minutes)
        else:
            until = self._next_market_day_start(moment)
        if self._cooldown_until is None or until > self._cooldown_until:
            self._cooldown_until = until
            logger.warning(
                "Consecutive-loss cooldown armed until %s (%d losses)",
                until.astimezone(timezone.utc).isoformat(),
                self._consecutive_losses,
            )

    def _next_market_day_start(self, moment: datetime) -> datetime:
        """Return the start of the next market day in the configured timezone."""
        tz_name = str(
            getattr(self.settings, "market_timezone", "") or "UTC"
        )
        try:
            tz: Any = ZoneInfo(tz_name)
        except Exception:  # noqa: BLE001 - unknown tz falls back to UTC
            tz = timezone.utc
        local = moment.astimezone(tz)
        next_day = (local + timedelta(days=1)).date()
        return datetime(
            next_day.year, next_day.month, next_day.day, tzinfo=tz,
        ).astimezone(timezone.utc)

    # ------------------------------------------------------------------
    # Persistence (owned by the risk engine's state file)
    # ------------------------------------------------------------------
    def snapshot_state(self) -> Dict[str, Any]:
        """JSON-safe state for the risk engine's persistence file."""
        return {
            "date": self._date,
            "realized_pnl_usd": round(self._realized_pnl_usd, 6),
            "entries": self._entries,
            "consecutive_losses": self._consecutive_losses,
            "cooldown_until": (
                self._cooldown_until.astimezone(timezone.utc).isoformat()
                if self._cooldown_until is not None else None
            ),
            "trade_refs": sorted(self._trade_refs),
            "entry_refs": sorted(self._entry_refs),
        }

    def load_state(self, payload: Any) -> None:
        """Restore persisted state; day-scoped fields reset on a new day.

        The consecutive-loss streak and an armed cooldown survive a restart
        and a day boundary (the cooldown is time-based and simply expires);
        the day's P&L, entry count and dedup refs do not.
        """
        if not isinstance(payload, dict):
            return
        today = self._market_day_fn(self._now())
        stored_date = str(payload.get("date") or today)
        if stored_date != today:
            self._realized_pnl_usd = 0.0
            self._entries = 0
            self._trade_refs = set()
            self._entry_refs = set()
            self._date = today
        else:
            self._realized_pnl_usd = _as_finite_float(
                payload.get("realized_pnl_usd")
            )
            entries = payload.get("entries") or 0
            self._entries = int(entries) if entries >= 0 else 0
            self._trade_refs = {str(ref) for ref in payload.get("trade_refs") or ()}
            self._entry_refs = {str(ref) for ref in payload.get("entry_refs") or ()}
        losses = payload.get("consecutive_losses") or 0
        self._consecutive_losses = int(losses) if losses >= 0 else 0
        cooldown_raw = payload.get("cooldown_until")
        if cooldown_raw:
            try:
                parsed = datetime.fromisoformat(str(cooldown_raw))
                self._cooldown_until = (
                    parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
                )
            except (TypeError, ValueError):
                self._cooldown_until = None
        else:
            self._cooldown_until = None

    # ------------------------------------------------------------------
    # Clock / rollover helpers
    # ------------------------------------------------------------------
    def set_clock(self, clock: Optional[Callable[[], datetime]]) -> None:
        """Install a clock (used by the backtester for simulated time)."""
        self._clock = clock

    def rollover(self) -> None:
        """Public rollover hook: reset day-scoped state on a new market day.

        The risk engine calls this when it rolls over its own daily-loss
        state so both stay consistent in the shared persistence file.
        """
        self._rollover_if_needed(None)

    def reset_daily_state(self) -> None:
        """Hard-reset day-scoped counters and any armed entry pause.

        Used by the CLI / state API so an operator can clear a profit-target
        block, trade-count cap, or consecutive-loss cooldown without waiting
        for the next market day. The circuit breaker is owned by the risk
        engine and is not touched here.
        """
        self._date = self._market_day_fn(self._now())
        self._realized_pnl_usd = 0.0
        self._entries = 0
        self._consecutive_losses = 0
        self._cooldown_until = None
        self._trade_refs = set()
        self._entry_refs = set()
        logger.info("Daily performance state reset")

    def _prepare_day(self, when: Optional[datetime]) -> bool:
        """Align the manager with ``when``'s market day.

        Returns True when the event belongs to the (possibly rolled-forward)
        current market day and should be counted. A ``when`` from an
        *earlier* market day returns False: past results never use up
        today's budgets. A ``when`` from a later day rolls the day forward
        first (defensive; callers pass monotone times in practice).
        """
        moment = self._coerce(when)
        if moment is None:
            self._rollover_if_needed(None)
            return True
        day = self._market_day_fn(moment)
        if day < self._date:
            return False
        if day > self._date:
            self._date = day
            self._realized_pnl_usd = 0.0
            self._entries = 0
            self._trade_refs = set()
            self._entry_refs = set()
        return True

    def _rollover_if_needed(self, when: Optional[datetime]) -> None:
        """Reset day-scoped state when the market date changes.

        The consecutive-loss streak and the armed cooldown intentionally
        survive a day boundary.
        """
        moment = self._coerce(when) or self._now()
        today = self._market_day_fn(moment)
        if today == self._date:
            return
        self._date = today
        self._realized_pnl_usd = 0.0
        self._entries = 0
        self._trade_refs = set()
        self._entry_refs = set()

    def _now(self) -> datetime:
        if self._clock is not None:
            moment = self._coerce(self._clock())
            if moment is not None:
                return moment
        return datetime.now(timezone.utc)

    @staticmethod
    def _coerce(moment: Optional[datetime]) -> Optional[datetime]:
        if moment is None:
            return None
        if moment.tzinfo is None:
            return moment.replace(tzinfo=timezone.utc)
        return moment

    def _tz_market_day(self, moment: datetime) -> str:
        """Market date of ``moment`` in the configured timezone."""
        tz_name = str(
            getattr(self.settings, "market_timezone", "") or "UTC"
        )
        try:
            tz: Any = ZoneInfo(tz_name)
        except Exception:  # noqa: BLE001 - unknown tz falls back to UTC
            tz = timezone.utc
        return moment.astimezone(tz).date().isoformat()


def _is_number(value: Any) -> bool:
    try:
        return math.isfinite(float(value))  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return False


def _as_finite_float(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return number if math.isfinite(number) else 0.0
