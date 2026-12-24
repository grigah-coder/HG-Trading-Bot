"""Binance broker adapter (USD-M Futures testnet by default).

Implements the same surface the MT5 adapter does so the engine can trade
against Binance instead of MetaTrader5. **Real-money trading is impossible by
construction**: when ``testnet`` is false the settings validator rejects
startup, and this adapter refuses to trade on mainnet regardless.

Positions on Binance futures are per-symbol (no integer ticket), so we mint a
stable integer ticket per symbol and remember the mapping for closes.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from trading_bot.instrument import InstrumentSpec
from trading_bot.logging_config import get_logger

logger = get_logger(__name__)

try:  # ccxt is a runtime dependency; keep the import soft for test collection.
    import ccxt
except Exception:  # pragma: no cover - only without ccxt installed
    ccxt = None  # type: ignore[assignment]


class BinanceBrokerAdapter:
    """Broker adapter for Binance USD-M Futures (testnet by default)."""

    def __init__(
        self,
        *,
        api_key: str = "",
        secret: str = "",
        testnet: bool = True,
        symbol: str = "XAUUSDT",
        futures: bool = True,
        client: Any = None,
    ) -> None:
        if not testnet:
            # Safety net even if validation is bypassed: never touch mainnet.
            raise ValueError(
                "Binance mainnet trading is disabled; use the testnet "
                "(set testnet=true)"
            )
        self.api_key = api_key
        self.secret = secret
        self.testnet = bool(testnet)
        self.symbol = symbol.upper()
        self.futures = bool(futures)
        self._client = client
        self._connected = False
        self._ticket_map: Dict[str, int] = {}
        self._symbol_by_ticket: Dict[int, str] = {}
        self._next_ticket = 1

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
            }
        )
        if self.testnet:
            client.set_sandbox_mode(True)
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
            raise ConnectionError("Binance testnet is not reachable")

    def is_connected(self) -> bool:
        return self._connected

    def close(self) -> None:
        """ccxt clients hold no persistent socket; nothing to release."""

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
        equity = info.get("totalWalletBalance")
        unreal = info.get("totalUnrealizedProfit")
        if equity is not None and unreal is not None:
            equity = float(equity) + float(unreal)
        elif equity is not None:
            equity = float(equity)
        else:
            equity = float(balance.get("USDT", {}).get("total", 0.0))
        balance_total = float(info.get("totalWalletBalance", equity or 0.0))
        return {
            "account_id": "binance-testnet" if self.testnet else "binance",
            "trade_mode": 0 if self.testnet else 2,  # 0=demo, 2=real (parity w/ MT5)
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

    def get_positions(self) -> List[Dict[str, Any]]:
        if not self.ensure_connected():
            return []
        try:
            raw = self._get_client().fetch_positions([self.symbol])
        except Exception as exc:  # noqa: BLE001
            logger.warning("Binance fetch_positions failed: %s", exc)
            return []
        out: List[Dict[str, Any]] = []
        for p in raw or []:
            qty = float(p.get("contracts") or p.get("amount") or 0)
            if not qty:
                continue
            symbol = str(p.get("symbol", "")).upper()
            side = "short" if qty < 0 else "long"
            ticket = self._assign_ticket(symbol)
            out.append(
                {
                    "symbol": symbol,
                    "side": side,
                    "qty": abs(qty),
                    "entry_price": float(p.get("entryPrice") or 0),
                    "mark_price": float(p.get("markPrice") or 0),
                    "unrealized_pnl": float(p.get("unrealizedPnl") or 0),
                    "leverage": float(p.get("leverage") or 1),
                    "ticket": ticket,
                    "identifier": ticket,
                    "position_id": ticket,
                }
            )
        return out

    def get_position(self, symbol: str) -> Optional[Dict[str, Any]]:
        symbol = symbol.upper()
        for p in self.get_positions():
            if p["symbol"] == symbol:
                return p
        return None

    def get_orders(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        """No resting orders are used; returns an empty list."""
        return []

    # ------------------------------------------------------------------
    # Orders
    # ------------------------------------------------------------------
    def submit_order(self, order: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if not self.ensure_connected():
            return None
        symbol = str(order.get("symbol", self.symbol)).upper()
        side = str(order.get("side", "buy")).lower()
        qty = float(order.get("quantity") or 0)
        if qty <= 0:
            logger.warning("Binance submit_order: non-positive qty %s", qty)
            return None
        params: Dict[str, Any] = {}
        if order.get("stop_price") is not None:
            params["stopLoss"] = float(order["stop_price"])
        if order.get("limit_price") is not None:
            params["takeProfit"] = float(order["limit_price"])
        try:
            result = self._get_client().create_order(
                symbol, "market", side, qty, params=params
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Binance submit_order failed: %s", exc)
            return None
        return self._normalize_order(result, order.get("signal_id"))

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
        if not symbol:
            logger.warning("close_position_ticket: unknown ticket %s", ticket)
            return None
        position = self.get_position(symbol)
        if not position or float(position.get("qty") or 0) <= 0:
            return None
        close_side = "sell" if position["side"] == "long" else "buy"
        qty = float(position["qty"])
        params = {"reduceOnly": True}
        if not self.ensure_connected():
            return None
        try:
            result = self._get_client().create_order(
                symbol, "market", close_side, qty, params=params
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Binance close_position_ticket failed: %s", exc)
            return None
        return self._normalize_order(result, None)

    # ------------------------------------------------------------------
    # Instrument / deals
    # ------------------------------------------------------------------
    def get_instrument(self, symbol: str) -> InstrumentSpec:
        if not self.ensure_connected():
            return InstrumentSpec()
        try:
            market = self._get_client().market(symbol.upper())
        except Exception as exc:  # noqa: BLE001
            logger.warning("Binance market lookup failed: %s", exc)
            return InstrumentSpec()
        limits = market.get("limits", {}) or {}
        amount = limits.get("amount", {}) or {}
        price_precision = int(market.get("precision", {}).get("price", 2) or 2)
        amount_precision = int(market.get("precision", {}).get("amount", 0) or 0)
        step = float(amount.get("step") or 0)
        if step <= 0 and amount_precision > 0:
            step = 1.0 / (10 ** amount_precision)
        contract_size = float(market.get("contractSize", 1.0) or 1.0)
        return InstrumentSpec(
            symbol=symbol.upper(),
            value_per_lot=contract_size,
            volume_min=float(amount.get("min", 0.0) or 0.0),
            volume_step=step,
            volume_max=float(amount.get("max", float("inf")) or float("inf")),
            digits=price_precision,
            commission_per_lot=0.0,
        )

    def get_deals(self, since: datetime) -> Optional[List[Dict[str, Any]]]:
        """Return realized PnL / commission / funding deals since ``since``.

        On Binance futures realized PnL lives in the income history, not in
        trade prints, so we read it there. Returns ``None`` (not empty) on
        failure so the engine pauses entries rather than trading blind.
        """
        if not self.futures or not self.ensure_connected():
            return [] if not self.futures else None
        if not hasattr(self._get_client(), "fapiPrivateGetIncome"):
            return None
        start_ms = int(since.timestamp() * 1000)
        try:
            rows = self._get_client().fapiPrivateGetIncome(  # type: ignore[attr-defined]
                {
                    "symbol": self.symbol,
                    "startTime": start_ms,
                    "limit": 1000,
                }
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Binance income history failed: %s", exc)
            return None
        deals: List[Dict[str, Any]] = []
        for r in rows or []:
            itype = str(r.get("incomeType", ""))
            if itype not in {"REALIZED_PNL", "COMMISSION", "FUNDING_FEE"}:
                continue
            ts = int(r.get("time", 0))
            if ts <= 0:
                continue
            ticket = self._assign_ticket(self.symbol)
            income = float(r.get("income", 0.0))
            deals.append(
                {
                    "deal_id": str(r.get("tranId") or f"{self.symbol}-{ts}"),
                    "order_id": str(r.get("tranId") or ""),
                    "symbol": self.symbol,
                    "side": "sell",
                    "quantity": 0.0,
                    "price": 0.0,
                    "time": datetime.fromtimestamp(ts / 1000, timezone.utc),
                    "net": income,  # negative => loss, counts against daily limit
                    "is_exit": itype == "REALIZED_PNL",
                    "position_id": ticket,
                }
            )
        return deals

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _normalize_order(data: Dict[str, Any], signal_id: Any) -> Dict[str, Any]:
        info = data.get("info", {}) or {}
        return {
            "order_id": str(data.get("id") or info.get("orderId") or ""),
            "client_order_id": str(data.get("clientOrderId") or info.get("clientOrderId") or ""),
            "symbol": str(data.get("symbol", "")).upper(),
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
