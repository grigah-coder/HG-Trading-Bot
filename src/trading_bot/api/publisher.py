"""Supabase state publisher (Phase C).

Each iteration the bot upserts a read-only snapshot of its testnet state to
Supabase. The web dashboard polls these tables. Writes use the service key
(bypasses Row Level Security); publication errors are logged and never affect
the trading loop.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from trading_bot.logging_config import get_logger

logger = get_logger(__name__)

try:  # requests is a runtime dependency; keep the import soft for tests.
    import requests
except Exception:  # pragma: no cover - only without the dependency
    requests = None  # type: ignore[assignment]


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
        self.url = (url or "").rstrip("/")
        self.service_key = service_key
        self.owner_id = str(owner_id or "").strip()
        self.publish_state = bool(publish_state)
        self.publish_signals = bool(publish_signals)
        self.publish_trades = bool(publish_trades)
        self.timeout = float(timeout)
        self._client = client
        self._last_error: Optional[str] = None

    @property
    def configured(self) -> bool:
        return bool(self.url and self.service_key and self.owner_id)

    # ------------------------------------------------------------------
    # Main entry point (called once per engine iteration)
    # ------------------------------------------------------------------
    def publish(self, engine: Any) -> None:
        """Build a snapshot from the engine and push it to Supabase."""
        if not self.configured or not self.publish_state:
            return
        try:
            account = self._safe_call(engine, "get_account")
            positions = self._safe_call(engine, "get_positions")
            if account is None or positions is None:
                # Preserve the previous timestamp rather than publishing a
                # falsely fresh, flat account when the broker is unavailable.
                logger.warning("Skipping state publish: broker snapshot unavailable")
                return
            snapshot = self._build_snapshot(engine, account, positions)
            if self._upsert("bot_state", snapshot, on_conflict="id"):
                self._upsert_positions(engine, positions)
        except Exception as exc:  # noqa: BLE001
            self._last_error = str(exc)
            logger.warning("Supabase state publish failed: %s", exc)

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
        return {
            "apikey": self.service_key,
            "Authorization": f"Bearer {self.service_key}",
            "Content-Type": "application/json",
            "Prefer": "return=minimal",
        }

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
