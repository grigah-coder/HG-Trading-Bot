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
    stop_pct = _as_float(signal.get("stop_loss_pct"), settings.stop_loss_pct)
    risk_per_lot = (
        abs(price * stop_pct) + instrument.spread
    ) * instrument.value_per_lot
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


def compute_position_size(
    signal: Dict[str, Any], account: Dict[str, Any], settings: Any,
    instrument: InstrumentSpec = UNIT_INSTRUMENT,
    *,
    open_risk_usd: float = 0.0,
    daily_loss_usd: float = 0.0,
) -> Tuple[Optional[float], str]:
    """Compute the maximum allowable quantity for the signal.

    Sizing is by **risk**: the quantity whose loss at the stop price (plus
    the spread the entry pays) equals ``max_portfolio_risk_pct`` of equity,
    rounded *down* to a volume the broker accepts. The notional caps
    (``position_size_pct`` share of equity and ``max_position_notional``,
    where 0 means no absolute cap) and the per-trade count cap remain as
    secondary ceilings and the smallest of all of them wins.

    The risk budget is additionally capped at what remains of the daily
    loss limit after today's realized losses and the planned risk of open
    positions (``open_risk_usd``), so one trade can never plan to lose more
    than the whole daily budget — the per-trade percentage and the daily
    limit stay compatible even if the percentage is configured higher.

    Returns ``(qty, reason)``. ``qty`` is ``None`` when the trade cannot be
    sized (e.g. no price, no equity, or the caps are below the minimum lot).
    """
    price = _as_float(signal.get("price"))
    equity = _as_float(account.get("equity"))
    cash = _as_float(account.get("cash"))
    if price <= 0:
        return None, "no usable price in signal"
    if equity <= 0 and cash <= 0:
        return None, "no usable equity/cash in account"
    base = equity if equity > 0 else cash

    notional_caps = [base * settings.position_size_pct]
    if _as_float(settings.max_position_notional) > 0:
        notional_caps.append(float(settings.max_position_notional))
    max_notional = min(notional_caps)
    value_per_unit = price * instrument.value_per_lot
    # Contract / share count cap (the broker trades in contracts; fall back to shares).
    max_lots = getattr(settings, "max_lots_per_trade", None)
    if max_lots is not None and float(max_lots) > 0:
        max_by_count = float(max_lots)
        count_label = "lots"
    else:
        max_by_count = float(settings.max_shares_per_trade)
        count_label = "shares"

    # Risk-based size: risk budget divided by the loss per unit at the stop.
    stop_pct = _as_float(signal.get("stop_loss_pct"), settings.stop_loss_pct)
    risk_per_unit = (
        abs(price * stop_pct) + instrument.spread
    ) * instrument.value_per_lot
    risk_budget = base * _as_float(settings.max_portfolio_risk_pct, 0.0025)
    # Never plan to lose more than today's remaining daily budget; open
    # positions' planned risk is reserved against it first.
    remaining_daily = daily_risk_remaining_usd(
        settings, base, daily_loss_usd, open_risk_usd,
    )
    capped_by_daily = remaining_daily < risk_budget
    if capped_by_daily:
        risk_budget = max(0.0, remaining_daily)
    if risk_budget <= 0:
        return None, (
            "daily loss/risk budget exhausted: no room for this trade's "
            "planned risk today"
        )
    by_risk = risk_budget / risk_per_unit if risk_per_unit > 0 else max_by_count

    wanted = min(max_notional / value_per_unit, max_by_count, by_risk)
    if wanted <= 0:
        return None, "computed quantity is zero or negative"
    qty = instrument.round_volume(wanted)
    if qty <= 0:
        minimum = max(instrument.volume_min, instrument.volume_step)
        budget_note = "daily/per-trade risk budget" if capped_by_daily else "allowed risk"
        return None, (
            f"smallest tradable size {minimum:g} lots is worth "
            f"${minimum * value_per_unit:,.2f} notional / "
            f"${minimum * risk_per_unit:,.2f} at risk, above the allowed "
            f"${wanted * value_per_unit:,.2f} / ${risk_budget:,.2f} {budget_note}"
        )
    suffix = " (daily loss budget)" if capped_by_daily else ""
    return qty, f"sized to {qty:.4f} {count_label} by risk{suffix}"


def check_position_size(
    signal: Dict[str, Any], account: Dict[str, Any], settings: Any,
    instrument: InstrumentSpec = UNIT_INSTRUMENT,
) -> RuleResult:
    """Return True when the computed size is tradable."""
    qty, reason = compute_position_size(signal, account, settings, instrument)
    if qty is None:
        return False, reason, {"rule": "position_size"}
    return True, f"position sized to {qty:.4f} lots", {
        "rule": "position_size",
        "qty": qty,
    }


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
