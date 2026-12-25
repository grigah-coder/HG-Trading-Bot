#!/usr/bin/env python3
"""Publish live bot state to Supabase WITHOUT restarting the running bot.

Why this exists
---------------
The trading bot builds its Supabase publisher once at startup. If
``SUPABASE_ENABLED`` was false/incomplete back then (or a key/URL/owner in
``.env`` was wrong), the already-running process will never publish — yet it
keeps trading normally, so the website freezes on old data ("غير متصل" /
"بيانات قديمة") with no visible error. Editing ``.env`` alone cannot fix a
process that already read it.

This sidecar runs **alongside** the bot in a separate terminal. It:

* re-reads ``.env`` on every pass, so fixing the file reconnects it live;
* reads the Binance Demo account/positions/candles with read-only calls
  (``get_account`` / ``get_positions`` / closed klines) — it never places,
  cancels or modifies an order, and refuses non-Demo (mainnet) mode;
* upserts the same ``bot_state`` / ``positions`` rows the bot publishes;
* never touches the bot process, its files (except reading ``.env``, the log
  timestamp and ``risk_state.json``), or its open positions.

Run it next to the running bot (same folder / virtualenv as the bot):

    python scripts/publish_state.py            # loop every 20s (Ctrl+C stops only this sidecar)
    python scripts/publish_state.py --once     # one publish + full config diagnosis

Stop this sidecar before restarting the bot with a fixed ``.env`` (newer bot
code hot-reloads ``.env`` itself, so the sidecar is only needed for a bot
that is already running with publishing broken/disabled).

Exit codes (``--once``): 0 published, 2 configuration invalid, 3 publish failed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from trading_bot.api.publisher import (  # noqa: E402
    StatePublisher,
    _normalize_supabase_url,
    _read_env_file,
    service_key_kind,
)
from trading_bot.broker.binance_adapter import BinanceBrokerAdapter  # noqa: E402
from trading_bot.data.binance_provider import BinanceDataProvider  # noqa: E402
from trading_bot.state import AppState  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
_CONFIG_KEYS = (
    "SUPABASE_ENABLED",
    "SUPABASE_URL",
    "SUPABASE_SERVICE_KEY",
    "SUPABASE_OWNER_ID",
    "SUPABASE_PUBLISH_STATE",
    "SUPABASE_PUBLISH_SIGNALS",
    "SUPABASE_PUBLISH_TRADES",
    "BINANCE_API_KEY",
    "BINANCE_API_SECRET",
    "BINANCE_DEMO_TRADING",
    "BINANCE_SYMBOL",
    "BINANCE_FUTURES",
    "WATCHLIST",
    "INDICATOR_TIMEFRAME",
    "INDICATOR_LOOKBACK",
    "RISK_STATE_FILE",
)
_TRUE_VALUES = {"1", "true", "yes", "y", "on"}


def _flag(values: Dict[str, str], name: str, default: bool = False) -> bool:
    """Parse a boolean env value with the same values as the bot settings."""
    if name not in values:
        return default
    return str(values.get(name) or "").strip().lower() in _TRUE_VALUES


def _is_placeholder(value: str) -> bool:
    """Return True for untouched ``YOUR_...`` placeholders from .env.example."""
    return value.strip().upper().startswith("YOUR_")


def load_values(env_file: Path) -> Dict[str, str]:
    """Read config fresh from ``.env`` (file wins over the shell environment).

    The file winning is intentional here: the whole point of the sidecar is
    that editing ``.env`` while the bot runs takes effect immediately.
    """
    values = {key: os.environ[key] for key in _CONFIG_KEYS if key in os.environ}
    if env_file.exists():
        values.update(_read_env_file(env_file))
    return values


def validate(values: Dict[str, str]) -> Tuple[List[str], Dict[str, Any]]:
    """Validate the values this sidecar needs; return (problems, parsed)."""
    problems: List[str] = []
    supabase_enabled = _flag(values, "SUPABASE_ENABLED", False)
    url = _normalize_supabase_url(values.get("SUPABASE_URL", ""))
    service_key = (values.get("SUPABASE_SERVICE_KEY") or "").strip()
    owner_raw = (values.get("SUPABASE_OWNER_ID") or "").strip()
    if not supabase_enabled:
        problems.append("SUPABASE_ENABLED is not true")
    if not url or _is_placeholder(url):
        problems.append("SUPABASE_URL is empty or still a placeholder")
    if not service_key or _is_placeholder(service_key):
        problems.append("SUPABASE_SERVICE_KEY is empty or still a placeholder")
    elif service_key.startswith("sb_publishable_"):
        problems.append(
            "SUPABASE_SERVICE_KEY is a publishable key — RLS will reject "
            "writes; use the secret (sb_secret_...) or legacy service_role key"
        )
    owner_id = ""
    if not owner_raw or _is_placeholder(owner_raw):
        problems.append("SUPABASE_OWNER_ID is empty or still a placeholder")
    else:
        try:
            owner_id = str(UUID(owner_raw))
        except (TypeError, ValueError, AttributeError):
            problems.append("SUPABASE_OWNER_ID is not a valid Auth user UUID")
    demo_trading = _flag(values, "BINANCE_DEMO_TRADING", True)
    if not demo_trading:
        problems.append(
            "BINANCE_DEMO_TRADING is false — refusing to run against mainnet"
        )
    api_key = (values.get("BINANCE_API_KEY") or "").strip()
    api_secret = (values.get("BINANCE_API_SECRET") or "").strip()
    if not api_key or _is_placeholder(api_key):
        problems.append("BINANCE_API_KEY is empty or still a placeholder")
    if not api_secret or _is_placeholder(api_secret):
        problems.append("BINANCE_API_SECRET is empty or still a placeholder")
    try:
        lookback = int(values.get("INDICATOR_LOOKBACK") or 200)
    except ValueError:
        lookback = 200
        problems.append("INDICATOR_LOOKBACK is not an integer (using 200)")
    watchlist_raw = values.get("WATCHLIST") or values.get("BINANCE_SYMBOL") or "BTCUSDT"
    watchlist = [
        item.strip().upper()
        for item in watchlist_raw.replace(";", ",").split(",")
        if item.strip()
    ] or ["BTCUSDT"]
    parsed: Dict[str, Any] = {
        "url": url,
        "service_key": service_key,
        "owner_id": owner_id,
        "publish_state": _flag(values, "SUPABASE_PUBLISH_STATE", True),
        "publish_signals": _flag(values, "SUPABASE_PUBLISH_SIGNALS", True),
        "publish_trades": _flag(values, "SUPABASE_PUBLISH_TRADES", True),
        "api_key": api_key,
        "api_secret": api_secret,
        "demo_trading": demo_trading,
        "symbol": (values.get("BINANCE_SYMBOL") or "BTCUSDT").strip().upper(),
        "futures": _flag(values, "BINANCE_FUTURES", True),
        "timeframe": (values.get("INDICATOR_TIMEFRAME") or "1m").strip(),
        "lookback": max(1, min(lookback, 500)),
        "watchlist": watchlist,
        "risk_state_file": (
            values.get("RISK_STATE_FILE") or "logs/risk_state.json"
        ).strip(),
    }
    return problems, parsed


def print_diagnosis(values: Dict[str, str], env_file: Path) -> None:
    """Print a secret-free checklist of the bot↔website connection."""
    problems, parsed = validate(values)

    def mark(ok: bool) -> str:
        return "[OK]  " if ok else "[FIX] "

    print("=== Bot <-> website connection check ===")
    print(f"env file: {env_file} ({'found' if env_file.exists() else 'MISSING'})")
    print(
        mark(_flag(values, "SUPABASE_ENABLED", False))
        + f"SUPABASE_ENABLED={values.get('SUPABASE_ENABLED', '(unset)')}"
    )
    print(mark(bool(parsed['url'])) + f"SUPABASE_URL={parsed['url'] or '(empty)'}")
    key = parsed["service_key"]
    print(
        mark(bool(key and not key.startswith('sb_publishable_')))
        + f"SUPABASE_SERVICE_KEY: {service_key_kind(key) if key else '(empty)'}"
    )
    print(
        mark(bool(parsed["owner_id"]))
        + "SUPABASE_OWNER_ID: "
        + (parsed["owner_id"] or "(empty/invalid)")
        + "  <- must be the UUID of the user you log into the website with"
    )
    print(
        mark(bool(parsed["api_key"] and parsed["api_secret"]))
        + "BINANCE_API_KEY/SECRET: "
        + ("present" if parsed["api_key"] else "(missing)")
    )
    print(
        mark(parsed["demo_trading"])
        + f"BINANCE_DEMO_TRADING={values.get('BINANCE_DEMO_TRADING', '(default true)')}"
    )
    print(f"timeframe={parsed['timeframe']} watchlist={','.join(parsed['watchlist'])}")
    if problems:
        print("Problems to fix in .env:")
        for problem in problems:
            print(f"  - {problem}")
    else:
        print("Configuration looks complete.")
    print("=========================================")


class Sidecar:
    """Read-only bridge: Binance Demo account -> Supabase ``bot_state``."""

    def __init__(self, env_file: Path, bot_log: Path, log_max_age: float) -> None:
        """Initialise with lazy component caches keyed by their config."""
        self._env_file = env_file
        self._bot_log = bot_log
        self._log_max_age = float(log_max_age)
        self._broker_key: Optional[Tuple[Any, ...]] = None
        self._broker: Optional[BinanceBrokerAdapter] = None
        self._provider: Optional[BinanceDataProvider] = None
        self._publisher_key: Optional[Tuple[Any, ...]] = None
        self._publisher: Optional[StatePublisher] = None
        self._state = AppState()
        self._engine = SimpleNamespace(
            broker_adapter=None,
            state=self._state,
            settings=SimpleNamespace(
                trading_mode="paper", broker="binance", indicator_timeframe="1m"
            ),
            committee=None,
            supervisor=None,
            _iteration=0,
            _last_signal_result="",
            _last_order_attempt="",
            _latest_market_bars={},
        )
        self._warned_no_log = False
        self._risk_state_warned = False

    def _components(self, cfg: Dict[str, Any]) -> None:
        """(Re)build broker/provider/publisher only when config changed."""
        broker_key = (
            cfg["api_key"], cfg["api_secret"], cfg["demo_trading"],
            cfg["symbol"], cfg["futures"], cfg["timeframe"],
        )
        if broker_key != self._broker_key:
            self._broker_key = broker_key
            self._broker = BinanceBrokerAdapter(
                api_key=cfg["api_key"],
                secret=cfg["api_secret"],
                demo_trading=cfg["demo_trading"],
                symbol=cfg["symbol"],
                futures=cfg["futures"],
            )
            self._provider = BinanceDataProvider(
                symbol=cfg["symbol"],
                futures=cfg["futures"],
                demo_trading=cfg["demo_trading"],
                timeframe=cfg["timeframe"],
            )
            self._engine.broker_adapter = self._broker
            self._engine.settings.indicator_timeframe = cfg["timeframe"]
        publisher_key = (
            cfg["url"], cfg["service_key"], cfg["owner_id"],
            cfg["publish_state"], cfg["publish_signals"], cfg["publish_trades"],
        )
        if publisher_key != self._publisher_key:
            self._publisher_key = publisher_key
            self._publisher = StatePublisher(
                url=cfg["url"],
                service_key=cfg["service_key"],
                owner_id=cfg["owner_id"],
                publish_state=cfg["publish_state"],
                publish_signals=cfg["publish_signals"],
                publish_trades=cfg["publish_trades"],
            )

    def _bot_running(self) -> bool:
        """Infer bot liveness from its log file mtime when available."""
        try:
            age = time.time() - self._bot_log.stat().st_mtime
        except OSError:
            if not self._warned_no_log:
                self._warned_no_log = True
                print(
                    f"[sidecar] bot log {self._bot_log} not found — assuming "
                    "the bot is running. Stop this sidecar when you stop "
                    "the bot, or pass --bot-log with the real path."
                )
            return True
        return age <= self._log_max_age

    def _circuit_breaker(self, risk_state_file: str) -> bool:
        """Best-effort read of the bot's persisted halt flag."""
        path = Path(risk_state_file)
        if not path.is_absolute():
            path = REPO_ROOT / path
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            return bool(payload.get("halted"))
        except Exception:  # noqa: BLE001 - status file is optional garnish
            if not self._risk_state_warned:
                self._risk_state_warned = True
                print(f"[sidecar] risk state {path} unreadable; assuming no halt")
            return False

    def publish_once(self, cfg: Dict[str, Any]) -> bool:
        """Publish one fresh snapshot; True iff ``bot_state`` was upserted."""
        self._components(cfg)
        assert self._publisher is not None and self._provider is not None
        self._engine._iteration += 1
        self._state.running = self._bot_running()
        self._state.circuit_breaker_tripped = self._circuit_breaker(
            cfg["risk_state_file"]
        )
        self._state.set_data_stale(False)
        bars: Dict[str, Any] = {}
        for symbol in cfg["watchlist"]:
            try:
                rows = self._provider.get_historical_bars(
                    symbol, cfg["lookback"], cfg["timeframe"]
                )
                if rows:
                    bars[symbol] = rows
            except Exception as exc:  # noqa: BLE001 - candles are optional
                print(f"[sidecar] candle fetch failed for {symbol}: {exc}")
        self._engine._latest_market_bars = bars
        return self._publisher.publish(self._engine)

    @property
    def last_error(self) -> Optional[str]:
        """Most recent publisher error, for the status line."""
        return self._publisher.last_error if self._publisher else None


def main() -> int:
    """Run the sidecar once (``--once``) or as a reconnect loop."""
    parser = argparse.ArgumentParser(
        description=(
            "Publish bot state to Supabase alongside the already-running "
            "bot (read-only; never stops or modifies the bot)."
        )
    )
    parser.add_argument("--once", action="store_true", help="publish once, print diagnosis, exit")
    parser.add_argument(
        "--interval", type=float, default=20.0,
        help="seconds between publishes in loop mode (default 20; keep <120)",
    )
    parser.add_argument("--env-file", default=str(REPO_ROOT / ".env"))
    parser.add_argument(
        "--bot-log", default=str(REPO_ROOT / "logs" / "hg-trading-bot.log"),
        help="bot log used only to infer bot liveness from its mtime",
    )
    parser.add_argument(
        "--log-max-age", type=float, default=180.0,
        help="max log age (seconds) to still report running=true",
    )
    args = parser.parse_args()

    env_file = Path(args.env_file)
    sidecar = Sidecar(env_file, Path(args.bot_log), args.log_max_age)
    interval = max(5.0, float(args.interval))
    if interval >= 100:
        print("[sidecar] WARNING: interval >=100s will look stale on the website (stale after 120s)")

    if args.once:
        values = load_values(env_file)
        print_diagnosis(values, env_file)
        problems, cfg = validate(values)
        if problems:
            print("[sidecar] not publishing: fix the problems above in .env")
            return 2
        if not sidecar.publish_once(cfg):
            print(
                "[sidecar] publish FAILED: "
                + (sidecar.last_error or "broker snapshot unavailable (see log above)")
            )
            return 3
        print("[sidecar] OK: bot_state published. Refresh the website — it should show connected within ~30s.")
        return 0

    print(
        "[sidecar] read-only bridge running next to your bot (no orders, "
        "bot untouched). Ctrl+C stops ONLY this sidecar."
    )
    last_problems: Optional[Tuple[str, ...]] = None
    try:
        while True:
            values = load_values(env_file)
            problems, cfg = validate(values)
            if problems:
                stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
                if tuple(problems) != last_problems:
                    print_diagnosis(values, env_file)
                    last_problems = tuple(problems)
                print(f"{stamp} [sidecar] waiting for valid .env: {'; '.join(problems)}")
            elif sidecar.publish_once(cfg):
                stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
                print(f"{stamp} [sidecar] published bot_state OK")
                last_problems = None
            else:
                stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
                print(
                    f"{stamp} [sidecar] publish failed: "
                    + (sidecar.last_error or "broker snapshot unavailable")
                )
            time.sleep(interval)
    except KeyboardInterrupt:
        print("\n[sidecar] stopped. Your bot was not touched and keeps running.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
