"""Order manager.

Implements the :class:`trading_bot.engine.OrderManager` protocol: submission,
fill handling and reconciliation. It wraps a broker adapter (the Binance testnet
adapter) and keeps an in-memory view of every order the bot has submitted,
deduplicating submissions by ``client_order_id`` so a retry never double-fills.

Responsibilities
----------------
* Translate an engine order dict into a broker market-order call (with
  stop-loss/take-profit attached when the risk decision carries them).
* Track each order's lifecycle (pending -> open -> filled/cancelled/rejected).
* Apply fills (full or partial) via :meth:`on_fill`.
* Reconcile the in-memory view against broker-reported positions and orders
  via :meth:`reconcile`, marking terminal orders and surfacing any fills the
  engine missed.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from trading_bot.exceptions import OrderStateError
from trading_bot.logging_config import get_logger
from trading_bot.order.lifecycle import (
    TERMINAL_STATES,
    Order,
    normalize_status,
    valid_transition,
)

logger = get_logger(__name__)


def _as_optional_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class OrderManager:
    """Order submission, fill tracking and reconciliation.

    Parameters
    ----------
    broker_adapter:
        Broker adapter used to actually place orders. May be ``None`` in
        which case submissions are recorded locally but never sent to the
        broker (useful for offline tests).

    """

    def __init__(
        self,
        broker_adapter: Optional[Any] = None,
        *,
        submission_failure_window: int = 2,
    ) -> None:
        self.broker_adapter = broker_adapter
        self._lock = threading.RLock()
        # order_id -> Order
        self._orders: Dict[str, Order] = {}
        # client_order_id -> order_id (dedup index)
        self._by_client_order_id: Dict[str, str] = {}
        # signal_id -> order_id (dedup index)
        self._by_signal_id: Dict[str, str] = {}
        # order_id -> reconcile sequence number when submission failed.
        # Entries are dropped after ``submission_failure_window`` reconciles
        # so a transient failure cannot block a symbol forever.
        self._failed_submissions: Dict[str, int] = {}
        # order_id -> broker failure message (incl. broker error code), so callers
        # can report/notify the real reason instead of a generic failure.
        self._submission_failure_texts: Dict[str, str] = {}
        # order_id -> consecutive reconciles missing from the broker list
        self._vanished_counts: Dict[str, int] = {}
        self._submission_failure_window = max(0, int(submission_failure_window))
        self._reconcile_seq = 0

    # ------------------------------------------------------------------
    # OrderManager protocol
    # ------------------------------------------------------------------
    def submit(self, order: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Submit an order to the broker and track it locally.

        Returns the normalized order dict, or ``None`` when the order could
        not be placed and no existing order was found.
        """
        order = dict(order or {})
        symbol = str(order.get("symbol", "")).upper()
        side = str(order.get("side", "buy")).strip().lower()
        qty = float(order.get("quantity") or order.get("qty") or 0)
        order_type = str(order.get("order_type", "market")).strip().lower()
        client_order_id = str(order.get("client_order_id") or "")
        signal_id = str(order.get("signal_id") or "")
        time_in_force = str(order.get("time_in_force", "day")).strip().lower()
        limit_price = _as_optional_float(
            order.get("limit_price") or order.get("price")
        )
        stop_price = _as_optional_float(order.get("stop_price"))
        use_bracket = stop_price is not None and limit_price is not None

        if not symbol:
            raise OrderStateError("order missing symbol")
        if side not in {"buy", "sell"}:
            raise OrderStateError(f"invalid order side {side!r}")
        if qty <= 0:
            raise OrderStateError(f"order quantity must be positive, got {qty!r}")

        with self._lock:
            # Idempotency: never submit the same client_order_id twice.
            if client_order_id and client_order_id in self._by_client_order_id:
                existing_id = self._by_client_order_id[client_order_id]
                existing = self._orders[existing_id]
                if existing_id in self._failed_submissions:
                    # Unresolved failed submission: report failure rather
                    # than a phantom pending order.
                    return None
                logger.info(
                    "Order %s already submitted via client_order_id %s; not resubmitting",
                    existing_id, client_order_id,
                )
                return existing.to_dict()

            # Idempotency: same signal should not spawn two orders.
            if signal_id and signal_id in self._by_signal_id:
                existing_id = self._by_signal_id[signal_id]
                existing = self._orders[existing_id]
                if existing_id in self._failed_submissions:
                    return None
                logger.info(
                    "Signal %s already has order %s; not resubmitting",
                    signal_id, existing_id,
                )
                return existing.to_dict()

            # Fallback ids are generated under the lock so the counter is safe.
            fallback_client_id = client_order_id or f"tb-{self._next_id():x}"
            fallback_signal_id = signal_id or f"sig-{self._next_id():x}"

            # Create a pending order first so we have an id even if the
            # broker response is lost (uncertain-timeout safety).
            pending = Order(
                order_id=order.get("order_id") or f"ord-{self._next_id():x}",
                client_order_id=client_order_id or fallback_client_id,
                symbol=symbol,
                side=side,
                quantity=qty,
                order_type=order_type,
                limit_price=limit_price,
                stop_price=stop_price,
                time_in_force=time_in_force,
                signal_id=signal_id or fallback_signal_id,
                position_ticket=order.get("position_ticket"),
                status="pending_new",
            )
            self._register_locked(pending)

            if self.broker_adapter is None:
                # Offline mode: record locally, never send anything.
                return pending.to_dict()

        # --- broker call, deliberately outside the lock ------------------
        try:
            submitted = self._submit_to_broker(
                pending, use_bracket=use_bracket,
            )
        except Exception as exc:  # noqa: BLE001 - typed by the adapter
            self._record_submission_failure(pending.order_id, exc)
            return None

        with self._lock:
            if submitted is None:
                self._record_submission_failure_locked(pending.order_id)
                return None

            # Broker acknowledged: adopt its ids/status and clear any failure
            # marker (an uncertain timeout may have been resolved here).
            self._failed_submissions.pop(pending.order_id, None)
            self._submission_failure_texts.pop(pending.order_id, None)
            broker_id = str(
                submitted.get("order_id")
                or submitted.get("id")
                or pending.order_id
            )
            broker_client_id = str(
                submitted.get("client_order_id") or pending.client_order_id
            )
            if broker_id != pending.order_id:
                self._rekey_locked(pending.order_id, broker_id)
            pending.order_id = broker_id
            pending.client_order_id = broker_client_id
            pending.status = normalize_status(
                submitted.get("status", "new")
            )
            pending.filled_qty = float(submitted.get("filled_qty") or 0)
            pending.avg_fill_price = float(submitted.get("filled_avg_price") or 0)
            pending.updated_at = submitted.get(
                "updated_at", datetime.now(timezone.utc).isoformat()
            )
            self._reindex_locked(pending)
            result = pending.to_dict()
            if pending.is_terminal:
                # A filled market order is done: the broker removes it from
                # orders_get immediately, so keeping it tracked would leak
                # entries (and a stale dedup index) forever. The position
                # itself now blocks re-entry via the risk engine.
                self._drop_locked(pending)
                logger.info(
                    "Order %s filled on submission; removed from tracking",
                    pending.order_id,
                )
            elif pending.order_type == "market" and pending.filled_qty <= 0:
                # Placed-but-unfilled market order (some brokers return
                # TRADE_RETCODE_PLACED): keep it tracked as open; reconcile
                # resolves it from the resulting position/deal.
                logger.info(
                    "Market order %s placed but not yet filled; tracking "
                    "as open until reconcile confirms execution",
                    pending.order_id,
                )
            return result

    def _submit_to_broker(
        self, pending: Order, *, use_bracket: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Send ``pending`` to the broker. Must be called without the lock.

        Entries are market orders; protective stop/take prices ride on the
        same broker deal (the broker has no bracket orders). ``use_bracket`` is kept
        only for call-site compatibility and no longer changes routing.
        """
        adapter = self.broker_adapter
        assert adapter is not None
        if pending.position_ticket is not None:
            return adapter.close_position_ticket(pending.position_ticket)
        return adapter.submit_market_order(
            symbol=pending.symbol,
            qty=pending.quantity,
            side=pending.side,
            client_order_id=pending.client_order_id,
            stop_price=pending.stop_price,
            limit_price=pending.limit_price,
            time_in_force=pending.time_in_force,
        )

    def submission_failure(self, order_id: str) -> Optional[str]:
        """Return the broker's failure message for a recent submission.

        ``None`` when this manager has no recorded failure for the order
        (e.g. the broker returned no result rather than raising).
        """
        with self._lock:
            return self._submission_failure_texts.get(str(order_id))

    def _record_submission_failure(
        self, order_id: str, exc: BaseException,
    ) -> None:
        """Track a failed submission without holding the caller's lock."""
        with self._lock:
            self._submission_failure_texts[str(order_id)] = str(exc)
            self._record_submission_failure_locked(order_id)
        logger.warning(
            "Order submission failed for %s (%s): %s",
            order_id,
            type(exc).__name__,
            exc,
        )

    def _record_submission_failure_locked(self, order_id: str) -> None:
        order = self._orders.get(order_id)
        if order is None:
            return
        if order.position_ticket is not None:
            # Closing by ticket cannot double up, so allow an instant retry.
            self._drop_locked(order)
            return
        # Keep the order and its dedup indices for a bounded number of
        # reconciles so a late broker order can still be adopted. The engine
        # receives ``None`` and counts the attempt as failed.
        self._failed_submissions[order_id] = self._reconcile_seq

    def on_fill(self, fill: Dict[str, Any]) -> None:
        """Apply a fill (full or partial) to a tracked order.

        ``fill`` may carry ``order_id``, ``client_order_id``, ``filled_qty``
        and ``fill_price`` / ``price``.
        """
        if not fill:
            return
        order_id = str(fill.get("order_id") or "")
        client_order_id = str(fill.get("client_order_id") or "")
        fill_qty = float(fill.get("filled_qty") or fill.get("qty") or 0)
        fill_price = fill.get("fill_price") or fill.get("price")

        with self._lock:
            order = self._orders.get(order_id)
            if order is None and client_order_id:
                order = self._orders.get(self._by_client_order_id.get(client_order_id, ""))
            if order is None:
                logger.warning("Fill received for unknown order %s", order_id or client_order_id)
                return
            if fill_qty > 0 and fill_price is not None:
                order.fill(fill_qty, float(fill_price))
            elif order.is_terminal:
                # A fill report with no qty for an already-terminal order is a dup.
                return
            else:
                # Fill acknowledged but qty unknown: mark filled if terminal per broker.
                broker_status = normalize_status(fill.get("status", ""))
                if broker_status in TERMINAL_STATES and broker_status == "filled":
                    order.transition("filled")
            if order.is_terminal:
                self._drop_locked(order)
                logger.info(
                    "Order %s filled; removed from tracking", order.order_id,
                )

    def reconcile(
        self, positions: List[Dict[str, Any]], orders: List[Dict[str, Any]]
    ) -> None:
        """Sync tracked orders with broker-reported positions and orders.

        Terminal broker orders are marked terminal locally; any newly-observed
        fill is applied. Orders that are terminal in both views are dropped
        from active tracking (kept in ``recent`` via ``get_recent``).
        """
        with self._lock:
            self._reconcile_seq += 1
            broker_by_id: Dict[str, Dict[str, Any]] = {}
            broker_by_client: Dict[str, Dict[str, Any]] = {}
            for raw in orders or ():
                oid = str(raw.get("order_id") or raw.get("id") or "")
                if oid:
                    broker_by_id[oid] = raw
                cid = str(raw.get("client_order_id") or "")
                if cid:
                    broker_by_client[cid] = raw

            newly_terminal: List[str] = []
            for order in list(self._orders.values()):
                broker_raw = broker_by_id.get(order.order_id) or broker_by_client.get(
                    order.client_order_id
                )
                if broker_raw is None:
                    continue
                # A submission whose response was lost is adopted here: take
                # the broker's order id and bracket legs, and clear the
                # failure marker so the dedup index is kept normally.
                broker_id = str(
                    broker_raw.get("order_id") or broker_raw.get("id") or ""
                )
                if broker_id and broker_id != order.order_id and not order.is_terminal:
                    old_id = order.order_id
                    self._rekey_locked(old_id, broker_id)
                    self._failed_submissions.pop(old_id, None)
                    self._failed_submissions.pop(order.order_id, None)
                    self._reindex_locked(order)
                broker_status = normalize_status(broker_raw.get("status", ""))
                if broker_status and broker_status != order.status:
                    if valid_transition(order.status, broker_status):
                        order.transition(broker_status)
                    else:
                        logger.debug(
                            "Order %s broker status %s not a valid transition from %s; keeping local",
                            order.order_id, broker_status, order.status,
                        )
                # Apply any fill delta the broker reports.
                broker_filled = float(broker_raw.get("filled_qty") or 0)
                if broker_filled > order.filled_qty and broker_raw.get("filled_avg_price") not in (None, ""):
                    order.fill(
                        broker_filled - order.filled_qty,
                        float(broker_raw.get("filled_avg_price") or 0),
                    )
                if order.is_terminal:
                    newly_terminal.append(order.order_id)

            for oid in newly_terminal:
                dropped = self._orders.get(oid)
                if dropped is not None:
                    del self._orders[oid]
                    if dropped.client_order_id:
                        self._by_client_order_id.pop(dropped.client_order_id, None)
                    if dropped.signal_id:
                        self._by_signal_id.pop(dropped.signal_id, None)
                    logger.info(
                        "Order %s reached terminal state %s; removed from active tracking",
                        oid, dropped.status,
                    )

            self._resolve_vanished_locked(positions, broker_by_id, broker_by_client)
            self._prune_failed_submissions_locked()

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------
    def get_order(self, order_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            order = self._orders.get(order_id)
            return order.to_dict() if order else None

    def get_active_orders(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [o.to_dict() for o in self._orders.values() if o.is_open]

    def get_recent(self) -> List[Dict[str, Any]]:
        """All tracked orders including terminal ones still in memory."""
        with self._lock:
            return [o.to_dict() for o in self._orders.values()]

    def orders_for_symbol(self, symbol: str) -> List[Dict[str, Any]]:
        sym = symbol.upper()
        with self._lock:
            return [
                o.to_dict()
                for o in self._orders.values()
                if o.symbol == sym
            ]

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _next_id(self) -> int:
        # Monotonic counter for locally-generated ids.
        if not hasattr(self, "_id_counter"):
            self._id_counter = 0
        self._id_counter += 1
        return self._id_counter

    def _register_locked(self, order: Order) -> None:
        self._orders[order.order_id] = order
        if order.client_order_id:
            self._by_client_order_id[order.client_order_id] = order.order_id
        if order.signal_id:
            self._by_signal_id[order.signal_id] = order.order_id

    def _drop_locked(self, order: Order) -> None:
        self._orders.pop(order.order_id, None)
        if order.client_order_id:
            self._by_client_order_id.pop(order.client_order_id, None)
        if order.signal_id:
            self._by_signal_id.pop(order.signal_id, None)

    def _reindex_locked(self, order: Order) -> None:
        # Rebuild indices after id/client_order_id may have changed.
        self._by_client_order_id = {
            cid: oid for cid, oid in self._by_client_order_id.items() if oid != order.order_id
        }
        self._by_signal_id = {
            sid: oid for sid, oid in self._by_signal_id.items() if oid != order.order_id
        }
        self._register_locked(order)

    def _rekey_locked(self, old_id: str, new_id: str) -> None:
        order = self._orders.pop(old_id, None)
        if order is None:
            return
        order.order_id = new_id
        self._orders[new_id] = order

    def _resolve_vanished_locked(
        self,
        positions: List[Dict[str, Any]],
        broker_by_id: Dict[str, Dict[str, Any]],
        broker_by_client: Dict[str, Dict[str, Any]],
    ) -> None:
        """Resolve tracked market orders missing from the broker's list.

        The broker only reports *working* orders: an executed
        market order disappears at once. A tracked market order that is no
        longer reported has therefore executed (entry: a position now
        exists; exit: the position is gone) or vanished unexecuted. Entry
        resolution is confirmed by the reported positions so a genuinely
        worked order is never dropped early; after two unexplained
        absences an entry with no position is dropped as vanished.
        """
        position_tickets = {
            int(float(pp.get("ticket") or 0)) for pp in positions or ()
            if pp.get("ticket") is not None
        }
        position_symbols = {
            str(pp.get("symbol", "")).upper() for pp in positions or ()
        }
        for order in list(self._orders.values()):
            if order.is_terminal:
                self._vanished_counts.pop(order.order_id, None)
                continue
            seen = (
                order.order_id in broker_by_id
                or order.client_order_id in broker_by_client
            )
            if seen or order.order_id in self._failed_submissions:
                self._vanished_counts.pop(order.order_id, None)
                continue
            if order.order_type != "market":
                continue
            if order.position_ticket is not None:
                if int(order.position_ticket) not in position_tickets:
                    self._drop_locked(order)
                    self._vanished_counts.pop(order.order_id, None)
                    logger.info(
                        "Exit order %s executed (position %s gone); "
                        "removed from tracking",
                        order.order_id, order.position_ticket,
                    )
                continue
            if order.symbol in position_symbols:
                self._drop_locked(order)
                self._vanished_counts.pop(order.order_id, None)
                logger.info(
                    "Market order %s executed into a position; "
                    "removed from tracking", order.order_id,
                )
                continue
            misses = self._vanished_counts.get(order.order_id, 0) + 1
            self._vanished_counts[order.order_id] = misses
            if misses >= 2:
                self._drop_locked(order)
                self._vanished_counts.pop(order.order_id, None)
                logger.warning(
                    "Market order %s vanished from the broker without a "
                    "position after %d reconciles; dropping from tracking",
                    order.order_id, misses,
                )

    def _prune_failed_submissions_locked(self) -> None:
        """Drop dedup indices for failed submissions after a bounded window."""
        if not self._failed_submissions:
            return
        window = self._submission_failure_window
        expired = [
            order_id
            for order_id, seq in list(self._failed_submissions.items())
            if self._reconcile_seq - seq >= window
        ]
        for order_id in expired:
            self._failed_submissions.pop(order_id, None)
            self._submission_failure_texts.pop(order_id, None)
            order = self._orders.get(order_id)
            if order is None:
                continue
            # A late broker order was adopted above when it matched, so only
            # orders still stuck in pending_new are discarded.
            if order.status != "pending_new":
                continue
            self._drop_locked(order)
            logger.info(
                "Dropped failed submission %s after %d reconcile(s)",
                order_id, window,
            )
