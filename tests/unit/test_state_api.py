"""Unit tests for the built-in state API (halt_reason + reset entrypoints)."""

from __future__ import annotations

import json
import threading
from http.client import HTTPConnection
from typing import Any

import pytest

from trading_bot.api.server import StateAPIServer
from trading_bot.config.settings import Settings
from trading_bot.risk.engine import RiskEngine
from trading_bot.state import AppState


class _Engine:
    def __init__(self, risk: RiskEngine, state: AppState) -> None:
        self.risk_engine = risk
        self.state = state
        self.settings = risk.settings
        self.committee = None
        self._iteration = 0
        self._last_signal_result = ""
        self._last_suppression = None
        self.broker_adapter = None


def _free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture
def api_server():
    settings = Settings(risk_state_file="")
    state = AppState()
    risk = RiskEngine(settings, state=state)
    engine = _Engine(risk, state)
    port = _free_port()
    server = StateAPIServer(engine, host="127.0.0.1", port=port)
    server.start()
    # Give the thread a moment to bind.
    for _ in range(50):
        try:
            conn = HTTPConnection("127.0.0.1", port, timeout=0.2)
            conn.request("GET", "/api/health")
            resp = conn.getresponse()
            resp.read()
            conn.close()
            if resp.status == 200:
                break
        except OSError:
            threading.Event().wait(0.02)
    yield server, engine, port
    server.stop()


def _get(port: int, path: str) -> Any:
    conn = HTTPConnection("127.0.0.1", port, timeout=2)
    conn.request("GET", path)
    resp = conn.getresponse()
    body = json.loads(resp.read().decode("utf-8"))
    conn.close()
    return resp.status, body


def _post(port: int, path: str) -> Any:
    conn = HTTPConnection("127.0.0.1", port, timeout=2)
    conn.request("POST", path, body=b"{}", headers={"Content-Type": "application/json"})
    resp = conn.getresponse()
    body = json.loads(resp.read().decode("utf-8"))
    conn.close()
    return resp.status, body


def test_state_exposes_halt_reason(api_server):
    server, engine, port = api_server
    engine.risk_engine.trip_circuit_breaker("manual test halt")
    status, body = _get(port, "/api/state")
    assert status == 200
    assert body["circuit_breaker"] is True
    assert body["halt_reason"] == "manual test halt"


def test_reset_circuit_breaker_endpoint(api_server):
    server, engine, port = api_server
    engine.risk_engine.trip_circuit_breaker("tripped for reset test")
    status, body = _post(port, "/api/reset-circuit-breaker")
    assert status == 200
    assert body["ok"] is True
    assert engine.risk_engine.is_halted() is False
    status, state = _get(port, "/api/state")
    assert status == 200
    assert state["circuit_breaker"] is False
    assert state["halt_reason"] == ""


def test_reset_daily_state_endpoint(api_server):
    server, engine, port = api_server
    engine.risk_engine.record_trade_result(999.0, ref="big-win")
    # With target disabled this is a no-op for entries; just verify the call.
    status, body = _post(port, "/api/reset-daily-state")
    assert status == 200
    assert body["ok"] is True
    assert body["daily_state_reset"] is True
