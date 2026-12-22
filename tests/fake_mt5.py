"""A stand-in for the Windows-only ``MetaTrader5`` package.

``FakeMT5`` imitates the parts of a real terminal that broke this bot before:
NumPy bars, a server clock that is not UTC, lot steps, per-symbol filling
modes, hedging accounts, and executed trades that show up only in deal
history. Constant values match MetaTrader5 5.0.6231.
"""

from __future__ import annotations

import time
from types import ModuleType, SimpleNamespace

import numpy as np

CONSTANTS = {
    "ACCOUNT_TRADE_MODE_DEMO": 0, "ACCOUNT_TRADE_MODE_CONTEST": 1,
    "ACCOUNT_TRADE_MODE_REAL": 2,
    "POSITION_TYPE_BUY": 0, "POSITION_TYPE_SELL": 1,
    "ORDER_TYPE_BUY": 0, "ORDER_TYPE_SELL": 1,
    "ORDER_TYPE_BUY_LIMIT": 2, "ORDER_TYPE_SELL_LIMIT": 3,
    "ORDER_TYPE_BUY_STOP": 4, "ORDER_TYPE_SELL_STOP": 5,
    "ORDER_TYPE_BUY_STOP_LIMIT": 6, "ORDER_TYPE_SELL_STOP_LIMIT": 7,
    "ORDER_STATE_STARTED": 0, "ORDER_STATE_PLACED": 1, "ORDER_STATE_CANCELED": 2,
    "ORDER_STATE_PARTIAL": 3, "ORDER_STATE_FILLED": 4, "ORDER_STATE_REJECTED": 5,
    "ORDER_STATE_EXPIRED": 6, "ORDER_STATE_REQUEST_ADD": 7,
    "ORDER_STATE_REQUEST_MODIFY": 8, "ORDER_STATE_REQUEST_CANCEL": 9,
    "ORDER_FILLING_FOK": 0, "ORDER_FILLING_IOC": 1, "ORDER_FILLING_RETURN": 2,
    "ORDER_TIME_GTC": 0,
    "TRADE_ACTION_DEAL": 1, "TRADE_ACTION_PENDING": 5, "TRADE_ACTION_SLTP": 6,
    "TRADE_ACTION_MODIFY": 7, "TRADE_ACTION_REMOVE": 8,
    "TRADE_RETCODE_REQUOTE": 10004, "TRADE_RETCODE_REJECT": 10006,
    "TRADE_RETCODE_PLACED": 10008, "TRADE_RETCODE_DONE": 10009,
    "TRADE_RETCODE_DONE_PARTIAL": 10010, "TRADE_RETCODE_INVALID_VOLUME": 10014,
    "TRADE_RETCODE_INVALID_FILL": 10030, "TRADE_RETCODE_POSITION_CLOSED": 10036,
    "DEAL_TYPE_BUY": 0, "DEAL_TYPE_SELL": 1,
    "DEAL_REASON_CLIENT": 0, "DEAL_REASON_MOBILE": 1, "DEAL_REASON_WEB": 2,
    "DEAL_REASON_EXPERT": 3, "DEAL_REASON_SL": 4, "DEAL_REASON_TP": 5,
    "DEAL_REASON_SO": 6,
    "DEAL_ENTRY_IN": 0, "DEAL_ENTRY_OUT": 1, "DEAL_ENTRY_INOUT": 2,
    "DEAL_ENTRY_OUT_BY": 3,
    "TIMEFRAME_M1": 1, "TIMEFRAME_M5": 5, "TIMEFRAME_M15": 15,
    "TIMEFRAME_M30": 30, "TIMEFRAME_H1": 16385, "TIMEFRAME_H4": 16388,
    "TIMEFRAME_D1": 16408, "TIMEFRAME_W1": 32769, "TIMEFRAME_MN1": 49153,
}

_RATES = np.dtype([
    ("time", "<i8"), ("open", "<f8"), ("high", "<f8"), ("low", "<f8"),
    ("close", "<f8"), ("tick_volume", "<u8"), ("spread", "<i4"),
    ("real_volume", "<u8"),
])


def constants_module() -> ModuleType:
    """Importable ``MetaTrader5`` replacement that carries constants only."""
    module = ModuleType("MetaTrader5")
    vars(module).update(CONSTANTS)
    return module


class FakeMT5:
    """A small simulated terminal: one XAUUSD symbol, one hedging account."""

    CONTRACT = 100.0
    SPREAD = 0.23

    def __init__(self, *, server_offset_hours: float = 2.0, login: int = 123456):
        vars(self).update(CONSTANTS)
        self.server_offset = int(server_offset_hours * 3600)
        self.login = login
        self.trade_mode = self.ACCOUNT_TRADE_MODE_DEMO
        self.balance = 100_000.0
        self.bid = 3592.16
        self.closes: list[float] = [3592.0] * 60
        self.commission_per_lot = 0.0
        self.tick_age = 0
        # Chart history that has not caught up with live prices: seconds
        # behind, and how many requests until the terminal has synced it.
        self.history_lag = 0
        self.history_synced_after: int | None = None
        self.connected = False
        self.selected: set[str] = set()
        self.positions: list[SimpleNamespace] = []
        self.deals: list[SimpleNamespace] = []
        self.requests: list[dict] = []
        self.next_retcode: int | None = None
        self._ticket = 1000

    # -- connection ------------------------------------------------------
    def initialize(self, **_kwargs):
        self.connected = True
        return True

    def shutdown(self):
        self.connected = False

    def last_error(self):
        return (1, "Success") if self.connected else (-10004, "No IPC connection")

    def terminal_info(self):
        if not self.connected:
            return None
        return SimpleNamespace(connected=True, trade_allowed=True)

    def account_info(self):
        if not self.connected:
            return None
        equity = self.balance + sum(self._profit(p, self.bid) for p in self.positions)
        return SimpleNamespace(
            login=self.login, trade_mode=self.trade_mode, margin_mode=2,
            balance=self.balance, equity=equity, margin=0.0, margin_free=equity,
            margin_level=0.0, currency="USD", trade_allowed=True,
            trade_expert=True, limit_orders=200,
        )

    # -- market data -----------------------------------------------------
    def server_time(self) -> int:
        return int(time.time()) + self.server_offset

    def symbol_select(self, symbol, _enable=True):
        if not self.connected or symbol != "XAUUSD":
            return False
        self.selected.add(symbol)
        return True

    def symbol_info(self, symbol):
        if symbol not in self.selected:
            return None
        return SimpleNamespace(
            trade_contract_size=self.CONTRACT, currency_profit="USD",
            trade_tick_size=0.01, trade_tick_value=1.0, volume_min=0.01,
            volume_step=0.01, volume_max=100.0, digits=2, point=0.01,
            spread=23, filling_mode=3,
        )

    def symbol_info_tick(self, symbol):
        if not self.connected or symbol not in self.selected:
            return None
        return SimpleNamespace(
            time=self.server_time() - self.tick_age, bid=self.bid,
            ask=round(self.bid + self.SPREAD, 2), last=0.0, volume=0,
        )

    def copy_rates_from_pos(self, symbol, _timeframe, start, count):
        if not self.connected or symbol not in self.selected:
            return None
        if self.history_lag and self.history_synced_after is not None:
            self.history_synced_after -= 1
            if self.history_synced_after < 0:
                self.history_lag = 0
        now = self.server_time() - self.history_lag
        forming = now - now % 300
        # ``closes`` are closed bars; the newest row is the forming bar.
        closes = [*self.closes, self.bid][-(start + count):]
        return np.array([
            (forming - 300 * (len(closes) - 1 - i), c, c + 1, c - 1, c, 100, 23, 0)
            for i, c in enumerate(closes)
        ], dtype=_RATES)

    # -- trading ---------------------------------------------------------
    def positions_get(self, symbol=None, ticket=None):
        if not self.connected:
            return None
        return tuple(
            p for p in self.positions
            if (symbol is None or p.symbol == symbol)
            and (ticket is None or p.ticket == ticket)
        )

    def orders_get(self, **_kwargs):
        return () if self.connected else None

    def history_deals_get(self, date_from=None, date_to=None, position=None):
        if not self.connected:
            return None
        if position is not None:
            return tuple(d for d in self.deals if d.position_id == position)
        # Like the real terminal, compare against *server* time.
        return tuple(
            d for d in self.deals
            if date_from.timestamp() <= d.time <= date_to.timestamp()
        )

    def order_send(self, request):
        self.requests.append(dict(request))
        if self.next_retcode is not None:
            retcode, self.next_retcode = self.next_retcode, None
            return self._result(retcode)
        volume = request["volume"]
        steps = volume / 0.01
        if volume < 0.01 or abs(steps - round(steps)) > 1e-6:
            return self._result(self.TRADE_RETCODE_INVALID_VOLUME)
        if request["type_filling"] == self.ORDER_FILLING_RETURN:
            return self._result(self.TRADE_RETCODE_INVALID_FILL)
        is_buy = request["type"] == self.ORDER_TYPE_BUY
        price = round(self.bid + self.SPREAD, 2) if is_buy else self.bid
        if request.get("position"):
            held = next(
                (p for p in self.positions if p.ticket == request["position"]), None,
            )
            if held is None:
                return self._result(self.TRADE_RETCODE_POSITION_CLOSED)
            order = self._close(held, price, magic=request["magic"])
        else:
            # Hedging account: an order without a ticket always opens.
            order = self._open(request, price)
        return self._result(
            self.TRADE_RETCODE_DONE, order=order, volume=volume, price=price,
        )

    def move_price(self, bid: float) -> None:
        """Move the market, triggering stop-losses and take-profits."""
        self.bid = bid
        for position in list(self.positions):
            for level, hit, reason in (
                (position.sl, position.sl and bid <= position.sl, 4),
                (position.tp, position.tp and bid >= position.tp, 5),
            ):
                if hit and position in self.positions:
                    self._close(position, level, magic=position.magic, reason=reason)

    def close_by_hand(self, position) -> None:
        """The user closes a position in the terminal (no magic number)."""
        self._close(position, self.bid, magic=0, reason=0)

    # -- internals -------------------------------------------------------
    def _next(self) -> int:
        self._ticket += 1
        return self._ticket

    def _profit(self, position, price):
        sign = 1 if position.type == self.POSITION_TYPE_BUY else -1
        return sign * (price - position.price_open) * position.volume * self.CONTRACT

    def _open(self, request, price):
        ticket = self._next()
        self.positions.append(SimpleNamespace(
            ticket=ticket, identifier=ticket, symbol=request["symbol"],
            type=request["type"], volume=request["volume"], price_open=price,
            price_current=price, sl=request.get("sl", 0.0),
            tp=request.get("tp", 0.0), profit=0.0, swap=0.0,
            magic=request["magic"], reason=3, comment="", external_id="",
            time=self.server_time(), time_update=self.server_time(),
        ))
        self._deal(ticket, ticket, request["type"], self.DEAL_ENTRY_IN,
                   request["volume"], price, 0.0, request["magic"])
        return ticket

    def _close(self, position, price, *, magic, reason=3):
        self.positions.remove(position)
        profit = round(self._profit(position, price), 2)
        order = self._next()
        self._deal(order, position.ticket, 1 - position.type, self.DEAL_ENTRY_OUT,
                   position.volume, price, profit, magic, reason)
        self.balance += profit
        return order

    def _deal(self, order, position_id, kind, entry, volume, price, profit, magic,
              reason=3):
        self.deals.append(SimpleNamespace(
            ticket=self._next(), order=order, position_id=position_id,
            symbol="XAUUSD", type=kind, entry=entry, volume=volume, price=price,
            profit=profit, commission=-self.commission_per_lot * volume, swap=0.0,
            fee=0.0, magic=magic, reason=reason, time=self.server_time(),
        ))

    @staticmethod
    def _result(retcode, order=0, volume=0.0, price=0.0):
        return SimpleNamespace(
            retcode=retcode, order=order, deal=0, volume=volume, price=price,
            comment="", request_id=1,
        )
