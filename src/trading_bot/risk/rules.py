"""Pure risk rules.

Each rule is a pure function: given the signal, account, positions and
settings it returns ``(ok, reason, detail)``. Rules never mutate state and
never reach out to the broker or market data, so they are easy to unit test
and reason about.

The risk engine (``engine.py``) composes these rules and owns all mutable
state (circuit breaker, daily loss tracking).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from trading_bot.instrument import UNIT_INSTRUMENT, InstrumentSpec

RuleResult = Tuple[bool, str, Dict[str, Any]]


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value) if value is not None else default
    except (TypeError, ValueError):
        return default


def _side(signal: Dict[str, Any]) -> str:
    return str(signal.get("side", "buy")).strip().lower()


def effective_daily_limit_usd(settings: Any, equity: float) -> float:
    """Return the daily loss budget in account currency.

    The lower of the configured absolute amount and percentage-of-equity
    limits (the percentage applies only when equity is known).
    """
    limit_usd = _as_float(getattr(settings, "daily_loss_limit_usd", 250.0))
    pct = _as_float(getattr(settings, "daily_loss_limit_pct", 0.0))
    if equity > 0 and pct > 0:
        return min(limit_usd, equity * pct)
    return limit_usd


def daily_risk_remaining_usd(
    settings: Any, equity: float, daily_loss_usd: float,
    open_risk_usd: float = 0.0,
) -> float:
    """Daily budget left for a new trade's planned loss.

    Realized losses today and the planned (stop-loss) risk of positions
    already open are reserved first, so aggregate planned risk can never
    exceed the daily limit. Returns infinity when the daily limit is off.
    """
    if not getattr(settings, "daily_loss_limit_enabled", True):
        return float("inf")
    limit = effective_daily_limit_usd(settings, equity)
    return limit - _as_float(daily_loss_usd) - _as_float(open_risk_usd)


def planned_risk_usd(
    signal: Dict[str, Any], qty: float, settings: Any,
    instrument: InstrumentSpec = UNIT_INSTRUMENT,
) -> float:
    """Worst-case planned loss of a trade in account currency.

    Entry-to-stop distance plus the spread the entry pays, times the
    contract value per lot (tick value / tick size, or contract size for
    cash-quoted instruments), times the volume.
    """
    price = _as_float(signal.get("price"))
    if price <= 0 or qty <= 0:
        return 0.0
    distance = _stop_distance(signal, settings)
    if distance <= 0:
        return 0.0
    risk_per_lot = (distance + instrument.spread) * instrument.value_per_lot
    return risk_per_lot * qty


def position_risk_usd(
    position: Dict[str, Any], instrument: InstrumentSpec,
) -> Optional[float]:
    """Planned stop-loss risk of an open position, or ``None`` if unknown.

    Uses the position's own stop when the broker reports one; falls back to
    a fractional stop distance when present. ``None`` means the caller must
    reserve a conservative amount instead of pretending the risk is zero.
    """
    qty = abs(_as_float(position.get("qty")))
    if qty <= 0:
        return 0.0
    entry = _as_float(
        position.get("avg_entry_price") or position.get("price_open"),
    )
    stop = _as_float(position.get("sl") or position.get("stop_price"))
    if entry > 0 and stop > 0:
        distance = abs(entry - stop)
    elif entry > 0 and _as_float(position.get("stop_loss_pct")) > 0:
        distance = entry * _as_float(position.get("stop_loss_pct"))
    else:
        return None
    return (distance + instrument.spread) * instrument.value_per_lot * qty


def check_account_tradable(account: Dict[str, Any]) -> RuleResult:
    """Return True when the account may trade."""
    if not account:
        return False, "account unavailable", {"rule": "account_tradable"}
    if account.get("account_blocked"):
        return False, "account blocked", {"rule": "account_tradable"}
    if account.get("trading_blocked"):
        return False, "trading blocked", {"rule": "account_tradable"}
    status = str(account.get("status", "")).lower()
    # The broker adapter reports "demo"/"testnet" or "live"; only demo may trade.
    if status not in {"active", "trading", "demo"}:
        return False, (
            f"account not tradable (status={status!r})"
        ), {"rule": "account_tradable"}
    return True, "account tradable", {"rule": "account_tradable"}


def check_concurrent_positions(
    positions: List[Dict[str, Any]], settings: Any,
) -> RuleResult:
    """Return True when under the position cap."""
    open_positions = [
        p for p in positions
        if _as_float(p.get("qty")) != 0
    ]
    if len(open_positions) >= settings.max_concurrent_positions:
        return False, (
            f"max concurrent positions reached "
            f"({len(open_positions)}/{settings.max_concurrent_positions})"
        ), {"rule": "concurrent_positions"}
    return True, "concurrent positions within limit", {
        "rule": "concurrent_positions",
    }


def check_symbol_not_already_held(
    signal: Dict[str, Any], positions: List[Dict[str, Any]],
) -> RuleResult:
    """Return True when the symbol is not held."""
    symbol = str(signal.get("symbol", "")).upper()
    for position in positions:
        if str(position.get("symbol", "")).upper() == symbol:
            return False, f"already holding position in {symbol}", {
                "rule": "symbol_not_held",
                "symbol": symbol,
            }
    return True, "symbol not already held", {"rule": "symbol_not_held"}


def _stop_distance(signal: Dict[str, Any], settings: Any) -> float:
    """Absolute entry-to-stop distance in price units (0 when invalid)."""
    entry = _as_float(signal.get("price"))
    if entry <= 0:
        return 0.0
    stop = _as_float(signal.get("stop_price") or signal.get("stop_loss"))
    if stop > 0:
        return abs(entry - stop)
    stop_pct = _as_float(signal.get("stop_loss_pct"), settings.stop_loss_pct)
    if stop_pct <= 0:
        return 0.0
    return abs(entry * stop_pct)


def compute_position_size(
    signal: Dict[str, Any], account: Dict[str, Any], settings: Any,
    instrument: InstrumentSpec = UNIT_INSTRUMENT,
    *,
    open_risk_usd: float = 0.0,
    daily_loss_usd: float = 0.0,
) -> Tuple[float, str]:
    """Compute the maximum allowable quantity for the signal.

    Primary formula (risk per trade)::

        size = (equity * risk_per_trade) / abs(entry - stop)

    where ``risk_per_trade`` is ``max_portfolio_risk_pct``. The result is
    rounded *down* to the broker lot step, then clamped to the upper bounds
    of min-notional floor (reject below), ``max_position_notional`` /
    ``position_size_pct``, per-trade count caps, and available margin
    (``buying_power`` / cash). Spread and ``value_per_lot`` scale the
    denominator so contract instruments size correctly.

    The risk budget is additionally capped at what remains of the daily
    loss limit after today's realized losses and the planned risk of open
    positions (``open_risk_usd``).

    The signal confidence (when supplied) scales the allowed quantity after
    all hard risk ceilings are calculated; it can only reduce risk.

    Returns ``(qty, reason)``. ``qty`` is ``0.0`` when the trade cannot be
    sized (missing/invalid inputs, stop == entry, or below the minimum lot).
    Callers must log ``ENTRY_SUPPRESSED reason=MIN_SIZE`` rather than crash
    or silently skip.
    """
    entry = _as_float(signal.get("price"))
    equity = _as_float(account.get("equity"))
    cash = _as_float(account.get("cash"))
    buying_power = _as_float(
        account.get("buying_power", account.get("free_margin", account.get("free"))),
    )
    if entry <= 0:
        return 0.0, "no usable price in signal"
    if equity <= 0 and cash <= 0:
        return 0.0, "no usable equity/cash in account"
    base = equity if equity > 0 else cash

    stop_distance = _stop_distance(signal, settings)
    if stop_distance <= 0:
        return 0.0, "stop distance is zero or invalid (stop == entry or missing)"

    risk_per_trade = _as_float(
        getattr(settings, "risk_per_trade", None),
        _as_float(settings.max_portfolio_risk_pct, 0.0025),
    )
    if risk_per_trade <= 0:
        return 0.0, "risk_per_trade / max_portfolio_risk_pct is not positive"

    confidence = _as_float(signal.get("confidence", signal.get("strength", 1.0)), 1.0)
    if not 0.0 <= confidence <= 1.0:
        return 0.0, "signal confidence must be in [0, 1]"

    risk_per_unit = (
        stop_distance + instrument.spread
    ) * instrument.value_per_lot
    if risk_per_unit <= 0:
        return 0.0, "risk per unit is zero or invalid"

    risk_budget = base * risk_per_trade
    remaining_daily = daily_risk_remaining_usd(
        settings, base, daily_loss_usd, open_risk_usd,
    )
    capped_by_daily = remaining_daily < risk_budget
    if capped_by_daily:
        risk_budget = max(0.0, remaining_daily)
    if risk_budget <= 0:
        return 0.0, (
            "daily loss/risk budget exhausted: no room for this trade's "
            "planned risk today"
        )

    # size = (equity * risk_per_trade) / abs(entry - stop)  [× value_per_lot]
    by_risk = risk_budget / risk_per_unit

    value_per_unit = entry * instrument.value_per_lot
    if value_per_unit <= 0:
        return 0.0, "price/contract value is not positive"

    notional_caps = [base * _as_float(settings.position_size_pct, 1.0)]
    max_position = _as_float(settings.max_position_notional)
    if max_position > 0:
        notional_caps.append(max_position)
    max_notional = min(notional_caps) if notional_caps else float("inf")
    max_by_notional = (
        max_notional / value_per_unit if max_notional < float("inf") else float("inf")
    )

    # Available margin: refuse to size above free buying power.
    available_margin = buying_power if buying_power > 0 else (
        cash if cash > 0 else base
    )
    max_by_margin = (
        available_margin / value_per_unit if available_margin > 0 else 0.0
    )

    max_lots = getattr(settings, "max_lots_per_trade", None)
    if max_lots is None:
        max_lots = getattr(settings, "max_contracts_per_trade", None)
    if max_lots is not None and float(max_lots) > 0:
        max_by_count = float(max_lots)
        count_label = "lots"
    else:
        max_by_count = float(getattr(settings, "max_shares_per_trade", 0) or 0)
        if max_by_count <= 0:
            max_by_count = float("inf")
        count_label = "shares"

    wanted = min(by_risk, max_by_notional, max_by_margin, max_by_count) * confidence
    if wanted <= 0:
        return 0.0, "computed quantity is zero or negative after clamps"

    qty = instrument.round_volume(wanted)
    min_notional = instrument.volume_min * value_per_unit
    if qty <= 0 or (min_notional > 0 and qty * value_per_unit + 1e-9 < min_notional):
        minimum = max(instrument.volume_min, instrument.volume_step)
        budget_note = (
            "daily/per-trade risk budget" if capped_by_daily else "allowed risk"
        )
        return 0.0, (
            f"smallest tradable size {minimum:g} lots is worth "
            f"${minimum * value_per_unit:,.2f} notional / "
            f"${minimum * risk_per_unit:,.2f} at risk, above the allowed "
            f"${wanted * value_per_unit:,.2f} / ${risk_budget:,.2f} {budget_note}"
        )
    suffix = " (daily loss budget)" if capped_by_daily else ""
    return qty, f"sized to {qty:.4f} {count_label} by risk{suffix}"


def check_portfolio_risk(
    signal: Dict[str, Any], account: Dict[str, Any], qty: float,
    settings: Any, instrument: InstrumentSpec = UNIT_INSTRUMENT,
    *,
    open_risk_usd: float = 0.0,
    daily_loss_usd: float = 0.0,
) -> RuleResult:
    """Return True when stop-distance risk is within every risk budget.

    The proposed trade's planned loss must fit both the per-trade limit
    (``max_portfolio_risk_pct`` of equity) and today's remaining daily
    budget after realized losses and open positions' planned risk.
    """
    price = _as_float(signal.get("price"))
    equity = _as_float(account.get("equity"))
    if price <= 0 or equity <= 0 or qty <= 0:
        return False, "no usable price/equity/qty for portfolio risk", {
            "rule": "portfolio_risk",
        }
    risk_usd = planned_risk_usd(signal, qty, settings, instrument)
    per_trade_max = equity * _as_float(
        getattr(settings, "max_portfolio_risk_pct", 0.0025), 0.0025,
    )
    remaining_daily = daily_risk_remaining_usd(
        settings, equity, daily_loss_usd, open_risk_usd,
    )
    max_risk_usd = min(per_trade_max, remaining_daily)
    # Sizing rounds to the risk budget, so allow float epsilon at the cap.
    if risk_usd > max_risk_usd * (1.0 + 1e-9) + 1e-9:
        if remaining_daily < per_trade_max:
            return False, (
                f"trade risk ${risk_usd:.2f} exceeds remaining daily "
                f"risk budget ${max(0.0, remaining_daily):.2f} "
                f"(daily loss ${daily_loss_usd:,.2f} + open risk "
                f"${open_risk_usd:,.2f} already reserved)"
            ), {"rule": "portfolio_risk"}
        return False, (
            f"trade risk ${risk_usd:.2f} exceeds max ${max_risk_usd:.2f}"
        ), {"rule": "portfolio_risk"}
    return True, "portfolio risk within limit", {"rule": "portfolio_risk"}


def check_stop_loss_band(signal: Dict[str, Any], settings: Any) -> RuleResult:
    """Return True when the stop pct is inside the sanity band."""
    price = _as_float(signal.get("price"))
    stop_pct = _as_float(signal.get("stop_loss_pct"), settings.stop_loss_pct)
    if price <= 0:
        return False, "no usable price for stop loss check", {
            "rule": "stop_loss_band",
        }
    if stop_pct < settings.stop_loss_min_pct:
        return False, (
            f"stop loss {stop_pct:.3f} below minimum "
            f"{settings.stop_loss_min_pct:.3f}"
        ), {"rule": "stop_loss_band"}
    if stop_pct > settings.stop_loss_max_pct:
        return False, (
            f"stop loss {stop_pct:.3f} above maximum "
            f"{settings.stop_loss_max_pct:.3f}"
        ), {"rule": "stop_loss_band"}
    return True, "stop loss within band", {"rule": "stop_loss_band"}


def check_reward_risk(signal: Dict[str, Any], settings: Any) -> RuleResult:
    """Return True when reward/risk meets the minimum."""
    price = _as_float(signal.get("price"))
    stop_pct = _as_float(signal.get("stop_loss_pct"), settings.stop_loss_pct)
    take_pct = _as_float(signal.get("take_profit_pct"), settings.take_profit_pct)
    if price <= 0:
        return False, "no usable price for reward/risk check", {
            "rule": "reward_risk",
        }
    risk = price * stop_pct
    reward = price * take_pct
    if risk <= 0:
        return False, "non-positive risk", {"rule": "reward_risk"}
    ratio = reward / risk
    if ratio < settings.min_reward_risk_ratio:
        return False, (
            f"reward/risk {ratio:.2f} below minimum "
            f"{settings.min_reward_risk_ratio:.2f}"
        ), {"rule": "reward_risk"}
    return True, f"reward/risk {ratio:.2f} acceptable", {
        "rule": "reward_risk",
    }


def check_daily_loss_limit(
    daily_loss_usd: float, settings: Any, equity: float = 0.0,
) -> RuleResult:
    """Return True when today's loss is under the limit."""
    if not settings.daily_loss_limit_enabled:
        return True, "daily loss limit disabled", {"rule": "daily_loss_limit"}
    effective_limit = effective_daily_limit_usd(settings, equity)
    if daily_loss_usd >= effective_limit:
        return False, (
            f"daily loss limit reached (${daily_loss_usd:.2f} >= "
            f"${effective_limit:.2f})"
        ), {"rule": "daily_loss_limit"}
    return True, "daily loss limit not reached", {"rule": "daily_loss_limit"}
