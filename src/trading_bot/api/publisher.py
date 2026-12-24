"""Supabase state publisher (Phase C).

Each engine iteration the bot builds a snapshot of its live state — account
equity, open positions, running/halted flags, the last committee decision —
and upserts it to Supabase. The web front-end subscribes to these tables via
Supabase Realtime and updates live, so the user no longer has to watch the
terminal.

Writes use the service key (bypasses Row Level Security). When Supabase is
unconfigured or any call fails, publishing degrades silently — it must never
affect trading.
"""

from __future__ import annotations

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
        publish_state: bool = True,
        publish_signals: bool = True,
        publish_trades: bool = True,
        timeout: float = 10.0,
        client: Any = None,
    ) -> None:
        self.url = (url or "").rstrip("/")
        self.service_key = service_key
        self.publish_state = bool(publish_state)
        self.publish_signals = bool(publish_signals)
        self.publish_trades = bool(publish_trades)
        self.timeout = float(timeout)
        self._client = client
        self._last_error: Optional[str] = None

    @property
    def configured(self) -> bool:
        return bool(self.url and self.service_key)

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
            if positions is None:
                positions = []
            snapshot = self._build_snapshot(engine, account or {}, positions or [])
            self._upsert("bot_state", snapshot, on_conflict="id")
            if positions:
                self._upsert_positions(engine, positions)
        except Exception as exc:  # noqa: BLE001
            self._last_error = str(exc)
            logger.warning("Supabase state publish failed: %s", exc)

    def publish_signal(self, decision: Any) -> None:
        """Log a committee signal/decision to the signals table."""
        if not self.configured or not self.publish_signals or decision is None:
            return
        row = {
            "symbol": getattr(decision, "symbol", None) or "",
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

    def publish_trade(self, deal: Dict[str, Any]) -> None:
        """Log a realized trade/deal to the trades table."""
        if not self.configured or not self.publish_trades or not deal:
            return
        row = {
            "symbol": str(deal.get("symbol", "") or ""),
            "side": str(deal.get("side", "") or ""),
            "qty": float(deal.get("quantity") or deal.get("qty") or 0),
            "price": float(deal.get("price") or 0),
            "realized_pl": (
                float(deal["net"]) if deal.get("net") is not None else None
            ),
            "reason": str(deal.get("reason", "") or ""),
            "raw": None,
        }
        self._insert("trades", row)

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
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "running": bool(_get(state, "is_running", lambda: False)())
            if callable(_get(state, "is_running", None)) else False,
            "mode": str(_get(settings, "trading_mode", "") or ""),
            "broker": str(_get(settings, "broker", "") or ""),
            "demo": bool(_get(settings, "is_demo", lambda: True)())
            if callable(_get(settings, "is_demo", None)) else True,
            "equity": _num(_get(state, "equity", 0.0)),
            "balance": _num(account.get("balance")),
            "free_margin": _num(account.get("free")),
            "open_positions": len(positions),
            "circuit_breaker": bool(_get(state, "circuit_breaker_tripped", False)),
            "data_stale": bool(_get(state, "data_stale", False)),
            "last_iteration": int(_get(engine, "_iteration", 0) or 0),
            "last_signal": str(_get(engine, "_last_signal_result", "") or ""),
            "last_decision": decision_text,
            "last_error": str(_get(engine, "_last_order_attempt", "") or ""),
            "raw": None,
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
            entry = _pick(p, "entry_price", "avg_entry_price", "price_open")
            current = _pick(p, "mark_price", "current_price", "price_current")
            pnl = _pick(p, "unrealized_pnl", "unrealized_pl")
            pnl_pct = (
                (current - entry) / entry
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
                    "symbol": symbol,
                    "side": str(p.get("side", "long") or "long").lower(),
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
        if rows:
            self._upsert("positions", rows, on_conflict="symbol")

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

    def _upsert(self, table: str, row: Any, *, on_conflict: str) -> bool:
        if isinstance(row, list):
            rows = row
        else:
            rows = [row]
        url = f"{self.url}/rest/v1/{table}?on_conflict={on_conflict}"
        try:
            resp = self._client.post(url, json=rows, headers=self._headers(),
                                     timeout=self.timeout) if self._client \
                else requests.post(url, json=rows, headers=self._headers(),
                                   timeout=self.timeout)
        except Exception as exc:  # noqa: BLE001
            self._last_error = str(exc)
            logger.warning("Supabase upsert %s failed: %s", table, exc)
            return False
        if resp.status_code >= 300:
            self._last_error = f"{table}: HTTP {resp.status_code}"
            logger.warning("Supabase upsert %s -> HTTP %s", table, resp.status_code)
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
            self._last_error = f"{table}: HTTP {resp.status_code}"
            logger.warning("Supabase insert %s -> HTTP %s", table, resp.status_code)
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
        return float(value)
    except (TypeError, ValueError):
        return None


def _pick(d: Dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in d and d[key] not in (None, ""):
            return d[key]
    return None
