"""Lightweight HTTP API server for live bot state (Phase C).

A stdlib-only HTTP server that exposes the bot's live state over JSON so the
web front-end (or any client) can poll it without a terminal. This is the
fallback channel alongside Supabase Realtime — the primary real-time bridge
is Supabase, but this gives a direct, self-contained endpoint for local dev
and for environments where Supabase is not configured.

Runs in its own background thread; binding to 0.0.0.0 so it is reachable
from the preview environment.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional, Tuple

from trading_bot.logging_config import get_logger

logger = get_logger(__name__)


class _StateRequestHandler(BaseHTTPRequestHandler):
    """Serves live state from the engine attached to the server."""

    engine: Any = None  # injected onto the server, read via self.server

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        payload, status = self._route_get(path)
        self._write_json(payload, status)

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        # Drain body (unused; endpoints are action-only).
        length = int(self.headers.get("Content-Length") or 0)
        if length > 0:
            try:
                self.rfile.read(length)
            except Exception:  # noqa: BLE001
                pass
        payload, status = self._route_post(path)
        self._write_json(payload, status)

    def _write_json(self, payload: Dict[str, Any], status: int) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _route_get(self, path: str) -> Tuple[Dict[str, Any], int]:
        engine = self.engine
        if engine is None:
            return {"error": "no engine attached"}, 503
        if path in ("/", "/api/health"):
            return self._health(), 200
        if path == "/api/state":
            return self._state(engine), 200
        if path == "/api/positions":
            positions = self._positions(engine)
            return positions, 200 if positions["positions"] is not None else 503
        return {"error": f"unknown path {path}"}, 404

    def _route_post(self, path: str) -> Tuple[Dict[str, Any], int]:
        engine = self.engine
        if engine is None:
            return {"error": "no engine attached"}, 503
        risk = getattr(engine, "risk_engine", None)
        if path == "/api/reset-circuit-breaker":
            if risk is None or not callable(
                getattr(risk, "reset_circuit_breaker", None)
            ):
                return {"error": "risk engine unavailable"}, 503
            risk.reset_circuit_breaker()
            return {
                "ok": True,
                "circuit_breaker": False,
                "halt_reason": "",
            }, 200
        if path == "/api/reset-daily-state":
            if risk is None or not callable(
                getattr(risk, "reset_daily_state", None)
            ):
                return {"error": "risk engine unavailable"}, 503
            risk.reset_daily_state()
            return {"ok": True, "daily_state_reset": True}, 200
        return {"error": f"unknown path {path}"}, 404

    @staticmethod
    def _health() -> Dict[str, Any]:
        return {"status": "ok"}

    @staticmethod
    def _halt_reason(engine: Any) -> str:
        risk = getattr(engine, "risk_engine", None)
        if risk is None:
            return ""
        try:
            if callable(getattr(risk, "is_halted", None)) and not risk.is_halted():
                return ""
            return str(getattr(risk, "halt_reason", "") or "")
        except Exception:  # noqa: BLE001
            return ""

    @staticmethod
    def _state(engine: Any) -> Dict[str, Any]:
        state = getattr(engine, "state", None)
        settings = getattr(engine, "settings", None)
        committee = getattr(engine, "committee", None)
        decision = getattr(committee, "last_decision", None) if committee else None
        running = False
        if state is not None and callable(getattr(state, "is_running", None)):
            try:
                running = bool(state.is_running())
            except Exception:  # noqa: BLE001
                running = False
        risk = getattr(engine, "risk_engine", None)
        halted = False
        if risk is not None and callable(getattr(risk, "is_halted", None)):
            try:
                halted = bool(risk.is_halted())
            except Exception:  # noqa: BLE001
                halted = bool(getattr(state, "circuit_breaker_tripped", False))
        else:
            halted = bool(getattr(state, "circuit_breaker_tripped", False))
        return {
            "running": running,
            "mode": str(getattr(settings, "trading_mode", "") or ""),
            "broker": str(getattr(settings, "broker", "") or ""),
            "equity": getattr(state, "equity", 0.0),
            "circuit_breaker": halted,
            "halt_reason": _StateRequestHandler._halt_reason(engine),
            "data_stale": bool(getattr(state, "data_stale", False)),
            "iteration": int(getattr(engine, "_iteration", 0) or 0),
            "last_signal": str(getattr(engine, "_last_signal_result", "") or ""),
            "last_suppression": (
                getattr(engine, "_last_suppression", None)
                or getattr(state, "last_suppression", None)
            ),
            "decision": (
                {
                    "action": getattr(decision.action, "value", None),
                    "side": getattr(decision, "side", None),
                    "confidence": getattr(decision, "confidence", None),
                    "source": getattr(decision, "source", None),
                }
                if decision is not None
                else None
            ),
        }

    @staticmethod
    def _positions(engine: Any) -> Dict[str, Any]:
        broker = getattr(engine, "broker_adapter", None)
        call = getattr(broker, "get_positions", None) if broker else None
        positions = None
        if callable(call):
            try:
                positions = call()
            except Exception as exc:  # noqa: BLE001
                logger.debug("positions fetch failed: %s", exc)
        return {"positions": positions}

    def log_message(self, fmt: str, *args: Any) -> None:  # keep logs clean
        logger.debug("state-api %s - %s", self.address_string(), fmt % args)


class StateAPIServer:
    """Background HTTP server exposing live bot state."""

    def __init__(
        self,
        engine: Any,
        *,
        host: str = "127.0.0.1",
        port: int = 8787,
    ) -> None:
        self.engine = engine
        self.host = host
        self.port = int(port)
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        handler = type(
            "BoundStateHandler",
            (_StateRequestHandler,),
            {"engine": self.engine},
        )
        self._server = ThreadingHTTPServer((self.host, self.port), handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever, name="state-api", daemon=True
        )
        self._thread.start()
        logger.info("State API server on http://%s:%d", self.host, self.port)

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
