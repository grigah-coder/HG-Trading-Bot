"""MetaTrader5 broker adapter (DEMO accounts only).

Implements the :class:`trading_bot.engine.BrokerAdapter` protocol using the
MetaTrader5 Python package against a DEMO account. Live trading is disabled by
design: no order is sent unless ``account_info().trade_mode ==
ACCOUNT_TRADE_MODE_DEMO``.

Responsibilities:
* MT5 terminal connection and login (DEMO account)
* account information (equity, balance, margin)
* position and order retrieval
* market order submission
* order cancellation and position closing
* broker error handling translated to :mod:`trading_bot.exceptions`

Safety rules:
* DEMO only — every trade-sending method verifies
  ``account_info().trade_mode == ACCOUNT_TRADE_MODE_DEMO`` before sending.
  Live accounts are refused.
* Order submission is synchronous: ``mt5.order_send`` returns a result
  immediately, so there is no blind retry after an uncertain timeout.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

import MetaTrader5 as mt5  # pyright: ignore[reportMissingImports]  # noqa: N813

from trading_bot.config.settings import Settings
from trading_bot.exceptions import (
    BrokerError,
    BrokerUnavailableError,
    OrderRejectedError,
)
from trading_bot.logging_config import get_logger

logger = get_logger(__name__)

# MT5 order states considered "open / working".
MT5_OPEN_STATES = frozenset(
    {
        mt5.ORDER_STATE_STARTED,
        mt5.ORDER_STATE_PLACED,
        mt5.ORDER_STATE_PARTIAL,
        mt5.ORDER_STATE_REQUEST_ADD,
        mt5.ORDER_STATE_REQUEST_MODIFY,
        mt5.ORDER_STATE_REQUEST_CANCEL,
    }
)
# MT5 order states considered terminal.
MT5_TERMINAL_STATES = frozenset(
    {
        mt5.ORDER_STATE_FILLED,
        mt5.ORDER_STATE_CANCELED,
        mt5.ORDER_STATE_REJECTED,
        mt5.ORDER_STATE_EXPIRED,
    }
)

# MT5 order type -> canonical side.
_ORDER_TYPE_TO_SIDE: dict[int, str] = {
    mt5.ORDER_TYPE_BUY: "buy",
    mt5.ORDER_TYPE_SELL: "sell",
    mt5.ORDER_TYPE_BUY_LIMIT: "buy",
    mt5.ORDER_TYPE_SELL_LIMIT: "sell",
    mt5.ORDER_TYPE_BUY_STOP: "buy",
    mt5.ORDER_TYPE_SELL_STOP: "sell",
    mt5.ORDER_TYPE_BUY_STOP_LIMIT: "buy",
    mt5.ORDER_TYPE_SELL_STOP_LIMIT: "sell",
}

# MT5 order state -> canonical status.
_ORDER_STATE_TO_STATUS: dict[int, str] = {
    mt5.ORDER_STATE_STARTED: "new",
    mt5.ORDER_STATE_PLACED: "new",
    mt5.ORDER_STATE_PARTIAL: "partially_filled",
    mt5.ORDER_STATE_FILLED: "filled",
    mt5.ORDER_STATE_CANCELED: "canceled",
    mt5.ORDER_STATE_REJECTED: "rejected",
    mt5.ORDER_STATE_EXPIRED: "expired",
}

# MT5 retcodes that represent an accepted / placed / done outcome.
_ACCEPTED_RETCODES = frozenset(
    {mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_DONE_PARTIAL, mt5.TRADE_RETCODE_PLACED}
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_optional_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_iso(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat()
    return str(value)


def _mt5_error(exc: Exception, context: str) -> Exception:
    """Translate MT5 failures to bot exceptions; pass programming errors through."""
    if isinstance(exc, (OrderRejectedError, BrokerError, BrokerUnavailableError)):
        return exc
    text = str(exc).lower()
    if any(tok in text for tok in ("not connected", "no connection", "initialize", "shutdown")):
        return BrokerUnavailableError(f"{context}: {exc}")
    if any(tok in text for tok in ("invalid", "rejected", "invalid stops", "invalid price", "invalid volume", "no money")):
        return OrderRejectedError(f"{context}: {exc}")
    return BrokerError(f"{context}: {exc}")


class Mt5BrokerAdapter:
    """MetaTrader5 DEMO broker adapter."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

        # --- DEMO-only enforcement ---
        if not settings.is_demo():
            raise ValueError(
                "Mt5BrokerAdapter requires MT5_DEMO_ONLY=true "
                "(MetaTrader5 DEMO accounts only)"
            )
        if not settings.mt5_login or not settings.mt5_password or not settings.mt5_server:
            raise ValueError(
                "MT5_LOGIN, MT5_PASSWORD and MT5_SERVER are required for the MT5 adapter"
            )

        self._login = int(settings.mt5_login)
        self._password = settings.mt5_password
        self._server = settings.mt5_server
        self._symbol = str(settings.mt5_symbol).upper()
        self._deviation = int(settings.mt5_deviation)
        self._magic = self._login

        ok = mt5.initialize(
            login=self._login,
            password=self._password,
            server=self._server,
        )
        if not ok:
            code, desc = mt5.last_error()
            raise BrokerUnavailableError(
                f"MT5 initialize failed (code={code}): {desc}"
            )

    # ------------------------------------------------------------------
    # BrokerAdapter protocol
    # ------------------------------------------------------------------
    def is_connected(self) -> bool:
        """True when the MT5 terminal is connected and logged in."""
        try:
            return bool(mt5.terminal_info() is not None)
        except Exception:  # noqa: BLE001
            return False

    def get_account(self) -> Optional[dict[str, Any]]:
        """Return a normalized account snapshot from account_info()."""
        try:
            info = mt5.account_info()
        except Exception as exc:  # noqa: BLE001
            raise _mt5_error(exc, "get_account")
        if info is None:
            return None
        return self._normalize_account(info)

    def get_positions(self) -> list[dict[str, Any]]:
        """Return all open positions as normalized dicts."""
        try:
            raw = mt5.positions_get(symbol=self._symbol) or ()
        except Exception as exc:  # noqa: BLE001
            raise _mt5_error(exc, "get_positions")
        return [self._normalize_position(p) for p in raw]

    def get_position(self, symbol: str) -> Optional[dict[str, Any]]:
        """Return the open position for ``symbol`` (or ``None``)."""
        try:
            raw = mt5.positions_get(symbol=str(symbol).upper()) or ()
        except Exception as exc:  # noqa: BLE001
            raise _mt5_error(exc, f"get_position[{symbol}]")
        if not raw:
            return None
        return self._normalize_position(raw[0])

    def get_orders(self, status: Optional[str] = None) -> list[dict[str, Any]]:
        """Return orders, optionally filtered by canonical status."""
        try:
            raw = mt5.orders_get(symbol=self._symbol) or ()
        except Exception as exc:  # noqa: BLE001
            raise _mt5_error(exc, "get_orders")
        orders = [self._normalize_order(o) for o in raw]
        if status is None:
            return orders
        want = status.strip().lower()
        return [o for o in orders if o.get("status") == want]

    def get_order(self, ticket: int) -> Optional[dict[str, Any]]:
        """Return a single order by MT5 ticket (or ``None``)."""
        try:
            raw = mt5.orders_get(ticket=ticket) or ()
        except Exception as exc:  # noqa: BLE001
            raise _mt5_error(exc, f"get_order[{ticket}]")
        if not raw:
            return None
        return self._normalize_order(raw[0])

    def submit_order(self, order: dict[str, Any]) -> Optional[dict[str, Any]]:
        """Submit a market order from an engine order dict (DEMO only)."""
        self._require_demo()
        symbol = str(order.get("symbol") or self._symbol).upper()
        side = str(order.get("side", "buy")).strip().lower()
        qty = float(order.get("quantity") or order.get("qty") or 0)
        if side not in {"buy", "sell"}:
            raise OrderRejectedError(f"invalid order side {side!r}")
        if qty <= 0:
            raise OrderRejectedError(f"order quantity must be positive, got {qty!r}")
        return self._submit_market(symbol, qty, side, order)

    def submit_market_order(
        self,
        symbol: str,
        qty: float,
        side: str,
        *,
        client_order_id: Optional[str] = None,
        time_in_force: str = "day",
        extended_hours: bool = False,
    ) -> Optional[dict[str, Any]]:
        """Submit a market order (DEMO only)."""
        self._require_demo()
        symbol = str(symbol).upper()
        return self._submit_market(symbol, float(qty), str(side).lower(), {})

    def submit_limit_order(
        self,
        symbol: str,
        qty: float,
        side: str,
        limit_price: float,
        *,
        client_order_id: Optional[str] = None,
        time_in_force: str = "day",
        extended_hours: bool = False,
    ) -> Optional[dict[str, Any]]:
        """Submit a limit order (DEMO only)."""
        self._require_demo()
        symbol = str(symbol).upper()
        return self._submit_pending(
            symbol, float(qty), str(side).lower(),
            mt5.ORDER_TYPE_BUY_LIMIT if str(side).lower() == "buy" else mt5.ORDER_TYPE_SELL_LIMIT,
            float(limit_price),
        )

    def submit_bracket_order(
        self,
        symbol: str,
        qty: float,
        side: str,
        stop_price: float,
        take_profit_price: Optional[float] = None,
        *,
        limit_price: Optional[float] = None,
        client_order_id: Optional[str] = None,
        time_in_force: str = "day",
    ) -> Optional[dict[str, Any]]:
        """Submit a market entry with attached stop-loss and take-profit (DEMO only).

        MT5 does not have native bracket orders; the entry is sent as a market
        deal and the stop/take prices are attached via ``sl``/``tp`` on the
        request. Protective orders are managed separately by the order manager.
        """
        self._require_demo()
        symbol = str(symbol).upper()
        tp = take_profit_price if take_profit_price is not None else limit_price
        return self._submit_market(
            symbol, float(qty), str(side).lower(),
            {}, stop=_as_float(stop_price), limit=_as_float(tp),
        )

    def cancel_order(self, ticket: int | str) -> bool:
        """Cancel a pending order by MT5 ticket (DEMO only)."""
        self._require_demo()
        try:
            result = mt5.order_delete({"action": mt5.TRADE_ACTION_REMOVE, "order": int(ticket)})
        except Exception as exc:  # noqa: BLE001
            raise _mt5_error(exc, f"cancel_order[{ticket}]")
        if result is None:
            code, desc = mt5.last_error()
            logger.warning("cancel_order[%s] returned None (code=%s): %s", ticket, code, desc)
            return False
        return int(getattr(result, "retcode", 0)) in _ACCEPTED_RETCODES

    def cancel_all_orders(self) -> int:
        """Cancel all open orders for the symbol. Returns number cancelled."""
        count = 0
        for order in self.get_orders():
            ticket = order.get("order_id")
            if ticket is None:
                continue
            try:
                if self.cancel_order(ticket):
                    count += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning("cancel_all_orders: failed to cancel %s: %s", ticket, exc)
        return count

    def replace_order(
        self, order_id: int | str, *, qty: float, limit_price: Optional[float] = None
    ) -> Optional[dict[str, Any]]:
        """Replace an open order (qty and/or limit price)."""
        self._require_demo()
        fields: dict[str, Any] = {
            "action": mt5.TRADE_ACTION_MODIFY,
            "order": int(order_id),
            "volume": float(qty),
        }
        if limit_price is not None:
            fields["price"] = float(limit_price)
        try:
            result = mt5.order_send(fields)
        except Exception as exc:  # noqa: BLE001
            raise _mt5_error(exc, f"replace_order[{order_id}]")
        if result is None:
            code, desc = mt5.last_error()
            raise BrokerUnavailableError(f"replace_order[{order_id}] returned None (code={code}): {desc}")
        return self.get_order(int(order_id))

    def close_position(self, symbol: str) -> Optional[dict[str, Any]]:
        """Close (liquidate) a single position at market (DEMO only)."""
        self._require_demo()
        symbol = str(symbol).upper()
        position = self.get_position(symbol)
        if position is None:
            return None
        ticket = int(position["ticket"])
        side = str(position["side"]).lower()
        close_type = mt5.ORDER_TYPE_SELL if side == "long" else mt5.ORDER_TYPE_BUY
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            raise BrokerUnavailableError(f"close_position[{symbol}]: no tick price")
        price = float(tick.bid if side == "long" else tick.ask)
        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": float(position["qty"]),
            "type": close_type,
            "position": ticket,
            "price": price,
            "deviation": self._deviation,
            "magic": self._magic,
            "comment": "tb-close",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_RETURN,
        }
        try:
            result = mt5.order_send(request)
        except Exception as exc:  # noqa: BLE001
            raise _mt5_error(exc, f"close_position[{symbol}]")
        if result is None:
            code, desc = mt5.last_error()
            raise BrokerUnavailableError(f"close_position[{symbol}] returned None (code={code}): {desc}")
        if int(getattr(result, "retcode", 0)) not in _ACCEPTED_RETCODES:
            raise OrderRejectedError(
                f"close_position[{symbol}] rejected (retcode={getattr(result, 'retcode', '?')})"
            )
        return self._order_send_result_to_dict(result, symbol, close_type, float(position["qty"]), price)

    def close_all_positions(self, cancel_orders: bool = True) -> list[dict[str, Any]]:
        """Close all open positions for the symbol. Returns close responses."""
        closed: list[dict[str, Any]] = []
        for position in self.get_positions():
            try:
                result = self.close_position(str(position["symbol"]))
                if result is not None:
                    closed.append(result)
            except Exception as exc:  # noqa: BLE001
                logger.warning("close_all_positions: failed to close %s: %s", position.get("symbol"), exc)
        if cancel_orders:
            try:
                self.cancel_all_orders()
            except Exception as exc:  # noqa: BLE001
                logger.warning("close_all_positions: failed to cancel orders: %s", exc)
        return closed

    # ------------------------------------------------------------------
    # DEMO guard
    # ------------------------------------------------------------------
    def _require_demo(self) -> None:
        """Refuse to send orders unless the account is a DEMO account."""
        try:
            info = mt5.account_info()
        except Exception as exc:  # noqa: BLE001
            raise BrokerUnavailableError(f"could not read account_info(): {exc}")
        if info is None:
            raise BrokerUnavailableError("MT5 account_info() returned None; refusing to send orders")
        trade_mode = int(getattr(info, "trade_mode", -1))
        if trade_mode != int(mt5.ACCOUNT_TRADE_MODE_DEMO):
            raise OrderRejectedError(
                "account trade_mode is not ACCOUNT_TRADE_MODE_DEMO; "
                "MetaTrader5 live trading is disabled (DEMO accounts only)"
            )

    # ------------------------------------------------------------------
    # Submission helpers
    # ------------------------------------------------------------------
    def _submit_market(
        self,
        symbol: str,
        qty: float,
        side: str,
        order: dict[str, Any],
        *,
        stop: Optional[float] = None,
        limit: Optional[float] = None,
    ) -> Optional[dict[str, Any]]:
        if qty <= 0:
            raise OrderRejectedError(f"order quantity must be positive, got {qty!r}")
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            raise BrokerUnavailableError(f"submit_market_order[{symbol}]: no tick price")
        price = float(tick.ask if side == "buy" else tick.bid)
        order_type = mt5.ORDER_TYPE_BUY if side == "buy" else mt5.ORDER_TYPE_SELL
        request: dict[str, Any] = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": qty,
            "type": order_type,
            "price": price,
            "deviation": self._deviation,
            "magic": self._magic,
            "comment": str(order.get("client_order_id") or order.get("signal_id") or "tb"),
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_RETURN,
        }
        if stop:
            request["sl"] = float(stop)
        if limit:
            request["tp"] = float(limit)
        try:
            result = mt5.order_send(request)
        except Exception as exc:  # noqa: BLE001
            raise _mt5_error(exc, f"submit_market_order[{symbol}]")
        if result is None:
            code, desc = mt5.last_error()
            raise BrokerUnavailableError(f"submit_market_order[{symbol}] returned None (code={code}): {desc}")
        retcode = int(getattr(result, "retcode", 0))
        if retcode not in _ACCEPTED_RETCODES:
            raise OrderRejectedError(
                f"submit_market_order[{symbol}] rejected (retcode={retcode})"
            )
        return self._order_send_result_to_dict(result, symbol, order_type, qty, price)

    def _submit_pending(
        self,
        symbol: str,
        qty: float,
        side: str,
        order_type: int,
        price: float,
    ) -> Optional[dict[str, Any]]:
        if qty <= 0:
            raise OrderRejectedError(f"order quantity must be positive, got {qty!r}")
        if price <= 0:
            raise OrderRejectedError(f"limit price must be positive, got {price!r}")
        request = {
            "action": mt5.TRADE_ACTION_PENDING,
            "symbol": symbol,
            "volume": qty,
            "type": order_type,
            "price": price,
            "deviation": self._deviation,
            "magic": self._magic,
            "comment": "tb",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_RETURN,
        }
        try:
            result = mt5.order_send(request)
        except Exception as exc:  # noqa: BLE001
            raise _mt5_error(exc, f"submit_limit_order[{symbol}]")
        if result is None:
            code, desc = mt5.last_error()
            raise BrokerUnavailableError(f"submit_limit_order[{symbol}] returned None (code={code}): {desc}")
        retcode = int(getattr(result, "retcode", 0))
        if retcode not in _ACCEPTED_RETCODES:
            raise OrderRejectedError(f"submit_limit_order[{symbol}] rejected (retcode={retcode})")
        return self._order_send_result_to_dict(result, symbol, order_type, qty, price)

    def _order_send_result_to_dict(
        self,
        result: Any,
        symbol: str,
        order_type: int,
        qty: float,
        price: float,
    ) -> dict[str, Any]:
        """Normalize an mt5.order_send result into a broker order dict."""
        retcode = int(getattr(result, "retcode", 0))
        status = "filled" if retcode == mt5.TRADE_RETCODE_DONE else "new"
        order_id = int(getattr(result, "order", 0) or 0)
        deal = int(getattr(result, "deal", 0) or 0)
        filled = float(getattr(result, "volume", qty) or qty)
        fill_price = float(getattr(result, "price", price) or price)
        return {
            "order_id": str(order_id),
            "deal": str(deal),
            "client_order_id": "",
            "symbol": str(symbol).upper(),
            "side": _ORDER_TYPE_TO_SIDE.get(int(order_type), "buy"),
            "qty": qty,
            "filled_qty": filled,
            "filled_avg_price": fill_price,
            "order_type": "market",
            "status": status,
            "is_open": retcode not in _ACCEPTED_RETCODES,
            "is_terminal": retcode == mt5.TRADE_RETCODE_DONE,
            "is_filled": retcode == mt5.TRADE_RETCODE_DONE,
            "retcode": retcode,
            "comment": str(getattr(result, "comment", "") or ""),
            "request_id": int(getattr(result, "request_id", 0) or 0),
            "submitted_at": _now_iso(),
            "raw": result,
        }

    # ------------------------------------------------------------------
    # Normalization
    # ------------------------------------------------------------------
    def _normalize_account(self, info: Any) -> dict[str, Any]:
        trade_mode = int(getattr(info, "trade_mode", -1))
        return {
            "account_id": str(getattr(info, "login", "")),
            "trade_mode": trade_mode,
            "trade_mode_demo": trade_mode == int(mt5.ACCOUNT_TRADE_MODE_DEMO),
            "status": (
                "demo"
                if trade_mode == int(mt5.ACCOUNT_TRADE_MODE_DEMO)
                else ("live" if trade_mode == int(mt5.ACCOUNT_TRADE_MODE_REAL) else "unknown")
            ),
            "currency": getattr(info, "currency", "USD"),
            "balance": _as_float(getattr(info, "balance", None)),
            "equity": _as_float(getattr(info, "equity", None)),
            "cash": _as_float(getattr(info, "margin_free", None)),
            "portfolio_value": _as_float(getattr(info, "equity", None)),
            "buying_power": _as_float(getattr(info, "margin_free", None)),
            "margin": _as_float(getattr(info, "margin", None)),
            "margin_level": _as_float(getattr(info, "margin_level", None)),
            "margin_maintenance": _as_float(getattr(info, "margin_maintenance", None)),
            "assets": _as_float(getattr(info, "assets", None)),
            "liabilities": _as_float(getattr(info, "liabilities", None)),
            "net": _as_float(getattr(info, "net", None)),
            "trade_allowed": bool(getattr(info, "trade_allowed", False)),
            "trade_expert": bool(getattr(info, "trade_expert", False)),
            "limit_orders": int(getattr(info, "limit_orders", 0) or 0),
            "raw": info,
        }

    def _normalize_position(self, position: Any) -> dict[str, Any]:
        position_type = int(getattr(position, "type", 0))
        side = "long" if position_type == mt5.POSITION_TYPE_BUY else "short"
        return {
            "ticket": int(getattr(position, "ticket", 0) or 0),
            "symbol": str(getattr(position, "symbol", "")).upper(),
            "qty": _as_float(getattr(position, "volume", None)),
            "side": side,
            "type": position_type,
            "price_open": _as_float(getattr(position, "price_open", None)),
            "price_current": _as_float(getattr(position, "price_current", None)),
            "sl": _as_float(getattr(position, "sl", None)),
            "tp": _as_float(getattr(position, "tp", None)),
            "profit": _as_float(getattr(position, "profit", None)),
            "swap": _as_float(getattr(position, "swap", None)),
            "magic": int(getattr(position, "magic", 0) or 0),
            "identifier": int(getattr(position, "identifier", 0) or 0),
            "reason": int(getattr(position, "reason", 0) or 0),
            "time": _to_iso(getattr(position, "time", None)),
            "time_update": _to_iso(getattr(position, "time_update", None)),
            "comment": str(getattr(position, "comment", "") or ""),
            "external_id": str(getattr(position, "external_id", "") or ""),
            "raw": position,
        }

    def _normalize_order(self, order: Any) -> dict[str, Any]:
        order_type = int(getattr(order, "type", 0))
        state = int(getattr(order, "state", 0))
        status = _ORDER_STATE_TO_STATUS.get(state, "new")
        is_open = state in MT5_OPEN_STATES
        return {
            "order_id": str(int(getattr(order, "ticket", 0) or 0)),
            "ticket": int(getattr(order, "ticket", 0) or 0),
            "client_order_id": str(getattr(order, "comment", "") or ""),
            "symbol": str(getattr(order, "symbol", "")).upper(),
            "side": _ORDER_TYPE_TO_SIDE.get(order_type, "buy"),
            "type": order_type,
            "qty": _as_float(getattr(order, "volume", None)),
            "price_open": _as_float(getattr(order, "price_open", None)),
            "sl": _as_float(getattr(order, "sl", None)),
            "tp": _as_float(getattr(order, "tp", None)),
            "status": status,
            "state": state,
            "is_open": is_open,
            "is_terminal": state in MT5_TERMINAL_STATES,
            "is_filled": state == mt5.ORDER_STATE_FILLED,
            "is_cancelled": state == mt5.ORDER_STATE_CANCELED,
            "is_rejected": state == mt5.ORDER_STATE_REJECTED,
            "time_setup": _to_iso(getattr(order, "time_setup", None)),
            "time_expiration": _to_iso(getattr(order, "time_expiration", None)),
            "comment": str(getattr(order, "comment", "") or ""),
            "magic": int(getattr(order, "magic", 0) or 0),
            "raw": order,
        }
