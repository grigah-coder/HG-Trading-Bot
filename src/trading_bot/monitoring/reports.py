"""Messages for the person running the bot: trades, problems, daily summary.

:class:`Reporter` turns events from the engine into short messages and hands
them to monitoring, which logs them and forwards them to Telegram. Times are
in the PC's local time. Nothing here may raise into the trading loop.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import wraps
from typing import Any, Callable, Dict, List, Optional
from zoneinfo import ZoneInfo

from trading_bot.logging_config import get_logger

logger = get_logger(__name__)

# How long a problem must last before it is reported.
_PROBLEM_AFTER = timedelta(minutes=5)
# Old prices are normal for an hour every day while gold is on its break.
_STALE_AFTER = timedelta(minutes=75)
_STALE_PREFIX = "stale/missing data"

_SUMMARY_EVENT = "daily_summary"
_ALL_TIME = datetime(2000, 1, 1, tzinfo=timezone.utc)
_NEW_YORK = "America/New_York"


def _never_raise(method: Callable) -> Callable:
    @wraps(method)
    def wrapper(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - reporting must not stop trading
            logger.warning("Could not report %s: %s", method.__name__, exc)
            return None

    return wrapper


def _weekend(now: datetime) -> bool:
    """Return True while gold is closed: Fri 17:00 to Sun 18:00 New York."""
    local = now.astimezone(ZoneInfo(_NEW_YORK))
    day, hour = local.weekday(), local.hour
    return (day == 4 and hour >= 17) or day == 5 or (day == 6 and hour < 18)


class Reporter:
    """Decides what is worth a message and words it."""

    def __init__(
        self,
        *,
        settings: Any,
        monitoring: Any = None,
        broker: Any = None,
        database: Any = None,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self.settings = settings
        self.monitoring = monitoring
        self.broker = broker
        self.database = database
        # An aware datetime in local time.
        self._now = clock or (lambda: datetime.now(timezone.utc).astimezone())
        self._currency = "USD"
        self._entry_prices: Dict[int, float] = {}
        self._failed_exits: set[Any] = set()
        self._problem_since: Optional[datetime] = None
        self._problem_reported = False
        # Date of the last daily summary that is done; None until looked up.
        self._summary_done: Optional[str] = None

    # ------------------------------------------------------------------
    # Start and stop
    # ------------------------------------------------------------------
    @_never_raise
    def started(self) -> None:
        lines = [
            "Bot started",
            f"Watching {', '.join(self.settings.watchlist)} (demo account)",
            *self._account_lines(),
            *self._position_lines(self.broker.get_positions()),
        ]
        if self.settings.daily_summary_time:
            lines.append(f"Daily summary at {self.settings.daily_summary_time}")
        self._send(lines, "info")

    @_never_raise
    def stopped(self) -> None:
        lines = ["Bot stopped"]
        try:
            count = len(self.broker.get_positions())
        except Exception:  # noqa: BLE001 - MT5 may already be gone
            lines.append("Could not check for open positions; look in MT5.")
        else:
            lines.append(
                f"Still open in MT5: {count}. The stop-loss and take-profit stay "
                "active, but the bot cannot sell on a signal while it is off."
                if count else "No open positions."
            )
        self._send(lines, "info")

    # ------------------------------------------------------------------
    # Trades
    # ------------------------------------------------------------------
    def remember_entries(self, deals: List[Dict[str, Any]]) -> None:
        """Keep entry prices so a close can show where it started."""
        for deal in deals:
            if not deal["is_exit"]:
                self._entry_prices[deal["position_id"]] = deal["price"]

    @_never_raise
    def deal(self, deal: Dict[str, Any]) -> None:
        """Report an executed trade, whoever or whatever triggered it."""
        if deal["is_exit"]:
            self._closed(deal)
        else:
            self._opened(deal)

    def _opened(self, deal: Dict[str, Any]) -> None:
        is_long = deal.get("side") == "buy"
        verb = "BUY" if is_long else "SELL"
        lines = [
            f"{verb} {deal['symbol']} ({'long' if is_long else 'short'}): "
            f"{deal['quantity']:.2f} lots at {deal['price']:,.2f}",
        ]
        try:
            position = next(
                (p for p in self.broker.get_positions()
                 if p["ticket"] == deal["position_id"]), None,
            )
            value = self.broker.get_instrument(deal["symbol"]).value_per_lot
        except Exception:  # noqa: BLE001 - the trade itself still gets reported
            position = None
        if position:
            for label, level in (
                ("Stop-loss", position["sl"]), ("Take-profit", position["tp"]),
            ):
                if level:
                    direction = 1.0 if is_long else -1.0
                    result = direction * (level - deal["price"]) * deal["quantity"] * value
                    lines.append(f"{label}: {level:,.2f} (about {self._signed(result)})")
                else:
                    lines.append(f"{label}: NOT SET")
        lines.append(self._when(deal["time"]))
        protected = position is None or (position["sl"] and position["tp"])
        self._send(lines, "info" if protected else "warning")

    def _closed(self, deal: Dict[str, Any]) -> None:
        self._failed_exits.discard(deal["position_id"])
        entry = self._entry_prices.get(deal["position_id"])
        entered = f" (entered at {entry:,.2f})" if entry else ""
        verb = "SELL" if deal.get("side") == "sell" else "BUY"
        self._send([
            f"{verb} {deal['symbol']}: {deal['quantity']:.2f} lots at "
            f"{deal['price']:,.2f}{entered}",
            f"Result: {self._signed(deal['net'])}",
            f"Reason: {deal.get('reason') or 'closed'}",
            self._when(deal["time"]),
        ], "info")

    @_never_raise
    def buy_skipped(self, symbol: str, reason: str) -> None:
        self._send([f"BUY signal for {symbol} skipped", reason], "info")

    @_never_raise
    def entry_skipped(self, symbol: str, side: str, reason: str) -> None:
        """Report a new entry refused by a filter (either direction)."""
        verb = "BUY" if str(side).lower() == "buy" else "SELL"
        self._send([f"{verb} signal for {symbol} skipped", reason], "info")

    def close_failed(self, symbol: str, side: str, ticket: Any, reason: str) -> None:
        """Report once per position; the engine retries on every pass."""
        if ticket in self._failed_exits:
            return
        self._failed_exits.add(ticket)
        verb = "BUY" if str(side).lower() == "buy" else "SELL"
        self._send([
            f"{verb} {symbol} FAILED; the position is still open",
            reason, "The bot keeps retrying.",
        ], "error")

    @_never_raise
    def buy_failed(self, symbol: str, reason: str) -> None:
        self._send([f"BUY {symbol} FAILED; no trade was opened", reason], "error")

    @_never_raise
    def sell_failed(self, symbol: str, ticket: Any, reason: str) -> None:
        """Report a failed sell-to-close once per position."""
        self.close_failed(symbol, "sell", ticket, reason)

    # ------------------------------------------------------------------
    # Loss limit and problems
    # ------------------------------------------------------------------
    @_never_raise
    def paused(self, cause: str) -> None:
        self._send([
            "New buys are paused",
            f"Reason: {cause}",
            "Open positions can still be closed.",
        ], "critical")

    @_never_raise
    def resumed(self) -> None:
        self._send(["New buys are allowed again"], "info")

    @_never_raise
    def status(self, errors: List[str]) -> None:
        """Report a problem that lasts, once, and then its end."""
        now = self._now()
        if not errors:
            if self._problem_reported and self._problem_since:
                self._send([
                    "Working again",
                    f"The problem lasted from {self._clock_text(self._problem_since)} "
                    f"to {self._clock_text(now)}.",
                ], "info")
            self._problem_since, self._problem_reported = None, False
            return
        if _weekend(now) and not self._problem_reported:
            self._problem_since = None
            return
        self._problem_since = self._problem_since or now
        stale = all(error.startswith(_STALE_PREFIX) for error in errors)
        lasted = now - self._problem_since
        if self._problem_reported or lasted < (_STALE_AFTER if stale else _PROBLEM_AFTER):
            return
        self._problem_reported = True
        lines = [f"Problem since {self._clock_text(self._problem_since)}"]
        if stale:
            lines += [
                "MT5 is sending no new prices, so the bot is not trading.",
                "Normal on a market holiday; otherwise check MT5 and the internet.",
            ]
        elif "broker not connected" in errors:
            lines += [
                "MT5 is not connected, so the bot is not trading.",
                "Check that MT5 is open, logged in and online.",
            ]
        else:
            lines += errors
        self._send(lines, "warning")

    # ------------------------------------------------------------------
    # Daily summary
    # ------------------------------------------------------------------
    @_never_raise
    def daily_summary(self) -> None:
        """Send the summary once a day; retried until MT5 can supply it."""
        if not self.settings.daily_summary_time:
            return
        now = self._now()
        hour, minute = map(int, self.settings.daily_summary_time.split(":"))
        due = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if due > now:
            due -= timedelta(days=1)
        key = due.date().isoformat()
        if self._summary_done is None:
            self._summary_done = self.database.last_system_event(_SUMMARY_EVENT)
            if self._summary_done is None:
                # First run ever: begin with the next one.
                self._mark_summary(key)
        if self._summary_done == key:
            return

        if not self.broker.is_connected():
            return
        deals = self.broker.get_deals(_ALL_TIME)
        account = self.broker.get_account()
        if deals is None or not account:
            return
        positions = self.broker.get_positions()
        start = due - timedelta(days=1)
        today = [d for d in deals if start <= d["time"] < due]
        if today or due.weekday() < 5:
            closed = [d["net"] for d in today if d["is_exit"]]
            lines = [
                f"Daily summary, {due:%a %d %b %Y}",
                f"24 hours up to {due:%H:%M}",
                "",
                f"Result: {self._signed(sum(d['net'] for d in today))}",
                f"Opened: {len(today) - len(closed)}, closed: {len(closed)}",
            ]
            if closed:
                lines += [
                    f"Won: {sum(n > 0 for n in closed)}, "
                    f"lost: {sum(n < 0 for n in closed)}",
                    f"Best: {self._signed(max(closed))}, "
                    f"worst: {self._signed(min(closed))}",
                ]
            exits = sum(d["is_exit"] for d in deals)
            lines += [
                "", *self._account_lines(account), *self._position_lines(positions),
                f"All trades so far: {exits} closed, "
                f"{self._signed(sum(d['net'] for d in deals))}",
            ]
            self._send(lines, "info")
        self._mark_summary(key)

    def _mark_summary(self, key: str) -> None:
        self._summary_done = key
        self.database.save_system_event({"type": _SUMMARY_EVENT, "detail": key})

    # ------------------------------------------------------------------
    # Wording
    # ------------------------------------------------------------------
    def _account_lines(self, account: Optional[Dict[str, Any]] = None) -> List[str]:
        account = account or self.broker.get_account()
        if not account:
            return []
        self._currency = str(account.get("currency") or "USD")
        return [
            f"Balance: {self._money(account['balance'])}",
            f"Equity: {self._money(account['equity'])}",
        ]

    def _position_lines(self, positions: List[Dict[str, Any]]) -> List[str]:
        if not positions:
            return ["Open positions: none"]
        return [
            f"Open: {p['qty']:.2f} lots {p['symbol']} from "
            f"{p['avg_entry_price']:,.2f}, now {self._signed(p['unrealized_pl'])}"
            for p in positions
        ]

    def _money(self, value: float) -> str:
        if self._currency == "USD":
            return f"${value:,.2f}"
        return f"{value:,.2f} {self._currency}"

    def _signed(self, value: float) -> str:
        value = round(value, 2)
        sign = "+" if value > 0 else "-" if value < 0 else ""
        return sign + self._money(abs(value))

    def _clock_text(self, when: datetime) -> str:
        now = self._now()
        local = when.astimezone(now.tzinfo)
        return f"{local:%H:%M}" if local.date() == now.date() else f"{local:%d %b %H:%M}"

    def _when(self, when: datetime) -> str:
        return f"Time: {self._clock_text(when)}"

    def _send(self, lines: List[str], level: str) -> None:
        if self.monitoring is not None:
            self.monitoring.alert("\n".join(lines), level=level)


__all__ = ["Reporter"]
