"""Notification backends for alerts.

Provides :class:`Notifier` (base interface), :class:`ConsoleNotifier` (logs
alerts — the default, network-free fallback) and :class:`TelegramNotifier`
(sends alerts via the Telegram Bot API when ``TELEGRAM_ENABLED=true``).

The :func:`build_notifier` factory reads :class:`trading_bot.config.settings.Settings`
and returns the appropriate backend. All notifiers are best-effort: network
failures are logged, never raised, so alerting can never crash the trading
loop.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Any, Optional, Tuple

try:  # requests is a declared runtime dependency
    import requests  # pyright: ignore[reportMissingModuleSource]
except Exception:  # pragma: no cover - requests always present in this project
    requests = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

_TELEGRAM_API = "https://api.telegram.org/bot{token}/{method}"
_ICONS = {
    "critical": "\U0001f6a8 ", "error": "\u274c ", "warning": "\u26a0\ufe0f ",
}
# Telegram accepts at most 4096 characters.
_MAX_TEXT = 4000
# Seconds between attempts while Telegram cannot be reached, and how long an
# undelivered message is kept.
_RETRY_FIRST = 5.0
_RETRY_MAX = 60.0
_KEEP_FOR = 12 * 3600.0


class Notifier:
    """Base interface for alert notifiers."""

    def notify(self, message: str, level: str = "error") -> None:
        """Send ``message`` at ``level``. Best-effort; never raises."""
        raise NotImplementedError


class ConsoleNotifier(Notifier):
    """Logs alerts to the application logger. No network, always safe."""

    def __init__(self, name: str = "monitoring.notifier") -> None:
        self._logger = logging.getLogger(name)

    def notify(self, message: str, level: str = "error") -> None:
        level = (level or "error").strip().lower()
        if level == "critical":
            self._logger.critical("ALERT: %s", message)
        elif level == "error":
            self._logger.error("ALERT: %s", message)
        elif level == "warning":
            self._logger.warning("ALERT: %s", message)
        else:
            self._logger.info("ALERT: %s", message)


class TelegramNotifier(Notifier):
    """Sends messages to a Telegram chat via the Bot API.

    :meth:`notify` only queues the message; one background thread delivers them
    in order. A slow or unreachable Telegram therefore cannot block trading,
    and messages written while the internet is down arrive once it is back.
    """

    def __init__(self, token: str, chat_id: str, timeout: float = 5.0) -> None:
        self.token = token.strip()
        self.chat_id = chat_id.strip()
        self.timeout = max(1.0, float(timeout))
        self._session = requests.Session() if requests is not None else None
        self._queue: "queue.Queue[Any]" = queue.Queue()
        self._closed = threading.Event()
        self._thread = threading.Thread(
            target=self._worker, name="telegram", daemon=True,
        )
        self._thread.start()

    def notify(self, message: str, level: str = "error") -> None:
        """Queue a message for delivery. Never blocks."""
        if self._closed.is_set():
            logger.debug("Telegram notifier closed; dropping message")
            return
        icon = _ICONS.get(str(level or "error").strip().lower(), "")
        self._queue.put((time.monotonic(), f"{icon}{message}"[:_MAX_TEXT]))

    def flush(self, timeout: Optional[float] = None) -> bool:
        """Wait until queued messages have been processed."""
        deadline = None if timeout is None else time.monotonic() + timeout
        while self._queue.unfinished_tasks:
            if deadline is not None and time.monotonic() >= deadline:
                return False
            time.sleep(0.01)
        return True

    def close(self) -> None:
        """Send what is queued (one attempt each), then stop the thread."""
        if self._closed.is_set():
            return
        self._closed.set()
        self._queue.put(None)
        self._thread.join(timeout=self.timeout + 1.0)

    def _worker(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item is None:
                    return
                self._deliver(*item)
            except Exception as exc:  # noqa: BLE001 - keep the thread alive
                # Only the type: the error text can contain the bot token.
                logger.warning("Telegram message failed: %s", type(exc).__name__)
            finally:
                self._queue.task_done()

    def _deliver(self, queued_at: float, text: str) -> None:
        """Send one message, waiting out network trouble."""
        delay = _RETRY_FIRST
        warned = False
        while True:
            problem, retry_after = self.send(text)
            if not problem:
                return
            if retry_after is None:
                logger.warning("Telegram refused a message: %s", problem)
                return
            if self._closed.is_set() or time.monotonic() - queued_at > _KEEP_FOR:
                logger.warning("Telegram message not delivered: %s", problem)
                return
            if not warned:
                logger.warning("Telegram unavailable, will keep trying: %s", problem)
                warned = True
            self._closed.wait(max(delay, retry_after))
            delay = min(delay * 2, _RETRY_MAX)

    def send(self, text: str) -> Tuple[str, Optional[float]]:
        """Send now. Returns ``(problem, retry_after)``.

        ``problem`` is empty on success. ``retry_after`` is the least number of
        seconds to wait, or ``None`` when trying again cannot help.
        """
        # Plain text: Markdown parse_mode rejects messages containing
        # underscores/asterisks from symbols, paths or stack traces.
        status, body = _call(
            self._session, self.token, "sendMessage", self.timeout,
            {"chat_id": self.chat_id, "text": text, "disable_web_page_preview": True},
        )
        if status == 200:
            return "", None
        problem = _explain(status, body)
        if status == 429:
            parameters = body.get("parameters") or {}
            return problem, float(parameters.get("retry_after") or 0)
        if status == 0 or status >= 500:
            return problem, 0.0
        return problem, None


def _call(
    session: Any, token: str, method: str, timeout: float, payload: Any = None,
) -> Tuple[int, dict]:
    """Call the Bot API. Returns HTTP status (0: unreachable) and JSON body.

    Exception details are never passed on, because they contain the URL and so
    the bot token.
    """
    if session is None:
        return 0, {"description": "the 'requests' package is missing"}
    url = _TELEGRAM_API.format(token=token, method=method)
    try:
        resp = session.post(url, json=payload or {}, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return 0, {"description": f"no connection ({type(exc).__name__})"}
    try:
        body = resp.json()
    except Exception:  # noqa: BLE001 - e.g. a proxy's HTML error page
        body = {}
    return int(resp.status_code), body if isinstance(body, dict) else {}


def _explain(status: int, body: dict) -> str:
    detail = str(body.get("description") or f"HTTP {status}")
    if status in (401, 404):
        return f"{detail}. TELEGRAM_TOKEN is wrong; copy it again from @BotFather"
    if status == 403 or (status == 400 and "chat" in detail.lower()):
        return (
            f"{detail}. Check TELEGRAM_CHAT_ID, and press Start in your bot's chat"
        )
    return detail


def _credential(settings: Any, name: str) -> str:
    """Return a Telegram setting, or "" when it still has its example value."""
    value = str(getattr(settings, name, "") or "").strip()
    return "" if value.startswith("your_") else value


def check_telegram(settings: Any) -> bool:
    """Guide the user through the setup and send a test message."""
    token = _credential(settings, "telegram_token")
    chat_id = _credential(settings, "telegram_chat_id")
    timeout = float(getattr(settings, "telegram_timeout", 5.0))
    if not token:
        logger.error(
            "TELEGRAM_TOKEN is not set in .env. In Telegram, message @BotFather, "
            "send /newbot, and copy the token it gives you",
        )
        return False
    if not chat_id:
        _show_chat_ids(token, timeout)
        return False
    notifier = TelegramNotifier(token, chat_id, timeout)
    try:
        problem, _ = notifier.send("Test message: your trading bot can reach you.")
    finally:
        notifier.close()
    if problem:
        logger.error("Telegram test failed: %s", problem)
        return False
    logger.info("Telegram test message sent; check your phone")
    if not getattr(settings, "telegram_enabled", False):
        logger.warning("Set TELEGRAM_ENABLED=true in .env to receive real messages")
    return True


def _show_chat_ids(token: str, timeout: float) -> None:
    """List who has written to the bot, so the user can find their chat id."""
    session = requests.Session() if requests is not None else None
    status, body = _call(session, token, "getUpdates", timeout)
    if status != 200:
        logger.error("Telegram test failed: %s", _explain(status, body))
        return
    chats = {}
    for update in body.get("result") or ():
        chat = (update.get("message") or {}).get("chat") or {}
        if chat.get("id"):
            chats[chat["id"]] = (
                chat.get("title") or chat.get("first_name") or chat.get("username")
            )
    if not chats:
        logger.error(
            "The token works. Now open your bot in Telegram, press Start, send it "
            "any message, and run this again to see your chat id",
        )
    for chat, name in chats.items():
        logger.info(
            "Message received from %s. If that is you, put this in .env: "
            "TELEGRAM_CHAT_ID=%s", name, chat,
        )


def build_notifier(settings: Any) -> Notifier:
    """Build a notifier from application settings.

    Returns :class:`TelegramNotifier` when ``telegram_enabled`` is true and
    token/chat_id are set; otherwise :class:`ConsoleNotifier`.
    """
    token = _credential(settings, "telegram_token")
    chat_id = _credential(settings, "telegram_chat_id")
    if not getattr(settings, "telegram_enabled", False):
        logger.info("Telegram messages are off (TELEGRAM_ENABLED is not true)")
        return ConsoleNotifier()
    if not token or not chat_id:
        logger.warning(
            "Telegram messages are off: TELEGRAM_TOKEN or TELEGRAM_CHAT_ID is "
            "missing. Run: python -m trading_bot --telegram-test",
        )
        return ConsoleNotifier()
    logger.info("Telegram messages are on")
    return TelegramNotifier(
        token=token, chat_id=chat_id,
        timeout=float(getattr(settings, "telegram_timeout", 5.0)),
    )


__all__ = [
    "Notifier", "ConsoleNotifier", "TelegramNotifier", "build_notifier",
    "check_telegram",
]
