"""Central trading engine.

Wires the data provider, broker adapter, risk engine, strategy, order
manager, database and monitoring together and runs the trading loop:

    market data → strategy → signal validation → risk approval →
    portfolio validation → order management → broker execution →
    fill handling → position management → database → monitoring

Components are injected through the constructor (dependency injection). The
engine owns no trading logic itself — it orchestrates. The risk engine is the
sole gatekeeper: no order reaches the broker without its approval.

Implemented in Phase 2 (Core Architecture). Concrete components are supplied
in Phases 3–8.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Protocol, runtime_checkable

from trading_bot.committee.decision import DecisionAction
from trading_bot.config.settings import Settings
from trading_bot.data.events import UsdEventCalendar, events_file_is_fresh
from trading_bot.exceptions import (
    ConfigurationError,
    RiskDataUnavailableError,
)
from trading_bot.logging_config import get_logger
from trading_bot.markets import requires_demo_validation
from trading_bot.monitoring.reports import Reporter
from trading_bot.order.lifecycle import OPEN_STATES
from trading_bot.scheduler import Scheduler
from trading_bot.state import AppState
from trading_bot.supervisor.trade_supervisor import ExitAction, TradeSupervisor
from trading_bot.suppression import SuppressionReason

logger = get_logger(__name__)

# Repeat an unchanged status line after this many passes (hourly at 60 s).
_STATUS_EVERY = 60

# A pause of new entries, reported separately from connection problems.
_HALTED = "circuit breaker halted; no new trades"

# How far back to look for deals that happened while the bot was off.
_DEAL_LOOKBACK = timedelta(days=30)
# Overlap between two deal queries; duplicates are skipped by deal id.
_DEAL_OVERLAP = timedelta(days=1)
# On a first-ever run (no notified-deals file yet), deals older than this
# are recorded silently instead of flooding Telegram with history. Deals
# from the last day — e.g. a stop-loss hit while the bot was briefly off —
# are still reported once.
_DEAL_SEED_AGE = timedelta(days=1)


def _retcode_of(text: Any) -> Optional[int]:
    """Extract a numeric broker error code from a failure message, if present."""
    match = re.search(r"retcode=(\d+)", str(text or ""))
    return int(match.group(1)) if match else None


# ---------------------------------------------------------------------------
# Component interfaces (protocols)
# ---------------------------------------------------------------------------
@runtime_checkable
class DataProvider(Protocol):
    """Market data provider protocol."""

    def get_latest_bar(self, symbol: str) -> Optional[Dict[str, Any]]: ...
    def get_historical_bars(
        self, symbol: str, limit: int, timeframe: str
    ) -> Optional[List[Dict[str, Any]]]: ...
    def is_market_open(self) -> bool: ...
    def is_data_fresh(self, symbol: str) -> bool: ...


@runtime_checkable
class BrokerAdapter(Protocol):
    """Broker adapter protocol (paper trading only)."""

    def get_account(self) -> Optional[Dict[str, Any]]: ...
    def get_positions(self) -> Optional[List[Dict[str, Any]]]: ...
    def get_orders(self) -> List[Dict[str, Any]]: ...
    def submit_order(self, order: Dict[str, Any]) -> Optional[Dict[str, Any]]: ...
    def cancel_order(self, order_id: str) -> bool: ...
    def is_connected(self) -> bool: ...


@runtime_checkable
class RiskEngine(Protocol):
    """Independent risk engine protocol — approves or rejects every trade."""

    def assess(
        self, signal: Dict[str, Any], account: Dict[str, Any],
        positions: List[Dict[str, Any]],
    ) -> Dict[str, Any]: ...
    def is_halted(self) -> bool: ...
    def trip_circuit_breaker(self, reason: str) -> None: ...
    def record_loss(
        self, usd: float, *, when: Any = None, ref: Any = None,
        equity: Any = None,
    ) -> None: ...
    def record_trade_result(
        self, pnl: float, *, when: Any = None, ref: Any = None,
        equity: Any = None,
    ) -> None: ...
    def note_entry(
        self, *, when: Any = None, ref: Any = None,
    ) -> None: ...


@runtime_checkable
class Strategy(Protocol):
    """Strategy protocol — generates signals from market data."""

    def generate_signals(
        self, bars: Dict[str, List[Dict[str, Any]]]
    ) -> List[Dict[str, Any]]: ...


@runtime_checkable
class OrderManager(Protocol):
    """Order manager protocol — submission, fills, stops, lifecycle."""

    def submit(self, order: Dict[str, Any]) -> Optional[Dict[str, Any]]: ...
    def on_fill(self, fill: Dict[str, Any]) -> None: ...
    def reconcile(self, positions: List[Dict[str, Any]], orders: List[Dict[str, Any]]) -> None: ...


@runtime_checkable
class Database(Protocol):
    """Persistence protocol."""

    def save_order(self, order: Dict[str, Any]) -> None: ...
    def save_fill(
        self, fill: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]: ...
    def save_position(self, position: Dict[str, Any]) -> None: ...
    def save_signal(self, signal: Dict[str, Any]) -> None: ...
    def save_risk_event(self, event: Dict[str, Any]) -> None: ...
    def save_account_snapshot(self, snapshot: Dict[str, Any]) -> None: ...
    def save_system_event(self, event: Dict[str, Any]) -> None: ...


@runtime_checkable
class Monitoring(Protocol):
    """Monitoring / alerting protocol."""

    def health_check(self) -> Dict[str, Any]: ...
    def alert(
        self,
        message: str,
        level: str = "error",
        telegram_message: Optional[str] = None,
    ) -> None: ...
    def record_metric(self, name: str, value: float) -> None: ...


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------
class TradingEngine:
    """Central trading engine.

    Parameters are injected so the engine can be tested with mock components
    and so no component is a global singleton.
    """

    def __init__(
        self,
        settings: Settings,
        state: AppState,
        data_provider: Optional[DataProvider] = None,
        broker_adapter: Optional[BrokerAdapter] = None,
        risk_engine: Optional[RiskEngine] = None,
        strategy: Optional[Strategy] = None,
        order_manager: Optional[OrderManager] = None,
        database: Optional[Database] = None,
        monitoring: Optional[Monitoring] = None,
        news_sentiment_provider: Optional[Any] = None,
        committee: Optional[Any] = None,
        supervisor: Optional[TradeSupervisor] = None,
        state_publisher: Optional[Any] = None,
    ) -> None:
        self.settings = settings
        self.state = state
        self.data_provider = data_provider
        self.broker_adapter = broker_adapter
        self.risk_engine = risk_engine
        self.strategy = strategy
        self.order_manager = order_manager
        self.database = database
        self.monitoring = monitoring
        self.news_sentiment_provider = news_sentiment_provider
        # Phase A: AI-directed analyst committee. When present it provides the
        # final EXECUTE/HOLD/CLOSE intent; the risk engine still approves every
        # order. Disabled (None) preserves the original single-strategy flow.
        self.committee = committee
        # symbol -> committee Decision for the current pass (recomputed once).
        # Phase B: in-process supervisor. None disables its exit checks;
        # exchange-side protection must be verified independently.
        self.supervisor = supervisor
        # Phase C: State publisher. Pushes live state/positions/signals/trades
        # to Supabase for the web dashboard (real-time). None disables it.
        self.state_publisher = state_publisher
        self.reporter = Reporter(
            settings=settings, monitoring=monitoring,
            broker=broker_adapter, database=database, risk=risk_engine,
            language=str(getattr(settings, "bot_language", "en") or "en"),
        )

        self._iteration = 0
        self._lock = threading.Lock()
        # Broker order id -> cumulative filled qty already processed.
        self._processed_fills: Dict[str, float] = {}
        self._halt_reported = False
        # Last status line logged, and the iteration it was logged on.
        self._reported_status: Optional[str] = None
        self._status_iteration = 0
        # Broker deals already recorded, and when they were last read.
        self._processed_deals: set[str] = set()
        # Publishing is separately retried; the database also deduplicates by
        # broker id so a restart cannot duplicate an income event.
        self._published_deals: set[str] = set()
        self._deals_synced_at: Optional[datetime] = None
        # Positions whose closing deal has been recorded.
        self._recorded_exits: set[int] = set()
        # symbol -> timestamp of the last bar the strategy evaluated.
        self._evaluated_bars: Dict[str, str] = {}
        # Deal ids already reported to Telegram, persisted across restarts
        # (``telegram_state_file``) so a restart/backfill cannot resend.
        self._constructed_at = datetime.now(timezone.utc)
        self._telegram_state_path = str(
            getattr(settings, "telegram_state_file", "") or ""
        )
        self._notified_deals: Dict[str, str] = {}
        self._notified_file_existed = False
        self._load_notified_deals()
        # Heartbeat / diagnostics snapshot (see _maybe_heartbeat).
        self._heartbeat_last_mono = time.monotonic()
        self._last_evaluation_at: Optional[datetime] = None
        self._last_signal_result = "not evaluated yet"
        self._last_suppression: Optional[Dict[str, str]] = None
        self._committee_suppression_reasons: Dict[str, tuple[SuppressionReason, str]] = {}
        self._last_order_attempt = "none"
        self._last_bar_times: Dict[str, str] = {}
        # Latest validated bars, published for a read-only dashboard chart.
        self._latest_market_bars: Dict[str, List[Dict[str, Any]]] = {}
        self._last_data_fresh = True
        self._last_open_positions = 0
        # (symbol, closing side) exits not executed yet. Persisted to
        # ``pending_exits_file`` so a failed exit survives a restart.
        self._pending_exits: set[tuple[str, str]] = set()
        self._pending_exits_path = str(
            getattr(settings, "pending_exits_file", "") or ""
        )
        self._load_pending_exits()
        # High-impact USD news calendar (CSV from the news-calendar export;
        # the broker package has no calendar API).
        self._news_calendar: Optional[UsdEventCalendar] = None
        self._news_mtime: Optional[float] = None
        self._load_news_calendar()

    # ------------------------------------------------------------------
    # Initialization / validation
    # ------------------------------------------------------------------
    def validate(self) -> None:
        """Validate that required components and configuration are present.

        Fails closed: raises :class:`ConfigurationError` if the system cannot
        operate safely.
        """
        if not self.settings.is_paper():
            raise ConfigurationError(
                "system is not configured for paper/Binance Demo Trading; "
                "refusing to start"
            )
        unsupported = requires_demo_validation(self.settings.watchlist)
        if unsupported:
            symbols = ", ".join(unsupported)
            raise ConfigurationError(
                f"{symbols} are not enabled for Binance Demo execution yet. "
                "The contracts may exist on Binance production, but the bot "
                "requires verified Demo-market availability and exchange-side "
                "protective-order support before enabling them"
            )
        # Binance credentials are required to connect to the account.
        api_key = str(getattr(self.settings, "binance_api_key", "") or "").strip()
        secret = str(getattr(self.settings, "binance_api_secret", "") or "").strip()
        if not api_key or not secret:
            raise ConfigurationError(
                "BINANCE_API_KEY / BINANCE_API_SECRET are not set; refusing "
                "to start (Binance testnet only)"
            )
        # Broker and data provider are required for live/paper operation.
        # Risk engine is mandatory — trades cannot proceed without it.
        if self.risk_engine is None:
            raise ConfigurationError(
                "risk engine is required; trades cannot proceed without it"
            )
        # Telegram credentials are validated at startup when enabled, so a
        # typo fails fast here instead of silently never messaging. (The
        # --telegram-test helper deliberately bypasses this check: its job
        # is to discover the chat id.)
        if bool(getattr(self.settings, "telegram_enabled", False)):
            token = str(getattr(self.settings, "telegram_token", "") or "").strip()
            chat_id = str(getattr(self.settings, "telegram_chat_id", "") or "").strip()
            if (
                not token or token.startswith("your_")
                or not chat_id or chat_id.startswith("your_")
            ):
                raise ConfigurationError(
                    "TELEGRAM_ENABLED=true but TELEGRAM_TOKEN / "
                    "TELEGRAM_CHAT_ID are missing or still placeholder "
                    "values; run: python -m trading_bot --telegram-test"
                )
        logger.info(
            "Engine validated (paper=%s, watchlist=%d symbols)",
            self.settings.is_paper(),
            len(self.settings.watchlist),
        )

    # ------------------------------------------------------------------
    # Single iteration
    # ------------------------------------------------------------------
    def run_iteration(self) -> Dict[str, Any]:
        """Execute one trading iteration.

        Returns a summary dict describing what happened. Never raises —
        failures are caught, logged, recorded as system events, and the
        iteration continues with a safe (no-trade) outcome.
        """
        self._iteration += 1
        logger.debug("Scheduler iteration %d started", self._iteration)
        summary: Dict[str, Any] = {
            "iteration": self._iteration,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "signals": 0,
            "approved": 0,
            "rejected": 0,
            "orders": 0,
            "exits": 0,
            "failed": 0,
            "entries_blocked": 0,
            "entry_suppression_reasons": [],
            "ignored_sells": 0,
            "errors": [],
        }

        # Never republish old candles as a fresh snapshot after an early exit.
        self._latest_market_bars = {}
        try:
            if not self.state.is_running():
                summary["errors"].append("application not running")
                for symbol in self.settings.watchlist:
                    self._record_entry_suppression(
                        SuppressionReason.OTHER, symbol, "application not running",
                    )
                return self._finish(summary)

            ensure_connected = getattr(
                self.broker_adapter, "ensure_connected", None,
            )
            if callable(ensure_connected) and not ensure_connected():
                summary["errors"].append("broker not connected")
                self.state.set_data_stale(True)
                for symbol in self.settings.watchlist:
                    self._record_entry_suppression(
                        SuppressionReason.BROKER_UNREACHABLE, symbol,
                        "broker connection check failed",
                    )
                return self._finish(summary)

            # 1. Market data, then losses realized since the last pass (a
            #    stop-loss may have been hit in between).
            bars = self._load_bars(summary)
            self._latest_market_bars = bars or {}
            losses_known = self._sync_deals(summary)
            # A halt blocks new entries only; open positions can still exit.
            halted = self._check_halt(summary)
            if bars is None:
                self._last_signal_result = "not evaluated (no market data)"
                for symbol in self.settings.watchlist:
                    self._record_entry_suppression(
                        SuppressionReason.STALE_DATA, symbol,
                        "market data unavailable",
                    )
                # A broker mark may still allow the supervisor to reduce an
                # existing position; missing chart data must not block exits.
                self._run_supervisor(summary, {})
                return self._finish(summary)

            self._review_after_missed_bars(bars, summary)

            # 2. Strategy -> signals
            signals: List[Dict[str, Any]] = []
            if self.strategy is not None:
                try:
                    signals = self.strategy.generate_signals(bars) or []
                except Exception as exc:  # noqa: BLE001
                    summary["errors"].append(f"strategy error: {exc}")
                    logger.error("Strategy failed: %s", exc, exc_info=True)
                    self._last_signal_result = "strategy error"
            else:
                self._last_signal_result = "no strategy configured"
            self._last_evaluation_at = datetime.now(timezone.utc)
            if signals:
                self._last_signal_result = ", ".join(
                    f"{str(s.get('side', 'buy')).upper()} "
                    f"{str(s.get('symbol', '')).upper()}"
                    for s in signals
                )
            elif self._last_signal_result != "strategy error":
                self._last_signal_result = "HOLD (no signal)"
            signal_symbols = {
                str(signal.get("symbol", "")).upper() for signal in signals
            }
            for symbol in bars:
                if str(symbol).upper() not in signal_symbols:
                    self._record_entry_suppression(
                        SuppressionReason.NO_SIGNAL, symbol,
                        "strategy produced no entry signal",
                    )
            logger.info(
                "Strategy evaluated: %d signal(s) [%s]",
                len(signals), self._last_signal_result,
            )
            # A signal is not a trade: notify it as SIGNAL (when enabled)
            # before any risk check or order submission happens.
            for signal in signals:
                self.reporter.signal_detected(signal)
            signals = self._with_pending_exits(signals, bars)
            summary["signals"] = len(signals)
            self.state.increment("signals_generated", len(signals))

            # 3. Risk approval (gatekeeper) + 4. portfolio validation
            account = self._fetch_account(summary)
            known_positions = self._fetch_positions(summary)
            positions = known_positions or []
            # Include symbols with open orders so concurrency/already-held
            # checks cannot be bypassed while an entry is still working.
            assess_positions = self._assessment_positions(positions, summary)

            # 2b. Phase A committee gate: the analyst committee (Gemini
            #     director) turns strategy signals into a final EXECUTE / HOLD /
            #     CLOSE direction. It only re-writes signals; the risk engine
            #     still approves every order below. CLOSE can synthesize an
            #     exit for a held position even without a strategy signal.
            if self.committee is not None:
                self._committee_suppression_reasons = {}
                signals = self._apply_committee_gate(
                    signals, bars, positions, account, summary,
                )

            closed_symbols: set[str] = set()

            approved: List[tuple[Dict[str, Any], Dict[str, Any]]] = []
            entry_suppression_reasons: List[str] = []
            if halted:
                halt_reason = str(
                    getattr(self.risk_engine, "halt_reason", "") or "risk circuit breaker"
                )
                entry_suppression_reasons.append(f"risk halted: {halt_reason}")
            if not losses_known:
                entry_suppression_reasons.append("realized loss history unavailable")
            if known_positions is None:
                entry_suppression_reasons.append("broker positions unavailable")
            market_open = self._new_entries_allowed()
            if not market_open:
                entry_suppression_reasons.append("market/session entry gate closed")
            summary["entry_suppression_reasons"] = list(
                entry_suppression_reasons
            )
            entries_allowed = not entry_suppression_reasons
            if entry_suppression_reasons:
                logger.info(
                    "New entries suppressed: %s",
                    "; ".join(entry_suppression_reasons),
                )
            allow_short = bool(getattr(self.settings, "allow_short", True))
            for signal in signals:
                side = str(signal.get("side", "buy")).strip().lower()
                symbol_u = str(signal.get("symbol", "")).upper()
                prior_suppression: Optional[tuple[SuppressionReason, str]] = None
                held = [
                    pp for pp in positions
                    if str(pp.get("symbol", "")).upper() == symbol_u
                    and float(pp.get("qty") or 0) != 0
                ]
                held_long = any(
                    str(pp.get("side", "long")).lower() != "short" for pp in held
                )
                held_short = any(
                    str(pp.get("side", "long")).lower() == "short" for pp in held
                )
                sentiment_reason = None
                if entries_allowed and not signal.get("exit_only"):
                    sentiment_reason = self._sentiment_block_reason(
                        side, held_long, held_short, allow_short,
                    )
                if sentiment_reason is not None:
                    summary["entries_blocked"] += 1
                    logger.info(
                        "Entry blocked by news sentiment for %s (%s): %s",
                        symbol_u, side.upper(), sentiment_reason,
                    )
                    if self.reporter is not None:
                        self.reporter.trade_blocked(
                            symbol_u, side, sentiment_reason,
                        )
                    if not held:
                        self._record_entry_suppression(
                            SuppressionReason.OTHER, symbol_u, sentiment_reason,
                        )
                        self._discard_pending_exit(symbol_u, side)
                        continue
                    # Only the new side is refused: the opposite position
                    # this signal closes must still be closed.
                    signal = {**signal, "exit_only": True}
                    prior_suppression = (SuppressionReason.OTHER, sentiment_reason)
                # Opposite position: close it first (exits always allowed),
                # then flip into the signal direction when entries are.
                if side == "sell" and held_long:
                    self._add_pending_exit(symbol_u, "sell")
                    if known_positions is None:
                        continue  # retried once positions are known
                    closed_ok = self._handle_close(
                        signal, positions, assess_positions, closed_symbols,
                        summary, position_side="long",
                    )
                    if not closed_ok or not allow_short or not entries_allowed:
                        if not entries_allowed:
                            reason, detail = self._global_suppression_reason(
                                entry_suppression_reasons,
                            )
                            self._record_entry_suppression(reason, symbol_u, detail)
                        elif not closed_ok:
                            self._record_entry_suppression(
                                SuppressionReason.OTHER, symbol_u,
                                "could not close existing long before opening short",
                            )
                        elif not allow_short:
                            self._record_entry_suppression(
                                SuppressionReason.OTHER, symbol_u,
                                "short entries are disabled after closing long",
                            )
                        continue
                    refreshed_account = self._account_after_close(
                        account, held, "sell", summary,
                    )
                    if refreshed_account is None:
                        self._record_entry_suppression(
                            SuppressionReason.BROKER_UNREACHABLE, symbol_u,
                            "account unavailable after closing long",
                        )
                        continue
                    account = refreshed_account
                    # fall through: open the short in the same pass
                elif side == "buy" and held_short:
                    self._add_pending_exit(symbol_u, "buy")
                    if known_positions is None:
                        continue
                    closed_ok = self._handle_close(
                        signal, positions, assess_positions, closed_symbols,
                        summary, position_side="short",
                    )
                    if not closed_ok or not entries_allowed:
                        if not entries_allowed:
                            reason, detail = self._global_suppression_reason(
                                entry_suppression_reasons,
                            )
                            self._record_entry_suppression(reason, symbol_u, detail)
                        elif not closed_ok:
                            self._record_entry_suppression(
                                SuppressionReason.OTHER, symbol_u,
                                "could not close existing short before opening long",
                            )
                        continue
                    refreshed_account = self._account_after_close(
                        account, held, "buy", summary,
                    )
                    if refreshed_account is None:
                        self._record_entry_suppression(
                            SuppressionReason.BROKER_UNREACHABLE, symbol_u,
                            "account unavailable after closing short",
                        )
                        continue
                    account = refreshed_account
                    # fall through: open the long in the same pass
                elif side == "sell" and held_short:
                    self._discard_pending_exit(symbol_u, "sell")
                    summary["ignored_sells"] += 1
                    logger.info("Ignoring sell signal for %s (already short)", symbol_u)
                    continue
                elif side == "sell" and not allow_short:
                    self._discard_pending_exit(symbol_u, "sell")
                    summary["ignored_sells"] += 1
                    self._record_entry_suppression(
                        SuppressionReason.OTHER, symbol_u,
                        "short entries are disabled",
                    )
                    logger.info(
                        "Ignoring sell signal for %s (shorts disabled, flat)",
                        symbol_u,
                    )
                    continue
                self._discard_pending_exit(symbol_u, side)
                if signal.get("exit_only"):
                    committee_reason = self._committee_suppression_reasons.get(
                        symbol_u,
                    )
                    if prior_suppression is not None:
                        self._record_entry_suppression(
                            prior_suppression[0], symbol_u, prior_suppression[1],
                        )
                    elif committee_reason is not None:
                        self._record_entry_suppression(
                            committee_reason[0], symbol_u, committee_reason[1],
                        )
                    else:
                        self._record_entry_suppression(
                            SuppressionReason.OTHER, symbol_u,
                            self._exit_only_detail(signal),
                        )
                    logger.info(
                        "No %s entry for %s: this signal may only close a position",
                        side, symbol_u,
                    )
                    continue
                if not entries_allowed:
                    summary["entries_blocked"] += 1
                    reason, detail = self._global_suppression_reason(
                        entry_suppression_reasons,
                    )
                    self._record_entry_suppression(reason, symbol_u, detail)
                    logger.debug(
                        "Blocked new entry for %s outside the entry window",
                        signal.get("symbol"),
                    )
                    continue
                filter_reason = self._entry_filter_reason(symbol_u)
                if filter_reason is not None:
                    summary["entries_blocked"] += 1
                    self._record_entry_suppression(
                        self._entry_filter_suppression_reason(filter_reason),
                        symbol_u, filter_reason,
                    )
                    logger.info(
                        "Entry for %s %s blocked: %s", side, symbol_u, filter_reason,
                    )
                    self.reporter.entry_skipped(symbol_u, side, filter_reason)
                    continue
                try:
                    assert self.risk_engine is not None
                    decision = self.risk_engine.assess(
                        signal, account, assess_positions,
                    )
                except RiskDataUnavailableError as exc:
                    summary["errors"].append(f"risk data unavailable: {exc}")
                    self.state.set_data_stale(True)
                    self._record_entry_suppression(
                        SuppressionReason.BROKER_UNREACHABLE, symbol_u, str(exc),
                    )
                    break  # fail closed — stop processing signals
                except Exception as exc:  # noqa: BLE001
                    summary["errors"].append(f"risk assessment error: {exc}")
                    logger.error("Risk assessment failed: %s", exc, exc_info=True)
                    self._record_entry_suppression(
                        SuppressionReason.OTHER, symbol_u,
                        f"risk assessment error: {exc}",
                    )
                    continue
                if decision.get("approved"):
                    approved.append((signal, decision))
                    self._append_pending_position(
                        assess_positions, signal, decision,
                    )
                    summary["approved"] += 1
                    self.state.increment("signals_approved")
                    if self.database is not None:
                        try:
                            self.database.save_signal(signal)
                        except Exception as exc:  # noqa: BLE001
                            logger.warning("failed to save signal: %s", exc)
                else:
                    summary["rejected"] += 1
                    reason = (
                        decision.get("rejection_reason")
                        or decision.get("reason")
                        or "rejected"
                    )
                    self._record_entry_suppression(
                        self._risk_suppression_reason(decision), symbol_u, reason,
                    )
                    logger.info(
                        "Risk rejected %s %s: %s", side, signal.get("symbol"), reason,
                    )
                    self.reporter.trade_blocked(
                        str(signal.get("symbol") or ""), side, reason,
                    )
                    self.state.increment("signals_rejected")
                    self._save_risk_event({
                        "event_type": "rejected",
                        "symbol": signal.get("symbol"),
                        "side": side,
                        "quantity": signal.get("quantity"),
                        "price": signal.get("price"),
                        "reason": reason,
                        "metadata": {"rules": decision.get("rules", [])},
                    })

            # 5-7. Order management -> broker execution -> fills
            # NOTE: a submission result is not a filled trade. TRADE OPENED
            # notifications come only from broker-confirmed deals in
            # _sync_deals, never from this loop.
            for signal, decision in approved:
                order = self._build_order(signal, decision)
                logger.info(
                    "Order request %s %s qty=%s price=%s stop=%s take_profit=%s "
                    "planned_risk=%s",
                    str(order.get("side") or "").upper(), order.get("symbol"),
                    order.get("quantity"), signal.get("price"),
                    order.get("stop_price"), order.get("limit_price"),
                    decision.get("planned_risk_usd"),
                )
                # Phase B: tell the supervisor the planned entry stop so it can
                # set the initial stop / risk distance when the fill appears.
                if self.supervisor is not None:
                    self.supervisor.note_entry(
                        str(order.get("symbol") or ""), order.get("stop_price"),
                    )
                self._last_order_attempt = (
                    f"{str(order.get('side') or '').upper()} "
                    f"{order.get('symbol')} requested"
                )
                try:
                    submitted = self._submit_order(order, summary)
                except Exception as exc:  # noqa: BLE001
                    summary["failed"] += 1
                    summary["errors"].append(f"order submission failed: {exc}")
                    logger.error("Order submission failed: %s", exc, exc_info=True)
                    retcode = _retcode_of(exc)
                    self._record_entry_suppression(
                        SuppressionReason.BROKER_UNREACHABLE,
                        str(order.get("symbol") or ""), str(exc),
                    )
                    self._last_order_attempt = (
                        f"{str(order.get('side') or '').upper()} "
                        f"{order.get('symbol')} FAILED"
                        + (f" (retcode {retcode})" if retcode is not None else "")
                    )
                    self.reporter.order_failed(
                        str(order.get("symbol") or ""),
                        str(order.get("side") or "buy"), str(exc),
                        retcode=retcode,
                    )
                    continue
                if submitted is None:
                    summary["failed"] += 1
                    summary["errors"].append(
                        f"order submission failed for {order.get('symbol')}"
                    )
                    # The order manager converts broker rejections to None
                    # but keeps the failure text (with the broker error code).
                    failure_text = ""
                    lookup = getattr(
                        self.order_manager, "submission_failure", None,
                    )
                    if callable(lookup):
                        try:
                            failure_text = str(
                                lookup(str(order.get("order_id"))) or ""
                            )
                        except Exception:  # noqa: BLE001
                            failure_text = ""
                    retcode = _retcode_of(failure_text)
                    self._record_entry_suppression(
                        SuppressionReason.BROKER_UNREACHABLE,
                        str(order.get("symbol") or ""),
                        failure_text or "broker rejected order submission",
                    )
                    self._last_order_attempt = (
                        f"{str(order.get('side') or '').upper()} "
                        f"{order.get('symbol')} FAILED"
                        + (f" (retcode {retcode})" if retcode is not None else "")
                    )
                    self.reporter.order_failed(
                        str(order.get("symbol") or ""),
                        str(order.get("side") or "buy"),
                        failure_text
                        or "The broker did not accept the order; no confirmation received.",
                        retcode=retcode,
                    )
                    if (
                        "protective order" in failure_text.lower()
                        or "sl/tp" in failure_text.lower()
                        or "sl and tp" in failure_text.lower()
                        or "one-way mode" in failure_text.lower()
                        or "critical:" in failure_text.lower()
                    ):
                        reason = f"Binance protective-order failure: {failure_text}"
                        order_symbol = str(
                            order.get("symbol") or ""
                        ).upper()
                        self._record_entry_suppression(
                            SuppressionReason.CIRCUIT_BREAKER_TRIPPED,
                            order_symbol, reason,
                        )
                        if self.risk_engine is not None:
                            self.risk_engine.trip_circuit_breaker(reason)
                        self._alert(reason, level="critical")
                    continue
                retcode = submitted.get("retcode")
                self._last_order_attempt = (
                    f"{str(order.get('side') or '').upper()} "
                    f"{order.get('symbol')} submitted "
                    f"order={submitted.get('order_id')}"
                    + (f" retcode={retcode}" if retcode is not None else "")
                )
                logger.info(
                    "Order submitted %s %s retcode=%s comment=%r status=%s "
                    "(TRADE OPENED is reported when the broker deal confirms)",
                    str(order.get("side") or "").upper(), order.get("symbol"),
                    retcode, submitted.get("comment"), submitted.get("status"),
                )
                summary["orders"] += 1
                self.state.increment("orders_submitted")
                # Daily performance: an accepted entry submission counts
                # toward today's trade cap. Over-counting (an accepted order
                # that never fills) blocks entries early, which is the safe
                # direction; exits are never affected.
                note_entry = getattr(self.risk_engine, "note_entry", None)
                if callable(note_entry):
                    try:
                        note_entry(
                            ref=str(
                                submitted.get("order_id")
                                or order.get("order_id") or "",
                            ),
                        )
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("note_entry failed: %s", exc)
                if self.database is not None:
                    try:
                        self.database.save_order(submitted)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("failed to save order: %s", exc)

            # 8-10. Reconciliation + persistence + monitoring
            self._reconcile(summary)
            # 8b. Phase B: Trade Supervisor — actively manage exits on open
            # trades (trail winners, early-exit losers, let runners run).
            self._run_supervisor(summary, bars)
            self._emit_metrics(summary)

        except Exception as exc:  # noqa: BLE001 - never crash the loop
            summary["errors"].append(f"unexpected: {exc}")
            logger.critical("Trading iteration crashed: %s", exc, exc_info=True)
            self._record_system_event("iteration_crash", str(exc))
            self._alert(
                f"trading iteration crashed: {exc}", level="critical",
            )

        return self._finish(summary)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _check_halt(self, summary: Dict[str, Any]) -> bool:
        """Return True while the risk engine is halted; report it once."""
        if self.risk_engine is None or not self.risk_engine.is_halted():
            if self._halt_reported:
                self._halt_reported = False
                self.reporter.resumed()
                self._sync_monitoring_breaker(False)
            return False
        reason = _HALTED
        summary["errors"].append(reason)
        self._report_halt(reason)
        # Keep the health monitor's breaker in sync with the risk engine
        # (quietly; the alert above already notified).
        self._sync_monitoring_breaker(True, reason)
        return True

    def _report_halt(self, reason: str) -> None:
        """Persist and alert a halt, once per halt."""
        if self._halt_reported:
            return
        self._halt_reported = True
        cause = getattr(self.risk_engine, "halt_reason", "")
        self.reporter.paused(cause or reason)
        if cause:
            reason = f"{reason} ({cause})"
        self._save_risk_event({"event_type": "halted", "reason": reason})

    def _load_bars(
        self, summary: Dict[str, Any],
    ) -> Optional[Dict[str, List[Dict[str, Any]]]]:
        """Fresh bars per symbol; ``None`` when there is no data provider."""
        if self.data_provider is None:
            summary["errors"].append("no data provider")
            self.state.set_data_stale(True)
            self._last_data_fresh = False
            return None
        bars: Dict[str, List[Dict[str, Any]]] = {}
        data_stale = False
        for symbol in self.settings.watchlist:
            try:
                symbol_bars = self.data_provider.get_historical_bars(
                    symbol, self.settings.indicator_lookback,
                    self.settings.indicator_timeframe,
                )
                if not symbol_bars or not self.data_provider.is_data_fresh(symbol):
                    summary["errors"].append(f"stale/missing data for {symbol}")
                    data_stale = True
                    self._record_entry_suppression(
                        SuppressionReason.STALE_DATA, symbol,
                        "stale or missing market bars",
                    )
                    logger.warning(
                        "Market data %s %s: stale/missing (%d bars)",
                        symbol, self.settings.indicator_timeframe,
                        len(symbol_bars or []),
                    )
                    continue
                bars[symbol] = symbol_bars
                latest = str(symbol_bars[-1].get("timestamp", "unknown"))
                self._last_bar_times[str(symbol).upper()] = latest
                logger.debug(
                    "Market data %s %s: %d bars, latest=%s, fresh=True",
                    symbol, self.settings.indicator_timeframe,
                    len(symbol_bars), latest,
                )
            except Exception as exc:  # noqa: BLE001
                summary["errors"].append(f"data error for {symbol}: {exc}")
                data_stale = True
                self._record_entry_suppression(
                    SuppressionReason.STALE_DATA, symbol,
                    f"market data fetch failed: {exc}",
                )
        # Stale only when at least one symbol failed this pass.
        self.state.set_data_stale(data_stale)
        self._last_data_fresh = not data_stale and bool(bars)
        return bars

    def _with_pending_exits(
        self,
        signals: List[Dict[str, Any]],
        bars: Dict[str, List[Dict[str, Any]]],
    ) -> List[Dict[str, Any]]:
        """Re-issue exits that failed earlier (requote, lost connection...).

        The strategy emits each sell only once, so without this a single
        rejected close would leave the position open until the next cross.
        """
        fresh = {str(symbol).upper() for symbol in bars}
        signalled = {
            (str(s.get("symbol", "")).upper(),
             str(s.get("side", "buy")).strip().lower())
            for s in signals
        }
        retries = [
            {"symbol": symbol, "side": side, "exit_only": True}
            for symbol, side in sorted(self._pending_exits)
            if symbol in fresh and (symbol, side) not in signalled
        ]
        return retries + list(signals)

    # -- Phase A committee gate -------------------------------------------
    def _apply_committee_gate(
        self,
        signals: List[Dict[str, Any]],
        bars: Dict[str, List[Dict[str, Any]]],
        positions: List[Dict[str, Any]],
        account: Optional[Dict[str, Any]],
        summary: Dict[str, Any],
    ) -> List[Dict[str, Any]]:
        """Apply the analyst committee's EXECUTE/HOLD/CLOSE direction.

        Converts each strategy signal into the committee's direction. The
        committee only *directs*: entries still pass through the risk engine,
        and exits still go through ``_handle_close``. If the enabled committee
        fails or returns an invalid verdict, entries fail closed while signals
        that can close an existing position remain eligible as exit-only.
        """
        held_by_symbol: Dict[str, List[Dict[str, Any]]] = {}
        for pos in positions or []:
            sym = str(pos.get("symbol", "")).upper()
            if float(pos.get("qty") or 0) != 0:
                held_by_symbol.setdefault(sym, []).append(pos)

        committee = self.committee
        if committee is None:
            return signals
        gate_entries = bool(
            getattr(
                getattr(self, "settings", None), "committee_gate_entries", False
            )
        )
        decisions: Dict[str, Optional[Any]] = {}
        def decide_for(
            symbol: str, strategy_confidence: Optional[float] = None,
        ) -> Optional[Any]:
            symbol = symbol.upper()
            if symbol not in decisions:
                sym_positions = held_by_symbol.get(symbol, [])
                try:
                    decisions[symbol] = committee.decide(
                        symbol, bars.get(symbol, []), sym_positions, account,
                        strategy_confidence=strategy_confidence,
                    )
                    # Phase C: log the committee decision to Supabase.
                    publisher = getattr(self, "state_publisher", None)
                    if publisher is not None:
                        try:
                            publisher.publish_signal(decisions[symbol], symbol=symbol)
                        except Exception as exc:  # noqa: BLE001
                            logger.debug(
                                "signal publish failed for %s: %s", symbol, exc
                            )
                except Exception as exc:  # noqa: BLE001
                    summary["errors"].append(f"committee error: {exc}")
                    logger.warning(
                        "Committee decision failed for %s: %s", symbol, exc
                    )
                    decisions[symbol] = None
            return decisions[symbol]

        rewritten: List[Dict[str, Any]] = []
        for signal in signals:
            symbol = str(signal.get("symbol", "")).upper()
            if not symbol:
                rewritten.append(signal)
                continue
            try:
                strategy_confidence = float(
                    signal.get("confidence", signal.get("strength", 1.0))
                )
            except (TypeError, ValueError):
                strategy_confidence = 0.0
            decision = decide_for(symbol, strategy_confidence)
            action = getattr(decision, "action", None)
            valid = action in {DecisionAction.EXECUTE, DecisionAction.HOLD, DecisionAction.CLOSE}
            if action == DecisionAction.EXECUTE:
                valid = valid and getattr(decision, "side", None) in {"buy", "sell"}
            if not valid:
                if not gate_entries and not signal.get("exit_only"):
                    logger.warning(
                        "Committee unavailable or invalid for %s; preserving strategy signal because committee entry gating is disabled",
                        symbol,
                    )
                    rewritten.append(signal)
                    continue
                if not signal.get("exit_only"):
                    summary["entries_blocked"] += 1
                    self._committee_suppression_reasons[symbol] = (
                        self._committee_reason(decision, "committee unavailable or invalid"),
                        str(getattr(decision, "rationale", "") or "committee unavailable or invalid"),
                    )
                logger.warning("Committee unavailable or invalid for %s; entries suppressed", symbol)
                rewritten.append({**signal, "exit_only": True})
                continue
            if action == DecisionAction.CLOSE:
                held = held_by_symbol.get(symbol, [])
                if held:
                    # Force the exit side that actually closes the position.
                    side = held[0].get("side", "long")
                    close_side = "sell" if str(side).lower() != "short" else "buy"
                    rewritten.append({**signal, "side": close_side,
                                      "exit_only": True})
                else:
                    summary["ignored_sells"] += 1
                    if gate_entries and not signal.get("exit_only"):
                        self._committee_suppression_reasons[symbol] = (
                            SuppressionReason.OTHER,
                            "committee chose CLOSE but no position is open",
                        )
                    logger.info(
                        "Committee CLOSE for %s ignored: no open position", symbol
                    )
                    if not gate_entries and not signal.get("exit_only"):
                        rewritten.append(signal)
            elif action == DecisionAction.HOLD:
                # Committee HOLD can be advisory. Regardless of this setting,
                # strategy exits remain eligible and new entries still pass
                # through the independent risk and portfolio checks below.
                if gate_entries and not signal.get("exit_only"):
                    summary["entries_blocked"] += 1
                    self._committee_suppression_reasons[symbol] = (
                        self._committee_reason(decision, "committee HOLD"),
                        str(getattr(decision, "rationale", "") or "committee HOLD"),
                    )
                    logger.info(
                        "Committee HOLD suppressed entry for %s %s",
                        symbol, str(signal.get("side", "buy")).upper(),
                    )
                    rewritten.append({**signal, "exit_only": True})
                else:
                    if not gate_entries and not signal.get("exit_only"):
                        logger.info(
                            "Committee HOLD is advisory for %s %s; keeping strategy signal",
                            symbol, str(signal.get("side", "buy")).upper(),
                        )
                    rewritten.append(signal)
            else:  # EXECUTE
                want = str(getattr(decision, "side", "") or "").lower()
                got = str(signal.get("side", "buy")).lower()
                if want and want != got:
                    # Strategy signals define the setup and direction. The
                    # committee is advisory here: its opposite EXECUTE cannot
                    # reverse the signal or turn an entry into an exit-only
                    # signal. Keep the strategy direction and let the normal
                    # risk and portfolio checks decide whether it can trade.
                    logger.info(
                        "Committee EXECUTE %s disagrees with signal %s for %s; keeping strategy direction",
                        want, got, symbol,
                    )
                    rewritten.append(signal)
                else:
                    committee_score = float(getattr(decision, "confidence", 1.0))
                    combined_score = max(0.0, min(1.0, committee_score))
                    rewritten.append({
                        **signal,
                        "confidence": combined_score,
                        "strength": combined_score,
                    })

        # CLOSE can fire without a strategy signal: synthesize an exit for any
        # held position the committee wants closed this pass.
        for symbol, held in held_by_symbol.items():
            decision = decide_for(symbol)
            if getattr(decision, "action", None) != DecisionAction.CLOSE:
                continue
            already = any(
                str(s.get("symbol", "")).upper() == symbol and s.get("exit_only")
                for s in rewritten
            )
            if already:
                continue
            side = held[0].get("side", "long")
            close_side = "sell" if str(side).lower() != "short" else "buy"
            rewritten.append({
                "symbol": symbol, "side": close_side, "exit_only": True,
            })
        return rewritten

    # -- pending-exit persistence ----------------------------------------
    def _add_pending_exit(self, symbol: str, side: str) -> None:
        key = (str(symbol).upper(), str(side).strip().lower())
        if key[0] and key not in self._pending_exits:
            self._pending_exits.add(key)
            self._persist_pending_exits()

    def _discard_pending_exit(self, symbol: str, side: str) -> None:
        key = (str(symbol).upper(), str(side).strip().lower())
        if key in self._pending_exits:
            self._pending_exits.discard(key)
            self._persist_pending_exits()

    def _load_pending_exits(self) -> None:
        path = getattr(self, "_pending_exits_path", "")
        if not path or not os.path.exists(path):
            return
        try:
            with open(path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except Exception as exc:  # noqa: BLE001 - corrupt state is non-fatal
            logger.warning("Could not read pending exits %s: %s", path, exc)
            return
        entries = payload.get("pending_exits") if isinstance(payload, dict) else payload
        for entry in entries or ():
            if isinstance(entry, dict):
                symbol = str(entry.get("symbol", "")).upper()
                side = str(entry.get("side", "sell")).strip().lower()
            elif isinstance(entry, (list, tuple)) and len(entry) == 2:
                symbol, side = str(entry[0]).upper(), str(entry[1]).strip().lower()
            else:
                continue
            if symbol and side in {"buy", "sell"}:
                self._pending_exits.add((symbol, side))
        if self._pending_exits:
            logger.info(
                "Restored %d pending exit(s) from %s: %s",
                len(self._pending_exits), path, sorted(self._pending_exits),
            )

    def _persist_pending_exits(self) -> None:
        path = getattr(self, "_pending_exits_path", "")
        if not path:
            return
        payload = {
            "pending_exits": [
                {"symbol": symbol, "side": side}
                for symbol, side in sorted(self._pending_exits)
            ],
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        tmp_path = ""
        try:
            directory = os.path.dirname(os.path.abspath(path)) or "."
            os.makedirs(directory, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(
                prefix=".pending_exits.", suffix=".tmp", dir=directory,
            )
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
            os.replace(tmp_path, path)
        except Exception as exc:  # noqa: BLE001 - never break trading
            logger.warning("Could not save pending exits %s: %s", path, exc)
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    # -- notified-deals persistence (Telegram idempotency) ----------------
    def _load_notified_deals(self) -> None:
        path = self._telegram_state_path
        if not path or not os.path.exists(path):
            return
        self._notified_file_existed = True
        try:
            with open(path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except Exception as exc:  # noqa: BLE001 - corrupt state is non-fatal
            logger.warning("Could not read notified deals %s: %s", path, exc)
            return
        entries = (
            payload.get("notified_deals") if isinstance(payload, dict)
            else payload
        )
        if isinstance(entries, dict):
            self._notified_deals = {
                str(k): str(v) for k, v in entries.items() if str(k)
            }
        elif isinstance(entries, list):
            self._notified_deals = {
                str(item): "" for item in entries if str(item)
            }
        if self._notified_deals:
            logger.info(
                "Loaded %d already-notified deal id(s) from %s",
                len(self._notified_deals), path,
            )

    def _persist_notified_deals(self) -> None:
        path = self._telegram_state_path
        if not path:
            return
        # Keep only what deal history can still return (lookback + overlap,
        # plus a day of slack), so the file stays bounded forever.
        cutoff = (
            datetime.now(timezone.utc) - _DEAL_LOOKBACK - _DEAL_OVERLAP
        ).isoformat()
        self._notified_deals = {
            deal_id: when
            for deal_id, when in self._notified_deals.items()
            if not when or when >= cutoff
        }
        payload = {
            "notified_deals": self._notified_deals,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        tmp_path = ""
        try:
            directory = os.path.dirname(os.path.abspath(path)) or "."
            os.makedirs(directory, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(
                prefix=".notified_deals.", suffix=".tmp", dir=directory,
            )
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
            os.replace(tmp_path, path)
        except Exception as exc:  # noqa: BLE001 - never break trading
            logger.warning("Could not save notified deals %s: %s", path, exc)
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    def _entry_filter_reason(self, symbol: str) -> Optional[str]:
        """Reason to refuse a *new entry* for ``symbol``, or ``None``.

        Covers the high-impact USD news blackout and the wide-spread
        filter. Session/rollover/weekend gating lives in the data
        provider's market-open check (``_new_entries_allowed``).
        """
        settings = self.settings
        news_file = str(getattr(settings, "news_events_file", "") or "")
        if news_file:
            self._load_news_calendar()
            if self._news_calendar is None:
                return "USD news calendar unavailable (run ExportUSDEvents.mq5)"
            if not events_file_is_fresh(news_file):
                return "USD news calendar is stale (re-run ExportUSDEvents.mq5)"
            now = datetime.now(timezone.utc)
            if self._news_calendar.in_blackout(now):
                return "high-impact USD news window"
            # An unreadable or outdated export must not look like "no news".
            if self._news_calendar.next_event_after(now) is None:
                return (
                    "USD news calendar has no upcoming events "
                    "(re-run ExportUSDEvents.mq5 with a later ToDate)"
                )
        max_spread_pct = float(getattr(settings, "max_spread_pct", 0.0) or 0.0)
        if max_spread_pct > 0 and self.data_provider is not None:
            quote = None
            getter = getattr(self.data_provider, "get_latest_quote", None)
            if callable(getter):
                try:
                    quote = getter(symbol)
                except Exception:  # noqa: BLE001
                    quote = None
            if quote:
                try:
                    bid_f, ask_f = float(quote.get("bid")), float(quote.get("ask"))
                except (TypeError, ValueError):
                    bid_f = ask_f = 0.0
                mid = (bid_f + ask_f) / 2.0
                if mid > 0 and (ask_f - bid_f) / mid > max_spread_pct:
                    return f"spread too wide ({ask_f - bid_f:.2f})"
        return None

    def _load_news_calendar(self) -> None:
        """Load the events file, and again whenever it is exported anew."""
        path = str(getattr(self.settings, "news_events_file", "") or "")
        if not path:
            return
        try:
            mtime: Optional[float] = os.path.getmtime(path)
        except OSError:
            mtime = None
        if mtime is not None and mtime == self._news_mtime:
            return
        self._news_mtime = mtime
        self._news_calendar = UsdEventCalendar.load(
            path,
            before_minutes=int(getattr(self.settings, "news_blackout_before_minutes", 15) or 0),
            after_minutes=int(getattr(self.settings, "news_blackout_after_minutes", 30) or 0),
        )

    def _account_after_close(
        self,
        account: Dict[str, Any],
        closed: List[Dict[str, Any]],
        side: str,
        summary: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """Account state for sizing a flip, with the closing loss counted.

        Deals are read again so the loss just taken reduces today's budget
        before the new side is sized. If the broker has not published the
        closing deal yet, the position's last known loss is reserved instead.
        """
        if not self._sync_deals(summary):
            return None  # Never reopen while the closing loss is unknown.
        unrecorded = 0.0
        for position in closed:
            position_id = int(
                position.get("identifier") or position.get("ticket") or 0
            )
            if position_id and position_id in self._recorded_exits:
                continue
            unrealized = position.get("unrealized_pl")
            if unrealized is None:
                unrealized = position.get("unrealized_pnl")
            result = float(unrealized or 0.0) + float(position.get("swap") or 0.0)
            unrecorded += max(0.0, -result)
        if unrecorded <= 0:
            return account
        logger.info(
            "Reserving $%.2f for the %s flip: closing deal not in history yet",
            unrecorded, side,
        )
        return {
            **account,
            "unrecorded_loss_usd": unrecorded + float(
                account.get("unrecorded_loss_usd") or 0.0
            ),
        }

    def _review_after_missed_bars(
        self, bars: Dict[str, List[Dict[str, Any]]], summary: Dict[str, Any],
    ) -> None:
        """Review open positions when closed bars went by without a look.

        The strategy only reports a cross on the newest closed bar. After a
        lost connection or stale prices a cross may lie further back, and the
        position would stay open against the trend until the next one.
        """
        missed: Dict[str, List[Dict[str, Any]]] = {}
        for symbol, symbol_bars in bars.items():
            stamps = [str(bar.get("timestamp", "")) for bar in symbol_bars[-2:]]
            previous = self._evaluated_bars.get(symbol)
            if previous is not None and previous not in stamps:
                missed[symbol] = symbol_bars
            self._evaluated_bars[symbol] = stamps[-1]
        if missed:
            logger.warning(
                "Bars closed unseen for %s; reviewing open positions",
                ", ".join(missed),
            )
            self._review_positions(missed, summary)

    def _review_positions_at_startup(self) -> None:
        """Close or keep open positions per current strategy state.

        A cross that happened while the bot was off never re-emits, so at
        startup each held position is compared with the strategy's current
        desired side (MA state on closed bars): opposite -> pending exit
        (executed on the first pass), aligned -> the exit is cancelled.
        """
        if self.broker_adapter is None or self.strategy is None:
            return
        if not callable(getattr(self.strategy, "desired_side", None)):
            return
        summary: Dict[str, Any] = {"errors": []}
        bars = self._load_bars(summary)
        if bars:
            self._review_positions(bars, summary)

    def _review_positions(
        self, bars: Dict[str, List[Dict[str, Any]]], summary: Dict[str, Any],
    ) -> None:
        """Queue exits for positions held against the current MA state."""
        desired_fn = getattr(self.strategy, "desired_side", None)
        if not callable(desired_fn):
            return
        positions = self._fetch_positions(summary)
        if not positions:
            return
        for position in positions:
            symbol = str(position.get("symbol", "")).upper()
            if not symbol or symbol not in bars:
                continue
            try:
                desired = desired_fn(bars[symbol])
            except Exception as exc:  # noqa: BLE001
                logger.warning("Position review failed for %s: %s", symbol, exc)
                continue
            is_short = str(position.get("side", "long")).lower() == "short"
            if desired == "sell" and not is_short:
                self._add_pending_exit(symbol, "sell")
                logger.warning(
                    "Position review: %s is long but trend is down; closing",
                    symbol,
                )
            elif desired == "buy" and is_short:
                self._add_pending_exit(symbol, "buy")
                logger.warning(
                    "Position review: %s is short but trend is up; closing",
                    symbol,
                )
            elif desired == "buy" and not is_short:
                self._discard_pending_exit(symbol, "sell")
            elif desired == "sell" and is_short:
                self._discard_pending_exit(symbol, "buy")

    def reconcile_startup(self) -> None:
        """Reconcile broker positions/orders before the first iteration.

        Recovers fills and order state that changed while the bot was down,
        so the first trading decision is based on current broker truth.
        """
        if self.order_manager is None or self.broker_adapter is None:
            return
        summary: Dict[str, Any] = {"errors": []}
        try:
            self._reconcile(summary)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Startup reconciliation failed: %s", exc)
        for message in summary.get("errors", ()):
            logger.warning("Startup reconciliation: %s", message)
        try:
            self._review_positions_at_startup()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Startup position review failed: %s", exc)

    def _finish(self, summary: Dict[str, Any]) -> Dict[str, Any]:
        """Record iteration errors on shared state and return the summary."""
        recorder = getattr(self.state, "record_error", None)
        if callable(recorder):
            for message in summary.get("errors", ()):
                try:
                    recorder(message)
                except Exception:  # noqa: BLE001
                    pass
        self._report_status(summary["errors"])
        self.reporter.status([e for e in summary["errors"] if e != _HALTED])
        self.reporter.daily_summary()
        self._maybe_heartbeat(summary)
        # Phase C: publish live state to Supabase for the web dashboard.
        publisher = getattr(self, "state_publisher", None)
        if publisher is not None:
            try:
                publisher.publish(self)
            except Exception as exc:  # noqa: BLE001
                logger.warning("state publish failed: %s", exc)
        return summary

    def _heartbeat_snapshot(self, summary: Dict[str, Any]) -> Dict[str, Any]:
        """Truthful health snapshot for the heartbeat line."""
        connected: Optional[bool] = None
        checker = getattr(self.broker_adapter, "is_connected", None)
        if callable(checker):
            try:
                connected = bool(checker())
            except Exception:  # noqa: BLE001 - report unknown, not OK
                connected = False
        # Refresh the open-position count when the broker can answer.
        counter = getattr(self.broker_adapter, "get_positions", None)
        if callable(counter):
            try:
                positions = counter()
                if positions is not None:
                    self._last_open_positions = len(positions)
            except Exception:  # noqa: BLE001 - keep last known count
                pass
        errors = [e for e in summary.get("errors", []) if e != _HALTED]
        data_fresh = bool(getattr(self, "_last_data_fresh", True))
        risk_halted: Optional[bool] = None
        risk_halt_reason = ""
        if self.risk_engine is not None:
            checker = getattr(self.risk_engine, "is_halted", None)
            if callable(checker):
                try:
                    risk_halted = bool(checker())
                    risk_halt_reason = str(
                        getattr(self.risk_engine, "halt_reason", "") or ""
                    )
                except Exception:  # noqa: BLE001 - unknown risk state is degraded
                    risk_halted = None
        ok = (
            connected is not False
            and data_fresh
            and not errors
            and risk_halted is False
        )
        watchlist = list(getattr(self.settings, "watchlist", []) or [])
        symbol = watchlist[0] if watchlist else ""
        return {
            "ok": ok,
            "broker_connected": bool(connected),
            "data_fresh": data_fresh,
            "risk_halted": risk_halted,
            "risk_halt_reason": risk_halt_reason,
            "symbol": symbol,
            "timeframe": str(
                getattr(self.settings, "indicator_timeframe", "") or ""
            ),
            "last_bar": self._last_bar_times.get(str(symbol).upper(), "unknown"),
            "last_evaluation": (
                self._last_evaluation_at.isoformat(timespec="seconds")
                if self._last_evaluation_at else "unknown"
            ),
            "last_signal": self._last_signal_result,
            "last_suppression": self._last_suppression,
            "open_positions": self._last_open_positions,
            "last_order_attempt": self._last_order_attempt,
            "iteration": self._iteration,
            "errors": errors,
        }

    def _maybe_heartbeat(self, summary: Dict[str, Any]) -> None:
        """Log a heartbeat every configured interval; Telegram if enabled.

        The local log line is always written (so "is it alive?" is answerable
        from the log file), while the Telegram copy is sent only when
        ``TELEGRAM_NOTIFY_HEARTBEAT=true``. An unhealthy state is reported
        as DEGRADED here and by the persistent-problem alerts separately.
        """
        try:
            interval_minutes = int(
                getattr(self.settings, "telegram_heartbeat_interval_minutes", 5)
                or 5
            )
        except (TypeError, ValueError):
            interval_minutes = 5
        now_mono = time.monotonic()
        if now_mono - self._heartbeat_last_mono < interval_minutes * 60:
            return
        self._heartbeat_last_mono = now_mono
        snapshot = self._heartbeat_snapshot(summary)
        lines = self.reporter.heartbeat(snapshot)
        if not lines:
            lines = self.reporter.heartbeat_lines(snapshot)
        text = " | ".join(lines)
        if snapshot["ok"]:
            logger.info("%s", text)
        else:
            logger.warning("%s", text)

    def _report_status(self, errors: List[str]) -> None:
        """Log whether the bot can trade: on every change, then periodically.

        Without this, a lost connection or old prices look the same on screen
        as a healthy bot that is waiting for a signal.
        """
        status = "; ".join(errors)
        due = self._iteration - self._status_iteration >= _STATUS_EVERY
        if status == self._reported_status and not due:
            return
        self._reported_status = status
        self._status_iteration = self._iteration
        if status:
            logger.warning("Status: problem on this pass: %s", status)
        else:
            logger.info(
                "Status: OK, connected with live prices, watching %s",
                ", ".join(self.settings.watchlist),
            )

    def _alert(self, message: str, level: str = "error") -> None:
        """Forward an alert to monitoring; never let it break the loop."""
        if self.monitoring is None:
            return
        try:
            self.monitoring.alert(message, level=level)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Monitoring alert failed: %s", exc)

    def _sync_monitoring_breaker(
        self, tripped: bool, reason: str = "",
    ) -> None:
        """Mirror the risk engine's breaker onto the health monitor."""
        if self.monitoring is None:
            return
        sync = getattr(self.monitoring, "set_circuit_breaker", None)
        if not callable(sync):
            return
        try:
            sync(tripped, reason)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Monitoring breaker sync failed: %s", exc)

    def _sentiment_block_reason(
        self,
        side: str,
        held_long: bool,
        held_short: bool,
        allow_short: bool,
    ) -> Optional[str]:
        """Return why news sentiment vetoes this entry, or None to allow.

        Only entry/flip openings are gated: pure exits (closing a long
        with shorts disabled, or a signal agreeing with the held side)
        always pass. A buy is blocked when headlines are strongly
        gold-hostile (score <= -threshold), a sell when strongly
        gold-supportive (score >= threshold). An unavailable score
        blocks only when news_sentiment_fail_closed is set.
        """
        provider = self.news_sentiment_provider
        if provider is None:
            return None
        is_entry = (side == "buy" and not held_long) or (
            side == "sell" and allow_short and not held_short
        )
        if not is_entry:
            return None
        score_fn = getattr(provider, "score", None)
        if not callable(score_fn):
            return None
        try:
            raw_score = score_fn()
        except Exception:  # noqa: BLE001 - provider must never stall entries
            raw_score = None
        raw_threshold = getattr(
            self.settings, "news_sentiment_block_threshold", 0.35,
        )
        threshold = 0.35 if raw_threshold is None else float(raw_threshold)
        if raw_score is None:
            if bool(getattr(self.settings, "news_sentiment_fail_closed", False)):
                return "NEWS SENTIMENT unavailable (fail-closed)"
            return None
        score = float(raw_score)
        if side == "buy" and score <= -threshold:
            return f"NEWS SENTIMENT bearish ({score:+.2f})"
        if side == "sell" and score >= threshold:
            return f"NEWS SENTIMENT bullish ({score:+.2f})"
        return None

    def _record_entry_suppression(
        self, reason: SuppressionReason, symbol: str, detail: str,
    ) -> None:
        """Emit and retain one stable diagnostic for a suppressed entry."""
        payload = {
            "reason": reason.value,
            "symbol": str(symbol or "").upper(),
            "detail": " ".join(str(detail or "").splitlines()),
            "ts": datetime.now(timezone.utc).isoformat(),
        }
        self._last_suppression = payload
        recorder = getattr(self.state, "record_suppression", None)
        if callable(recorder):
            recorder(payload)
        logger.info(
            "ENTRY_SUPPRESSED reason=%s symbol=%s detail=%s",
            payload["reason"], payload["symbol"], payload["detail"],
        )

    @staticmethod
    def _entry_filter_suppression_reason(detail: str) -> SuppressionReason:
        normalized = str(detail or "").lower()
        if "news" in normalized or "event" in normalized:
            return SuppressionReason.NEWS_BLACKOUT
        if "spread" in normalized:
            return SuppressionReason.SPREAD_TOO_WIDE
        return SuppressionReason.OTHER

    @staticmethod
    def _global_suppression_reason(
        reasons: List[str],
    ) -> tuple[SuppressionReason, str]:
        detail = "; ".join(reasons)
        normalized = detail.lower()
        if "risk halted:" in normalized:
            return SuppressionReason.RISK_HALTED, detail
        if "broker positions unavailable" in normalized:
            return SuppressionReason.BROKER_UNREACHABLE, detail
        if "market/session entry gate closed" in normalized:
            return SuppressionReason.SESSION_CLOSED, detail
        if "realized loss history unavailable" in normalized:
            return SuppressionReason.BROKER_UNREACHABLE, detail
        return SuppressionReason.OTHER, detail

    @staticmethod
    def _risk_suppression_reason(
        decision: Dict[str, Any],
    ) -> SuppressionReason:
        reason = str(
            decision.get("rejection_reason") or decision.get("reason") or ""
        ).lower()
        rule_names = {
            str(rule.get("name", "")).lower()
            for rule in decision.get("rules", [])
            if isinstance(rule, dict)
        }
        if "circuit_breaker" in rule_names or reason.startswith("halted:"):
            return SuppressionReason.RISK_HALTED
        if "daily_loss_limit" in rule_names or "daily loss limit" in reason:
            return SuppressionReason.DAILY_LOSS_LIMIT
        if "daily_performance" in rule_names:
            if "profit target" in reason:
                return SuppressionReason.DAILY_PROFIT_TARGET
            if "max trades per day" in reason:
                return SuppressionReason.MAX_TRADES_PER_DAY
            if "cooldown" in reason or "consecutive-loss" in reason:
                return SuppressionReason.COOLDOWN
        if "symbol_not_held" in rule_names or "already holding position" in reason:
            return SuppressionReason.SYMBOL_ALREADY_HELD
        if "position_size" in rule_names:
            if "daily" in reason and "budget" in reason:
                return SuppressionReason.DAILY_LOSS_LIMIT
            return SuppressionReason.MIN_SIZE
        if (
            "smallest tradable size" in reason
            or "quantity is zero" in reason
            or "computed quantity" in reason
            or "stop distance is zero" in reason
            or "no usable price" in reason
            or "no usable equity" in reason
        ):
            return SuppressionReason.MIN_SIZE
        return SuppressionReason.OTHER

    @staticmethod
    def _committee_reason(
        decision: Optional[Any], fallback: str,
    ) -> SuppressionReason:
        rationale = str(getattr(decision, "rationale", "") or fallback).lower()
        if "consensus requirement" in rationale or "consensus not met" in rationale:
            return SuppressionReason.COMMITTEE_CONSENSUS
        if "confidence" in rationale or "no consensus" in rationale:
            return SuppressionReason.COMMITTEE_LOW_CONFIDENCE
        return SuppressionReason.OTHER

    @staticmethod
    def _exit_only_detail(signal: Dict[str, Any]) -> str:
        metadata = signal.get("metadata") or {}
        if not isinstance(metadata, dict):
            return "signal is exit-only"
        regime = metadata.get("regime")
        if isinstance(regime, dict) and regime.get("state"):
            return f"entry blocked by regime {regime['state']}"
        quality = metadata.get("quality_score")
        if quality is not None:
            return f"entry marked exit-only by signal quality score {quality}"
        return "signal is exit-only"

    def _new_entries_allowed(self) -> bool:
        """Return True when the session rules permit new entries.

        Exits and protection are never gated by this method. The provider's
        market-open check covers the weekend close, the Sunday-evening open
        and the daily-rollover blackout (all in market-local time).
        """
        provider = self.data_provider
        if provider is None:
            return True
        if bool(getattr(self.settings, "time_filter_enabled", True)):
            open_check = getattr(provider, "is_market_open", None)
            if callable(open_check):
                try:
                    if not bool(open_check()):
                        return False
                except Exception as exc:  # noqa: BLE001 - fail closed
                    logger.warning("Market-open check failed: %s", exc)
                    return False
        return True

    def _assessment_positions(
        self, positions: List[Dict[str, Any]], summary: Dict[str, Any],
    ) -> List[Dict[str, Any]]:
        """Positions plus synthetic entries for symbols with working orders."""
        result = [dict(position) for position in positions]
        seen = {
            str(position.get("symbol", "")).upper()
            for position in result
        }
        for symbol in self._open_order_symbols(summary):
            if symbol in seen:
                continue
            seen.add(symbol)
            result.append({
                "symbol": symbol,
                "qty": 1.0,
                "side": "long",
                "pending": True,
            })
        return result

    def _open_order_symbols(self, summary: Dict[str, Any]) -> set[str]:
        """Symbols that currently have a working entry order."""
        symbols: set[str] = set()
        if self.order_manager is not None:
            getter = getattr(self.order_manager, "get_active_orders", None)
            if callable(getter):
                try:
                    for order in getter() or ():
                        symbol = str(order.get("symbol", "")).upper()
                        if symbol:
                            symbols.add(symbol)
                except Exception as exc:  # noqa: BLE001
                    summary["errors"].append(
                        f"active order fetch failed: {exc}"
                    )
        if self.broker_adapter is not None:
            getter = getattr(self.broker_adapter, "get_orders", None)
            if callable(getter):
                try:
                    for order in getter() or ():
                        status = str(order.get("status", "")).lower()
                        if not (
                            order.get("is_open")
                            or status in OPEN_STATES
                        ):
                            continue
                        symbol = str(order.get("symbol", "")).upper()
                        if symbol:
                            symbols.add(symbol)
                except Exception as exc:  # noqa: BLE001
                    summary["errors"].append(
                        f"open order fetch failed: {exc}"
                    )
        return symbols

    @staticmethod
    def _append_pending_position(
        positions: List[Dict[str, Any]],
        signal: Dict[str, Any],
        decision: Dict[str, Any],
    ) -> None:
        """Reserve a slot immediately so later signals see this approval."""
        symbol = str(signal.get("symbol", "")).upper()
        if not symbol:
            return
        if any(
            str(position.get("symbol", "")).upper() == symbol
            for position in positions
        ):
            return
        try:
            qty = abs(float(decision.get("qty") or 0.0))
        except (TypeError, ValueError):
            qty = 0.0
        positions.append({
            "symbol": symbol,
            "qty": qty if qty > 0 else 1.0,
            "side": (
                "short"
                if str(signal.get("side", "buy")).strip().lower() == "sell"
                else "long"
            ),
            "pending": True,
        })

    def _handle_close(
        self,
        signal: Dict[str, Any],
        positions: List[Dict[str, Any]],
        assess_positions: List[Dict[str, Any]],
        closed_symbols: set[str],
        summary: Dict[str, Any],
        *,
        position_side: str,
    ) -> bool:
        """Close every held position of ``position_side`` for the symbol.

        Returns True when all closes were accepted by the broker. Exchange
        protection and outstanding conditional orders must be checked at the
        broker; this method does not assume attached stops exist.
        """
        symbol = str(signal.get("symbol", "")).upper()
        want_short = position_side == "short"
        held = [
            pp for pp in positions
            if str(pp.get("symbol", "")).upper() == symbol
            and float(pp.get("qty") or 0) != 0
            and (str(pp.get("side", "long")).lower() == "short") == want_short
        ]
        if not symbol or symbol in closed_symbols or not held:
            return False

        # A hedging account can hold several positions in one symbol.
        results = [
            self._close_held(signal, position, summary) for position in held
        ]
        if not all(results):
            return False  # still pending; retried on the next pass

        self._discard_pending_exit(symbol, "buy" if want_short else "sell")
        closed_symbols.add(symbol)
        assess_positions[:] = [
            pp for pp in assess_positions
            if str(pp.get("symbol", "")).upper() != symbol
        ]
        return True

    def _close_held(
        self,
        signal: Dict[str, Any],
        position: Dict[str, Any],
        summary: Dict[str, Any],
    ) -> bool:
        """Close one open position. Returns True when the broker accepted."""
        symbol = str(position.get("symbol", "")).upper()
        qty = abs(float(position.get("qty") or 0))
        is_short = str(position.get("side", "long")).lower() == "short"
        signal_id = signal.get("signal_id")
        ticket = position.get("ticket")
        if ticket and signal_id:
            signal_id = f"{signal_id}:{ticket}"
        order = {
            "order_id": str(uuid.uuid4()),
            "symbol": symbol,
            "side": "buy" if is_short else "sell",
            "quantity": qty,
            "order_type": "market",
            "position_ticket": ticket,
            "signal_id": signal_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            submitted = self._submit_order(order, summary)
        except Exception as exc:  # noqa: BLE001
            summary["failed"] += 1
            summary["errors"].append(f"exit order failed for {symbol}: {exc}")
            logger.error("Exit order failed for %s: %s", symbol, exc, exc_info=True)
            self.reporter.close_failed(symbol, str(order.get("side") or "sell"), ticket, str(exc))
            return False
        if submitted is None:
            summary["failed"] += 1
            summary["errors"].append(f"exit order submission failed for {symbol}")
            failure_text = ""
            lookup = getattr(self.order_manager, "submission_failure", None)
            if callable(lookup):
                try:
                    failure_text = str(lookup(str(order.get("order_id"))) or "")
                except Exception:  # noqa: BLE001
                    failure_text = ""
            self._last_order_attempt = f"CLOSE {symbol} FAILED"
            self.reporter.close_failed(
                symbol, str(order.get("side") or "sell"), ticket,
                failure_text or "The broker did not accept the order.",
            )
            return False

        summary["orders"] += 1
        summary["exits"] += 1
        self.state.increment("orders_submitted")
        if self.database is not None:
            try:
                self.database.save_order(submitted)
            except Exception as exc:  # noqa: BLE001
                logger.warning("failed to save exit order: %s", exc)
        logger.info("Closed position %s (qty=%.4f)", symbol, qty)
        return True

    def _run_supervisor(
        self, summary: Dict[str, Any], bars: Dict[str, List[Dict[str, Any]]],
    ) -> None:
        """Phase B: evaluate and execute active exits for open trades.

        Runs after reconciliation so positions and fills are current. Each
        :class:`ExitAction` is closed through the normal exit path
        (:meth:`_close_held`); a position the broker already closed simply
        won't be reported and is skipped by the supervisor's reconcile.
        """
        if self.supervisor is None:
            return
        positions = self._fetch_positions(summary)
        if not positions:
            return
        # Portfolio risk sees every account position, but the supervisor may
        # manage only positions explicitly owned by this adapter. A manual or
        # out-of-watchlist position must never be auto-closed by bot logic.
        positions = [
            position for position in positions
            if position.get("managed", True) is not False
        ]
        if not positions:
            return
        try:
            actions: List[ExitAction] = self.supervisor.update(positions, bars)
        except Exception as exc:  # noqa: BLE001
            summary["errors"].append(f"supervisor error: {exc}")
            logger.warning("Trade supervisor failed: %s", exc)
            return

        # Keep the supervisor's breakeven/trailing stop on the exchange too.
        # The local supervisor is not a substitute for a server-side stop.
        sync_stop = getattr(self.broker_adapter, "update_stop_loss", None)
        get_stops = getattr(self.supervisor, "protective_stop_levels", None)
        if callable(sync_stop) and callable(get_stops):
            for symbol, stop_price in get_stops().items():
                try:
                    if not sync_stop(symbol, stop_price):
                        reason = f"exchange stop update failed for {symbol}"
                        summary["errors"].append(reason)
                        if self.risk_engine is not None:
                            self.risk_engine.trip_circuit_breaker(reason)
                        self._alert(reason, level="critical")
                        break
                except Exception as exc:  # noqa: BLE001
                    reason = f"exchange stop update failed for {symbol}: {exc}"
                    summary["errors"].append(reason)
                    if self.risk_engine is not None:
                        self.risk_engine.trip_circuit_breaker(reason)
                    self._alert(reason, level="critical")
                    break

        for action in actions:
            pos_side = str(action.state.get("side", "long")).lower()
            signal = {
                "symbol": action.symbol,
                "side": action.side,
                "signal_id": f"supervisor:{action.reason}:{action.symbol}",
            }
            position = {
                "symbol": action.symbol,
                "side": pos_side,
                "qty": action.qty,
                "ticket": action.ticket,
            }
            logger.info(
                "Supervisor %s %s (%s) entry=%.5f current=%.5f pnl=%.2f%%",
                action.reason, action.symbol, action.side,
                action.entry_price, action.current_price, action.pnl_pct * 100,
            )
            ok = self._close_held(signal, position, summary)
            if ok:
                self.supervisor.drop(action.symbol)
                self._discard_pending_exit(action.symbol, action.side)
                # _close_held already counted the order/exit in the summary.
            else:
                # Close failed (rejected/not filled): keep watching it and
                # retry next pass; it stays tracked by the supervisor.
                summary["failed"] += 1
                summary["errors"].append(
                    f"supervisor exit failed for {action.symbol} ({action.reason})"
                )

    def _fetch_account(self, summary: Dict[str, Any]) -> Dict[str, Any]:
        if self.broker_adapter is None:
            return {}
        try:
            account = self.broker_adapter.get_account()
            if account:
                setter = getattr(self.state, "set_equity", None)
                if callable(setter):
                    setter(account.get("equity"))
            return account or {}
        except Exception as exc:  # noqa: BLE001
            summary["errors"].append(f"account fetch failed: {exc}")
            self.state.set_data_stale(True)
            return {}

    def _fetch_positions(
        self, summary: Dict[str, Any],
    ) -> Optional[List[Dict[str, Any]]]:
        """Open positions, or ``None`` when the broker could not say."""
        if self.broker_adapter is None:
            return []
        try:
            positions = self.broker_adapter.get_positions()
            if positions is None:
                raise RiskDataUnavailableError("broker returned no position snapshot")
            self._last_open_positions = len(positions)
            return positions
        except Exception as exc:  # noqa: BLE001
            summary["errors"].append(f"position fetch failed: {exc}")
            self.state.set_data_stale(True)
            return None

    def _build_order(
        self, signal: Dict[str, Any], decision: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Build the broker order from the risk decision, not the raw signal."""
        return {
            "order_id": str(uuid.uuid4()),
            "symbol": signal.get("symbol"),
            "side": signal.get("side", "buy"),
            "quantity": decision.get("qty"),
            "order_type": "market",
            "stop_price": decision.get("stop_price"),
            "limit_price": decision.get("limit_price"),
            "signal_id": signal.get("signal_id"),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }

    def _submit_order(
        self, order: Dict[str, Any], summary: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        if self.order_manager is not None:
            return self.order_manager.submit(order)
        if self.broker_adapter is not None:
            return self.broker_adapter.submit_order(order)
        return None

    @staticmethod
    def _iter_broker_orders(
        orders: List[Dict[str, Any]],
    ):
        """Yield broker orders (no nested bracket legs)."""
        for order in orders or ():
            if isinstance(order, dict):
                yield order

    def _reconcile(self, summary: Dict[str, Any]) -> None:
        if self.order_manager is None or self.broker_adapter is None:
            return
        try:
            positions = self.broker_adapter.get_positions()
            if positions is None:
                raise RiskDataUnavailableError("broker returned no position snapshot")
            self._last_open_positions = len(positions)

            # Exchanges with native conditional orders must prove that every
            # open position still has matching SL and TP coverage. A failed
            # check blocks new entries through the independent circuit breaker.
            protection_check = getattr(
                self.broker_adapter, "reconcile_protection", None,
            )
            if callable(protection_check) and not protection_check(positions):
                reason = "exchange protective-order reconciliation failed"
                prot_symbol = ""
                if positions:
                    try:
                        prot_symbol = str(
                            positions[0].get("symbol", "") or ""
                        ).upper()
                    except (AttributeError, TypeError):
                        prot_symbol = ""
                self._record_entry_suppression(
                    SuppressionReason.PROTECTIVE_ORDERS_MISSING, prot_symbol,
                    reason,
                )
                # Do NOT trip the circuit breaker here: a protection gap on
                # existing positions must not blanket-suppress every new
                # entry. The binance adapter still requires SL/TP before
                # accepting any order, so the protection invariant holds at
                # the order-submission level. Log critically and let the
                # risk engine's normal gates decide per-entry.
                logger.critical(
                    "Protective orders missing for %s: %s — entries not "
                    "blanket-suppressed; check existing positions",
                    prot_symbol or "<unknown>", reason,
                )
                raise RiskDataUnavailableError(reason)
                raise RiskDataUnavailableError(reason)

            orders = self.broker_adapter.get_orders() or []

            # Detect new fills/terminal states before the manager reconciles
            # so partial-fill deltas are applied exactly once.
            self._process_fills(orders, summary)
            self._sync_deals(summary)
            self.order_manager.reconcile(positions, orders)

            if self.database is not None:
                for order in self._iter_broker_orders(orders):
                    if not order.get("order_id"):
                        continue
                    try:
                        self.database.save_order(order)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("failed to save order state: %s", exc)
                for position in positions:
                    try:
                        self.database.save_position(position)
                    except Exception:  # noqa: BLE001
                        pass
                pruner = getattr(self.database, "prune_positions", None)
                if callable(pruner):
                    try:
                        pruner({
                            str(p.get("symbol", "")).upper()
                            for p in positions
                            if p.get("symbol")
                        })
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("failed to prune positions: %s", exc)

            # A realized loss can trip the breaker below; persist the event.
            if (
                self.risk_engine is not None
                and self.risk_engine.is_halted()
            ):
                self._report_halt("daily loss limit reached")
        except Exception as exc:  # noqa: BLE001
            summary["errors"].append(f"reconciliation failed: {exc}")
            self.state.set_data_stale(True)
            logger.warning("Reconciliation failed: %s", exc)

    def _sync_deals(self, summary: Dict[str, Any]) -> bool:
        """Record new broker deals and feed losses to the risk engine.

        Deal history is the only place the broker reports fills and positions closed
        by their stop-loss or take-profit. Returns False when it could not be
        read, in which case today's losses are unknown and entries must wait.
        """
        get_deals = getattr(self.broker_adapter, "get_deals", None)
        if not callable(get_deals):
            return True  # fills arrive through get_orders() instead
        now = datetime.now(timezone.utc)
        since = (
            now - _DEAL_LOOKBACK if self._deals_synced_at is None
            else self._deals_synced_at - _DEAL_OVERLAP
        )
        try:
            deals = get_deals(since)
        except Exception as exc:  # noqa: BLE001
            summary["errors"].append(f"deal history unavailable: {exc}")
            self.state.set_data_stale(True)
            return False
        if deals is None:
            summary["errors"].append("deal history unavailable or incomplete")
            self.state.set_data_stale(True)
            return False
        try:
            # Income entries are cash movements, not confirmed trade fills.
            self.reporter.remember_entries([
                deal for deal in deals if deal.get("record_type") != "income"
            ])
            for deal in deals:
                deal_id = str(deal["deal_id"])
                if deal_id not in self._processed_deals:
                    self._record_deal(deal, summary)
                    self._processed_deals.add(deal_id)
                self._publish_deal(deal)
        except Exception as exc:  # noqa: BLE001 - incomplete risk accounting blocks entries
            summary["errors"].append(f"deal processing failed: {exc}")
            self.state.set_data_stale(True)
            logger.warning("Deal processing failed: %s", exc)
            return False
        self._deals_synced_at = now
        return True

    def _publish_deal(self, deal: Dict[str, Any]) -> None:
        """Retry failed publications without repeating confirmed writes this run."""
        publisher = getattr(self, "state_publisher", None)
        deal_id = str(deal.get("deal_id") or "")
        if (publisher is None or not deal_id or deal_id in self._published_deals
                or getattr(publisher, "configured", True) is False
                or getattr(publisher, "publish_trades", True) is False):
            return
        try:
            if publisher.publish_trade(deal):
                self._published_deals.add(deal_id)
        except Exception as exc:  # noqa: BLE001 - publishing never blocks trading
            logger.debug("trade publish failed for %s: %s", deal_id, exc)

    def _record_deal(self, deal: Dict[str, Any], summary: Dict[str, Any]) -> None:
        if deal.get("record_type") == "income":
            # Binance income records carry no fill price, side or true
            # position id; do not invent a trade or a TRADE OPENED alert.
            # REALIZED_PNL is a closed trade's realized result (either
            # sign): it updates the daily performance state (today's net
            # P&L and the consecutive-loss streak); negative results also
            # keep flowing through record_loss for the daily loss limit.
            if (
                str(deal.get("income_type") or "").upper() == "REALIZED_PNL"
                and self.risk_engine is not None
                and callable(getattr(self.risk_engine, "record_trade_result", None))
            ):
                try:
                    self.risk_engine.record_trade_result(
                        deal["net"], when=deal["time"], ref=deal["deal_id"],
                    )
                except Exception as exc:  # noqa: BLE001
                    summary["errors"].append(f"trade result recording failed: {exc}")
                    logger.warning(
                        "Could not record trade result %s: %s",
                        deal["deal_id"], exc,
                    )
            elif deal["net"] < 0 and self.risk_engine is not None:
                # Fees, funding and other debits conservatively count
                # against the daily loss budget, but are not trade results:
                # they never set the streak or the profit target.
                self.risk_engine.record_loss(
                    -deal["net"], when=deal["time"], ref=deal["deal_id"],
                )
            logger.info("Binance income %s %s: %s USDT", deal.get("income_type"), deal.get("symbol"), deal["net"])
            return
        # Long and short alike: buy entries open longs / close shorts,
        # sell entries open shorts / close longs.
        saved: Any = None
        if self.database is not None:
            fill = {
                "fill_id": f"deal-{deal['deal_id']}",
                "order_id": deal["order_id"],
                "symbol": deal["symbol"],
                "side": deal["side"],
                "quantity": deal["quantity"],
                "price": deal["price"],
                "filled_at": deal["time"].isoformat(),
                "realized_pl": deal["net"] if deal["is_exit"] else None,
            }
            try:
                ensure_order = getattr(self.database, "ensure_order", None)
                if callable(ensure_order):
                    ensure_order(fill)
                saved = self.database.save_fill(fill)
            except Exception as exc:  # noqa: BLE001
                summary["errors"].append(f"fill persistence failed: {exc}")
                logger.warning("Could not save deal %s: %s", deal["deal_id"], exc)
        if saved is not None:  # not already recorded before a restart
            self.state.increment("orders_filled")
        # Telegram notification, exactly once per broker deal. The persisted
        # notified set (plus the DB's own dedup) makes restarts, reconnects
        # and history backfills safe: an already-reported deal is never
        # resent, and a deal already in the DB from an earlier run is only
        # marked, not resent. On a first-ever run, deals older than a day
        # are seeded silently (still recorded above and counted for risk).
        deal_id = str(deal.get("deal_id") or "")
        if deal_id and deal_id not in self._notified_deals:
            deal_time = deal.get("time")
            if isinstance(deal_time, datetime) and deal_time.tzinfo is None:
                deal_time = deal_time.replace(tzinfo=timezone.utc)
            seeded = (
                not self._notified_file_existed
                and isinstance(deal_time, datetime)
                and deal_time < self._constructed_at - _DEAL_SEED_AGE
            )
            already_in_db = saved is None and self.database is not None
            if seeded:
                logger.debug("Seeded old deal %s without notifying", deal_id)
            elif not already_in_db:
                self.reporter.deal(deal)
            self._notified_deals[deal_id] = (
                deal_time.isoformat() if isinstance(deal_time, datetime) else ""
            )
            self._persist_notified_deals()
        # An entry deal can also cost money (commission). An exit deal's
        # net is the trade's realized result: feed profits and losses to
        # the daily performance manager; losses also use the daily budget.
        result_recorder = (
            getattr(self.risk_engine, "record_trade_result", None)
            if self.risk_engine is not None else None
        )
        if deal["is_exit"]:
            if callable(result_recorder):
                try:
                    result_recorder(
                        deal["net"], when=deal["time"], ref=deal["deal_id"],
                    )
                except Exception as exc:  # noqa: BLE001
                    summary["errors"].append(f"trade result recording failed: {exc}")
                    logger.warning(
                        "Could not record trade result %s: %s",
                        deal["deal_id"], exc,
                    )
            elif deal["net"] < 0 and self.risk_engine is not None:
                # Legacy risk engine without result recording: losses only.
                self.risk_engine.record_loss(
                    -deal["net"], when=deal["time"], ref=deal["deal_id"],
                )
        elif deal["net"] < 0 and self.risk_engine is not None:
            self.risk_engine.record_loss(
                -deal["net"], when=deal["time"], ref=deal["deal_id"],
            )
        if deal["is_exit"]:
            self._recorded_exits.add(int(deal["position_id"]))
            logger.info(
                "Position %s closed at %.2f, result %.2f",
                deal["position_id"], deal["price"], deal["net"],
            )
        else:
            logger.info(
                "Broker deal confirmed %s %s qty=%s price=%s position=%s",
                str(deal.get("side") or "").upper(), deal.get("symbol"),
                deal.get("quantity"), deal.get("price"),
                deal.get("position_id"),
            )

    def _process_fills(
        self, orders: List[Dict[str, Any]], summary: Dict[str, Any],
    ) -> None:
        """Record newly-filled quantities from broker orders."""
        for order in self._iter_broker_orders(orders):
            order_id = str(order.get("order_id") or "")
            if not order_id:
                continue
            try:
                filled = float(order.get("filled_qty") or 0.0)
            except (TypeError, ValueError):
                continue
            if filled <= 0:
                continue
            already = self._processed_fills.get(order_id, 0.0)
            if filled <= already + 1e-9:
                continue
            try:
                price = float(order.get("filled_avg_price") or 0.0)
            except (TypeError, ValueError):
                price = 0.0
            symbol = str(order.get("symbol", "")).upper()
            side = str(order.get("side", "")).strip().lower()
            if not symbol or side not in {"buy", "sell"} or price <= 0:
                continue

            delta = filled - already
            self._processed_fills[order_id] = filled
            fill = {
                # Deterministic per cumulative fill so restarts and repeated
                # reconciles are idempotent in the DB and the trade ledger.
                "fill_id": f"{order_id}:{filled:g}",
                "order_id": order_id,
                "symbol": symbol,
                "side": side,
                "quantity": delta,
                "price": price,
                "filled_at": (
                    order.get("filled_at")
                    or datetime.now(timezone.utc).isoformat()
                ),
            }

            # Persist the parent/leg order first: fills have a FK to orders.
            if self.database is not None:
                try:
                    self.database.save_order(order)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("failed to save filled order: %s", exc)

            if self.order_manager is not None:
                try:
                    self.order_manager.on_fill({
                        "order_id": order_id,
                        "client_order_id": order.get("client_order_id"),
                        "symbol": symbol,
                        "side": side,
                        "filled_qty": delta,
                        "fill_price": price,
                        "status": order.get("status"),
                    })
                except Exception as exc:  # noqa: BLE001
                    summary["errors"].append(f"fill handling failed: {exc}")
                    logger.warning("Fill handling failed for %s: %s", order_id, exc)

            ledger_result = None
            if self.database is not None:
                try:
                    ledger_result = self.database.save_fill(fill)
                except Exception as exc:  # noqa: BLE001
                    summary["errors"].append(f"fill persistence failed: {exc}")
                    logger.warning("Fill persistence failed for %s: %s", order_id, exc)

            self.state.increment("orders_filled")
            self._apply_realized_pl(fill, ledger_result)

    def _apply_realized_pl(
        self, fill: Dict[str, Any], ledger_result: Any,
    ) -> None:
        """Feed realized closing losses to the risk engine's daily counter.

        Only closing fills produce a ``realized_pl`` ledger result (sell
        closing a long, buy covering a short); entries return a dict
        without one and are skipped.
        """
        if not isinstance(ledger_result, dict):
            return
        realized = ledger_result.get("realized_pl")
        if realized is None:
            return
        try:
            realized = float(realized)
        except (TypeError, ValueError):
            return
        if realized >= 0:
            return
        risk_engine = self.risk_engine
        recorder = getattr(risk_engine, "record_loss", None)
        if not callable(recorder):
            return
        try:
            recorder(abs(realized))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to record realized loss: %s", exc)

    def _save_risk_event(self, event: Dict[str, Any]) -> None:
        if self.database is None:
            return
        try:
            self.database.save_risk_event({
                **event,
                "created_at": datetime.now(timezone.utc).isoformat(),
            })
        except Exception as exc:  # noqa: BLE001
            logger.warning("failed to save risk event: %s", exc)

    def _emit_metrics(self, summary: Dict[str, Any]) -> None:
        if self.monitoring is None:
            return
        try:
            self.monitoring.record_metric("signals_generated", summary["signals"])
            self.monitoring.record_metric("signals_approved", summary["approved"])
            self.monitoring.record_metric("signals_rejected", summary["rejected"])
            self.monitoring.record_metric("orders_submitted", summary["orders"])
            self.monitoring.health_check()
            self.state.touch_heartbeat()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Monitoring metric emission failed: %s", exc)

    def _record_system_event(self, event_type: str, detail: str) -> None:
        if self.database is None:
            return
        try:
            self.database.save_system_event({
                "type": event_type,
                "detail": detail,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            })
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------
    # Run loop entry point
    # ------------------------------------------------------------------
    def run_forever(self, callback_interval_seconds: float = 60.0) -> None:
        """Block running iterations until ``state`` is stopped."""
        self.validate()
        self.state.start(f"session-{uuid.uuid4().hex[:8]}")
        logger.info("Trading engine running (interval=%.1fs)", callback_interval_seconds)

        scheduler = Scheduler(
            self.state,
            interval_seconds=callback_interval_seconds,
        )
        try:
            scheduler.start(self.run_iteration)
            # Keep the main thread alive while the scheduler runs.
            while self.state.is_running() and scheduler.is_running():
                threading.Event().wait(1.0)
        except KeyboardInterrupt:
            logger.info("Interrupted by user")
        finally:
            scheduler.stop()
            self.state.stop()
            logger.info("Trading engine stopped")
