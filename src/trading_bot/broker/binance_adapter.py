"""Binance broker adapter (USD-M Futures Demo Trading by default).

Implements the broker surface the engine expects so it can trade against
Binance. **Real-money trading is impossible by construction**: Demo Trading is mandatory and this adapter refuses to initialize a live/mainnet client.

Positions on Binance futures are per-symbol (no integer ticket), so we mint a
stable integer ticket per symbol and remember the mapping for closes.
"""

from __future__ import annotations

import math
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional

from trading_bot.exceptions import OrderRejectedError, RiskDataUnavailableError
from trading_bot.instrument import InstrumentSpec
from trading_bot.logging_config import get_logger

logger = get_logger(__name__)

# The income endpoint caps each response at 1,000 records and retains only a
# limited history. Split full responses by time rather than silently losing
# later events; bound requests so an abnormal account cannot stall the loop.
_INCOME_LIMIT = 1000
_INCOME_WINDOW_MS = 7 * 24 * 60 * 60 * 1000
_INCOME_MAX_REQUESTS = 100
_INCOME_MAX_LOOKBACK = timedelta(days=89)
_TRADING_INCOME_TYPES = {
    "REALIZED_PNL", "COMMISSION", "FUNDING_FEE", "SPECIAL_FUNDING_FEE",
    "INSURANCE_CLEAR", "DELIVERED_SETTELMENT", "COMMISSION_REBATE",
}

try:  # ccxt is a runtime dependency; keep the import soft for test collection.
    import ccxt
except Exception:  # pragma: no cover - only without ccxt installed
    ccxt = None  # type: ignore[assignment]


def _precision_step(value: Any, tick_mode: bool) -> float:
    """Convert CCXT tick-size or decimal-place precision into a step."""
    if value is None:
        raise ValueError("missing exchange precision")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("invalid exchange precision")
    if tick_mode:
        return number
    if number < 0 or number > 12 or not number.is_integer():
        raise ValueError("invalid decimal-place precision")
    return 10 ** -int(number)


class BinanceBrokerAdapter:
    """Broker adapter for Binance USD-M Futures (Demo Trading by default)."""

    # Income events do not establish fill direction, volume, or trade counts.
    income_history_only = True

    def __init__(
        self,
        *,
        api_key: str = "",
        secret: str = "",
        demo_trading: bool = True,
        testnet: Optional[bool] = None,
        symbol: str = "BTCUSDT",
        futures: bool = True,
        client: Any = None,
    ) -> None:
        if testnet is not None:
            demo_trading = bool(testnet)
        if not demo_trading:
            raise ValueError("Binance live/mainnet trading is disabled; use Binance Demo Trading")
        self.api_key = api_key
        self.secret = secret
        self.demo_trading = bool(demo_trading)
        self.testnet = self.demo_trading  # deprecated compatibility alias
        self.symbol = symbol.upper()
        self.futures = bool(futures)
        self._client = client
        self._connected = False
        self._ticket_map: Dict[str, int] = {}
        self._symbol_by_ticket: Dict[int, str] = {}
        self._next_ticket = 1
        self._managed_symbols: set[str] = set()

    # ------------------------------------------------------------------
    # Client / connection
    # ------------------------------------------------------------------
    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if ccxt is None:  # pragma: no cover - only without dependency
            raise RuntimeError("ccxt is required for the Binance adapter")
        exchange = ccxt.binanceusdm if self.futures else ccxt.binance
        client = exchange(
            {
                "apiKey": self.api_key,
                "secret": self.secret,
                "enableRateLimit": True,
                # Keep signed requests aligned with Binance server time. This
                # prevents transient -1021 failures when the local clock drifts.
                "options": {
                    "adjustForTimeDifference": True,
                    "recvWindow": 10000,
                },
            }
        )
        enable_demo = getattr(client, "enable_demo_trading", None)
        if not callable(enable_demo):
            raise RuntimeError("Installed CCXT lacks Binance Demo Trading support; upgrade CCXT. Sandbox mode is not an equivalent fallback.")
        enable_demo(True)
        self._client = client
        return client

    def ensure_connected(self) -> bool:
        """Connect (load markets) and cache the connection state."""
        if self._connected:
            return True
        try:
            self._get_client().load_markets()
            self._connected = True
        except Exception as exc:  # noqa: BLE001
            logger.warning("Binance connect failed: %s", exc)
            self._connected = False
        return self._connected

    def verify_connection(self) -> None:
        """Raise if the exchange cannot be reached."""
        if not self.ensure_connected():
            raise ConnectionError("Binance Demo Trading is not reachable")

    def is_connected(self) -> bool:
        return self._connected

    def close(self) -> None:
        """Ccxt clients hold no persistent socket; nothing to release."""

    # ------------------------------------------------------------------
    # Account / positions
    # ------------------------------------------------------------------
    def get_account(self) -> Optional[Dict[str, Any]]:
        if not self.ensure_connected():
            return None
        try:
            balance = self._get_client().fetch_balance()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Binance fetch_balance failed: %s", exc)
            return None
        info = balance.get("info", {}) or {}
        equity = info.get("totalWalletBalance") if isinstance(info, dict) else None
        unreal = info.get("totalUnrealizedProfit") if isinstance(info, dict) else None
        if equity is not None and unreal is not None:
            equity = float(equity) + float(unreal)
        elif equity is not None:
            equity = float(equity)
        else:
            equity = float(balance.get("USDT", {}).get("total", 0.0))
        balance_total = float(
            info.get("totalWalletBalance", equity or 0.0)
            if isinstance(info, dict) else equity or 0.0
        )

        # Binance moved USD-M Futures trading permissions into the dedicated
        # account-configuration endpoint. The V3 balance/account payloads do
        # not reliably include canTrade, so do not infer permission from them.
        if self.futures:
            client = self._get_client()
            account_config_endpoint = getattr(
                client, "fapiPrivateGetAccountConfig", None
            )
            if callable(account_config_endpoint):
                account_config = account_config_endpoint()
            else:
                account_config = client.request(
                    "accountConfig", "fapiPrivate", "GET", {}
                )
            if not isinstance(account_config, dict) or "canTrade" not in account_config:
                logger.warning(
                    "Binance account configuration did not include canTrade"
                )
                return None
            can_trade_raw = account_config.get("canTrade")
        else:
            can_trade_raw = info.get("canTrade") if isinstance(info, dict) else None
        can_trade = can_trade_raw is True or str(can_trade_raw).lower() == "true"
        return {
            "account_id": "binance-demo",
            "trade_mode": 0,  # demo account
            # Unknown permission must not be silently treated as tradable.
            "status": "active" if can_trade else "unknown",
            "trading_blocked": not can_trade,
            "balance": balance_total,
            "equity": float(equity or 0.0),
            "currency": "USDT",
            "free": float(balance.get("USDT", {}).get("free", 0.0)),
        }

    def _assign_ticket(self, symbol: str) -> int:
        symbol = symbol.upper()
        if symbol not in self._ticket_map:
            self._ticket_map[symbol] = self._next_ticket
            self._symbol_by_ticket[self._next_ticket] = symbol
            self._next_ticket += 1
        return self._ticket_map[symbol]

    def get_positions(self) -> Optional[List[Dict[str, Any]]]:
        """Return all open positions, or ``None`` when their state is unknown.

        An exchange error is not an empty portfolio. Fetch all symbols so the
        portfolio risk gate cannot overlook positions outside the watchlist.
        """
        if not self.ensure_connected():
            return None
        try:
            raw = self._get_client().fetch_positions()
            if raw is None:
                return None
            out: List[Dict[str, Any]] = []
            seen_symbols: set[str] = set()
            for p in raw:
                info = p.get("info") if isinstance(p.get("info"), dict) else {}
                raw_qty = p.get("contracts")
                if raw_qty is None:
                    raw_qty = p.get("amount", info.get("positionAmt"))
                if raw_qty is None:
                    raise ValueError("position quantity unavailable")
                qty = float(raw_qty)
                if not math.isfinite(qty):
                    raise ValueError("non-finite position quantity")
                if not qty:
                    continue
                # CCXT unified symbols can be BTC/USDT:USDT, while the rest
                # of the bot uses the exchange id BTCUSDT.
                raw_symbol = str(info.get("symbol") or p.get("symbol") or "").upper()
                symbol = raw_symbol.split(":", 1)[0].replace("/", "")
                if not symbol:
                    raise ValueError("position has no symbol")
                if symbol in seen_symbols:
                    # Tickets and published positions are keyed by symbol.
                    # Hedge-mode long+short legs cannot safely share one ticket.
                    raise ValueError("multiple open legs for one symbol are unsupported")
                seen_symbols.add(symbol)
                reported_side = str(p.get("side") or "").lower()
                if reported_side in {"short", "sell"}:
                    side = "short"
                elif reported_side in {"long", "buy"}:
                    side = "long"
                else:
                    signed_value = info.get("positionAmt")
                    if signed_value is None and qty > 0:
                        raise ValueError("position side unavailable")
                    signed = float(signed_value if signed_value is not None else qty)
                    if not math.isfinite(signed) or signed == 0:
                        raise ValueError("position side unavailable")
                    side = "short" if signed < 0 else "long"
                entry = float(p.get("entryPrice") or 0)
                mark = float(p.get("markPrice") or 0)
                pnl = float(p.get("unrealizedPnl") or 0)
                leverage = float(p.get("leverage") or 1)
                if not all(math.isfinite(v) for v in (entry, mark, pnl, leverage)):
                    raise ValueError("non-finite position data")
                ticket = self._assign_ticket(symbol)
                out.append(
                    {
                        "symbol": symbol,
                        "side": side,
                        "qty": abs(qty),
                        "managed": symbol in self._managed_symbols,
                        "entry_price": entry,
                        "mark_price": mark,
                        "unrealized_pnl": pnl,
                        "leverage": leverage,
                        "ticket": ticket,
                        "identifier": ticket,
                        "position_id": ticket,
                    }
                )
            return out
        except Exception as exc:  # noqa: BLE001 - unknown is safer than flat
            logger.warning("Binance fetch_positions failed: %s", exc)
            return None

    def get_position(self, symbol: str) -> Optional[Dict[str, Any]]:
        symbol = symbol.upper()
        for p in self.get_positions() or []:
            if p["symbol"] == symbol:
                return p
        return None

    def _private_algo_request(self, path: str, method: str, params: Dict[str, Any]) -> Any:
        """Call Binance USD-M Futures' signed conditional-algo endpoint.

        CCXT method names are used when available; the generic request fallback
        supports CCXT versions that expose the endpoint before adding a wrapper.
        """
        client = self._get_client()
        names = {
            ("algoOrder", "POST"): "fapiPrivatePostAlgoOrder",
            ("openAlgoOrders", "GET"): "fapiPrivateGetOpenAlgoOrders",
            ("algoOrder", "DELETE"): "fapiPrivateDeleteAlgoOrder",
        }
        method_name = names.get((path, method.upper()))
        endpoint = getattr(client, method_name, None) if method_name else None
        if callable(endpoint):
            return endpoint(dict(params))
        request = getattr(client, "request", None)
        if callable(request):
            return request(path, "fapiPrivate", method.upper(), dict(params))
        raise RuntimeError(
            f"installed CCXT client does not expose Binance {method} {path}"
        )

    def _query_entry_by_client_id(self, symbol: str, client_order_id: str) -> Dict[str, Any]:
        """Resolve an uncertain market-entry response by its exchange client ID."""
        client = self._get_client()
        params = {"symbol": symbol, "origClientOrderId": client_order_id}
        endpoint = getattr(client, "fapiPrivateGetOrder", None)
        if callable(endpoint):
            result = endpoint(params)
        elif callable(getattr(client, "request", None)):
            result = client.request("order", "fapiPrivate", "GET", params)
        else:
            raise RuntimeError("CCXT does not expose signed Binance order lookup")
        if not isinstance(result, dict):
            raise ValueError("Binance order lookup returned an invalid response")
        return result

    def _recover_unknown_entry(
        self,
        symbol: str,
        side: str,
        qty: float,
        client_order_id: str,
        cause: Exception,
    ) -> None:
        """Cancel or flatten an entry whose initial HTTP result is uncertain."""
        try:
            snapshot = self._query_entry_by_client_id(symbol, client_order_id)
        except Exception as lookup_error:  # noqa: BLE001
            positions = self.get_positions()
            if positions is None:
                raise OrderRejectedError(
                    "CRITICAL: Binance entry outcome is unknown and position "
                    "state is unavailable; inspect the exchange before retrying"
                ) from lookup_error
            position = next(
                (p for p in positions if str(p.get("symbol") or "").upper() == symbol),
                None,
            )
            if position is not None:
                if not self._emergency_close_position(position):
                    raise OrderRejectedError(
                        "CRITICAL: uncertain Binance entry found an open position "
                        "and emergency close was not confirmed"
                    ) from lookup_error
                raise OrderRejectedError(
                    "CRITICAL: uncertain Binance entry was emergency-closed; "
                    "inspect order history before resuming"
                ) from cause
            raise OrderRejectedError(
                "CRITICAL: Binance could not resolve the entry by client ID; "
                "no position is currently visible, but execution status is unknown"
            ) from cause

        status = str(snapshot.get("status") or "").upper()
        try:
            executed = float(snapshot.get("executedQty") or 0)
        except (TypeError, ValueError, OverflowError):
            executed = 0.0

        if status in {"REJECTED", "CANCELED", "EXPIRED"} and executed <= 0:
            raise OrderRejectedError(
                f"Binance definitively {status.lower()} the market entry: {cause}"
            ) from cause

        if status in {"NEW", "PARTIALLY_FILLED"}:
            order_id = snapshot.get("orderId") or snapshot.get("id")
            if order_id not in (None, ""):
                try:
                    self._get_client().cancel_order(str(order_id), symbol)
                except Exception as cancel_error:  # noqa: BLE001
                    logger.critical(
                        "Could not cancel uncertain Binance entry %s: %s",
                        client_order_id, cancel_error,
                    )
            positions = self.get_positions()
            if positions is None:
                raise OrderRejectedError(
                    "CRITICAL: uncertain Binance entry could not be cancelled "
                    "and position state is unavailable"
                ) from cause
            position = next(
                (p for p in positions if str(p.get("symbol") or "").upper() == symbol),
                None,
            )
            if position is not None:
                if not self._emergency_close_position(position):
                    raise OrderRejectedError(
                        "CRITICAL: uncertain Binance entry remains exposed; "
                        "emergency close was not confirmed"
                    ) from cause
                raise OrderRejectedError(
                    "CRITICAL: uncertain Binance entry was emergency-closed"
                ) from cause
            try:
                final = self._query_entry_by_client_id(symbol, client_order_id)
            except Exception as final_error:  # noqa: BLE001
                raise OrderRejectedError(
                    "CRITICAL: Binance entry cancellation could not be verified"
                ) from final_error
            final_status = str(final.get("status") or "").upper()
            final_executed = float(final.get("executedQty") or 0)
            if final_status in {"CANCELED", "REJECTED", "EXPIRED"} and final_executed <= 0:
                raise OrderRejectedError(
                    "Binance uncertain entry was cancelled with no fill"
                ) from cause

        positions = self.get_positions()
        if positions is not None:
            position = next(
                (p for p in positions if str(p.get("symbol") or "").upper() == symbol),
                None,
            )
            if position is not None:
                if not self._emergency_close_position(position):
                    raise OrderRejectedError(
                        "CRITICAL: Binance entry outcome is uncertain and emergency "
                        "close was not confirmed"
                    ) from cause
                raise OrderRejectedError(
                    "CRITICAL: uncertain Binance entry was emergency-closed"
                ) from cause
        raise OrderRejectedError(
            "CRITICAL: Binance entry execution status remains unknown; "
            "verify the account before any retry"
        ) from cause

    def _ensure_one_way_mode(self) -> None:
        """Require Binance one-way mode; reduceOnly is not valid in hedge mode."""
        client = self._get_client()
        endpoint = getattr(client, "fapiPrivateGetPositionSideDual", None)
        if callable(endpoint):
            mode = endpoint({})
        elif callable(getattr(client, "request", None)):
            mode = client.request(
                "positionSide/dual", "fapiPrivate", "GET", {},
            )
        else:
            raise OrderRejectedError(
                "Cannot verify Binance position mode; entries are blocked"
            )
        dual = mode.get("dualSidePosition") if isinstance(mode, dict) else None
        if dual is not False and str(dual).strip().lower() not in {"false", "0"}:
            raise OrderRejectedError(
                "Binance Hedge Mode or unknown position mode is unsupported; "
                "switch the Demo Trading account to One-way Mode"
            )

    @staticmethod
    def _algo_status(order: Dict[str, Any]) -> str:
        return str(order.get("algoStatus") or order.get("status") or "").upper()

    @staticmethod
    def _algo_type(order: Dict[str, Any]) -> str:
        return str(order.get("orderType") or order.get("type") or "").upper()

    @staticmethod
    def _algo_symbol(order: Dict[str, Any]) -> str:
        return str(order.get("symbol") or "").upper()

    def _open_algo_orders(self, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
        # Binance charges much higher request weight when symbol is omitted.
        params = {"symbol": symbol} if symbol else {}
        response = self._private_algo_request(
            "openAlgoOrders", "GET", params,
        )
        if not isinstance(response, list) or any(not isinstance(row, dict) for row in response):
            raise ValueError("Binance returned an invalid open algo-order snapshot")
        return response

    def _cancel_algo_order(self, symbol: str, order: Dict[str, Any]) -> bool:
        algo_id = order.get("algoId") or order.get("id")
        if algo_id in (None, ""):
            return False
        try:
            self._private_algo_request(
                "algoOrder", "DELETE",
                {"symbol": symbol, "algoId": str(algo_id)},
            )
            return True
        except Exception as exc:  # noqa: BLE001
            logger.error("Could not cancel Binance algo order %s: %s", algo_id, exc)
            return False

    def _bot_algo_orders(self, symbol: str, orders: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return [
            row for row in orders
            if self._algo_symbol(row) == symbol
            and self._algo_status(row) in {"NEW", "WORKING"}
            and str(row.get("clientAlgoId") or "").startswith("hgtb-")
        ]

    def _protection_matches(
        self, position: Dict[str, Any], orders: List[Dict[str, Any]],
    ) -> bool:
        symbol = str(position.get("symbol") or "").upper()
        side = "SELL" if str(position.get("side")).lower() == "long" else "BUY"
        qty = float(position.get("qty") or 0)
        active = self._bot_algo_orders(symbol, orders)
        # Binance may report the market variant as STOP/TAKE_PROFIT in the
        # algo-order response even though STOP_MARKET/TAKE_PROFIT_MARKET was
        # submitted. Only bot-created conditional orders are considered here.
        stops = [o for o in active if self._algo_type(o) in {"STOP_MARKET", "STOP"}]
        targets = [
            o for o in active
            if self._algo_type(o) in {"TAKE_PROFIT_MARKET", "TAKE_PROFIT"}
        ]
        if len(stops) != 1 or len(targets) != 1:
            return False
        entry = float(position.get("entry_price") or 0)
        if entry <= 0:
            return False
        for order in (stops[0], targets[0]):
            try:
                order_qty = float(order.get("quantity") or 0)
                trigger = float(order.get("triggerPrice") or 0)
            except (TypeError, ValueError, OverflowError):
                return False
            reduce_only = order.get("reduceOnly")
            if (
                str(order.get("side") or "").upper() != side
                or not math.isclose(order_qty, qty, rel_tol=1e-8, abs_tol=1e-10)
                or not math.isfinite(trigger) or trigger <= 0
                or str(order.get("algoType") or "").upper() != "CONDITIONAL"
                or str(order.get("workingType") or "").upper() != "MARK_PRICE"
                or str(order.get("positionSide") or "").upper() != "BOTH"
                or str(order.get("closePosition")).lower() == "true"
                or (
                    reduce_only is not True
                    and str(reduce_only).lower() != "true"
                )
            ):
                return False
        stop_trigger = float(stops[0]["triggerPrice"])
        target_trigger = float(targets[0]["triggerPrice"])
        if str(position.get("side")).lower() == "long":
            return stop_trigger < entry < target_trigger
        return target_trigger < entry < stop_trigger

    def _emergency_close_position(self, position: Dict[str, Any]) -> bool:
        """Try to flatten a position when exchange-side protection is uncertain."""
        symbol = str(position.get("symbol") or "").upper()
        qty = float(position.get("qty") or 0)
        if not symbol or not math.isfinite(qty) or qty <= 0 or not self.ensure_connected():
            return False
        close_side = "sell" if str(position.get("side")).lower() == "long" else "buy"
        try:
            self._get_client().create_order(
                symbol, "market", close_side, qty,
                params={"reduceOnly": True, "newOrderRespType": "RESULT"},
            )
            remaining = self.get_positions()
            if remaining is None:
                return False
            if any(
                str(row.get("symbol") or "").upper() == symbol
                and float(row.get("qty") or 0) > 0
                for row in remaining
            ):
                return False
            for algo in self._bot_algo_orders(symbol, self._open_algo_orders(symbol)):
                if not self._cancel_algo_order(symbol, algo):
                    return False
            self._managed_symbols.discard(symbol)
            logger.critical(
                "Emergency close confirmed for %s after protection verification failed",
                symbol,
            )
            return True
        except Exception as exc:  # noqa: BLE001
            logger.critical("Emergency close failed for %s: %s", symbol, exc)
            return False

    def reconcile_protection(
        self, positions: Optional[List[Dict[str, Any]]],
    ) -> bool:
        """Verify bot-owned exchange SL/TP coverage and fail closed.

        Only the adapter's configured symbol is managed. A position with no
        bot-tagged algo order has unknown ownership (for example, a manual
        trade), so the bot halts entries but does not close that position.
        If at least one bot-owned protection leg exists but the pair is
        incomplete or mismatched, an emergency reduce-only close is attempted.
        """
        if positions is None or not self.ensure_connected():
            return False
        managed_positions = []
        for position in positions:
            symbol = str(position.get("symbol") or "").upper()
            if symbol != self.symbol:
                position["managed"] = False
                continue
            managed_positions.append(position)
        try:
            orders = self._open_algo_orders(self.symbol)
        except Exception as exc:  # noqa: BLE001
            logger.critical("Cannot verify Binance protective orders: %s", exc)
            return False

        is_open = bool(managed_positions)
        # Cancel stale bot-owned orders only for this adapter's configured symbol.
        if not is_open:
            self._managed_symbols.discard(self.symbol)
            for algo in self._bot_algo_orders(self.symbol, orders):
                if not self._cancel_algo_order(self.symbol, algo):
                    return False
            return True

        all_protected = True
        for position in managed_positions:
            symbol = str(position.get("symbol") or "").upper()
            owned_orders = self._bot_algo_orders(symbol, orders)
            position["managed"] = bool(owned_orders)
            if owned_orders:
                self._managed_symbols.add(symbol)
            else:
                self._managed_symbols.discard(symbol)
            if not owned_orders:
                # No bot tag means ownership cannot be proven. Never auto-close
                # a possible manual position; block new entries for operator review.
                logger.critical(
                    "Unrecognized %s position has no bot-tagged protection; "
                    "leaving it untouched and blocking new entries",
                    symbol,
                )
                all_protected = False
                continue
            if not self._protection_matches(position, orders):
                logger.critical(
                    "Bot-owned position %s has missing or mismatched exchange SL/TP; "
                    "attempting emergency reduce-only close",
                    symbol,
                )
                all_protected = False
                self._emergency_close_position(position)
        return all_protected

    def update_stop_loss(self, symbol: str, stop_price: float) -> bool:
        """Tighten an exchange stop without creating an unprotected interval.

        The replacement reduce-only stop is placed first. The previous stop is
        cancelled only after Binance acknowledges the replacement. Loosening
        a stop is ignored; a stop already through the mark price triggers an
        emergency close instead of submitting an immediately-triggering order.
        """
        symbol = str(symbol or "").upper()
        try:
            requested = float(stop_price)
        except (TypeError, ValueError, OverflowError):
            return False
        if (
            not symbol or symbol != self.symbol
            or not math.isfinite(requested) or requested <= 0
        ):
            return False
        positions = self.get_positions()
        if positions is None:
            return False
        position = next(
            (p for p in positions if str(p.get("symbol") or "").upper() == symbol),
            None,
        )
        if position is None:
            return True
        try:
            orders = self._open_algo_orders(symbol)
        except Exception as exc:  # noqa: BLE001
            logger.error("Cannot update %s stop: algo-order snapshot failed: %s", symbol, exc)
            return False
        active = self._bot_algo_orders(symbol, orders)
        stops = [o for o in active if self._algo_type(o) in {"STOP_MARKET", "STOP"}]
        targets = [
            o for o in active
            if self._algo_type(o) in {"TAKE_PROFIT_MARKET", "TAKE_PROFIT"}
        ]
        if len(stops) != 1 or len(targets) != 1:
            return False
        current = stops[0]
        side = str(position.get("side") or "").lower()
        mark = float(position.get("mark_price") or 0)
        qty = float(position.get("qty") or 0)
        old_trigger = float(current.get("triggerPrice") or 0)
        if mark <= 0 or qty <= 0 or old_trigger <= 0:
            return False
        if side == "long":
            if requested <= old_trigger:
                return True  # never loosen a long stop
            if requested >= mark:
                return self._emergency_close_position(position)
            close_side = "SELL"
        elif side == "short":
            if requested >= old_trigger:
                return True  # never loosen a short stop
            if requested <= mark:
                return self._emergency_close_position(position)
            close_side = "BUY"
        else:
            return False
        client = self._get_client()
        try:
            amount = client.amount_to_precision(symbol, qty)
            trigger = client.price_to_precision(symbol, requested)
            replacement = self._private_algo_request(
                "algoOrder", "POST",
                {
                    "algoType": "CONDITIONAL",
                    "symbol": symbol,
                    "side": close_side,
                    "type": "STOP_MARKET",
                    "quantity": amount,
                    "triggerPrice": trigger,
                    "workingType": "MARK_PRICE",
                    "positionSide": "BOTH",
                    "reduceOnly": "true",
                    "priceProtect": "false",
                    "clientAlgoId": f"hgtb-{uuid.uuid4().hex[:12]}-sl",
                },
            )
            if not isinstance(replacement, dict) or not replacement.get("algoId"):
                return False
        except Exception as exc:  # noqa: BLE001
            logger.error("Could not place replacement %s stop: %s", symbol, exc)
            return False
        if not self._cancel_algo_order(symbol, current):
            self._cancel_algo_order(symbol, replacement)
            return False
        try:
            refreshed = self._open_algo_orders(symbol)
        except Exception:
            return False
        return self._protection_matches(position, refreshed)

    def get_orders(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        """Return open standard orders; algo protection is reconciled separately."""
        if not self.ensure_connected():
            raise ConnectionError("Binance orders are unavailable")
        try:
            # Fetch only this adapter's managed symbol: Binance applies much
            # stricter rate limits to account-wide open-order calls, and CCXT
            # raises an error for them unless explicitly acknowledged.
            rows = self._get_client().fetch_open_orders(self.symbol)
            if not isinstance(rows, list):
                raise ValueError("invalid open-orders response")
            normalized = [
                self._normalize_order(row, None)
                for row in rows if isinstance(row, dict)
            ]
            return [row for row in normalized if row["symbol"] == self.symbol]
        except Exception as exc:  # noqa: BLE001
            logger.warning("Binance fetch_open_orders failed: %s", exc)
            raise

    # ------------------------------------------------------------------
    # Orders
    # ------------------------------------------------------------------
    def submit_order(self, order: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Submit a market entry only after verifying exchange-side SL and TP."""
        return self.submit_market_order(
            symbol=str(order.get("symbol", self.symbol)),
            side=str(order.get("side", "buy")),
            qty=order.get("quantity"),
            client_order_id=order.get("client_order_id") or order.get("signal_id"),
            stop_price=order.get("stop_price"),
            limit_price=order.get("limit_price"),
        )

    def submit_market_order(self, **kwargs: Any) -> Optional[Dict[str, Any]]:
        """Market entry protected by exchange-hosted reduce-only SL and TP.

        The market entry is sent with RESULT semantics. The actual exchange
        position is then read back, both conditional algo orders are installed
        and the pair is verified against the position. Any failure triggers an
        immediate reduce-only emergency close; if that fails, the exception
        explicitly reports the unresolved exposure.
        """
        if not self.ensure_connected():
            raise OrderRejectedError("Binance Demo Trading is unavailable")
        if not self.futures:
            raise OrderRejectedError(
                "Exchange-hosted reduce-only SL/TP is supported only on USD-M Futures"
            )
        symbol = str(kwargs.get("symbol") or self.symbol).upper()
        side = str(kwargs.get("side") or "").strip().lower()
        try:
            qty = float(kwargs.get("qty") or kwargs.get("quantity") or 0)
            stop = float(kwargs.get("stop_price") or 0)
            target = float(kwargs.get("limit_price") or 0)
        except (TypeError, ValueError, OverflowError) as exc:
            raise OrderRejectedError("Invalid quantity or protective prices") from exc
        if (
            not symbol or symbol != self.symbol
            or side not in {"buy", "sell"}
            or not all(math.isfinite(v) and v > 0 for v in (qty, stop, target))
        ):
            raise OrderRejectedError(
                f"Entry is supported only for configured symbol {self.symbol} "
                "with valid side, quantity, SL and TP"
            )
        self._ensure_one_way_mode()
        before = self.get_positions()
        if before is None:
            raise OrderRejectedError("Cannot verify existing Binance positions")
        if any(str(p.get("symbol") or "").upper() == symbol for p in before):
            raise OrderRejectedError("Position already exists for symbol; refusing to add exposure")

        client = self._get_client()
        client_id = str(kwargs.get("client_order_id") or f"hgtb-{uuid.uuid4().hex[:20]}")
        client_id = client_id[:36]
        try:
            entry = client.create_order(
                symbol, "market", side, qty, None,
                {
                    "newClientOrderId": client_id,
                    "newOrderRespType": "RESULT",
                },
            )
        except Exception as exc:  # noqa: BLE001
            self._recover_unknown_entry(symbol, side, qty, client_id, exc)
            raise OrderRejectedError(
                "CRITICAL: unresolved Binance entry state"
            ) from exc
        if not isinstance(entry, dict):
            self._recover_unknown_entry(
                symbol, side, qty, client_id,
                ValueError("Binance returned an invalid market-entry response"),
            )
            raise OrderRejectedError("CRITICAL: unresolved Binance entry state")

        positions = self.get_positions()
        position = next(
            (
                p for p in (positions or [])
                if str(p.get("symbol") or "").upper() == symbol
            ),
            None,
        )
        if positions is None or position is None:
            filled = 0.0
            try:
                filled = float(
                    entry.get("filled")
                    or (entry.get("info") or {}).get("executedQty")
                    or 0
                )
            except (TypeError, ValueError):
                pass
            if filled > 0:
                emergency = {
                    "symbol": symbol, "side": "long" if side == "buy" else "short",
                    "qty": filled,
                }
                if not self._emergency_close_position(emergency):
                    raise OrderRejectedError(
                        "CRITICAL: entry fill may exist but broker position cannot "
                        "be verified and emergency close was not confirmed"
                    )
            raise OrderRejectedError("Market entry was not confirmed as an open position")

        expected_side = "long" if side == "buy" else "short"
        if str(position.get("side") or "").lower() != expected_side:
            if not self._emergency_close_position(position):
                raise OrderRejectedError("CRITICAL: unexpected position side and close failed")
            raise OrderRejectedError("Unexpected position side; emergency close confirmed")

        entry_price = float(position.get("entry_price") or 0)
        actual_qty = float(position.get("qty") or 0)
        prices_valid = (
            entry_price > 0 and actual_qty > 0
            and (
                stop < entry_price < target if side == "buy"
                else target < entry_price < stop
            )
        )
        if not prices_valid:
            if not self._emergency_close_position(position):
                raise OrderRejectedError("CRITICAL: invalid bracket and emergency close failed")
            raise OrderRejectedError("SL/TP are not on the correct side of the actual fill")

        token = uuid.uuid4().hex[:12]
        close_side = "SELL" if side == "buy" else "BUY"
        try:
            amount = client.amount_to_precision(symbol, actual_qty)
            stop_price = client.price_to_precision(symbol, stop)
            target_price = client.price_to_precision(symbol, target)
            base_params = {
                "algoType": "CONDITIONAL",
                "symbol": symbol,
                "side": close_side,
                "quantity": amount,
                "workingType": "MARK_PRICE",
                "positionSide": "BOTH",
                "reduceOnly": "true",
                "priceProtect": "false",
            }
            stop_order = self._private_algo_request(
                "algoOrder", "POST",
                {
                    **base_params,
                    "type": "STOP_MARKET",
                    "triggerPrice": stop_price,
                    "clientAlgoId": f"hgtb-{token}-sl",
                },
            )
            if not isinstance(stop_order, dict) or not stop_order.get("algoId"):
                raise ValueError("Binance did not acknowledge the stop-loss algo order")
            target_order = self._private_algo_request(
                "algoOrder", "POST",
                {
                    **base_params,
                    "type": "TAKE_PROFIT_MARKET",
                    "triggerPrice": target_price,
                    "clientAlgoId": f"hgtb-{token}-tp",
                },
            )
            if not isinstance(target_order, dict) or not target_order.get("algoId"):
                raise ValueError("Binance did not acknowledge the take-profit algo order")
            active = self._open_algo_orders(symbol)
            if not self._protection_matches(position, active):
                raise ValueError("exchange did not confirm both reduce-only protective orders")
            self._managed_symbols.add(symbol)
        except Exception as exc:  # noqa: BLE001
            logger.critical("Protective order setup failed for %s: %s", symbol, exc)
            if not self._emergency_close_position(position):
                raise OrderRejectedError(
                    f"CRITICAL: {symbol} position may remain open after protective "
                    f"order failure ({exc}); inspect Binance Demo Trading immediately"
                ) from exc
            raise OrderRejectedError(
                f"Protective order setup failed; emergency close confirmed: {exc}"
            ) from exc

        normalized = self._normalize_order(entry, kwargs.get("signal_id"))
        normalized.update({
            "status": "closed",
            "filled_qty": actual_qty,
            "filled_avg_price": entry_price,
            "stop_algo_id": str(stop_order["algoId"]),
            "take_profit_algo_id": str(target_order["algoId"]),
            "protection_verified": True,
        })
        logger.info(
            "Protected Binance Demo Trading position %s %s qty=%s SL=%s TP=%s",
            symbol, side, amount, stop_price, target_price,
        )
        return normalized

    def cancel_order(self, order_id: Any) -> bool:
        if not self.ensure_connected():
            return False
        try:
            self._get_client().cancel_order(str(order_id), self.symbol)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("Binance cancel_order failed: %s", exc)
            return False

    def close_position_ticket(self, ticket: Any) -> Optional[Dict[str, Any]]:
        """Close the position identified by a previously assigned ticket."""
        try:
            ticket = int(ticket)  # type: ignore[assignment]
        except (TypeError, ValueError):
            return None
        symbol = self._symbol_by_ticket.get(ticket)
        if not symbol or symbol != self.symbol:
            logger.warning(
                "close_position_ticket: ticket %s is not managed by this adapter",
                ticket,
            )
            return None
        position = self.get_position(symbol)
        if not position or float(position.get("qty") or 0) <= 0:
            return None
        close_side = "sell" if position["side"] == "long" else "buy"
        qty = float(position["qty"])
        params = {"reduceOnly": True, "newOrderRespType": "RESULT"}
        if not self.ensure_connected():
            return None
        try:
            result = self._get_client().create_order(
                symbol, "market", close_side, qty, params=params
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Binance close_position_ticket failed: %s", exc)
            return None
        normalized = self._normalize_order(result, None)
        remaining = self.get_positions()
        if remaining is None or not self.reconcile_protection(remaining):
            logger.critical(
                "Position close %s acknowledged but residual protection cleanup "
                "could not be verified",
                symbol,
            )
            return None
        return normalized

    # ------------------------------------------------------------------
    # Instrument / deals
    # ------------------------------------------------------------------
    def get_instrument(self, symbol: str) -> InstrumentSpec:
        """Read exchange sizing rules; never guess when rules are unavailable."""
        if not self.ensure_connected():
            raise RiskDataUnavailableError(f"Binance instrument unavailable for {symbol}")
        try:
            client = self._get_client()
            market = client.market(symbol.upper())
            if market.get("active") is False:
                raise ValueError("market is inactive")
            limits = market.get("limits", {}) or {}
            amount = limits.get("amount", {}) or {}
            precision = market.get("precision", {}) or {}
            info = market.get("info", {}) or {}
            filters = {
                f.get("filterType"): f for f in info.get("filters", [])
                if isinstance(f, dict)
            }
            lot_filter = filters.get("LOT_SIZE", {})
            price_filter = filters.get("PRICE_FILTER", {})
            tick_mode = getattr(client, "precisionMode", None) == 4  # CCXT TICK_SIZE
            step = float(lot_filter.get("stepSize") or amount.get("step") or _precision_step(precision.get("amount"), tick_mode))
            tick = float(price_filter.get("tickSize") or _precision_step(precision.get("price"), tick_mode))
            contract_size = float(market.get("contractSize", 1.0) or 1.0)
            volume_min = float(amount.get("min") or lot_filter.get("minQty") or 0)
            volume_max = float(amount.get("max") or lot_filter.get("maxQty") or float("inf"))
            if not all(math.isfinite(v) and v > 0 for v in (step, tick, contract_size)):
                raise ValueError("invalid market precision or contract size")
            if not math.isfinite(volume_min) or volume_min < 0 or volume_max <= 0 or math.isnan(volume_max):
                raise ValueError("invalid market volume limits")
            exponent = Decimal(str(tick)).normalize().as_tuple().exponent
            if not isinstance(exponent, int):
                raise ValueError("invalid price tick")
            digits = max(0, -exponent)
            if digits > 12:
                raise ValueError("unsupported price precision")
            return InstrumentSpec(
                symbol=symbol.upper(), value_per_lot=contract_size,
                volume_min=volume_min, volume_step=step, volume_max=volume_max,
                digits=digits, commission_per_lot=0.0,
            )
        except Exception as exc:  # noqa: BLE001 - unknown sizing fails closed
            logger.warning("Binance market lookup failed for %s: %s", symbol, exc)
            raise RiskDataUnavailableError(f"no valid contract specification for {symbol}") from exc

    def get_deals(self, since: datetime) -> Optional[List[Dict[str, Any]]]:
        """Return complete account-wide income events, or ``None`` if uncertain.

        Income events are not fills. Negative entries, including fees, funding
        and other debits, conservatively count against the daily loss budget.
        A full page is split into smaller time windows; an indivisible full
        page, unsupported currency, malformed record or exhausted request
        budget fails closed rather than silently omitting losses.
        """
        if not self.futures or not self.ensure_connected():
            return None
        client = self._get_client()
        if not hasattr(client, "fapiPrivateGetIncome"):
            return None
        now = datetime.now(timezone.utc)
        if since.tzinfo is None:
            since = since.replace(tzinfo=timezone.utc)
        if since < now - _INCOME_MAX_LOOKBACK:
            logger.warning("Binance income query exceeds the supported history window")
            return None
        start_ms = int(since.timestamp() * 1000)
        end_ms = int(now.timestamp() * 1000)
        if start_ms > end_ms:
            return []
        windows = []
        cursor = start_ms
        while cursor <= end_ms:
            end = min(cursor + _INCOME_WINDOW_MS - 1, end_ms)
            windows.append((cursor, end))
            cursor = end + 1
        deals: Dict[str, Dict[str, Any]] = {}
        requests = 0
        try:
            while windows:
                start, end = windows.pop()
                requests += 1
                if requests > _INCOME_MAX_REQUESTS:
                    raise ValueError("income history request budget exceeded")
                rows = client.fapiPrivateGetIncome({  # type: ignore[attr-defined]
                    "startTime": start, "endTime": end, "limit": _INCOME_LIMIT,
                })
                if not isinstance(rows, list) or len(rows) > _INCOME_LIMIT:
                    raise ValueError("invalid income response")
                # Check even ignored rows: an endpoint ignoring the requested
                # window would make an apparently short page unreliable.
                for row in rows:
                    if not isinstance(row, dict):
                        raise ValueError("invalid income row")
                    stamp = int(row["time"])
                    if not start <= stamp <= end:
                        raise ValueError("income outside requested window")
                if len(rows) == _INCOME_LIMIT:
                    if start == end:
                        raise ValueError("too many income records at one timestamp")
                    middle = (start + end) // 2
                    windows.extend([(start, middle), (middle + 1, end)])
                    continue
                for row in rows:
                    income_type = str(row.get("incomeType") or "").upper()
                    income = float(row["income"])
                    if not income_type or not math.isfinite(income):
                        raise ValueError("invalid income amount or type")
                    if income_type not in _TRADING_INCOME_TYPES and income >= 0:
                        continue
                    asset = str(row.get("asset") or "").upper()
                    if income != 0 and asset != "USDT":
                        raise ValueError("income in unsupported or missing currency")
                    transaction = row.get("tranId")
                    if transaction is None or str(transaction) == "":
                        raise ValueError("income has no transaction id")
                    symbol = str(row.get("symbol") or "ACCOUNT").upper()
                    ts = int(row["time"])
                    deal_id = f"binance:{income_type}:{transaction}"
                    deal = {
                        "deal_id": deal_id,
                        "order_id": str(transaction),
                        "symbol": symbol,
                        "side": "",
                        "quantity": 0.0,
                        "price": 0.0,
                        "time": datetime.fromtimestamp(ts / 1000, timezone.utc),
                        "net": income,
                        "is_exit": False,
                        "position_id": 0,
                        "record_type": "income",
                        "income_type": income_type,
                    }
                    previous = deals.get(deal_id)
                    if previous is not None and previous != deal:
                        raise ValueError("conflicting income transaction id")
                    deals[deal_id] = deal
        except Exception as exc:  # noqa: BLE001 - incomplete history blocks entries
            logger.warning("Binance income history unavailable or incomplete: %s", exc)
            return None
        return sorted(deals.values(), key=lambda deal: (deal["time"], deal["deal_id"]))

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _normalize_order(data: Dict[str, Any], signal_id: Any) -> Dict[str, Any]:
        info = data.get("info", {}) or {}
        raw_symbol = str(data.get("symbol") or info.get("symbol") or "").upper()
        # CCXT unified symbols are BTC/USDT:USDT; the bot uses BTCUSDT.
        symbol = raw_symbol.split(":", 1)[0].replace("/", "")
        return {
            "order_id": str(data.get("id") or info.get("orderId") or ""),
            "client_order_id": str(data.get("clientOrderId") or info.get("clientOrderId") or ""),
            "symbol": symbol,
            "side": str(data.get("side", "buy")).lower(),
            "qty": float(data.get("amount") or 0),
            "quantity": float(data.get("amount") or 0),
            "order_type": "market",
            "status": str(data.get("status", "closed")).lower(),
            "filled_qty": float(data.get("filled") or 0),
            "filled_avg_price": float(data.get("average") or data.get("price") or 0),
            "stop_price": None,
            "limit_price": None,
            "signal_id": signal_id,
            "raw": data,
        }
