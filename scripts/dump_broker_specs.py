"""Dump MetaTrader5 symbol specs for XAUUSD to docs/BROKER_SPECS.md.

Reads ``mt5.symbol_info(symbol)`` and ``mt5.symbol_info_tick(symbol)`` from a
connected DEMO terminal and writes a markdown spec sheet with:

* contract size (SYMBOL_TRADE_CONTRACT_SIZE)
* tick size / tick value (SYMBOL_TRADE_TICK_SIZE, SYMBOL_TRADE_TICK_VALUE)
* lot min / step / max (VOLUME_MIN / VOLUME_STEP / VOLUME_MAX)
* spread (SPREAD, SPREAD_FLOAT, SPREAD_TICKS)
* swap long / short (SWAP_LONG / SWAP_SHORT) and swap type (SWAP_TYPE / SWAP_ROLLOVER3DAYS)
* commission (SYMBOL_TRADE_COMMISSION / COMMISSION_TYPE)
* server timezone (terminal time vs local time; DST offset)

Requirements
------------
* MetaTrader5 terminal running, logged into a DEMO account.
* MT5_LOGIN / MT5_PASSWORD / MT5_SERVER in environment or .env.

Usage
-----
    python scripts/dump_broker_specs.py
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timezone

from dotenv import load_dotenv

try:  # pragma: no cover
    import MetaTrader5 as mt5  # pyright: ignore[reportMissingImports]  # noqa: N813
except Exception as exc:  # pragma: no cover
    mt5 = None
    _MT5_IMPORT_ERROR = exc
else:
    _MT5_IMPORT_ERROR = None

SYMBOL = "XAUUSD"
OUT_PATH = "docs/BROKER_SPECS.md"


def _fail(msg: str) -> int:
    print(msg, file=sys.stderr)
    return 2


def main() -> int:
    """Dump MT5 XAUUSD symbol specs to docs/BROKER_SPECS.md (requires MT5 terminal)."""
    load_dotenv()
    if mt5 is None:
        return _fail(
            "MetaTrader5 package is not installed: pip install MetaTrader5 "
            f"(underlying error: {_MT5_IMPORT_ERROR})"
        )

    login = int(os.getenv("MT5_LOGIN", "0") or "0")
    password = os.getenv("MT5_PASSWORD", "")
    server = os.getenv("MT5_SERVER", "")
    if not login or not password or not server:
        return _fail(
            "Error: MT5_LOGIN, MT5_PASSWORD and MT5_SERVER are required "
            "(set them in .env or environment)."
        )

    if not mt5.initialize(login=login, password=password, server=server):
        code, desc = mt5.last_error()
        return _fail(f"MT5 initialize failed (code={code}): {desc}")

    info = mt5.account_info()
    if info is None:
        mt5.shutdown()
        code, desc = mt5.last_error()
        return _fail(f"MT5 account_info() returned None (code={code}): {desc}")
    if int(getattr(info, "trade_mode", -1)) != int(mt5.ACCOUNT_TRADE_MODE_DEMO):
        mt5.shutdown()
        return _fail("Account is not a DEMO account (trade_mode != ACCOUNT_TRADE_MODE_DEMO).")

    if not mt5.symbol_select(SYMBOL, True):
        mt5.shutdown()
        code, desc = mt5.last_error()
        return _fail(f"symbol_select({SYMBOL}) failed (code={code}): {desc}")

    si = mt5.symbol_info(SYMBOL)
    tick = mt5.symbol_info_tick(SYMBOL)
    terminal = mt5.terminal_info()
    mt5.shutdown()

    if si is None:
        return _fail(f"symbol_info({SYMBOL}) returned None.")
    if terminal is None:
        return _fail("terminal_info() returned None.")

    # --- extract fields (attribute names vary slightly by MT5 build) ---
    def g(obj, *names, default=None):
        for n in names:
            v = getattr(obj, n, None)
            if v is not None:
                return v
        return default

    contract_size = g(si, "trade_contract_size", "contract_size")
    tick_size = g(si, "trade_tick_size", "tick_size")
    tick_value = g(si, "trade_tick_value", "tick_value")
    volume_min = g(si, "volume_min", "min_volume")
    volume_step = g(si, "volume_step", "volume_step")
    volume_max = g(si, "volume_max", "max_volume")
    spread = g(si, "spread", "spread_points", default=None)
    spread_float = g(si, "spread_float", default=None)
    spread_ticks = g(si, "spread_ticks", default=None)
    swap_long = g(si, "swap_long", default=None)
    swap_short = g(si, "swap_short", default=None)
    swap_type = g(si, "swap_type", default=None)
    swap_rollover3days = g(si, "swap_rollover3days", default=None)
    commission = g(si, "trade_commission", default=None)
    commission_type = g(si, "trade_commission_type", default=None)
    digits = g(si, "digits", default=None)
    currency_base = g(si, "currency_base", default=None)
    currency_profit = g(si, "currency_profit", default=None)
    currency_deposit = g(si, "currency_deposit", default=None)
    trade_mode = g(si, "trade_mode", default=None)
    expiration = g(si, "expiration", default=None)
    filling_mode = g(si, "filling_mode", default=None)
    execution_mode = g(si, "execution_mode", default=None)

    tick_bid = getattr(tick, "bid", None) if tick is not None else None
    tick_ask = getattr(tick, "ask", None) if tick is not None else None
    tick_time = getattr(tick, "time", None) if tick is not None else None

    now_utc = datetime.now(timezone.utc)
    terminal_time = getattr(terminal, "time", None)
    local_now = datetime.now()

    lines: list[str] = []
    lines.append(f"# MetaTrader5 Symbol Specs — {SYMBOL}")
    lines.append("")
    lines.append(
        f"Generated: {now_utc.isoformat()} UTC  |  "
        f"Account: {getattr(info, 'login', '?')} ({getattr(info, 'server', '?')})  |  "
        "DEMO"
    )
    lines.append("")
    lines.append("## Contract")
    lines.append(f"- **Symbol**: {SYMBOL}")
    lines.append(f"- **Contract size (oz per lot)**: {contract_size}")
    lines.append(f"- **Currency base**: {currency_base}")
    lines.append(f"- **Currency profit**: {currency_profit}")
    lines.append(f"- **Currency deposit**: {currency_deposit}")
    lines.append(f"- **Digits**: {digits}")
    lines.append("")
    lines.append("## Ticks")
    lines.append(f"- **Tick size**: {tick_size}")
    lines.append(f"- **Tick value**: {tick_value}")
    lines.append(f"- **Tick bid**: {tick_bid}")
    lines.append(f"- **Tick ask**: {tick_ask}")
    lines.append(f"- **Tick time**: {tick_time}")
    lines.append("")
    lines.append("## Lots (volume)")
    lines.append(f"- **volume_min**: {volume_min}")
    lines.append(f"- **volume_step**: {volume_step}")
    lines.append(f"- **volume_max**: {volume_max}")
    lines.append("")
    lines.append("## Spread")
    lines.append(f"- **spread (points)**: {spread}")
    lines.append(f"- **spread_float**: {spread_float}")
    lines.append(f"- **spread_ticks**: {spread_ticks}")
    lines.append("")
    lines.append("## Swap")
    lines.append(f"- **swap_long**: {swap_long}")
    lines.append(f"- **swap_short**: {swap_short}")
    lines.append(f"- **swap_type**: {swap_type}")
    lines.append(f"- **swap_rollover3days**: {swap_rollover3days}")
    lines.append("")
    lines.append("## Commission")
    lines.append(f"- **trade_commission**: {commission}")
    lines.append(f"- **trade_commission_type**: {commission_type}")
    lines.append("")
    lines.append("## Trading modes")
    lines.append(f"- **symbol trade_mode**: {trade_mode}")
    lines.append(f"- **expiration**: {expiration}")
    lines.append(f"- **filling_mode**: {filling_mode}")
    lines.append(f"- **execution_mode**: {execution_mode}")
    lines.append("")
    lines.append("## Timezone / DST")
    lines.append(f"- **Terminal time**: {terminal_time}")
    lines.append(f"- **Local time (host)**: {local_now.isoformat()}")
    lines.append(f"- **UTC now**: {now_utc.isoformat()}")
    lines.append(f"- **Host DST active**: {bool(local_now.dst())}")
    lines.append("")
    lines.append(
        "## Notes"
    )
    lines.append(
        "- Values are read live from the connected DEMO terminal; they may differ "
        "between brokers and between demo/live servers. Re-run this script after "
        "any broker/server change."
    )
    lines.append(
        "- `swap_long`/`swap_short` are quoted in the deposit currency per lot per "
        "night (negative = charge). `swap_rollover3days` is the day of week (0=Mon) "
        "when triple swap is applied."
    )
    lines.append(
        "- Commission type: 0 = none, 1 = per lot, 2 = per lot per side, "
        "3 = per lot per min volume, 4 = per symbol (see MT5 docs)."
    )
    lines.append(
        "- Use `volume_step` to round order volumes and `volume_min`/`volume_max` "
        "to clamp before sending any order to MT5."
    )
    lines.append(
        "- Server timezone is derived from `terminal_info().time` compared against "
        "UTC; confirm the broker's server time (often EET/EET+DST or GMT+2/+3)."
    )

    os.makedirs(os.path.dirname(OUT_PATH) or ".", exist_ok=True)
    with open(OUT_PATH, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")

    print(f"Wrote {OUT_PATH}")
    print(f"contract_size={contract_size} tick_size={tick_size} tick_value={tick_value}")
    print(f"volume_min={volume_min} volume_step={volume_step} volume_max={volume_max}")
    print(f"spread={spread} swap_long={swap_long} swap_short={swap_short}")
    print(f"commission={commission} commission_type={commission_type}")
    print(f"terminal_time={terminal_time} host_dst={bool(local_now.dst())}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
