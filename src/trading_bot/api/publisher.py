"""Supabase state publisher (Phase C).

Each iteration the bot upserts a read-only snapshot of its testnet state to
Supabase. The web dashboard polls these tables. Writes use the service key
(bypasses Row Level Security); publication errors are logged and never affect
the trading loop.

``HotReloadStatePublisher`` wraps a publisher and re-reads the ``SUPABASE_*``
values from the ``.env`` file while the bot keeps running, so fixing the
configuration no longer requires stopping the trading process.
"""

from __future__ import annotations

import math
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from trading_bot.logging_config import get_logger

logger = get_logger(__name__)

try:  # requests is a runtime dependency; keep the import soft for tests.
    import requests
except Exception:  # pragma: no cover - only without the dependency
    requests = None  # type: ignore[assignment]

try:  # python-dotenv is a runtime dependency; soft-import for tests.
    from dotenv import dotenv_values
except Exception:  # pragma: no cover - only without the dependency
    dotenv_values = None  # type: ignore[assignment]

_TRUE_VALUES = {"1", "true", "yes", "y", "on"}


def _normalize_supabase_url(url: str) -> str:
    """Strip trailing slashes and a pasted ``/rest/v1`` suffix.

    Users commonly paste ``https://<ref>.supabase.co/rest/v1`` as the project
    URL; without this the publisher would request ``/rest/v1/rest/v1/...``
    and every write would fail with HTTP 404 while trading continued.
    """
    normalized = (url or "").strip().rstrip("/")
    if normalized.endswith("/rest/v1"):
        normalized = normalized[: -len("/rest/v1")].rstrip("/")
    return normalized


def _is_legacy_jwt(key: str) -> bool:
    """Return True for a legacy three-part JWT (service_role / anon)."""
    parts = (key or "").split(".")
    return len(parts) == 3 and all(parts)


def service_key_kind(key: str) -> str:
    """Classify a Supabase key without ever logging the key itself."""
    value = (key or "").strip()
    if value.startswith("sb_secret_"):
        return "secret key (sb_secret_...)"
    if value.startswith("sb_publishable_"):
        return "publishable key (sb_publishable_...) — cannot bypass RLS writes"
    if _is_legacy_jwt(value):
        return "legacy JWT key"
    return "unknown format"


class StatePublisher:
    """Publishes live bot state to Supabase over REST."""

    def __init__(
        self,
        *,
        url: str,
        service_key: str,
        owner_id: str = "",
        publish_state: bool = True,
        publish_signals: bool = True,
        publish_trades: bool = True,
        timeout: float = 10.0,
        client: Any = None,
    ) -> None:
        self.url = _normalize_supabase_url(url)
        self.service_key = (service_key or "").strip()
        self.owner_id = str(owner_id or "").strip()
        self.publish_state = bool(publish_state)
        self.publish_signals = bool(publish_signals)
        self.publish_trades = bool(publish_trades)
        self.timeout = float(timeout)
        self._client = client
        self._last_error: Optional[str] = None
        # Last complete broker snapshot, used only for a clearly marked
        # heartbeat (data_stale=true) if the broker becomes unavailable.
        self._last_good_snapshot: Optional[Tuple[Dict[str, Any], List[Dict[str, Any]]]] = None
        if self.service_key.startswith("sb_publishable_"):
            logger.warning(
                "SUPABASE_SERVICE_KEY is a publishable (sb_publishable_) key; "
                "it cannot write as service_role and every publish will be "
                "rejected by RLS. Use the secret (sb_secret_...) or legacy "
                "service_role key from the Supabase dashboard instead."
            )

    @property
    def configured(self) -> bool:
        return bool(self.url and self.service_key and self.owner_id)

    @property
    def last_error(self) -> Optional[str]:
        """Most recent publication error (diagnostics; never secrets)."""
        return self._last_error

    # ------------------------------------------------------------------
    # Main entry point (called once per engine iteration)
    # ------------------------------------------------------------------
    def publish(self, engine: Any) -> bool:
        """Build a snapshot from the engine and push it to Supabase.

        Returns True only when the ``bot_state`` row was upserted.
        """
        if not self.configured or not self.publish_state:
            return False
        try:
            account = self._safe_call(engine, "get_account")
            positions = self._safe_call(engine, "get_positions")
            stale_heartbeat = False
            if account is None or positions is None:
                if self._last_good_snapshot is None:
                    # Never invent a first snapshot: there is nothing truthful
                    # to publish yet, flat or otherwise.
                    logger.warning(
                        "Skipping state publish: broker snapshot unavailable"
                    )
                    return False
                # The broker dropped out after a good snapshot. Republish the
                # last complete account/positions, explicitly marked stale,
                # so the dashboard shows "bot alive, broker data old" instead
                # of silently freezing on an ancient timestamp that looks
                # like a dead connection.
                logger.warning(
                    "Broker snapshot unavailable; publishing last known state "
                    "marked data_stale=true"
                )
                account, positions = self._last_good_snapshot
                stale_heartbeat = True
            else:
                self._last_good_snapshot = (account, positions)
            snapshot = self._build_snapshot(engine, account, positions)
            if stale_heartbeat:
                snapshot["data_stale"] = True
            if self._upsert("bot_state", snapshot, on_conflict="id"):
                self._upsert_positions(engine, positions)
                self._last_error = None
                return True
            return False
        except Exception as exc:  # noqa: BLE001
            self._last_error = str(exc)
            logger.warning("Supabase state publish failed: %s", exc)
            return False

    def publish_signal(self, decision: Any, *, symbol: str = "") -> None:
        """Log a committee signal/decision to the signals table."""
        if not self.configured or not self.publish_signals or decision is None:
            return
        row = {
            "owner_id": self.owner_id,
            "symbol": symbol or getattr(decision, "symbol", None) or "",
            "side": getattr(decision, "side", None),
            "action": (
                getattr(decision, "action", None)
                and getattr(decision.action, "value", None)
                or str(getattr(decision, "action", "") or "")
            ),
            "confidence": float(getattr(decision, "confidence", 0.0) or 0.0),
            "rationale": str(getattr(decision, "rationale", "") or "")[:500],
            "source": str(getattr(decision, "source", "") or ""),
            "raw": None,
        }
        self._insert("signals", row)

    def publish_trade(self, deal: Dict[str, Any]) -> bool:
        """Publish a broker event idempotently; False lets the engine retry."""
        deal_id = str(deal.get("deal_id") or "")
        if not self.configured or not self.publish_trades or not deal_id:
            return False
        event_time = deal.get("time")
        if isinstance(event_time, datetime):
            event_time = event_time.isoformat()
        elif not isinstance(event_time, str):
            event_time = None
        row = {
            "owner_id": self.owner_id,
            "broker_deal_id": deal_id,
            "event_time": event_time,
            "symbol": str(deal.get("symbol", "") or ""),
            "side": str(deal.get("side", "") or ""),
            "qty": _num(deal.get("quantity") or deal.get("qty")) or 0,
            "price": _num(deal.get("price")) or 0,
            "realized_pl": _num(deal.get("net")),
            "reason": str(deal.get("income_type") or deal.get("reason") or ""),
            "raw": {"record_type": deal.get("record_type")} if deal.get("record_type") else None,
        }
        # Requires the additive Supabase migration documented in web/README.
        # Ignore duplicates rather than changing original publication time.
        return self._upsert("trades", row, on_conflict="broker_deal_id", ignore_duplicates=True)

    # ------------------------------------------------------------------
    # Snapshot building
    # ------------------------------------------------------------------
    def _build_snapshot(
        self,
        engine: Any,
        account: Dict[str, Any],
        positions: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        state = getattr(engine, "state", None)
        settings = getattr(engine, "settings", None)
        committee = getattr(engine, "committee", None)

        decision = getattr(committee, "last_decision", None) if committee else None
        decision_text = ""
        if decision is not None:
            action = getattr(decision, "action", None)
            decision_text = (
                f"{getattr(action, 'value', action) or ''} "
                f"{getattr(decision, 'side', '') or ''} "
                f"({getattr(decision, 'source', '')})"
            ).strip()

        def _get(obj: Any, name: str, default: Any = None) -> Any:
            return getattr(obj, name, default) if obj is not None else default

        return {
            "id": 1,
            "owner_id": self.owner_id,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "running": bool(_get(state, "is_running", lambda: False)())
            if callable(_get(state, "is_running", None)) else False,
            "mode": str(_get(settings, "trading_mode", "") or ""),
            "broker": str(_get(settings, "broker", "") or ""),
            "demo": bool(_get(settings, "is_demo", lambda: True)())
            if callable(_get(settings, "is_demo", None)) else True,
            "equity": _num(account.get("equity")),
            "balance": _num(account.get("balance")),
            "free_margin": _num(account.get("free")),
            "open_positions": len(positions),
            "circuit_breaker": bool(_get(state, "circuit_breaker_tripped", False)),
            "data_stale": bool(_get(state, "data_stale", False)),
            "last_iteration": int(_get(engine, "_iteration", 0) or 0),
            "last_signal": str(_get(engine, "_last_signal_result", "") or ""),
            "last_decision": decision_text,
            "last_error": str(_get(engine, "_last_order_attempt", "") or ""),
            "raw": _market_snapshot(engine, settings),
        }

    def _upsert_positions(
        self, engine: Any, positions: List[Dict[str, Any]]
    ) -> None:
        rows: List[Dict[str, Any]] = []
        supervisor = getattr(engine, "supervisor", None)
        for p in positions:
            symbol = str(p.get("symbol", "")).upper()
            if not symbol:
                continue
            entry = _num(_pick(p, "entry_price", "avg_entry_price", "price_open"))
            current = _num(_pick(p, "mark_price", "current_price", "price_current"))
            pnl = _pick(p, "unrealized_pnl", "unrealized_pl")
            side = str(p.get("side", "long") or "long").lower()
            pnl_pct = (
                (current - entry) / entry * (-1 if side == "short" else 1)
                if entry and current and entry > 0
                else None
            )
            reason = ""
            if supervisor is not None:
                tracked = getattr(supervisor, "_positions", {}).get(symbol)
                if tracked is not None:
                    reason = getattr(tracked, "reason", "") or ""
            rows.append(
                {
                    "owner_id": self.owner_id,
                    "symbol": symbol,
                    "side": side,
                    "qty": _num(p.get("qty") or p.get("quantity")),
                    "entry_price": _num(entry),
                    "current_price": _num(current),
                    "unrealized_pnl": _num(pnl),
                    "pnl_pct": _num(pnl_pct),
                    "ticket": str(p.get("ticket", "") or ""),
                    "supervisor_reason": reason,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                    "raw": None,
                }
            )
        # The positions table is a singleton-bot snapshot, not a history.
        # Remove closed symbols only after a complete broker read and a
        # successful upsert; never prune based on an unavailable snapshot.
        if positions and len(rows) != len(positions):
            logger.warning("Skipping position cleanup: snapshot contains an invalid symbol")
            return
        if not rows or self._upsert("positions", rows, on_conflict="symbol"):
            self._delete_missing_positions([row["symbol"] for row in rows])

    def _delete_missing_positions(self, symbols: List[str]) -> bool:
        """Prune closed positions from the published snapshot (not the broker)."""
        if any(not re.fullmatch(r"[A-Z0-9_-]+", symbol) for symbol in symbols):
            logger.warning("Skipping position cleanup: unsafe symbol")
            return False
        filter_query = (
            f"symbol=not.in.({','.join(symbols)})" if symbols else "symbol=not.is.null"
        )
        url = f"{self.url}/rest/v1/positions?owner_id=eq.{self.owner_id}&{filter_query}"
        try:
            client = self._client if self._client is not None else requests
            resp = client.delete(url, headers=self._headers(), timeout=self.timeout)
            if resp.status_code >= 300:
                self._last_error = f"positions cleanup: HTTP {resp.status_code}"
                logger.warning("Supabase position cleanup -> HTTP %s", resp.status_code)
                return False
            return True
        except Exception as exc:  # noqa: BLE001
            self._last_error = str(exc)
            logger.warning("Supabase position cleanup failed: %s", exc)
            return False

    # ------------------------------------------------------------------
    # REST helpers
    # ------------------------------------------------------------------
    def _headers(self) -> Dict[str, str]:
        headers = {
            "apikey": self.service_key,
            "Content-Type": "application/json",
            "Prefer": "return=minimal",
        }
        # New Supabase API keys (sb_secret_... / sb_publishable_...) are not
        # JWTs: PostgREST identifies them by the apikey header alone, and a
        # Bearer token built from one fails authentication on every write.
        # Legacy service_role/anon keys are JWTs and keep the Bearer header.
        if _is_legacy_jwt(self.service_key):
            headers["Authorization"] = f"Bearer {self.service_key}"
        return headers

    def _upsert(
        self, table: str, row: Any, *, on_conflict: str, ignore_duplicates: bool = False,
    ) -> bool:
        if isinstance(row, list):
            rows = row
        else:
            rows = [row]
        url = f"{self.url}/rest/v1/{table}?on_conflict={on_conflict}"
        resolution = "ignore-duplicates" if ignore_duplicates else "merge-duplicates"
        headers = {**self._headers(), "Prefer": f"resolution={resolution},return=minimal"}
        try:
            resp = self._client.post(url, json=rows, headers=headers,
                                     timeout=self.timeout) if self._client \
                else requests.post(url, json=rows, headers=headers,
                                   timeout=self.timeout)
        except Exception as exc:  # noqa: BLE001
            self._last_error = str(exc)
            logger.warning("Supabase upsert %s failed: %s", table, exc)
            return False
        if resp.status_code >= 300:
            detail = _response_detail(resp)
            self._last_error = f"{table}: HTTP {resp.status_code}" + (
                f" ({detail})" if detail else ""
            )
            logger.warning(
                "Supabase upsert %s -> HTTP %s%s", table, resp.status_code,
                f": {detail}" if detail else "",
            )
            return False
        return True

    def _insert(self, table: str, row: Dict[str, Any]) -> bool:
        url = f"{self.url}/rest/v1/{table}"
        try:
            resp = self._client.post(url, json=[row], headers=self._headers(),
                                     timeout=self.timeout) if self._client \
                else requests.post(url, json=[row], headers=self._headers(),
                                   timeout=self.timeout)
        except Exception as exc:  # noqa: BLE001
            self._last_error = str(exc)
            logger.warning("Supabase insert %s failed: %s", table, exc)
            return False
        if resp.status_code >= 300:
            detail = _response_detail(resp)
            self._last_error = f"{table}: HTTP {resp.status_code}" + (
                f" ({detail})" if detail else ""
            )
            logger.warning(
                "Supabase insert %s -> HTTP %s%s", table, resp.status_code,
                f": {detail}" if detail else "",
            )
            return False
        return True

    @staticmethod
    def _safe_call(engine: Any, method: str) -> Optional[Any]:
        broker = getattr(engine, "broker_adapter", None)
        call = getattr(broker, method, None) if broker is not None else None
        if not callable(call):
            return None
        try:
            return call()
        except Exception as exc:  # noqa: BLE001
            logger.debug("broker %s failed: %s", method, exc)
            return None


def _read_env_file(path: Path) -> Dict[str, str]:
    """Read a ``.env`` file fresh (never cached in ``os.environ``)."""
    values: Dict[str, str] = {}
    if dotenv_values is not None:
        try:
            for key, value in (dotenv_values(path) or {}).items():
                if key:
                    values[str(key)] = "" if value is None else str(value)
            return values
        except Exception:  # noqa: BLE001 - fall back to the manual parser
            values = {}
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            key, _, value = stripped.partition("=")
            key = key.strip()
            if key.startswith("export "):
                key = key[len("export ") :].strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            if key:
                values[key] = value
    except OSError:
        return {}
    return values


def _env_flag(values: Dict[str, str], name: str, default: bool) -> bool:
    if name not in values:
        return default
    return str(values.get(name) or "").strip().lower() in _TRUE_VALUES


class HotReloadStatePublisher:
    """State publisher that picks up ``.env`` fixes without a restart.

    The bot builds its publisher once at startup, so pointing
    ``SUPABASE_ENABLED`` / ``SUPABASE_URL`` / ``SUPABASE_SERVICE_KEY`` /
    ``SUPABASE_OWNER_ID`` at a corrected project in ``.env`` used to have no
    effect until the process was stopped and restarted — while the dashboard
    kept showing the last (old) row. This wrapper re-reads the ``.env`` file
    (throttled, and only when it changed) and rebuilds the delegate publisher
    when the Supabase settings change. It is a no-op while unconfigured and
    never raises into the trading loop.
    """

    def __init__(
        self,
        env_file: Any,
        *,
        initial: Optional[StatePublisher] = None,
        client: Any = None,
        check_interval_seconds: float = 15.0,
    ) -> None:
        self._env_file = Path(env_file)
        self._delegate = initial if initial is not None and initial.configured else None
        # A delegate handed in at boot (even unconfigured) still carries the
        # publish_* flags; remember them so file reloads keep the same flags
        # when the file does not mention them.
        self._boot_flags = (
            (initial.publish_state, initial.publish_signals, initial.publish_trades)
            if initial is not None
            else (True, True, True)
        )
        self._client = client
        self._check_interval = max(0.0, float(check_interval_seconds))
        self._lock = threading.Lock()
        self._last_check = 0.0
        self._signature: Optional[Tuple[int, int]] = None
        self._applied_tuple: Optional[Tuple[Any, ...]] = None
        self._warned_state: Optional[str] = None
        self._capture_signature()

    # -- introspection used by the engine --------------------------------
    @property
    def configured(self) -> bool:
        return self._delegate is not None and self._delegate.configured

    @property
    def publish_state(self) -> bool:
        return self._delegate.publish_state if self._delegate else False

    @property
    def publish_signals(self) -> bool:
        return self._delegate.publish_signals if self._delegate else False

    @property
    def publish_trades(self) -> bool:
        return self._delegate.publish_trades if self._delegate else False

    @property
    def last_error(self) -> Optional[str]:
        return self._delegate.last_error if self._delegate else None

    @property
    def url(self) -> str:
        return self._delegate.url if self._delegate else ""

    # -- publisher interface ----------------------------------------------
    def publish(self, engine: Any) -> bool:
        self._maybe_reload()
        if self._delegate is None:
            return False
        return self._delegate.publish(engine)

    def publish_signal(self, decision: Any, *, symbol: str = "") -> None:
        self._maybe_reload()
        if self._delegate is None:
            return
        self._delegate.publish_signal(decision, symbol=symbol)

    def publish_trade(self, deal: Dict[str, Any]) -> bool:
        self._maybe_reload()
        if self._delegate is None:
            return False
        return self._delegate.publish_trade(deal)

    # -- reload machinery ---------------------------------------------------
    def _capture_signature(self) -> Optional[Tuple[int, int]]:
        try:
            stat = self._env_file.stat()
        except OSError:
            self._signature = None
            return None
        self._signature = (stat.st_mtime_ns, stat.st_size)
        return self._signature

    def _maybe_reload(self) -> None:
        try:
            self._reload_inner()
        except Exception as exc:  # noqa: BLE001 - publishing never blocks trading
            logger.debug("publisher .env reload check failed: %s", exc)

    def _reload_inner(self) -> None:
        now = time.monotonic()
        if now - self._last_check < self._check_interval:
            return
        self._last_check = now
        with self._lock:
            try:
                stat = self._env_file.stat()
                signature = (stat.st_mtime_ns, stat.st_size)
            except OSError:
                if self._warned_state != "env-missing":
                    logger.warning(
                        "State publisher: %s not found; keeping current "
                        "Supabase settings (edit .env to change them without "
                        "restarting)",
                        self._env_file,
                    )
                    self._warned_state = "env-missing"
                return
            if signature == self._signature and self._applied_tuple is not None:
                return
            self._signature = signature
            values = _read_env_file(self._env_file)
            self._apply(values)

    def _delegate_tuple(self) -> Optional[Tuple[Any, ...]]:
        if self._delegate is None:
            return None
        return (
            True,
            self._delegate.url,
            self._delegate.service_key,
            self._delegate.owner_id,
            self._delegate.publish_state,
            self._delegate.publish_signals,
            self._delegate.publish_trades,
        )

    def _apply(self, values: Dict[str, str]) -> None:
        enabled = _env_flag(values, "SUPABASE_ENABLED", False)
        url = _normalize_supabase_url(values.get("SUPABASE_URL", ""))
        service_key = (values.get("SUPABASE_SERVICE_KEY") or "").strip()
        owner_raw = (values.get("SUPABASE_OWNER_ID") or "").strip()
        publish_state, publish_signals, publish_trades = self._boot_flags
        config_tuple = (
            enabled,
            url,
            service_key,
            owner_raw,
            _env_flag(values, "SUPABASE_PUBLISH_STATE", publish_state),
            _env_flag(values, "SUPABASE_PUBLISH_SIGNALS", publish_signals),
            _env_flag(values, "SUPABASE_PUBLISH_TRADES", publish_trades),
        )
        if config_tuple == self._applied_tuple or config_tuple == self._delegate_tuple():
            self._applied_tuple = config_tuple
            return
        self._applied_tuple = config_tuple
        if not enabled:
            if self._delegate is not None or self._warned_state != "disabled":
                logger.info(
                    "Supabase state publishing disabled in .env (will "
                    "auto-enable if .env is fixed while the bot runs)"
                )
            self._warned_state = "disabled"
            self._delegate = None
            return
        problems: List[str] = []
        if not url:
            problems.append("SUPABASE_URL is empty")
        if not service_key:
            problems.append("SUPABASE_SERVICE_KEY is empty")
        elif service_key.startswith("sb_publishable_"):
            problems.append(
                "SUPABASE_SERVICE_KEY is a publishable key; use the secret "
                "(sb_secret_...) or legacy service_role key"
            )
        owner_id = ""
        if not owner_raw:
            problems.append("SUPABASE_OWNER_ID is empty")
        else:
            try:
                owner_id = str(UUID(owner_raw))
            except (TypeError, ValueError, AttributeError):
                problems.append("SUPABASE_OWNER_ID is not a valid UUID")
        if problems:
            self._delegate = None
            state = "; ".join(problems)
            if self._warned_state != state:
                logger.warning(
                    "Supabase state publishing not active: %s. Fix .env — no "
                    "restart needed, publishing will auto-enable.",
                    state,
                )
                self._warned_state = state
            return
        self._delegate = StatePublisher(
            url=url,
            service_key=service_key,
            owner_id=owner_id,
            publish_state=config_tuple[4],
            publish_signals=config_tuple[5],
            publish_trades=config_tuple[6],
            client=self._client,
        )
        self._warned_state = None
        logger.info(
            "Supabase state publishing enabled (reloaded from .env) -> %s [%s]",
            url,
            service_key_kind(service_key),
        )


def _num(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _response_detail(resp: Any, limit: int = 300) -> str:
    """Return a bounded server error body for diagnostics (never secrets)."""
    text = getattr(resp, "text", None)
    if text is None:
        content = getattr(resp, "content", None)
        if isinstance(content, bytes):
            text = content.decode("utf-8", errors="replace")
    if not isinstance(text, str):
        return ""
    compact = " ".join(text.split())
    return compact[:limit]


def _pick(d: Dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in d and d[key] not in (None, ""):
            return d[key]
    return None


def _market_snapshot(engine: Any, settings: Any) -> Optional[Dict[str, Any]]:
    """Bound and validate the latest closed candles for the read-only UI.

    The existing ``raw`` JSON column is optional; an older bot simply won't
    provide chart data. No trading decision consumes this presentation copy.
    """
    source = getattr(engine, "_latest_market_bars", None)
    timeframe = str(getattr(settings, "indicator_timeframe", "") or "")
    if not isinstance(source, dict) or not timeframe:
        return None
    symbols: Dict[str, List[Dict[str, Any]]] = {}
    now_ms = datetime.now(timezone.utc).timestamp() * 1000
    for symbol, bars in list(source.items())[:10]:
        normalized = str(symbol).upper()
        if not re.fullmatch(r"[A-Z0-9_-]+", normalized) or not isinstance(bars, list):
            continue
        valid: Dict[int, Dict[str, Any]] = {}
        for bar in bars[-100:]:
            try:
                timestamp = bar.get("timestamp")
                if isinstance(timestamp, datetime):
                    moment = timestamp if timestamp.tzinfo else timestamp.replace(tzinfo=timezone.utc)
                    timestamp_ms = moment.timestamp() * 1000
                elif isinstance(timestamp, str) and not timestamp.replace(".", "", 1).isdigit():
                    moment = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
                    moment = moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
                    timestamp_ms = moment.timestamp() * 1000
                else:
                    timestamp_ms = float(timestamp)
                    if timestamp_ms < 100_000_000_000:  # seconds rather than milliseconds
                        timestamp_ms *= 1000
                values = {key: float(bar[key]) for key in ("open", "high", "low", "close", "volume")}
                if not math.isfinite(timestamp_ms) or timestamp_ms <= 0 or timestamp_ms > now_ms:
                    continue
                if not all(math.isfinite(value) for value in values.values()):
                    continue
                if min(values["open"], values["high"], values["low"], values["close"]) <= 0 or values["volume"] < 0:
                    continue
                if values["high"] < max(values["open"], values["close"]) or values["low"] > min(values["open"], values["close"]) or values["low"] > values["high"]:
                    continue
                valid[int(timestamp_ms)] = {"timestamp": int(timestamp_ms), **values}
            except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
                continue
        if valid:
            symbols[normalized] = [valid[key] for key in sorted(valid)]
    return {"market_bars": {"timeframe": timeframe, "symbols": symbols}} if symbols else None
