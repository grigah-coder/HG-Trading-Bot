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
* ``ORDER FAILED`` reports the broker's rejection comment; a failed order
  opens nothing.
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

# Broker deal close reasons (as normalized by the broker adapter) -> label.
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

_REASON_LABELS_AR = (
    ("stop-loss", "وقف الخسارة"),
    ("take-profit", "جني الأرباح"),
    ("by hand", "يدوي"),
    ("sell signal", "خروج حسب الإشارة"),
    ("buy signal", "خروج حسب الإشارة"),
    ("margin", "إيقاف إجباري من الوسيط"),
    ("expert", "خروج حسب الإشارة"),
)


def _close_reason_label(deal: Dict[str, Any], language: str = "en") -> str:
    """Human label for a closing deal's reason; unknown when unsure."""
    raw = str(deal.get("reason") or "").strip().lower()
    if language == "ar":
        for needle, label in _REASON_LABELS_AR:
            if needle in raw:
                return label
        return "غير معروف"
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
    """Extract a broker error code from a failure message, if present."""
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
        language: Optional[str] = None,
    ) -> None:
        self.settings = settings
        self.monitoring = monitoring
        self.broker = broker
        self.database = database
        self.risk = risk
        language_text = str(
            language or getattr(settings, "bot_language", "en") or "en"
        ).strip().lower()
        self.language = "ar" if language_text.startswith("ar") else "en"
        # (english, arabic) renderings recorded by _t while a report is
        # built. Terminal/log output is always English; the Arabic twin
        # is passed to the monitor as Telegram-only text (see _send).
        self._i18n_pairs: List[Tuple[str, str]] = []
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

    def _t(self, en: str, ar: str) -> str:
        """Return the English wording; record the Arabic twin for Telegram.

        Local terminal/log output is always English (Arabic right-to-left
        text garbles the one-line log layout). When BOT_LANGUAGE=ar,
        _send rebuilds the Arabic version from the recorded pairs and
        passes it to the monitor as the Telegram-only text.
        """
        if en != ar:
            self._i18n_pairs.append((en, ar))
        return en

    def _report(self, lines: List[str], level: str, enabled: bool = True) -> None:
        """Send via monitoring when enabled; otherwise only log locally."""
        if enabled:
            self._send(lines, level)
        else:
            self._i18n_pairs = []
            logger.info("Not sent (disabled in settings): %s", lines[0] if lines else "")

    # ------------------------------------------------------------------
    # Start and stop
    # ------------------------------------------------------------------
    @_never_raise
    def started(self) -> None:
        lines = [
            self._t(
                f"HG Trading Bot started (v{__version__})",
                f"بدأ بوت HG للتداول (الإصدار {__version__})",
            ),
            self._t(
                "Mode: TESTNET (paper trading only — live trading is disabled)",
                "الوضع: TESTNET (تداول افتراضي فقط — التداول الحقيقي معطّل)",
            ),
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
            lines.append(self._t(
                f"Broker account: {masked}" + (f" on {server}" if server else ""),
                f"حساب الوسيط: {masked}" + (f" على {server}" if server else ""),
            ))
        timeframe = str(
            getattr(self.settings, "indicator_timeframe", "") or ""
        ).strip()
        watched = ", ".join(self.settings.watchlist)
        lines.append(self._t(
            f"Watching: {watched}" + (f" ({timeframe})" if timeframe else ""),
            f"المراقبة: {watched}" + (f" ({timeframe})" if timeframe else ""),
        ))
        lines += self._account_lines(account)
        try:
            positions = self.broker.get_positions() if self.broker else None
        except Exception:  # noqa: BLE001
            positions = None
        count = str(len(positions)) if positions is not None else self._t("unknown", "غير معروف")
        lines.append(self._t(
            f"Open positions: {count}",
            f"المراكز المفتوحة: {count}",
        ))
        if positions:
            lines += self._position_lines(positions)
        if self.settings.daily_summary_time:
            lines.append(self._t(
                f"Daily summary at {self.settings.daily_summary_time}",
                f"ملخص اليوم الساعة {self.settings.daily_summary_time}",
            ))
        self._send(lines, "info")

    @_never_raise
    def stopped(self) -> None:
        lines = [
            self._t(
                f"HG Trading Bot stopped (v{__version__})",
                f"توقف بوت HG للتداول (الإصدار {__version__})",
            ),
            self._t(
                "Mode: TESTNET (paper trading only — live trading is disabled)",
                "الوضع: TESTNET (تداول افتراضي فقط — التداول الحقيقي معطّل)",
            ),
        ]
        try:
            count = len(self.broker.get_positions())
        except Exception:  # noqa: BLE001 - the broker may already be gone
            lines.append(self._t(
                "Could not check for open positions; look in the broker app.",
                "تعذّر التحقق من المراكز المفتوحة؛ راجع تطبيق الوسيط.",
            ))
        else:
            lines.append(self._t(
                f"Still open on the broker: {count}. Verify protective orders "
                "at the broker; the bot cannot manage positions while it is off."
                if count else "No open positions.",
                f"ما زال مفتوحًا على الوسيط: {count}. تحقّق من أوامر الحماية لدى "
                "الوسيط؛ لا يستطيع البوت إدارة المراكز وهو متوقف."
                if count else "لا توجد مراكز مفتوحة.",
            ))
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

        The engine calls this only for deals the broker has confirmed and that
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
        direction_en = "BUY (long)" if is_long else "SELL (short)"
        direction_ar = "شراء (طويل)" if is_long else "بيع (قصير)"
        emoji = "🟢" if is_long else "🔴"
        lines = [
            self._t(
                f"{emoji} TRADE OPENED — {deal['symbol']}",
                f"{emoji} تم فتح صفقة — {deal['symbol']}",
            ),
            self._t(f"Side: {direction_en}", f"الاتجاه: {direction_ar}"),
            self._t(
                f"Volume: {deal['quantity']:.2f} lots",
                f"الحجم: {deal['quantity']:.2f} لوت",
            ),
            self._t(
                f"Entry: {deal['price']:,.2f}",
                f"سعر الدخول: {deal['price']:,.2f}",
            ),
        ]
        position = self._find_position(deal["position_id"])
        if position:
            try:
                value = self.broker.get_instrument(
                    deal["symbol"]).value_per_lot
            except Exception:  # noqa: BLE001
                value = 0.0
            for label_en, label_ar, level in (
                ("Stop-loss", "وقف الخسارة", position.get("sl") or 0),
                ("Take-profit", "جني الأرباح", position.get("tp") or 0),
            ):
                label = self._t(label_en, label_ar)
                if level and value:
                    sign = 1.0 if is_long else -1.0
                    result = sign * (level - deal["price"]) * deal["quantity"] * value
                    lines.append(self._t(
                        f"{label_en}: {level:,.2f} (about {self._signed(result)})",
                        f"{label_ar}: {level:,.2f} (حوالي {self._signed(result)})",
                    ))
                elif level:
                    lines.append(f"{label}: {level:,.2f}")
                else:
                    lines.append(self._t(
                        f"{label_en}: NOT SET", f"{label_ar}: غير مضبوط",
                    ))
        lines += [
            self._t(
                f"Ticket: {deal['position_id']}",
                f"رقم الصفقة: {deal['position_id']}",
            ),
            self._when(deal["time"]),
            self._t("Mode: TESTNET", "الوضع: TESTNET"),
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

        # A partial close leaves the position open on the broker; only when the
        # position is gone is this the final close. (A failed lookup treats
        # the deal as final, matching the single-deal-per-position norm.)
        remaining = self._find_position(pid)
        is_partial = remaining is not None
        entry_price, entry_time = self._entry_info.get(pid, (None, None))
        original_en = "BUY" if deal.get("side") == "sell" else "SELL"
        original_ar = "شراء" if original_en == "BUY" else "بيع"
        header_en = (
            "🟡 TRADE PARTIALLY CLOSED" if is_partial else "⚪ TRADE CLOSED"
        )
        header_ar = (
            "🟡 أُغلق جزء من الصفقة" if is_partial else "⚪ أُغلقت الصفقة"
        )
        lines = [
            self._t(
                f"{header_en} — {deal['symbol']}",
                f"{header_ar} — {deal['symbol']}",
            ),
            self._t(
                f"Original side: {original_en}",
                f"الاتجاه الأصلي: {original_ar}",
            ),
        ]
        if entry_price:
            lines.append(self._t(
                f"Entry: {entry_price:,.2f}",
                f"سعر الدخول: {entry_price:,.2f}",
            ))
        lines.append(self._t(
            f"Exit: {deal['price']:,.2f}",
            f"سعر الخروج: {deal['price']:,.2f}",
        ))
        lines.append(self._t(
            f"Volume closed: {deal['quantity']:.2f} lots",
            f"الحجم المغلق: {deal['quantity']:.2f} لوت",
        ))
        if remaining is not None:
            left = float(remaining.get("qty") or 0)
            lines.append(self._t(
                f"Still open: {left:.2f} lots",
                f"ما زال مفتوحًا: {left:.2f} لوت",
            ))
        has_parts = any(
            field in deal for field in ("profit", "commission", "swap", "fee")
        )
        if has_parts:
            lines.append(self._t(
                f"Gross P/L: {self._signed(totals['profit'])}",
                f"الربح/الخسارة الإجمالي: {self._signed(totals['profit'])}",
            ))
            lines.append(self._t(
                f"Commission: {self._signed(totals['commission'])}",
                f"العمولة: {self._signed(totals['commission'])}",
            ))
            lines.append(self._t(
                f"Swap: {self._signed(totals['swap'])}",
                f"السواب: {self._signed(totals['swap'])}",
            ))
            if totals["fee"]:
                lines.append(self._t(
                    f"Fee: {self._signed(totals['fee'])}",
                    f"الرسوم: {self._signed(totals['fee'])}",
                ))
        net_label_en = "Realized P/L so far" if is_partial else "Realized P/L"
        net_label_ar = (
            "الربح/الخسارة المحقق حتى الآن" if is_partial
            else "الربح/الخسارة المحقق"
        )
        lines.append(self._t(
            f"{net_label_en}: {self._signed(totals['net'])}",
            f"{net_label_ar}: {self._signed(totals['net'])}",
        ))
        if is_partial and totals["quantity"]:
            lines.append(self._t(
                f"Closed so far: {totals['quantity']:.2f} lots",
                f"المغلق حتى الآن: {totals['quantity']:.2f} لوت",
            ))
        lines.append(self._t(
            f"Reason: {_close_reason_label(deal)}",
            f"السبب: {_close_reason_label(deal, 'ar')}",
        ))
        lines.append(self._t(f"Ticket: {pid}", f"رقم الصفقة: {pid}"))
        if entry_time is not None and deal.get("time") is not None:
            try:
                lines.append(self._t(
                    f"Duration: {_duration_text(deal['time'] - entry_time)}",
                    f"المدة: {_duration_text(deal['time'] - entry_time)}",
                ))
            except TypeError:
                pass
        lines.append(self._when(deal["time"]))
        lines.append(self._t("Mode: TESTNET", "الوضع: TESTNET"))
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
        direction_en = "BUY" if side == "buy" else "SELL"
        direction_ar = "شراء" if side == "buy" else "بيع"
        lines = [
            self._t(
                f"📊 SIGNAL — {signal.get('symbol', '')}",
                f"📊 إشارة — {signal.get('symbol', '')}",
            ),
            self._t(
                f"Direction: {direction_en}", f"الاتجاه: {direction_ar}",
            ),
        ]
        timeframe = str(
            getattr(self.settings, "indicator_timeframe", "") or ""
        ).strip()
        if timeframe:
            lines.append(self._t(
                f"Timeframe: {timeframe}", f"الإطار الزمني: {timeframe}",
            ))
        price = signal.get("price")
        if price:
            try:
                lines.append(self._t(
                    f"Price: {float(price):,.2f}",
                    f"السعر: {float(price):,.2f}",
                ))
            except (TypeError, ValueError):
                pass
        metadata = signal.get("metadata") or {}
        for label_en, label_ar, key in (
            ("Fast MA", "المتوسط السريع", "fast"),
            ("Slow MA", "المتوسط البطيء", "slow"),
        ):
            value = metadata.get(key)
            if value is not None:
                try:
                    lines.append(self._t(
                        f"{label_en}: {float(value):,.2f}",
                        f"{label_ar}: {float(value):,.2f}",
                    ))
                except (TypeError, ValueError):
                    pass
        bar_time = metadata.get("trigger_bar") or signal.get("timestamp")
        if bar_time:
            lines.append(self._t(
                f"Bar time: {bar_time}", f"وقت الشمعة: {bar_time}",
            ))
        lines += [
            self._t(
                "Status: SIGNAL only — not an executed trade; "
                "awaiting risk checks",
                "الحالة: إشارة فقط — ليست صفقة منفذة؛ بانتظار فحوصات المخاطر",
            ),
            self._t("Mode: TESTNET", "الوضع: TESTNET"),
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
        verb_en = "BUY" if str(side).strip().lower() == "buy" else "SELL"
        verb_ar = "شراء" if verb_en == "BUY" else "بيع"
        self._send([
            self._t(
                f"⚠️ TRADE BLOCKED — {symbol}",
                f"⚠️ تم حظر الصفقة — {symbol}",
            ),
            self._t(f"Signal: {verb_en}", f"إشارة: {verb_ar}"),
            self._t(f"Reason: {reason}", f"السبب: {reason}"),
            self._t("No order was sent.", "لم يُرسل أي أمر."),
            self._t("Mode: TESTNET", "الوضع: TESTNET"),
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
        """Report an order the broker rejected or that could not be confirmed."""
        verb_en = "BUY" if str(side or "buy").strip().lower() == "buy" else "SELL"
        verb_ar = "شراء" if verb_en == "BUY" else "بيع"
        lines = [
            self._t(
                f"❌ ORDER FAILED — {symbol}",
                f"❌ فشل الأمر — {symbol}",
            ),
            self._t(f"Side: {verb_en}", f"الاتجاه: {verb_ar}"),
        ]
        # The broker reports rejections as a comment / error text; surface
        # whatever detail is available rather than guessing a code.
        detail = comment or reason
        if retcode is not None:
            detail = f"broker code {int(retcode)}" + (f" — {detail}" if detail else "")
        if detail:
            lines.append(self._t(f"Detail: {detail}", f"التفاصيل: {detail}"))
        lines += [
            self._t("No position was opened.", "لم تُفتح أي صفقة."),
            self._t("Mode: TESTNET", "الوضع: TESTNET"),
        ]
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
        verb_en = "BUY" if str(side).lower() == "buy" else "SELL"
        verb_ar = "شراء" if verb_en == "BUY" else "بيع"
        lines = [
            self._t(
                f"{verb_en} {symbol} FAILED; the position is still open",
                f"فشل {verb_ar} {symbol}؛ المركز ما زال مفتوحًا",
            ),
            reason,
            self._t("The bot keeps retrying.", "البوت يواصل المحاولة."),
            self._t("Mode: TESTNET", "الوضع: TESTNET"),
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
            self._t("New buys are paused", "شراء جديد متوقف مؤقتًا"),
            self._t(f"Reason: {cause}", f"السبب: {cause}"),
            self._t(
                "Open positions can still be closed.",
                "يمكن إغلاق المراكز المفتوحة.",
            ),
        ], "critical")

    @_never_raise
    def resumed(self) -> None:
        self._send([self._t(
            "New buys are allowed again", "الشراء الجديد مسموح مرة أخرى",
        )], "info")

    @_never_raise
    def status(self, errors: List[str]) -> None:
        """Report a problem that lasts, once, and then its end."""
        now = self._now()
        if not errors:
            if self._problem_reported and self._problem_since:
                self._send([
                    self._t("Working again", "عاد البوت للعمل"),
                    self._t(
                        f"The problem lasted from {self._clock_text(self._problem_since)} "
                        f"to {self._clock_text(now)}.",
                        f"استمر المشكل من {self._clock_text(self._problem_since)} "
                        f"إلى {self._clock_text(now)}.",
                    ),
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
        lines = [self._t(
            f"Problem since {self._clock_text(self._problem_since)}",
            f"مشكل منذ {self._clock_text(self._problem_since)}",
        )]
        if stale:
            lines += [
                self._t(
                    "The broker is sending no new prices, so the bot is not trading.",
                    "الوسيط لا يرسل أسعارًا جديدة، لذلك البوت لا يتداول.",
                ),
                self._t(
                    "Normal on a market holiday; otherwise check the broker and the internet.",
                    "هذا طبيعي أثناء عطلة السوق؛ وإلا تحقق من الوسيط والإنترنت.",
                ),
            ]
        elif "broker not connected" in errors:
            lines += [
                self._t(
                    "The broker is not connected, so the bot is not trading.",
                    "الوسيط غير متصل، لذلك البوت لا يتداول.",
                ),
                self._t(
                    "Check that the broker connection is open and online.",
                    "تحقق من أن اتصال الوسيط مفتوح ومتصل بالإنترنت.",
                ),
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
            self._t(
                f"HEARTBEAT — {'OK' if ok else 'DEGRADED'}",
                "نبض البوت — سليم" if ok else "نبض البوت — متدهور",
            ),
            self._t(
                f"Broker: {'connected' if snapshot.get('broker_connected') else 'NOT connected'}",
                "الوسيط: متصل" if snapshot.get("broker_connected") else "الوسيط: غير متصل",
            ),
            self._t(
                f"Market data: {'fresh' if snapshot.get('data_fresh') else 'STALE'}",
                "بيانات السوق: جديدة" if snapshot.get("data_fresh")
                else "بيانات السوق: قديمة (لا توجد أسعار حديثة)",
            ),
        ]
        if snapshot.get("risk_halted") is True:
            reason = str(snapshot.get("risk_halt_reason") or "unspecified reason")
            lines.append(self._t(
                f"Risk gate: HALTED ({reason})",
                f"بوابة المخاطر: متوقفة ({reason})",
            ))
        elif snapshot.get("risk_halted") is False:
            lines.append(self._t(
                "Risk gate: active",
                "بوابة المخاطر: نشطة",
            ))
        else:
            lines.append(self._t(
                "Risk gate: UNKNOWN",
                "بوابة المخاطر: غير معروفة",
            ))
        if snapshot.get("symbol"):
            lines.append(self._t(
                f"Symbol: {snapshot['symbol']}",
                f"الرمز: {snapshot['symbol']}",
            ))
        if snapshot.get("timeframe"):
            lines.append(self._t(
                f"Timeframe: {snapshot['timeframe']}",
                f"الإطار الزمني: {snapshot['timeframe']}",
            ))
        lines += [
            self._t(
                f"Last bar: {snapshot.get('last_bar') or 'unknown'}",
                f"آخر شمعة: {snapshot.get('last_bar') or 'غير معروف'}",
            ),
            self._t(
                f"Last strategy evaluation: {snapshot.get('last_evaluation') or 'unknown'}",
                f"آخر تقييم للاستراتيجية: {snapshot.get('last_evaluation') or 'غير معروف'}",
            ),
            self._t(
                f"Last signal: {snapshot.get('last_signal') or 'none'}",
                f"آخر إشارة: {snapshot.get('last_signal') or 'لا شيء'}",
            ),
            self._t(
                f"Open positions: {snapshot.get('open_positions', 'unknown')}",
                f"المراكز المفتوحة: {snapshot.get('open_positions', 'غير معروف')}",
            ),
            self._t(
                f"Last order attempt: {snapshot.get('last_order_attempt') or 'none'}",
                f"آخر محاولة أمر: {snapshot.get('last_order_attempt') or 'لا شيء'}",
            ),
        ]
        if snapshot.get("iteration") is not None:
            lines.append(self._t(
                f"Iteration: {snapshot['iteration']}",
                f"التكرار: {snapshot['iteration']}",
            ))
        errors = snapshot.get("errors") or []
        if errors:
            lines.append(self._t(
                f"Problems: {'; '.join(str(e) for e in errors)}",
                f"مشاكل: {'; '.join(str(e) for e in errors)}",
            ))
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
        """Send the summary once a day; retried until the broker can supply it."""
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
        start = due - timedelta(days=1)
        income_only = bool(getattr(self.broker, "income_history_only", False))
        # Binance income history is retention-limited and is not a fill log.
        deals = self.broker.get_deals(start if income_only else _ALL_TIME)
        account = self.broker.get_account()
        if deals is None or not account:
            return
        positions = self.broker.get_positions()
        if positions is None:
            return  # Never report an unavailable portfolio as flat.
        # Deduplicate by deal id: history queries can repeat a deal, and
        # counting it twice would corrupt every figure below.
        unique: Dict[str, Dict[str, Any]] = {}
        for deal in deals:
            unique.setdefault(str(deal.get("deal_id")), deal)
        all_deals = list(unique.values())
        today = [d for d in all_deals if start <= d["time"] < due]
        if income_only:
            self._currency = str(account.get("currency") or "USD")
            net = sum(_deal_part(d, "net") for d in today)
            lines = [
                self._t(f"Daily income summary, {due:%Y-%m-%d}", f"ملخص الدخل اليومي، {due:%Y-%m-%d}"),
                self._t(f"Tracked income/debits: {self._signed(net)} ({len(today)} events)",
                        f"الدخل والخصومات المتتبعة: {self._signed(net)} ({len(today)} عمليات)"),
                self._t("Income events are not complete trades; transfers may be included.",
                        "سجلات الدخل ليست صفقات مكتملة؛ وقد تشمل تحويلات."),
                *self._daily_risk_lines(account),
                "", *self._account_lines(account), *self._position_lines(positions),
                self._t("Mode: TESTNET", "الوضع: TESTNET"),
            ]
            self._send(lines, "info")
            self._mark_summary(key)
            return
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
                self._t(
                    f"Daily summary, {due:%a %d %b %Y}",
                    f"ملخص اليوم، {due:%Y-%m-%d}",
                ),
                self._t(
                    f"24 hours up to {due:%H:%M} (PC local time)",
                    f"آخر 24 ساعة حتى {due:%H:%M} (توقيت الجهاز المحلي)",
                ),
                self._t(
                    f"Daily loss day: {getattr(self.settings, 'market_timezone', 'local')}",
                    f"يوم حد الخسارة اليومي: {getattr(self.settings, 'market_timezone', 'local')}",
                ),
                "",
                self._t(
                    f"Result: {self._signed(net)}",
                    f"النتيجة: {self._signed(net)}",
                ),
                self._t(
                    f"Opened: {len(opened_ids)} (BUY {buys}, SELL {sells}), "
                    f"closed: {len(closed_net)}",
                    f"فُتحت: {len(opened_ids)} (شراء {buys}، بيع {sells})، "
                    f"أُغلقت: {len(closed_net)}",
                ),
                self._t(
                    f"Gross P/L: {self._signed(gross)}, "
                    f"commission: {self._signed(commission)}, "
                    f"swap: {self._signed(swap)}, net P/L: {self._signed(net)}",
                    f"الإجمالي: {self._signed(gross)}، "
                    f"العمولة: {self._signed(commission)}، "
                    f"السواب: {self._signed(swap)}، الصافي: {self._signed(net)}",
                ),
            ]
            if closed_values:
                lines += [
                    self._t(
                        f"Won: {sum(n > 0 for n in closed_values)}, "
                        f"lost: {sum(n < 0 for n in closed_values)}",
                        f"رابحة: {sum(n > 0 for n in closed_values)}، "
                        f"خاسرة: {sum(n < 0 for n in closed_values)}",
                    ),
                    self._t(
                        f"Best: {self._signed(max(closed_values))}, "
                        f"worst: {self._signed(min(closed_values))}",
                        f"الأفضل: {self._signed(max(closed_values))}، "
                        f"الأسوأ: {self._signed(min(closed_values))}",
                    ),
                ]
            lines += self._daily_risk_lines(account)
            exits = len({
                d["position_id"] for d in all_deals if d["is_exit"]})
            lines += [
                "", *self._account_lines(account), *self._position_lines(positions),
                self._t(
                    f"All trades so far: {exits} closed, "
                    f"{self._signed(sum(_deal_part(d, 'net') for d in all_deals))}",
                    f"كل الصفقات حتى الآن: {exits} مغلقة، "
                    f"{self._signed(sum(_deal_part(d, 'net') for d in all_deals))}",
                ),
                self._t("Mode: TESTNET", "الوضع: TESTNET"),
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
            line = self._t(
                f"Daily loss limit: {self._signed(-loss)} of "
                f"{self._money(limit)} used",
                f"حد الخسارة اليومي: {self._signed(-loss)} من "
                f"{self._money(limit)} مستخدم",
            )
        else:
            line = self._t(
                "Daily loss limit: disabled", "حد الخسارة اليومي: معطّل",
            )
        if halted:
            line += self._t(
                " — new trades HALTED", " — الصفقات الجديدة متوقفة",
            )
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
            self._t(
                f"Balance: {self._money(account['balance'])}",
                f"الرصيد: {self._money(account['balance'])}",
            ),
            self._t(
                f"Equity: {self._money(account['equity'])}",
                f"حقوق الملكية: {self._money(account['equity'])}",
            ),
        ]

    def _position_lines(self, positions: List[Dict[str, Any]]) -> List[str]:
        if not positions:
            return [self._t("Open positions: none", "المراكز المفتوحة: لا شيء")]
        lines = []
        for p in positions:
            if not isinstance(p, dict):
                continue
            entry = p.get("avg_entry_price", p.get("entry_price"))
            pnl = p.get("unrealized_pl", p.get("unrealized_pnl"))
            if entry is None or pnl is None:
                continue
            try:
                qty, entry, pnl = float(p["qty"]), float(entry), float(pnl)
                symbol = str(p["symbol"])
            except (KeyError, TypeError, ValueError):
                continue
            lines.append(self._t(
                f"Open: {qty:.2f} lots {symbol} from {entry:,.2f}, now {self._signed(pnl)}",
                f"مفتوح: {qty:.2f} لوت {symbol} من {entry:,.2f}، الآن {self._signed(pnl)}",
            ))
        if len(lines) != len(positions):
            lines.append(self._t("Some position details are unavailable.", "بعض تفاصيل المراكز غير متاحة."))
        return lines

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
        return self._t(
            f"Time: {self._clock_text(when)}",
            f"الوقت: {self._clock_text(when)}",
        )

    def _telegram_text(self, english_text: str) -> Optional[str]:
        """Arabic twin of ``english_text`` for Telegram, or None.

        Applies the (english, arabic) pairs recorded by _t while the
        report was built, longest first so a short label cannot corrupt a
        longer line containing it. Consumes the recorded pairs. Returns
        None when BOT_LANGUAGE is not Arabic (Telegram then receives the
        English text through the normal alert path).
        """
        pairs, self._i18n_pairs = self._i18n_pairs, []
        if self.language != "ar" or not pairs:
            return None
        text = english_text
        for en, ar in sorted(pairs, key=lambda pair: -len(pair[0])):
            text = text.replace(en, ar, 1)
        return text if text != english_text else None

    def _send(self, lines: List[str], level: str) -> None:
        if self.monitoring is None:
            self._i18n_pairs = []
            return
        text = "\n".join(lines)
        telegram_text = self._telegram_text(text)
        try:
            self.monitoring.alert(
                text, level=level, telegram_message=telegram_text,
            )
        except TypeError:
            # Monitoring implementations predating telegram_message.
            self.monitoring.alert(text, level=level)


__all__ = ["Reporter"]
