"""MetaTrader5 broker adapter (DEMO accounts only).

Implements the :class:`trading_bot.engine.BrokerAdapter` protocol using the
MetaTrader5 Python package against a DEMO account. Live trading is disabled by
design: no order is sent unless ``account_info().trade_mode ==
ACCOUNT_TRADE_MODE_DEMO``.

Responsibilities:
* MT5 terminal connection and login (DEMO account)
* account information (equity, balance, margin) and contract specifications
* position, order and deal-history retrieval (this bot's trades only)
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

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

try:  # MetaTrader5 is published for Windows only. Keep the import soft so the
    # module (and the app, on the Binance broker) loads on other platforms.
    import MetaTrader5 as mt5  # pyright: ignore[reportMissingImports]  # noqa: N813
except Exception:  # pragma: no cover - only without the Windows package
    mt5 = None  # type: ignore[assignment]

from trading_bot.config.settings import Settings
from trading_bot.exceptions import (
    BrokerError,
    BrokerUnavailableError,
    OrderRejectedError,
)
from trading_bot.instrument import InstrumentSpec
from trading_bot.logging_config import get_logger
from trading_bot.mt5_time import ServerClock

logger = get_logger(__name__)

# When MetaTrader5 is unavailable (non-Windows / not installed) the MT5
# constant tables cannot be built; the adapter is unusable in that case and
# every method fails at connection, so empty tables are safe placeholders.
_MT5_AVAILABLE = mt5 is not None

# MT5 order states considered "open / working".
if _MT5_AVAILABLE:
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
else:
    MT5_OPEN_STATES: frozenset = frozenset()
    MT5_TERMINAL_STATES: frozenset = frozenset()
    _ORDER_TYPE_TO_SIDE: dict[int, str] = {}
    _ORDER_STATE_TO_STATUS: dict[int, str] = {}
    _ACCEPTED_RETCODES: frozenset = frozenset()

# ``last_error()`` code meaning "no error": the query was simply empty.
_RES_OK = 1
# Bits of ``symbol_info().filling_mode`` (not exported by the MT5 package).
_FILLING_FLAG_FOK = 1
_FILLING_FLAG_IOC = 2
# ``ACCOUNT_MARGIN_MODE_RETAIL_HEDGING``: several positions per symbol.
_HEDGING_MARGIN_MODE = 2
# MT5 refuses requests whose comment exceeds 31 characters.
_MAX_COMMENT = 27

# What to do about the rejections people actually run into.
_RETCODE_HINTS: dict[int, str] = {
    10004: "requote; the price moved",
    10006: "request rejected by the broker",
    10014: "invalid volume",
    10016: "invalid stops",
    10017: "trading is disabled for this account",
    10018: "the market is closed",
    10019: "not enough money",
    10021: "no quotes",
    10026: "algo trading is disabled by the broker",
    10027: "turn on the 'Algo Trading' button in the MT5 terminal",
    10030: "unsupported order filling mode",
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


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

    def __init__(
        self, settings: Settings, server_clock: Optional[ServerClock] = None,
    ) -> None:
        if mt5 is None:  # pragma: no cover - non-Windows / not installed
            raise RuntimeError(
                "MetaTrader5 is not available on this platform; use "
                "BROKER=binance (the Binance adapter is cross-platform)"
            )
        self.settings = settings
        self.server_clock = server_clock or ServerClock(
            settings.mt5_server_utc_offset,
        )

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
        # Brokers may use mixed-case names such as "XAUUSDm".
        self._broker_symbol = str(settings.mt5_symbol).strip()
        self._symbol = self._broker_symbol.upper()
        self._deviation = int(settings.mt5_deviation)
        self._magic = self._login

        # position id -> True when this bot opened the position.
        self._own_position_ids: dict[int, bool] = {}
        self._connect()

    # ------------------------------------------------------------------
    # Connection
    # ------------------------------------------------------------------
    def _connect(self) -> None:
        """Attach to the terminal, log in and make the symbol visible."""
        ok = mt5.initialize(
            login=self._login,
            password=self._password,
            server=self._server,
            timeout=int(self.settings.mt5_timeout_ms),
        )
        if not ok:
            code, desc = mt5.last_error()
            raise BrokerUnavailableError(
                f"MT5 initialize failed (code={code}): {desc}"
            )
        # Prices are only streamed for symbols shown in Market Watch.
        if not mt5.symbol_select(self._broker_symbol, True):
            raise BrokerUnavailableError(
                f"symbol {self._broker_symbol!r} is not available on "
                f"{self._server}; set MT5_SYMBOL to the exact name shown in "
                "Market Watch (e.g. XAUUSDm or GOLD)"
            )

    def ensure_connected(self) -> bool:
        """Return True when connected, re-attaching if the terminal restarted."""
        if mt5.terminal_info() is None:
            logger.warning("MT5 terminal is not reachable; reconnecting")
            try:
                self._connect()
            except BrokerUnavailableError as exc:
                logger.warning("MT5 reconnect failed: %s", exc)
                return False
        return self.is_connected()

    def verify_connection(self) -> None:
        """Startup check: right account, DEMO, and algo trading switched on."""
        self._require_demo()
        terminal = mt5.terminal_info()
        if terminal is not None and not getattr(terminal, "trade_allowed", True):
            logger.warning(
                "The 'Algo Trading' button is off in the MT5 terminal; "
                "every order will be rejected until you turn it on"
            )

    def close(self) -> None:
        """Detach from the terminal (open positions keep their SL/TP)."""
        mt5.shutdown()

    def get_instrument(self, symbol: str) -> InstrumentSpec:
        """Return the broker's contract specification for ``symbol``."""
        name = self._mt5_name(symbol)
        info = mt5.symbol_info(name)
        if info is None:
            raise BrokerUnavailableError(f"no symbol_info for {name}")
        contract = _as_float(getattr(info, "trade_contract_size", None))
        account = mt5.account_info()
        currency = getattr(account, "currency", None)
        if currency and currency == getattr(info, "currency_profit", None):
            value = contract
        else:
            # Tick value is quoted in the account currency.
            tick_size = _as_float(getattr(info, "trade_tick_size", None))
            tick_value = _as_float(getattr(info, "trade_tick_value", None))
            value = tick_value / tick_size if tick_size > 0 else 0.0
        volume_min = _as_float(getattr(info, "volume_min", None))
        volume_step = _as_float(getattr(info, "volume_step", None))
        volume_max = _as_float(getattr(info, "volume_max", None))
        if min(value, volume_min, volume_step, volume_max) <= 0:
            raise BrokerError(f"incomplete contract specification for {name}")
        # Swap (deposit currency per lot per night, signed) and commission.
        swap_long = _as_float(getattr(info, "swap_long", None))
        swap_short = _as_float(getattr(info, "swap_short", None))
        rollover_mt5 = getattr(info, "swap_rollover3days", None)
        try:
            # MT5 counts 0=Sunday..6=Saturday; convert to Python Mon=0.
            rollover_weekday = (int(float(rollover_mt5)) - 1) % 7  # type: ignore[arg-type]
        except (TypeError, ValueError):
            rollover_weekday = 2  # Wednesday
        commission = _as_float(getattr(info, "trade_commission", None))
        commission_type = int(
            _as_float(getattr(info, "trade_commission_type", None))
        )
        commission_per_lot = 0.0
        commission_per_fill = 0.0
        if commission > 0:
            if commission_type in (1, 2):
                commission_per_lot = commission
            elif commission_type == 3 and volume_min > 0:
                commission_per_lot = commission / volume_min
            elif commission_type == 4:
                commission_per_fill = commission
        return InstrumentSpec(
            symbol=self._symbol if name == self._broker_symbol else name,
            value_per_lot=value,
            volume_min=volume_min,
            volume_step=volume_step,
            volume_max=volume_max,
            digits=int(getattr(info, "digits", 2)),
            spread=(
                _as_float(getattr(info, "spread", None))
                * _as_float(getattr(info, "point", None))
            ),
            swap_long=swap_long,
            swap_short=swap_short,
            swap_rollover_weekday=rollover_weekday,
            commission_per_lot=commission_per_lot,
            commission_per_fill=commission_per_fill,
        )

    # ------------------------------------------------------------------
    # BrokerAdapter protocol
    # ------------------------------------------------------------------
    def is_connected(self) -> bool:
        """Return True when the MT5 terminal is connected and logged in."""
        try:
            info = mt5.terminal_info()
            return info is not None and bool(getattr(info, "connected", True))
        except Exception:  # noqa: BLE001
            return False

    def get_account(self) -> Optional[dict[str, Any]]:
        """Return a normalized account snapshot from account_info()."""
        try:
            info = mt5.account_info()
        except Exception as exc:  # noqa: BLE001
            raise _mt5_error(exc, "get_account") from exc
        if info is None:
            return None
        return self._normalize_account(info)

    def get_positions(self) -> list[dict[str, Any]]:
        """Return the positions *this bot* opened, as normalized dicts.

        Positions opened by hand or by another robot carry a different magic
        number and are never reported, so the bot cannot act on them.

        Raises when MT5 cannot answer: "unknown" must not look like "flat".
        """
        return [
            self._normalize_position(p)
            for p in self._raw_positions(self._symbol)
            if self._is_own(p)
        ]

    def get_position(self, symbol: str) -> Optional[dict[str, Any]]:
        """Return this bot's open position for ``symbol`` (or ``None``)."""
        for raw in self._raw_positions(symbol):
            if self._is_own(raw):
                return self._normalize_position(raw)
        return None

    def _raw_positions(self, symbol: str) -> tuple:
        try:
            raw = mt5.positions_get(symbol=self._mt5_name(symbol))
        except Exception as exc:  # noqa: BLE001
            raise _mt5_error(exc, "get_positions") from exc
        return self._rows(raw, "get_positions")

    def _is_own(self, item: Any) -> bool:
        return int(getattr(item, "magic", 0) or 0) == self._magic

    def _mt5_name(self, symbol: str) -> str:
        """Return the broker's exact spelling of ``symbol``."""
        text = str(symbol).strip()
        return self._broker_symbol if text.upper() == self._symbol else text

    @staticmethod
    def _rows(raw: Any, context: str) -> tuple:
        """Distinguish an empty MT5 result from a failed query."""
        if raw is not None:
            return tuple(raw)
        code, desc = mt5.last_error()
        if code == _RES_OK:
            return ()
        raise BrokerUnavailableError(f"{context} failed (code={code}): {desc}")

    def get_deals(self, since: datetime) -> Optional[list[dict[str, Any]]]:
        """Return this bot's executed deals since ``since`` (UTC), oldest first.

        MT5 removes executed orders from ``orders_get`` immediately, so deal
        history is the only record of fills and of positions closed by their
        stop-loss or take-profit. ``net`` is the account-currency result
        including commission, swap and fees.

        Returns ``None`` until the broker clock is known, because the deals
        could not be dated yet.
        """
        if not self.server_clock.is_known:
            return None
        margin = timedelta(days=1)  # server clock may differ from UTC
        try:
            raw = mt5.history_deals_get(
                since - margin, datetime.now(timezone.utc) + margin,
            )
        except Exception as exc:  # noqa: BLE001
            raise _mt5_error(exc, "get_deals") from exc
        trades = [
            d for d in self._rows(raw, "get_deals")
            if str(getattr(d, "symbol", "")) == self._broker_symbol
            and int(d.type) in (mt5.DEAL_TYPE_BUY, mt5.DEAL_TYPE_SELL)
        ]
        # A manual close has no magic number, so ownership is decided by the
        # deal that opened the position.
        for deal in trades:
            if int(deal.entry) != mt5.DEAL_ENTRY_OUT and self._is_own(deal):
                self._own_position_ids[int(deal.position_id)] = True
        deals = [
            self._normalize_deal(d) for d in trades
            if self._opened_position(int(d.position_id))
        ]
        deals = [d for d in deals if d["time"] >= since]
        return sorted(deals, key=lambda d: (d["time"], int(d["deal_id"])))

    def _opened_position(self, position_id: int) -> bool:
        known = self._own_position_ids.get(position_id)
        if known is None:
            history = self._rows(
                mt5.history_deals_get(position=position_id), "get_deals",
            )
            known = any(
                int(d.entry) != mt5.DEAL_ENTRY_OUT and self._is_own(d)
                for d in history
            )
            self._own_position_ids[position_id] = known
        return known

    def _close_reason(self, deal: Any) -> str:
        """Why a position was closed, in words (empty for an entry)."""
        if int(deal.entry) == mt5.DEAL_ENTRY_IN:
            return ""
        reason = getattr(deal, "reason", None)
        words = {
            mt5.DEAL_REASON_SL: "stop-loss hit",
            mt5.DEAL_REASON_TP: "take-profit hit",
            mt5.DEAL_REASON_SO: "closed by the broker (not enough margin)",
            mt5.DEAL_REASON_CLIENT: "closed by hand in MT5",
            mt5.DEAL_REASON_MOBILE: "closed by hand on the phone",
            mt5.DEAL_REASON_WEB: "closed by hand on the web",
        }
        if reason in words:
            return words[reason]
        return "sell signal" if self._is_own(deal) else "closed in MT5"

    def _normalize_deal(self, deal: Any) -> dict[str, Any]:
        # MT5 reports commission and swap as negative charges; ``net`` is
        # the realized result including all of them. The parts are carried
        # separately so notifications/summaries can show gross P/L,
        # commission and swap instead of only the net figure.
        parts = {
            field: _as_float(getattr(deal, field, None))
            for field in ("profit", "commission", "swap", "fee")
        }
        return {
            "deal_id": str(int(deal.ticket)),
            "order_id": str(int(deal.order)),
            "position_id": int(deal.position_id),
            "symbol": self._symbol,
            "side": "buy" if int(deal.type) == mt5.DEAL_TYPE_BUY else "sell",
            "is_exit": int(deal.entry) != mt5.DEAL_ENTRY_IN,
            "quantity": _as_float(deal.volume),
            "price": _as_float(deal.price),
            "profit": parts["profit"],
            "commission": parts["commission"],
            "swap": parts["swap"],
            "fee": parts["fee"],
            "net": sum(parts.values()),
            "reason": self._close_reason(deal),
            "time": self.server_clock.to_utc(deal.time),
        }

    def get_orders(self, status: Optional[str] = None) -> list[dict[str, Any]]:
        """Return this bot's working orders, optionally filtered by status."""
        try:
            raw = mt5.orders_get(symbol=self._broker_symbol)
        except Exception as exc:  # noqa: BLE001
            raise _mt5_error(exc, "get_orders") from exc
        orders = [
            self._normalize_order(o)
            for o in self._rows(raw, "get_orders") if self._is_own(o)
        ]
        if status is None:
            return orders
        want = status.strip().lower()
        return [o for o in orders if o.get("status") == want]

    def get_order(self, ticket: int) -> Optional[dict[str, Any]]:
        """Return a single order by MT5 ticket (or ``None``)."""
        try:
            raw = mt5.orders_get(ticket=ticket) or ()
        except Exception as exc:  # noqa: BLE001
            raise _mt5_error(exc, f"get_order[{ticket}]") from exc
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
        return self._submit_market(
            symbol, qty, side, order,
            stop=_as_float(order.get("stop_price")) or None,
            limit=_as_float(order.get("limit_price")) or None,
        )

    def submit_market_order(
        self,
        symbol: str,
        qty: float,
        side: str,
        *,
        client_order_id: Optional[str] = None,
        stop_price: Optional[float] = None,
        limit_price: Optional[float] = None,
        time_in_force: str = "day",
        extended_hours: bool = False,
    ) -> Optional[dict[str, Any]]:
        """Submit a market order with optional attached SL/TP (DEMO only).

        MT5 has no native bracket orders: protective stop/take prices are
        attached to the market deal itself via ``sl``/``tp``.
        """
        self._require_demo()
        symbol = str(symbol).upper()
        return self._submit_market(
            symbol, float(qty), str(side).lower(),
            {"client_order_id": client_order_id},
            stop=_as_float(stop_price) or None,
            limit=_as_float(limit_price) or None,
        )

    def cancel_order(self, ticket: int | str) -> bool:
        """Cancel a pending order by MT5 ticket (DEMO only)."""
        self._require_demo()
        try:
            result = mt5.order_send({"action": mt5.TRADE_ACTION_REMOVE, "order": int(ticket)})
        except Exception as exc:  # noqa: BLE001
            raise _mt5_error(exc, f"cancel_order[{ticket}]") from exc
        if result is None:
            code, desc = mt5.last_error()
            logger.warning("cancel_order[%s] returned None (code=%s): %s", ticket, code, desc)
            return False
        return int(getattr(result, "retcode", 0)) in _ACCEPTED_RETCODES

    def close_position_ticket(self, ticket: int) -> Optional[dict[str, Any]]:
        """Close one position by ticket (DEMO only); ``None`` if already gone.

        The request must name the position: on a hedging account a plain
        opposite order opens a second position instead of closing the first.
        """
        self._require_demo()
        context = f"close_position[{ticket}]"
        try:
            raw = mt5.positions_get(ticket=int(ticket))
        except Exception as exc:  # noqa: BLE001
            raise _mt5_error(exc, context) from exc
        rows = self._rows(raw, context)
        if not rows:
            return None
        if not self._is_own(rows[0]):
            raise OrderRejectedError(f"{context}: not opened by this bot")
        name = str(rows[0].symbol)
        volume = float(rows[0].volume)
        is_long = int(rows[0].type) == mt5.POSITION_TYPE_BUY
        close_type = mt5.ORDER_TYPE_SELL if is_long else mt5.ORDER_TYPE_BUY
        tick = mt5.symbol_info_tick(name)
        if tick is None:
            raise BrokerUnavailableError(f"{context}: no tick price")
        price = float(tick.bid if is_long else tick.ask)
        result = self._send({
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": name,
            "volume": volume,
            "type": close_type,
            "position": int(ticket),
            "price": price,
            "deviation": self._deviation,
            "magic": self._magic,
            "comment": "tb-close",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": self._market_filling(name),
        }, context)
        return self._order_send_result_to_dict(result, name, close_type, volume, price)

    # ------------------------------------------------------------------
    # DEMO guard
    # ------------------------------------------------------------------
    def _require_demo(self) -> None:
        """Refuse to send orders unless the account is a DEMO account."""
        try:
            info = mt5.account_info()
        except Exception as exc:  # noqa: BLE001
            raise BrokerUnavailableError(f"could not read account_info(): {exc}") from exc
        if info is None:
            raise BrokerUnavailableError("MT5 account_info() returned None; refusing to send orders")
        if int(getattr(info, "login", self._login)) != self._login:
            raise OrderRejectedError(
                f"the MT5 terminal is logged into account {info.login}, "
                f"not MT5_LOGIN={self._login}"
            )
        trade_mode = int(getattr(info, "trade_mode", -1))
        if trade_mode != int(mt5.ACCOUNT_TRADE_MODE_DEMO):
            raise OrderRejectedError(
                "account trade_mode is not ACCOUNT_TRADE_MODE_DEMO; "
                "MetaTrader5 live trading is disabled (DEMO accounts only)"
            )

    # ------------------------------------------------------------------
    # Submission helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _check_retcode(result: Any, context: str) -> None:
        retcode = int(getattr(result, "retcode", 0))
        if retcode in _ACCEPTED_RETCODES:
            return
        hint = _RETCODE_HINTS.get(retcode) or str(getattr(result, "comment", "") or "")
        logger.warning(
            "MT5 rejected %s: retcode=%s %s; no position was opened by "
            "this request", context, retcode, hint,
        )
        raise OrderRejectedError(
            f"{context} rejected (retcode={retcode}{': ' + hint if hint else ''})"
        )

    def _send(self, request: dict[str, Any], context: str) -> Any:
        """Send a trade request and raise unless the broker accepted it."""
        try:
            result = mt5.order_send(request)
        except Exception as exc:  # noqa: BLE001
            raise _mt5_error(exc, context) from exc
        if result is None:
            code, desc = mt5.last_error()
            raise BrokerUnavailableError(f"{context} returned None (code={code}): {desc}")
        self._check_retcode(result, context)
        return result

    @staticmethod
    def _market_filling(name: str) -> int:
        """Pick a filling mode the symbol accepts for market orders.

        ``ORDER_FILLING_RETURN`` is refused under market execution, which is
        what most brokers use for gold.
        """
        info = mt5.symbol_info(name)
        if info is None:
            raise BrokerUnavailableError(f"no symbol_info for {name}")
        flags = int(getattr(info, "filling_mode", 0) or 0)
        if flags & _FILLING_FLAG_FOK:
            return mt5.ORDER_FILLING_FOK
        if flags & _FILLING_FLAG_IOC:
            return mt5.ORDER_FILLING_IOC
        return mt5.ORDER_FILLING_RETURN

    def _tradable_volume(self, spec: InstrumentSpec, qty: float) -> float:
        volume = spec.round_volume(qty)
        if volume <= 0:
            raise OrderRejectedError(
                f"{qty:.4f} lots is below the broker minimum of "
                f"{spec.volume_min:g} for {spec.symbol}"
            )
        return volume

    def _refuse_shared_position(self, symbol: str) -> None:
        """On netting accounts, never merge into someone else's position."""
        margin_mode = getattr(mt5.account_info(), "margin_mode", _HEDGING_MARGIN_MODE)
        if margin_mode == _HEDGING_MARGIN_MODE:
            return
        if any(not self._is_own(p) for p in self._raw_positions(symbol)):
            raise OrderRejectedError(
                f"{symbol} already has a position this bot did not open, and "
                "a netting account would merge them"
            )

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
        name = self._mt5_name(symbol)
        context = f"submit_market_order[{symbol}]"
        self._refuse_shared_position(symbol)
        spec = self.get_instrument(symbol)
        volume = self._tradable_volume(spec, qty)
        tick = mt5.symbol_info_tick(name)
        if tick is None:
            raise BrokerUnavailableError(f"{context}: no tick price")
        price = float(tick.ask if side == "buy" else tick.bid)
        order_type = mt5.ORDER_TYPE_BUY if side == "buy" else mt5.ORDER_TYPE_SELL
        comment = str(order.get("client_order_id") or order.get("signal_id") or "tb")
        request: dict[str, Any] = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": name,
            "volume": volume,
            "type": order_type,
            "price": price,
            "deviation": self._deviation,
            "magic": self._magic,
            "comment": comment[:_MAX_COMMENT],
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": self._market_filling(name),
        }
        if stop:
            request["sl"] = round(float(stop), spec.digits)
        if limit:
            request["tp"] = round(float(limit), spec.digits)
        logger.info(
            "MT5 order request %s %s volume=%s price=%.2f sl=%s tp=%s",
            side.upper(), symbol, volume, price,
            request.get("sl"), request.get("tp"),
        )
        result = self._send(request, context)
        logger.info(
            "MT5 order_send result %s %s retcode=%s comment=%r order=%s deal=%s",
            side.upper(), symbol, int(getattr(result, "retcode", 0) or 0),
            str(getattr(result, "comment", "") or ""),
            getattr(result, "order", 0), getattr(result, "deal", 0),
        )
        return self._order_send_result_to_dict(result, symbol, order_type, volume, price)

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
        # DONE_PARTIAL is final too: the unfilled rest of an IOC is cancelled.
        filled_now = retcode in (
            mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_DONE_PARTIAL,
        ) and order_type in (mt5.ORDER_TYPE_BUY, mt5.ORDER_TYPE_SELL)
        status = "filled" if filled_now else "new"
        order_id = int(getattr(result, "order", 0) or 0)
        deal = int(getattr(result, "deal", 0) or 0)
        filled = float(getattr(result, "volume", qty) or qty) if filled_now else 0.0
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
            "order_type": (
                "market"
                if order_type in (mt5.ORDER_TYPE_BUY, mt5.ORDER_TYPE_SELL)
                else "limit"
            ),
            "status": status,
            "is_open": not filled_now,
            "is_terminal": filled_now,
            "is_filled": filled_now,
            "retcode": retcode,
            "comment": str(getattr(result, "comment", "") or ""),
            "request_id": int(getattr(result, "request_id", 0) or 0),
            "submitted_at": _now_iso(),
            "raw": result,
        }

    # ------------------------------------------------------------------
    # Normalization
    # ------------------------------------------------------------------
    def _iso(self, server_epoch: Any) -> Optional[str]:
        """Convert an MT5 server epoch to a UTC ISO string (0/None -> None)."""
        if not server_epoch:
            return None
        return self.server_clock.to_utc(server_epoch).isoformat()

    def _normalize_account(self, info: Any) -> dict[str, Any]:
        trade_mode = int(getattr(info, "trade_mode", -1))
        return {
            "account_id": str(getattr(info, "login", "")),
            "login": int(getattr(info, "login", 0) or 0),
            # The server name is connection configuration, not account_info;
            # it is safe to show (unlike the password) and useful in logs.
            "server": self._server,
            "trade_mode": trade_mode,
            "trade_mode_demo": trade_mode == int(mt5.ACCOUNT_TRADE_MODE_DEMO),
            "status": (
                "demo"
                if trade_mode == int(mt5.ACCOUNT_TRADE_MODE_DEMO)
                else ("live" if trade_mode == int(mt5.ACCOUNT_TRADE_MODE_REAL) else "unknown")
            ),
            "trading_blocked": not (
                getattr(info, "trade_allowed", True)
                and getattr(info, "trade_expert", True)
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
            # Names used by the persistence layer.
            "avg_entry_price": _as_float(getattr(position, "price_open", None)),
            "current_price": _as_float(getattr(position, "price_current", None)),
            "unrealized_pl": _as_float(getattr(position, "profit", None)),
            "sl": _as_float(getattr(position, "sl", None)),
            "tp": _as_float(getattr(position, "tp", None)),
            "profit": _as_float(getattr(position, "profit", None)),
            "swap": _as_float(getattr(position, "swap", None)),
            "magic": int(getattr(position, "magic", 0) or 0),
            "identifier": int(getattr(position, "identifier", 0) or 0),
            "reason": int(getattr(position, "reason", 0) or 0),
            "time": self._iso(getattr(position, "time", None)),
            "time_update": self._iso(getattr(position, "time_update", None)),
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
            "qty": _as_float(
                getattr(order, "volume_initial", None) or getattr(order, "volume", None)
            ),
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
            "time_setup": self._iso(getattr(order, "time_setup", None)),
            "time_expiration": self._iso(getattr(order, "time_expiration", None)),
            "comment": str(getattr(order, "comment", "") or ""),
            "magic": int(getattr(order, "magic", 0) or 0),
            "raw": order,
        }
