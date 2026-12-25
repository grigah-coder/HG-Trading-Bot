"""Independent risk engine.

Approves or rejects every trade before it reaches the broker. Implements the
:class:`trading_bot.engine.RiskEngine` protocol consumed by
:class:`trading_bot.engine.TradingEngine`.

The engine owns all mutable risk state (circuit breaker, daily loss tracking)
and composes the pure rule functions in :mod:`trading_bot.risk.rules`. It
fails closed: when account/market state is uncertain it raises
:class:`trading_bot.exceptions.RiskDataUnavailableError` rather than guessing.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
import threading
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional
from zoneinfo import ZoneInfo

from trading_bot.config.settings import Settings
from trading_bot.exceptions import RiskDataUnavailableError
from trading_bot.instrument import UNIT_INSTRUMENT, InstrumentSpec
from trading_bot.logging_config import get_logger
from trading_bot.risk import rules
from trading_bot.risk.daily import DailyPerformanceManager

logger = get_logger(__name__)


def _is_daily_loss_reason(reason: str) -> bool:
    """Return True when a halt reason came from the daily loss limit."""
    return str(reason or "").strip().lower().startswith("daily loss")


class RiskEngine:
    """Independent risk engine — sole gatekeeper for all trade entries.

    Parameters
    ----------
    settings:
        Validated application configuration (risk controls live here).
    state:
        Optional :class:`trading_bot.state.AppState` for surfacing circuit
        breaker and stale-data flags. When omitted the engine tracks state
        internally.
    instruments:
        Returns the broker's contract specification for a symbol, so sizes
        are real lots. Omit it only when one unit is worth its price.

    """

    def __init__(
        self,
        settings: Settings,
        state: Optional[Any] = None,
        instruments: Optional[Callable[[str], InstrumentSpec]] = None,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self.settings = settings
        self.state = state
        self._instruments = instruments
        # Injectable clock: live trading uses real UTC; the backtester
        # installs a simulated clock so the daily-loss day rolls over on
        # simulated time instead of wall-clock time.
        self._clock = clock
        self._lock = threading.RLock()
        self._halted = False
        self._halted_at: Optional[datetime] = None
        self._halt_reason = ""
        self._daily_loss_usd = 0.0
        # Broker deal ids already counted today (survives restarts).
        self._loss_refs: set[str] = set()
        self._state_path = str(
            getattr(settings, "risk_state_file", "") or ""
        )
        self._state_date = self._market_today()
        # Daily performance management (profit target / trade count /
        # consecutive-loss cooldown) shares the engine's clock, market-day
        # definition and persistence file.
        self._daily_perf = DailyPerformanceManager(
            settings,
            market_day_fn=self._market_day,
            clock=self._clock,
        )
        self._load_state()

    # ------------------------------------------------------------------
    # Protocol
    # ------------------------------------------------------------------
    def is_halted(self) -> bool:
        """Return True when a circuit breaker has halted new entries."""
        self._rollover_if_needed()
        with self._lock:
            return self._halted

    @property
    def halt_reason(self) -> str:
        """Why the breaker is tripped (empty when it is not)."""
        with self._lock:
            return self._halt_reason

    @property
    def daily_loss_usd(self) -> float:
        """Realized losses recorded against today's daily limit (USD)."""
        with self._lock:
            return self._daily_loss_usd

    def daily_limit_usd(self, equity: float) -> float:
        """Today's effective daily loss budget at ``equity`` (0 = disabled)."""
        if not self.settings.daily_loss_limit_enabled:
            return 0.0
        return rules.effective_daily_limit_usd(self.settings, equity)

    def _open_risk_usd(
        self, positions: List[Dict[str, Any]], equity: float,
    ) -> float:
        """Planned stop-loss risk already reserved by open positions.

        Positions whose stop/contract details are unavailable (e.g. entries
        approved earlier in this same batch, not yet filled) reserve the
        full per-trade risk budget each — unknown risk is never treated as
        zero.
        """
        total = 0.0
        fallback = equity * rules._as_float(
            getattr(self.settings, "max_portfolio_risk_pct", 0.0025), 0.0025,
        )
        for position in positions or ():
            if rules._as_float(position.get("qty")) == 0:
                continue
            symbol = str(position.get("symbol", ""))
            # Guessing a unit contract here can understate risk on an open
            # position. An unavailable contract spec must block new entries.
            instrument = self._instrument(symbol)
            risk = rules.position_risk_usd(position, instrument)
            total += fallback if risk is None else risk
        return total

    def assess(
        self,
        signal: Dict[str, Any],
        account: Dict[str, Any],
        positions: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Assess a signal and return a risk decision.

        Returns a dict with at least an ``approved`` key. When approved the
        dict also carries ``order`` (the risk-adjusted order), ``qty``,
        ``stop_price`` and ``limit_price``. When rejected it carries
        ``rejection_reason``. Never raises for normal rejections; raises
        :class:`RiskDataUnavailableError` only when state is too uncertain to
        assess.
        """
        decision: Dict[str, Any] = {
            "approved": False,
            "reason": "",
            "rejection_reason": None,
            "order": None,
            "rules": [],
            "qty": None,
            "stop_price": None,
            "limit_price": None,
        }

        self._rollover_if_needed()

        with self._lock:
            if self._halted:
                decision["reason"] = f"halted: {self._halt_reason}"
                decision["rejection_reason"] = self._halt_reason
                decision["rules"] = [{"name": "circuit_breaker", "passed": False,
                                      "reason": self._halt_reason}]
                return decision

        # Fail closed on uncertain account state.
        if not account:
            raise RiskDataUnavailableError(
                "risk assessment requires account state"
            )

        # 1. Account must be tradable.
        ok, reason, detail = rules.check_account_tradable(account)
        self._record_rule(decision, str(detail["name"] if "name" in detail else detail.get("rule") or ""), ok, reason)
        if not ok:
            decision["reason"] = reason
            decision["rejection_reason"] = reason
            return decision

        # Comparisons against NaN are false, which could otherwise let an
        # invalid stop/target bypass the risk rules. Validate before sizing.
        def finite_number(value: Any) -> Optional[float]:
            try:
                if isinstance(value, bool):
                    return None
                number = float(value)
                return number if math.isfinite(number) else None
            except (TypeError, ValueError, OverflowError):
                return None

        equity = finite_number(account.get("equity"))
        if equity is None or equity <= 0:
            raise RiskDataUnavailableError("valid account equity is required")
        if not isinstance(positions, list) or any(
            not isinstance(position, dict) or finite_number(position.get("qty")) is None
            for position in positions
        ):
            raise RiskDataUnavailableError("valid position quantities are required")
        if not math.isfinite(self._daily_loss_usd) or self._daily_loss_usd < 0:
            raise RiskDataUnavailableError("daily loss state is invalid")
        invalid_signal = (
            not str(signal.get("symbol") or "").strip()
            or str(signal.get("side") or "").strip().lower() not in {"buy", "sell"}
        )
        for field, default in (
            ("price", None),
            ("stop_loss_pct", self.settings.stop_loss_pct),
            ("take_profit_pct", self.settings.take_profit_pct),
        ):
            value = signal.get(field)
            value = finite_number(default if value is None else value)
            if value is None or value <= 0:
                invalid_signal = True
        if invalid_signal:
            reason = "invalid signal side, symbol, price, stop or target"
            decision["reason"] = decision["rejection_reason"] = reason
            self._record_rule(decision, "signal_validity", False, reason)
            return decision

        # 2. Daily loss limit (may trip the circuit breaker).
        ok, reason, detail = rules.check_daily_loss_limit(
            self._daily_loss_usd, self.settings, equity,
        )
        self._record_rule(decision, str(detail["rule"]), ok, reason)
        if not ok:
            self._halt(True, reason)
            decision["reason"] = reason
            decision["rejection_reason"] = reason
            return decision

        # 2b. Daily performance rules: profit target, trade count and
        #     consecutive-loss cooldown. Entry-only restrictions owned by
        #     the daily performance manager; exits are never blocked here.
        block_reason = self._daily_perf.entries_block_reason(
            self._now(), equity,
        )
        if block_reason is not None:
            decision["reason"] = block_reason
            decision["rejection_reason"] = block_reason
            decision["rules"].append({
                "name": "daily_performance", "passed": False,
                "reason": block_reason,
            })
            logger.info("Entry blocked by daily performance rule: %s", block_reason)
            return decision
        self._record_rule(decision, "daily_performance", True, "within daily limits")

        # 3. Concurrent position cap.
        ok, reason, detail = rules.check_concurrent_positions(
            positions, self.settings,
        )
        self._record_rule(decision, str(detail["rule"]), ok, reason)
        if not ok:
            decision["reason"] = reason
            decision["rejection_reason"] = reason
            return decision

        # 4. Symbol not already held (avoid adding to an open position).
        ok, reason, detail = rules.check_symbol_not_already_held(
            signal, positions,
        )
        self._record_rule(decision, str(detail["rule"]), ok, reason)
        if not ok:
            decision["reason"] = reason
            decision["rejection_reason"] = reason
            return decision

        # 5. Position sizing. Open positions' planned risk and today's
        # realized losses are reserved against the daily budget first, so
        # aggregate planned risk stays within the daily limit (rule 2 only
        # checks losses already realized; this reserves losses that would
        # be realized if every open stop were hit).
        instrument = self._instrument(str(signal.get("symbol", "")))
        with self._lock:
            daily_loss_now = self._daily_loss_usd
        # A position closed a moment ago may not be in the deal history yet;
        # the trading engine passes its loss so it is reserved all the same.
        daily_loss_now += max(
            0.0, rules._as_float(account.get("unrecorded_loss_usd")),
        )
        open_risk = self._open_risk_usd(positions, equity)
        qty, size_reason = rules.compute_position_size(
            signal, account, self.settings, instrument,
            open_risk_usd=open_risk, daily_loss_usd=daily_loss_now,
        )
        if qty is None or qty <= 0:
            decision["qty"] = 0.0
            decision["reason"] = size_reason
            decision["rejection_reason"] = size_reason
            decision["rules"].append({"name": "position_size", "passed": False,
                                      "reason": size_reason})
            logger.info(
                "ENTRY_SUPPRESSED reason=MIN_SIZE symbol=%s detail=%s",
                signal.get("symbol"), size_reason,
            )
            return decision
        decision["qty"] = qty

        # 6. Portfolio risk (per-trade risk vs equity and daily budget).
        ok, reason, detail = rules.check_portfolio_risk(
            signal, account, qty, self.settings, instrument,
            open_risk_usd=open_risk, daily_loss_usd=daily_loss_now,
        )
        self._record_rule(decision, str(detail["rule"]), ok, reason)
        if not ok:
            decision["reason"] = reason
            decision["rejection_reason"] = reason
            return decision

        # 7. Stop loss band.
        ok, reason, detail = rules.check_stop_loss_band(signal, self.settings)
        self._record_rule(decision, str(detail["rule"]), ok, reason)
        if not ok:
            decision["reason"] = reason
            decision["rejection_reason"] = reason
            return decision

        # 8. Reward / risk ratio.
        ok, reason, detail = rules.check_reward_risk(signal, self.settings)
        self._record_rule(decision, str(detail["rule"]), ok, reason)
        if not ok:
            decision["reason"] = reason
            decision["rejection_reason"] = reason
            return decision

        # All checks passed — build the risk-adjusted order.
        price = rules._as_float(signal.get("price"))
        side = _normalize_side(signal.get("side", "buy"))
        stop_pct = rules._as_float(
            signal.get("stop_loss_pct"), self.settings.stop_loss_pct,
        )
        take_pct = rules._as_float(
            signal.get("take_profit_pct"), self.settings.take_profit_pct,
        )
        if side == "buy":
            stop_price = price * (1.0 - stop_pct)
            limit_price = price * (1.0 + take_pct)
        else:
            stop_price = price * (1.0 + stop_pct)
            limit_price = price * (1.0 - take_pct)

        decision["approved"] = True
        decision["reason"] = "approved"
        decision["planned_risk_usd"] = round(
            rules.planned_risk_usd(signal, qty, self.settings, instrument), 2,
        )
        decision["open_risk_usd"] = round(open_risk, 2)
        decision["daily_loss_usd"] = round(daily_loss_now, 2)
        decision["daily_limit_usd"] = round(self.daily_limit_usd(equity), 2)
        decision["stop_price"] = round(stop_price, instrument.digits)
        decision["limit_price"] = round(limit_price, instrument.digits)
        decision["order"] = {
            "symbol": str(signal.get("symbol", "")).upper(),
            "side": side,
            "qty": round(qty, 4),
            "order_type": "market",
            "stop_price": round(stop_price, instrument.digits),
            "limit_price": round(limit_price, instrument.digits),
            "time_in_force": "day",
            "signal_id": signal.get("signal_id"),
            "created_at": self._now().isoformat(),
            "risk_reason": "approved",
        }
        logger.info(
            "Risk approved %s %s qty=%.4f stop=%.4f limit=%.4f "
            "planned_risk=$%.2f open_risk=$%.2f daily_loss=$%.2f/$%.2f",
            side, signal.get("symbol"), qty, stop_price, limit_price,
            decision["planned_risk_usd"], open_risk, daily_loss_now,
            decision["daily_limit_usd"],
        )
        return decision

    # ------------------------------------------------------------------
    # Mutable risk state (owned by engine)
    # ------------------------------------------------------------------
    def set_clock(self, clock: Optional[Callable[[], datetime]]) -> None:
        """Install a clock (used by the backtester for simulated time)."""
        self._clock = clock
        self._daily_perf.set_clock(clock)

    def record_loss(
        self,
        usd: float,
        *,
        when: Optional[datetime] = None,
        ref: Optional[str] = None,
        equity: Optional[float] = None,
    ) -> None:
        """Record a realized loss and trip the breaker at the daily limit.

        ``usd`` is the loss amount in account currency.

        ``when`` is the time of the loss: one from an earlier market day does
        not use up today's budget. ``ref`` identifies the loss (the broker
        deal id) so it is never counted twice, even across restarts.
        ``equity`` is the account equity the percentage limit applies to;
        when omitted the equity the engine last saw on shared state is used
        (the trading engine keeps it updated from the broker account).
        """
        try:
            loss = abs(float(usd))
        except (TypeError, ValueError, OverflowError) as exc:
            raise RiskDataUnavailableError("invalid realized loss") from exc
        if not math.isfinite(loss):
            raise RiskDataUnavailableError("invalid realized loss")
        self._rollover_if_needed()
        with self._lock:
            if when is not None and self._market_day(when) != self._state_date:
                return
            if ref is not None:
                if ref in self._loss_refs:
                    return
                self._loss_refs.add(ref)
            self._daily_loss_usd += loss
            resolved_equity = rules._as_float(equity) if equity else 0.0
            if resolved_equity <= 0 and self.state is not None:
                try:
                    resolved_equity = rules._as_float(
                        getattr(self.state, "equity", 0.0) or 0.0,
                    )
                except Exception:  # noqa: BLE001
                    resolved_equity = 0.0
            equity = resolved_equity
            if self._should_halt_daily_loss(equity):
                self._halt(
                    True,
                    f"daily loss limit reached (${self._daily_loss_usd:.2f})",
                )
            else:
                self._persist_locked()

    def record_trade_result(
        self,
        pnl: float,
        *,
        when: Optional[datetime] = None,
        ref: Optional[str] = None,
        equity: Optional[float] = None,
    ) -> None:
        """Record one realized trade result (profit **or** loss).

        Negative results also flow through :meth:`record_loss` so the daily
        loss limit and the circuit breaker behave exactly as before; all
        results update the daily performance state (today's realized net
        P&L and the consecutive-loss streak). ``ref`` deduplicates the
        result across restarts. Results from an earlier market day do not
        use up today's budgets.
        """
        try:
            value = float(pnl)
        except (TypeError, ValueError, OverflowError) as exc:
            raise RiskDataUnavailableError("invalid realized trade result") from exc
        if not math.isfinite(value):
            raise RiskDataUnavailableError("invalid realized trade result")
        if value < 0:
            self.record_loss(-value, when=when, ref=ref, equity=equity)
        with self._lock:
            try:
                self._daily_perf.record_result(value, when=when, ref=ref)
            except ValueError as exc:
                raise RiskDataUnavailableError(str(exc)) from exc
            self._persist_locked()

    def note_entry(
        self,
        *,
        when: Optional[datetime] = None,
        ref: Optional[str] = None,
    ) -> None:
        """Count one confirmed new position toward today's trade cap.

        Callers pass a ``ref`` (the broker order id) so a retried or
        re-reported submission is never counted twice.
        """
        with self._lock:
            self._daily_perf.note_entry(when, ref=ref)
            self._persist_locked()

    def reset_daily(self) -> None:
        """Reset the in-session daily loss tracker (call at session start)."""
        with self._lock:
            self._daily_loss_usd = 0.0
            self._loss_refs.clear()
            self._state_date = self._market_today()
            self._daily_perf.rollover()
            self._persist_locked()

    def reset_daily_state(self) -> None:
        """Public reset of day-scoped risk/performance state (CLI / API).

        Clears today's realized daily loss, trade-count / profit-target
        counters, consecutive-loss cooldown, and persists the empty day.
        Does **not** clear a tripped circuit breaker — use
        :meth:`reset_circuit_breaker` for that.
        """
        with self._lock:
            self._daily_loss_usd = 0.0
            self._loss_refs.clear()
            self._state_date = self._market_today()
            self._daily_perf.reset_daily_state()
            self._persist_locked()
        logger.info("Daily risk state reset via reset_daily_state()")

    def trip_circuit_breaker(self, reason: str) -> None:
        """Trip the circuit breaker, halting new entries."""
        self._halt(True, reason)

    def reset_circuit_breaker(self) -> None:
        """Clear the circuit breaker (manual or scheduled reset)."""
        self._halt(False, "")

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------
    def _instrument(self, symbol: str) -> InstrumentSpec:
        """Contract specification for ``symbol``; fails closed if unknown."""
        if self._instruments is None:
            return UNIT_INSTRUMENT
        try:
            return self._instruments(symbol)
        except Exception as exc:  # noqa: BLE001
            raise RiskDataUnavailableError(
                f"no contract specification for {symbol}: {exc}"
            ) from exc

    def _now(self) -> datetime:
        """Return the current time from the (possibly simulated) clock."""
        if self._clock is not None:
            moment = self._clock()
            return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc)

    def _market_today(self) -> str:
        """Return the current date in the configured market timezone."""
        return self._market_day(self._now())

    def _market_day(self, when: datetime) -> str:
        tz_name = str(
            getattr(self.settings, "market_timezone", "") or "UTC"
        )
        try:
            tz: Any = ZoneInfo(tz_name)
        except Exception:  # noqa: BLE001 - unknown tz falls back to UTC
            tz = timezone.utc
        return when.astimezone(tz).date().isoformat()

    def _load_state(self) -> None:
        """Load persisted daily-loss / breaker state, resetting on a new day."""
        if not self._state_path or not os.path.exists(self._state_path):
            return
        try:
            with open(self._state_path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except Exception as exc:  # noqa: BLE001 - corrupt state is non-fatal
            logger.warning(
                "Could not read risk state %s: %s", self._state_path, exc,
            )
            return
        if not isinstance(payload, dict):
            return

        today = self._market_today()
        self._daily_loss_usd = max(
            0.0, rules._as_float(payload.get("daily_loss_usd")),
        )
        self._loss_refs = {str(ref) for ref in payload.get("loss_refs") or ()}
        self._halted = bool(payload.get("halted"))
        self._halt_reason = str(payload.get("reason") or "")
        self._state_date = str(payload.get("date") or today)
        self._daily_perf.load_state(payload.get("daily_performance"))

        if self._state_date != today:
            # New trading day: yesterday's loss budget and its halt expire.
            self._daily_loss_usd = 0.0
            self._loss_refs.clear()
            self._state_date = today
            if self._halted and _is_daily_loss_reason(self._halt_reason):
                self._halted = False
                self._halt_reason = ""
            self._persist_locked()

        if self._halted:
            self._halted_at = self._now()
            if self.state is not None:
                try:
                    self.state.trip_circuit_breaker(self._halted_at)
                except Exception:  # noqa: BLE001
                    pass

    def _persist_locked(self) -> None:
        """Atomically write daily-loss / breaker state to ``risk_state_file``."""
        if not self._state_path:
            return
        payload = {
            "version": 2,
            "date": self._state_date,
            "daily_loss_usd": round(self._daily_loss_usd, 6),
            "loss_refs": sorted(self._loss_refs),
            "halted": self._halted,
            "reason": self._halt_reason,
            "daily_performance": self._daily_perf.snapshot_state(),
            "updated_at": self._now().isoformat(),
        }
        directory = os.path.dirname(os.path.abspath(self._state_path)) or "."
        tmp_path = ""
        try:
            os.makedirs(directory, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(
                prefix=".risk_state.", suffix=".tmp", dir=directory,
            )
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
            os.replace(tmp_path, self._state_path)
        except Exception as exc:  # noqa: BLE001 - never break trading
            logger.warning(
                "Could not save risk state %s: %s", self._state_path, exc,
            )
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    def _rollover_if_needed(self) -> None:
        """Reset daily loss (and its halt) when the market date changes."""
        with self._lock:
            today = self._market_today()
            if today == self._state_date:
                return
            self._daily_loss_usd = 0.0
            self._loss_refs.clear()
            self._state_date = today
            self._daily_perf.rollover()
            if self._halted and _is_daily_loss_reason(self._halt_reason):
                self._halt(False, "")
            else:
                self._persist_locked()

    def _halt(self, halted: bool, reason: str) -> None:
        with self._lock:
            self._halted = halted
            self._halt_reason = reason
            self._halted_at = (
                self._now() if halted else None
            )
            if self.state is not None:
                try:
                    if halted:
                        self.state.trip_circuit_breaker(self._halted_at)
                    else:
                        self.state.reset_circuit_breaker()
                except Exception:  # noqa: BLE001
                    pass
            self._persist_locked()
        if halted:
            logger.warning("Circuit breaker tripped: %s", reason)
        else:
            logger.info("Circuit breaker reset")

    def _should_halt_daily_loss(self, equity: float) -> bool:
        ok, _, _ = rules.check_daily_loss_limit(
            self._daily_loss_usd, self.settings, equity,
        )
        return not ok

    @staticmethod
    def _record_rule(
        decision: Dict[str, Any], name: str, ok: bool, reason: str,
    ) -> None:
        decision.setdefault("rules", []).append({
            "name": name,
            "passed": ok,
            "reason": reason,
        })


def _normalize_side(value: Any) -> str:
    return str(value or "buy").strip().lower()
