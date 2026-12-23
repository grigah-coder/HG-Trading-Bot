"""Messages for the person running the bot: trades, problems, daily summary.

:class:`Reporter` turns events from the engine into short messages and hands
them to monitoring, which logs them and forwards them to Telegram. Times are
in the PC's local time. Nothing here may raise into the trading loop.

Message discipline (this matters):

* ``SIGNAL`` means the strategy produced a signal. It is **not** a trade.
* ``TRADE OPENED`` / ``TRADE CLOSED`` are sent only for broker-confirmed
  deals reported by the engine (see :meth:`deal`), with realized P/L taken
  from those deals — never estimated from the current price.
* ``TRADE BLOCKED`` (risk/filter rejections) is rate-limited per
  symbol/side/reason so a persistent rejection cannot spam the chat.
* ``ORDER FAILED`` reports MT5 retcodes; a failed order opens nothing.
* ``HEARTBEAT`` is a cadence-based health line, sent to Telegram only when
  ``TELEGRAM_NOTIFY_HEARTBEAT=true``; the engine always logs it locally.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import wraps
from typing import Any, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from trading_bot import __version__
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

# Short descriptions for the MT5 retcodes traders actually hit. Anything not
# listed here is reported with the broker's own comment instead of a guess.
_RETCODE_TEXT = {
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
    10036: "position already closed",
}

# Broker deal close reasons (as normalized by the MT5 adapter) -> label.
# Anything unrecognized stays "Unknown": never guess why a position closed.
_REASON_LABELS = (
    ("stop-loss", "Stop Loss"),
    ("take-profit", "Take Profit"),
    ("by hand", "Manual"),
    ("sell signal", "Signal exit"),
    ("buy signal", "Signal exit"),
    ("margin", "Broker stop-out (margin)"),
    ("expert", "Signal exit"),
)


def _close_reason_label(deal: Dict[str, Any]) -> str:
    """Human label for a closing deal's reason; ``Unknown`` when unsure."""
    raw = str(deal.get("reason") or "").strip().lower()
    for needle, label in _REASON_LABELS:
        if needle in raw:
            return label
    return "Unknown"


def _deal_part(deal: Dict[str, Any], field: str) -> float:
    try:
        return float(deal.get(field) or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _deal_gross(deal: Dict[str, Any]) -> float:
    """Gross P/L of a deal: its reported profit, else net minus charges."""
    if deal.get("profit") is not None:
        return _deal_part(deal, "profit")
    return (
        _deal_part(deal, "net") - _deal_part(deal, "commission")
        - _deal_part(deal, "swap") - _deal_part(deal, "fee")
    )


def _duration_text(delta: timedelta) -> str:
    seconds = max(0, int(delta.total_seconds()))
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes = seconds // 60
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes or not parts:
        parts.append(f"{minutes}m")
    return " ".join(parts)


def _parse_retcode(text: str) -> Optional[int]:
    """Extract an MT5 retcode from an order-failure message, if present."""
    import re

    match = re.search(r"retcode=(\d+)", str(text or ""))
    return int(match.group(1)) if match else None


def _mask_login(login: Any) -> str:
    """Mask an account login for messages, keeping the last four digits."""
    text = str(login or "").strip()
    if not text:
        return ""
    return f"****{text[-4:]}" if len(text) > 4 else "****"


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
        risk: Any = None,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self.settings = settings
        self.monitoring = monitoring
        self.broker = broker
        self.database = database
        self.risk = risk
        # An aware datetime in local time.
        self._now = clock or (lambda: datetime.now(timezone.utc).astimezone())
        self._currency = "USD"
        # position_id -> (entry price, entry time) for close messages.
        self._entry_info: Dict[Any, Tuple[float, Optional[datetime]]] = {}
        # position_id -> accumulated closing-deal totals (partial closes).
        self._closed_totals: Dict[Any, Dict[str, float]] = {}
        # position_ids already reported as opened (partial-fill entry deals
        # for one position must not send duplicate TRADE OPENED messages).
        self._opened_reported: set[Any] = set()
        self._failed_exits: set[Any] = set()
        self._problem_since: Optional[datetime] = None
        self._problem_reported = False
        # (symbol, side, reason) -> last TRADE BLOCKED message sent.
        self._blocked_sent: Dict[Tuple[str, str, str], datetime] = {}
        # Date of the last daily summary that is done; None until looked up.
        self._summary_done: Optional[str] = None

    # ------------------------------------------------------------------
    # Notification switches (read fresh so tests/settings copies apply)
    # ------------------------------------------------------------------
    def _flag(self, name: str, default: bool) -> bool:
        return bool(getattr(self.settings, name, default))

    def _report(self, lines: List[str], level: str, enabled: bool = True) -> None:
        """Send via monitoring when enabled; otherwise only log locally."""
        if enabled:
            self._send(lines, level)
        else:
            logger.info("Not sent (disabled in settings): %s", lines[0] if lines else "")

    # ------------------------------------------------------------------
    # Start and stop
    # ------------------------------------------------------------------
    @_never_raise
    def started(self) -> None:
        lines = [
            f"HG Trading Bot started (v{__version__})",
            "Mode: DEMO (paper trading only — live trading is disabled)",
        ]
        account = None
        try:
            account = self.broker.get_account() if self.broker else None
        except Exception:  # noqa: BLE001 - startup note must still go out
            account = None
        masked = _mask_login(
            (account or {}).get("login") or (account or {}).get("account_id"),
        )
        if masked:
            server = str((account or {}).get("server") or "").strip()
            lines.append(
                f"MT5 account: {masked}" + (f" on {server}" if server else "")
            )
        timeframe = str(
            getattr(self.settings, "indicator_timeframe", "") or ""
        ).strip()
        watched = ", ".join(self.settings.watchlist)
        lines.append(
            f"Watching: {watched}" + (f" ({timeframe})" if timeframe else "")
        )
        lines += self._account_lines(account)
        try:
            positions = self.broker.get_positions() if self.broker else []
        except Exception:  # noqa: BLE001
            positions = []
        lines.append(f"Open positions: {len(positions)}")
        if positions:
            lines += self._position_lines(positions)
        if self.settings.daily_summary_time:
            lines.append(f"Daily summary at {self.settings.daily_summary_time}")
        self._send(lines, "info")

    @_never_raise
    def stopped(self) -> None:
        lines = [
            f"HG Trading Bot stopped (v{__version__})",
            "Mode: DEMO (paper trading only — live trading is disabled)",
        ]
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
        """Keep entry prices/times so a close can show where it started."""
        for deal in deals:
            if not deal["is_exit"]:
                self._entry_info[deal["position_id"]] = (
                    deal["price"], deal.get("time"),
                )

    @_never_raise
    def deal(self, deal: Dict[str, Any]) -> None:
        """Report a broker-confirmed deal (entry or exit), exactly once.

        The engine calls this only for deals MT5 has confirmed and that
        have not been reported before (see the engine's notified-deals
        tracking), so a message here always describes a real fill.
        """
        if deal["is_exit"]:
            self._closed(deal)
        else:
            self._opened(deal)

    def _find_position(self, ticket: Any) -> Optional[Dict[str, Any]]:
        try:
            return next(
                (p for p in self.broker.get_positions()
                 if p.get("ticket") == ticket), None,
            )
        except Exception:  # noqa: BLE001 - the trade itself still gets reported
            return None

    def _opened(self, deal: Dict[str, Any]) -> None:
        if deal["position_id"] in self._opened_reported:
            logger.debug(
                "Additional entry deal %s for position %s (partial fill); "
                "TRADE OPENED already reported",
                deal.get("deal_id"), deal["position_id"],
            )
            return
        self._opened_reported.add(deal["position_id"])
        is_long = deal.get("side") == "buy"
        direction = (
            "BUY (long)" if is_long else "SELL (short)"
        )
        lines = [
            f"{'🟢' if is_long else '🔴'} TRADE OPENED — {deal['symbol']}",
            f"Side: {direction}",
            f"Volume: {deal['quantity']:.2f} lots",
            f"Entry: {deal['price']:,.2f}",
        ]
        position = self._find_position(deal["position_id"])
        if position:
            try:
                value = self.broker.get_instrument(
                    deal["symbol"]).value_per_lot
            except Exception:  # noqa: BLE001
                value = 0.0
            for label, level in (
                ("Stop-loss", position.get("sl") or 0),
                ("Take-profit", position.get("tp") or 0),
            ):
                if level and value:
                    sign = 1.0 if is_long else -1.0
                    result = sign * (level - deal["price"]) * deal["quantity"] * value
                    lines.append(f"{label}: {level:,.2f} (about {self._signed(result)})")
                elif level:
                    lines.append(f"{label}: {level:,.2f}")
                else:
                    lines.append(f"{label}: NOT SET")
        lines += [
            f"Ticket: {deal['position_id']}",
            self._when(deal["time"]),
            "Mode: DEMO",
        ]
        protected = position is None or bool(
            position.get("sl") and position.get("tp"))
        enabled = self._flag("telegram_notify_trades", True)
        self._report(lines, "info" if protected else "warning", enabled)

    def _closed(self, deal: Dict[str, Any]) -> None:
        self._failed_exits.discard(deal["position_id"])
        pid = deal["position_id"]
        totals = self._closed_totals.setdefault(pid, {
            "net": 0.0, "profit": 0.0, "commission": 0.0, "swap": 0.0,
            "fee": 0.0, "quantity": 0.0,
        })
        totals["net"] += _deal_part(deal, "net")
        totals["profit"] += _deal_part(deal, "profit")
        totals["commission"] += _deal_part(deal, "commission")
        totals["swap"] += _deal_part(deal, "swap")
        totals["fee"] += _deal_part(deal, "fee")
        totals["quantity"] += _deal_part(deal, "quantity")

        # A partial close leaves the position open in MT5; only when the
        # position is gone is this the final close. (A failed lookup treats
        # the deal as final, matching the single-deal-per-position norm.)
        remaining = self._find_position(pid)
        is_partial = remaining is not None
        entry_price, entry_time = self._entry_info.get(pid, (None, None))
        original = "BUY" if deal.get("side") == "sell" else "SELL"
        header = (
            "🟡 TRADE PARTIALLY CLOSED" if is_partial else "⚪ TRADE CLOSED"
        )
        lines = [f"{header} — {deal['symbol']}", f"Original side: {original}"]
        if entry_price:
            lines.append(f"Entry: {entry_price:,.2f}")
        lines.append(f"Exit: {deal['price']:,.2f}")
        lines.append(f"Volume closed: {deal['quantity']:.2f} lots")
        if remaining is not None:
            left = float(remaining.get("qty") or 0)
            lines.append(f"Still open: {left:.2f} lots")
        has_parts = any(
            field in deal for field in ("profit", "commission", "swap", "fee")
        )
        if has_parts:
            lines.append(f"Gross P/L: {self._signed(totals['profit'])}")
            lines.append(f"Commission: {self._signed(totals['commission'])}")
            lines.append(f"Swap: {self._signed(totals['swap'])}")
            if totals["fee"]:
                lines.append(f"Fee: {self._signed(totals['fee'])}")
        net_label = (
            "Realized P/L so far" if is_partial else "Realized P/L"
        )
        lines.append(f"{net_label}: {self._signed(totals['net'])}")
        if is_partial and totals["quantity"]:
            lines.append(
                f"Closed so far: {totals['quantity']:.2f} lots")
        lines.append(f"Reason: {_close_reason_label(deal)}")
        lines.append(f"Ticket: {pid}")
        if entry_time is not None and deal.get("time") is not None:
            try:
                lines.append(
                    f"Duration: {_duration_text(deal['time'] - entry_time)}")
            except TypeError:
                pass
        lines.append(self._when(deal["time"]))
        lines.append("Mode: DEMO")
        enabled = self._flag("telegram_notify_trades", True)
        self._report(lines, "info", enabled)
        if not is_partial:
            self._closed_totals.pop(pid, None)
            self._entry_info.pop(pid, None)
            self._opened_reported.discard(pid)

    # ------------------------------------------------------------------
    # Signals, blocks and order failures
    # ------------------------------------------------------------------
    @_never_raise
    def signal_detected(self, signal: Dict[str, Any]) -> None:
        """Report a strategy signal. This is NOT an executed trade."""
        side = str(signal.get("side", "buy")).strip().lower()
        direction = "BUY" if side == "buy" else "SELL"
        lines = [
            f"📊 SIGNAL — {signal.get('symbol', '')}",
            f"Direction: {direction}",
        ]
        timeframe = str(
            getattr(self.settings, "indicator_timeframe", "") or ""
        ).strip()
        if timeframe:
            lines.append(f"Timeframe: {timeframe}")
        price = signal.get("price")
        if price:
            try:
                lines.append(f"Price: {float(price):,.2f}")
            except (TypeError, ValueError):
                pass
        metadata = signal.get("metadata") or {}
        for label, key in (("Fast MA", "fast"), ("Slow MA", "slow")):
            value = metadata.get(key)
            if value is not None:
                try:
                    lines.append(f"{label}: {float(value):,.2f}")
                except (TypeError, ValueError):
                    pass
        bar_time = metadata.get("trigger_bar") or signal.get("timestamp")
        if bar_time:
            lines.append(f"Bar time: {bar_time}")
        lines += [
            "Status: SIGNAL only — not an executed trade; "
            "awaiting risk checks",
            "Mode: DEMO",
        ]
        enabled = self._flag("telegram_notify_signals", True)
        self._report(lines, "info", enabled)

    @_never_raise
    def trade_blocked(self, symbol: str, side: str, reason: str) -> None:
        """Report a risk/filter rejection, rate-limited per reason."""
        if not self._flag("telegram_notify_risk_rejections", True):
            logger.info(
                "Trade blocked %s %s: %s (Telegram disabled in settings)",
                side, symbol, reason,
            )
            return
        cooldown = int(getattr(
            self.settings, "telegram_risk_rejection_cooldown_minutes", 30,
        ) or 0)
        key = (str(symbol).upper(), str(side).strip().lower(), str(reason))
        now = self._now()
        last = self._blocked_sent.get(key)
        if (
            cooldown > 0 and last is not None
            and now - last < timedelta(minutes=cooldown)
        ):
            logger.debug(
                "TRADE BLOCKED for %s suppressed (sent %s, cooldown %dm)",
                symbol, self._clock_text(last), cooldown,
            )
            return
        self._blocked_sent[key] = now
        verb = "BUY" if str(side).strip().lower() == "buy" else "SELL"
        self._send([
            f"⚠️ TRADE BLOCKED — {symbol}",
            f"Signal: {verb}",
            f"Reason: {reason}",
            "No order was sent.",
            "Mode: DEMO",
        ], "warning")

    @_never_raise
    def order_failed(
        self,
        symbol: str,
        side: str,
        reason: str,
        *,
        retcode: Optional[int] = None,
        comment: str = "",
    ) -> None:
        """Report an order MT5 rejected or that could not be confirmed."""
        verb = "BUY" if str(side or "buy").strip().lower() == "buy" else "SELL"
        lines = [
            f"❌ ORDER FAILED — {symbol}",
            f"Side: {verb}",
        ]
        if retcode is not None:
            text = _RETCODE_TEXT.get(int(retcode)) or comment or ""
            lines.append(
                f"MT5 retcode: {int(retcode)}" + (f" ({text})" if text else "")
            )
        if reason:
            lines.append(f"Detail: {reason}")
        lines += ["No position was opened.", "Mode: DEMO"]
        enabled = self._flag("telegram_notify_order_failures", True)
        self._report(lines, "error", enabled)

    @_never_raise
    def buy_skipped(self, symbol: str, reason: str) -> None:
        """Backward-compatible alias for a blocked BUY signal."""
        self.trade_blocked(symbol, "buy", reason)

    @_never_raise
    def entry_skipped(self, symbol: str, side: str, reason: str) -> None:
        """Report a new entry refused by a filter (either direction)."""
        self.trade_blocked(symbol, side, reason)

    def close_failed(self, symbol: str, side: str, ticket: Any, reason: str) -> None:
        """Report once per position; the engine retries on every pass."""
        if ticket in self._failed_exits:
            return
        self._failed_exits.add(ticket)
        verb = "BUY" if str(side).lower() == "buy" else "SELL"
        lines = [
            f"{verb} {symbol} FAILED; the position is still open",
            reason, "The bot keeps retrying.", "Mode: DEMO",
        ]
        enabled = self._flag("telegram_notify_order_failures", True)
        self._report(lines, "error", enabled)

    @_never_raise
    def buy_failed(self, symbol: str, reason: str) -> None:
        """Backward-compatible alias for a failed BUY entry order."""
        retcode = _parse_retcode(reason)
        self.order_failed(symbol, "buy", reason, retcode=retcode)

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
    # Heartbeat
    # ------------------------------------------------------------------
    def heartbeat_lines(self, snapshot: Dict[str, Any]) -> List[str]:
        """Format a heartbeat from an engine snapshot (truthful state)."""
        ok = bool(snapshot.get("ok", True))
        lines = [
            f"HEARTBEAT — {'OK' if ok else 'DEGRADED'}",
            f"MT5: {'connected' if snapshot.get('mt5_connected') else 'NOT connected'}",
            f"Market data: {'fresh' if snapshot.get('data_fresh') else 'STALE'}",
        ]
        if snapshot.get("symbol"):
            lines.append(f"Symbol: {snapshot['symbol']}")
        if snapshot.get("timeframe"):
            lines.append(f"Timeframe: {snapshot['timeframe']}")
        lines += [
            f"Last bar: {snapshot.get('last_bar') or 'unknown'}",
            f"Last strategy evaluation: "
            f"{snapshot.get('last_evaluation') or 'unknown'}",
            f"Last signal: {snapshot.get('last_signal') or 'none'}",
            f"Open positions: {snapshot.get('open_positions', 'unknown')}",
            f"Last order attempt: {snapshot.get('last_order_attempt') or 'none'}",
        ]
        if snapshot.get("iteration") is not None:
            lines.append(f"Iteration: {snapshot['iteration']}")
        errors = snapshot.get("errors") or []
        if errors:
            lines.append(f"Problems: {'; '.join(str(e) for e in errors)}")
        return lines

    @_never_raise
    def heartbeat(self, snapshot: Dict[str, Any]) -> Optional[List[str]]:
        """Send the heartbeat to Telegram when enabled there.

        Always returns the formatted lines so the engine can log them
        locally whether or not Telegram heartbeat messages are enabled.
        An unhealthy snapshot is sent at warning level — and the persistent
        problem alerts in :meth:`status` still apply regardless.
        """
        lines = self.heartbeat_lines(snapshot)
        if self._flag("telegram_notify_heartbeat", False):
            level = "info" if snapshot.get("ok", True) else "warning"
            self._send(lines, level)
        return lines

    # ------------------------------------------------------------------
    # Daily summary
    # ------------------------------------------------------------------
    @_never_raise
    def daily_summary(self) -> None:
        """Send the summary once a day; retried until MT5 can supply it."""
        if not self.settings.daily_summary_time or self.database is None:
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
        # Deduplicate by deal id: history queries can repeat a deal, and
        # counting it twice would corrupt every figure below.
        unique: Dict[str, Dict[str, Any]] = {}
        for deal in deals:
            unique.setdefault(str(deal.get("deal_id")), deal)
        all_deals = list(unique.values())
        today = [d for d in all_deals if start <= d["time"] < due]
        if today or due.weekday() < 5:
            # Count positions, not deals: partial fills/closes are several
            # deals for one trade. Wins/losses use each closed position's
            # total net result.
            opened_ids = {
                d["position_id"] for d in today if not d["is_exit"]}
            closed_net: Dict[Any, float] = {}
            for deal in today:
                if deal["is_exit"]:
                    closed_net[deal["position_id"]] = (
                        closed_net.get(deal["position_id"], 0.0)
                        + _deal_part(deal, "net")
                    )
            closed_values = list(closed_net.values())
            entry_side: Dict[Any, str] = {}
            for deal in today:
                if not deal["is_exit"]:
                    entry_side.setdefault(deal["position_id"], deal["side"])
            buys = sum(1 for s in entry_side.values() if s == "buy")
            sells = sum(1 for s in entry_side.values() if s == "sell")
            gross = sum(_deal_gross(d) for d in today)
            commission = sum(_deal_part(d, "commission") for d in today)
            swap = sum(_deal_part(d, "swap") for d in today)
            net = sum(_deal_part(d, "net") for d in today)
            lines = [
                f"Daily summary, {due:%a %d %b %Y}",
                f"24 hours up to {due:%H:%M} (PC local time)",
                f"Daily loss day: {getattr(self.settings, 'market_timezone', 'local')}",
                "",
                f"Result: {self._signed(net)}",
                f"Opened: {len(opened_ids)} (BUY {buys}, SELL {sells}), "
                f"closed: {len(closed_net)}",
                f"Gross P/L: {self._signed(gross)}, "
                f"commission: {self._signed(commission)}, "
                f"swap: {self._signed(swap)}, net P/L: {self._signed(net)}",
            ]
            if closed_values:
                lines += [
                    f"Won: {sum(n > 0 for n in closed_values)}, "
                    f"lost: {sum(n < 0 for n in closed_values)}",
                    f"Best: {self._signed(max(closed_values))}, "
                    f"worst: {self._signed(min(closed_values))}",
                ]
            lines += self._daily_risk_lines(account)
            exits = len({
                d["position_id"] for d in all_deals if d["is_exit"]})
            lines += [
                "", *self._account_lines(account), *self._position_lines(positions),
                f"All trades so far: {exits} closed, "
                f"{self._signed(sum(_deal_part(d, 'net') for d in all_deals))}",
                "Mode: DEMO",
            ]
            self._send(lines, "info")
        self._mark_summary(key)

    def _daily_risk_lines(self, account: Optional[Dict[str, Any]]) -> List[str]:
        """Daily loss-limit status from the risk engine, when available."""
        risk = self.risk
        if risk is None or not hasattr(risk, "daily_loss_usd"):
            return []
        try:
            loss = float(risk.daily_loss_usd)
            equity = _deal_part(account or {}, "equity")
            limit = 0.0
            getter = getattr(risk, "daily_limit_usd", None)
            if callable(getter):
                limit = float(getter(equity))
            halted = bool(risk.is_halted()) if callable(
                getattr(risk, "is_halted", None)) else False
        except Exception:  # noqa: BLE001 - summary must still go out
            return []
        if limit > 0:
            line = (
                f"Daily loss limit: {self._signed(-loss)} of "
                f"{self._money(limit)} used"
            )
        else:
            line = "Daily loss limit: disabled"
        if halted:
            line += " — new trades HALTED"
        return [line]

    def _mark_summary(self, key: str) -> None:
        self._summary_done = key
        self.database.save_system_event({"type": _SUMMARY_EVENT, "detail": key})

    # ------------------------------------------------------------------
    # Wording
    # ------------------------------------------------------------------
    def _account_lines(self, account: Optional[Dict[str, Any]] = None) -> List[str]:
        if account is None and self.broker is not None:
            try:
                account = self.broker.get_account()
            except Exception:  # noqa: BLE001
                account = None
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
        positions = [
            p for p in positions
            if isinstance(p, dict) and "qty" in p and "symbol" in p
            and "avg_entry_price" in p and "unrealized_pl" in p
        ]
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
