"""Binance broker adapter (USD-M Futures testnet by default).

Implements the broker surface the engine expects so it can trade against
Binance. **Real-money trading is impossible by construction**: when
``testnet`` is false the settings validator rejects startup, and this adapter
refuses to trade on mainnet regardless.

Positions on Binance futures are per-symbol (no integer ticket), so we mint a
stable integer ticket per symbol and remember the mapping for closes.
"""

from __future__ import annotations

import math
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
    """Broker adapter for Binance USD-M Futures (testnet by default)."""

    # Income events do not establish fill direction, volume, or trade counts.
    income_history_only = True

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
        equity = info.get("totalWalletBalance")
        unreal = info.get("totalUnrealizedProfit")
        if equity is not None and unreal is not None:
            equity = float(equity) + float(unreal)
        elif equity is not None:
            equity = float(equity)
        else:
            equity = float(balance.get("USDT", {}).get("total", 0.0))
        balance_total = float(info.get("totalWalletBalance", equity or 0.0))
        can_trade_raw = info.get("canTrade")
        can_trade = can_trade_raw is True or str(can_trade_raw).lower() == "true"
        return {
            "account_id": "binance-testnet" if self.testnet else "binance",
            "trade_mode": 0 if self.testnet else 2,  # 0=testnet, 2=real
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
        try:
            qty = float(order.get("quantity") or 0)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(qty) or qty <= 0 or side not in {"buy", "sell"}:
            logger.warning("Binance submit_order: invalid side or quantity")
            return None
        # CCXT's Binance USD-M adapter does not advertise atomic attached
        # stop/target orders. The old stopLoss/takeProfit parameters could be
        # ignored, so do not open an unprotected position. Exits use the
        # independent reduce-only close_position_ticket path below.
        logger.error("Binance entry for %s blocked: protected order routing is not implemented", symbol)
        return None

    def submit_market_order(self, **kwargs: Any) -> Optional[Dict[str, Any]]:
        """Reject managed entries until exchange protection is implemented."""
        raise OrderRejectedError(
            "Binance entries disabled: exchange-protected order routing is not implemented"
        )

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
