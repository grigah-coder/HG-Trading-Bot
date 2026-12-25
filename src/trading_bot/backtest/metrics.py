"""Performance metrics for backtesting.

Pure functions operating on equity curves and return series. No dependencies
beyond the standard library, so they are deterministic and easy to unit test.
"""

from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Optional, Sequence


def _as_floats(values: Iterable[Optional[float]]) -> List[float]:
    out: List[float] = []
    for v in values:
        if v is None:
            continue
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(f):
            out.append(f)
    return out


def returns_from_equity(equity: Sequence[float]) -> List[float]:
    """Per-period simple returns from an equity curve.

    ``returns[i] = equity[i]/equity[i-1] - 1``. The first entry has no prior
    point and is omitted.
    """
    eq = _as_floats(equity)
    rets: List[float] = []
    for i in range(1, len(eq)):
        prev = eq[i - 1]
        if prev <= 0:
            rets.append(0.0)
        else:
            rets.append(eq[i] / prev - 1.0)
    return rets


def total_return(equity: Sequence[float]) -> float:
    """Return the total return across an equity curve."""
    eq = _as_floats(equity)
    if len(eq) < 2 or eq[0] <= 0:
        return 0.0
    return eq[-1] / eq[0] - 1.0


def cagr(equity: Sequence[float], periods_per_year: float = 252.0) -> float:
    """Compound annual growth rate from an equity curve."""
    eq = _as_floats(equity)
    if len(eq) < 2 or eq[0] <= 0 or periods_per_year <= 0:
        return 0.0
    years = (len(eq) - 1) / periods_per_year
    if years <= 0:
        return 0.0
    return (eq[-1] / eq[0]) ** (1.0 / years) - 1.0


def max_drawdown(equity: Sequence[float]) -> float:
    """Maximum peak-to-trough drawdown as a positive fraction (0..1)."""
    eq = _as_floats(equity)
    if not eq:
        return 0.0
    peak = eq[0]
    mdd = 0.0
    for value in eq:
        if value > peak:
            peak = value
        if peak > 0:
            dd = (peak - value) / peak
            if dd > mdd:
                mdd = dd
    return mdd


def _mean(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    return sum(values) / len(values)


def _std(values: Sequence[float], ddof: int = 1) -> float:
    n = len(values)
    if n <= ddof:
        return 0.0
    m = _mean(values)
    var = sum((v - m) ** 2 for v in values) / (n - ddof)
    return math.sqrt(max(var, 0.0))


def sharpe_ratio(
    returns: Sequence[float],
    periods_per_year: float = 252.0,
    risk_free_per_period: float = 0.0,
) -> float:
    """Annualised Sharpe ratio.

    Uses excess returns over a per-period risk-free rate. Returns 0 when there
    is insufficient data or zero volatility.
    """
    rets = [r - risk_free_per_period for r in _as_floats(returns)]
    if len(rets) < 2:
        return 0.0
    mean = _mean(rets)
    std = _std(rets)
    # Identical returns leave only floating-point noise in ``std``.
    if std <= abs(mean) * 1e-9:
        return 0.0
    return (mean / std) * math.sqrt(periods_per_year)


def sortino_ratio(
    returns: Sequence[float],
    periods_per_year: float = 252.0,
    risk_free_per_period: float = 0.0,
    target_return_per_period: float = 0.0,
) -> float:
    """Annualised Sortino ratio (downside deviation only)."""
    rets = [r - risk_free_per_period for r in _as_floats(returns)]
    if len(rets) < 2:
        return 0.0
    mean = _mean(rets)
    downside = [
        min(r - target_return_per_period, 0.0) ** 2 for r in rets
    ]
    downside_std = math.sqrt(sum(downside) / len(downside)) if downside else 0.0
    if downside_std <= 0:
        return 0.0
    return (mean / downside_std) * math.sqrt(periods_per_year)


def _pnl(trade: Dict[str, Any]) -> Optional[float]:
    """Realised P/L for a trade, preferring ``realized_pl`` over ``pnl``.

    A zero P/L is preserved (it counts as breakeven); only missing values are
    dropped.
    """
    v = trade.get("realized_pl")
    if v is None:
        v = trade.get("pnl")
    return v


def win_rate(trades: Sequence[Dict[str, Any]]) -> float:
    """Fraction of trades with positive realised P/L."""
    pnls = _as_floats(_pnl(t) for t in trades)
    if not pnls:
        return 0.0
    wins = sum(1 for p in pnls if p > 0)
    return wins / len(pnls)


def expectancy(trades: Sequence[Dict[str, Any]]) -> float:
    """Average realised P/L per trade."""
    pnls = _as_floats(_pnl(t) for t in trades)
    if not pnls:
        return 0.0
    return sum(pnls) / len(pnls)


def profit_factor(trades: Sequence[Dict[str, Any]]) -> float:
    """Gross profit / gross loss. ``inf`` when there are no losses."""
    pnls = _as_floats(_pnl(t) for t in trades)
    if not pnls:
        return 0.0
    gross_profit = sum(p for p in pnls if p > 0)
    gross_loss = sum(-p for p in pnls if p < 0)
    if gross_loss <= 0:
        return float("inf") if gross_profit > 0 else 0.0
    return gross_profit / gross_loss


def calmar_ratio(
    equity: Sequence[float],
    periods_per_year: float = 252.0,
) -> float:
    """CAGR / max drawdown. 0 when there is no drawdown or no data."""
    eq = _as_floats(equity)
    if len(eq) < 2:
        return 0.0
    mdd = max_drawdown(eq)
    if mdd <= 0:
        return 0.0
    return cagr(eq, periods_per_year) / mdd


def summary_metrics(
    equity: Sequence[float],
    trades: Sequence[Dict[str, Any]],
    periods_per_year: float = 252.0,
) -> Dict[str, float]:
    """Aggregate the most commonly-reported backtest metrics."""
    eq = _as_floats(equity)
    rets = returns_from_equity(eq)
    pnls = _as_floats(_pnl(trade) for trade in trades)
    winners = [pnl for pnl in pnls if pnl > 0]
    losers = [pnl for pnl in pnls if pnl < 0]
    gross_profit = sum(winners)
    gross_loss = sum(-pnl for pnl in losers)
    holding_periods: List[float] = []
    for trade in trades:
        try:
            entry = trade.get("entry_index")
            exit_ = trade.get("exit_index")
            if entry is not None and exit_ is not None:
                duration = float(exit_) - float(entry)
                if math.isfinite(duration) and duration >= 0:
                    holding_periods.append(duration)
        except (AttributeError, TypeError, ValueError):
            continue
    return {
        "total_return": total_return(eq),
        "cagr": cagr(eq, periods_per_year),
        "max_drawdown": max_drawdown(eq),
        "sharpe": sharpe_ratio(rets, periods_per_year),
        "sortino": sortino_ratio(rets, periods_per_year),
        "calmar": calmar_ratio(eq, periods_per_year),
        "win_rate": win_rate(trades),
        "expectancy": expectancy(trades),
        "profit_factor": profit_factor(trades),
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        "average_win": _mean(winners),
        "average_loss": _mean(losers),
        "largest_win": max(winners, default=0.0),
        "largest_loss": min(losers, default=0.0),
        "breakeven_count": float(sum(1 for pnl in pnls if pnl == 0)),
        "average_holding_bars": _mean(holding_periods),
        "trade_count": float(len(pnls)),
    }


# ---------------------------------------------------------------------------
# Daily performance and streaks
# ---------------------------------------------------------------------------

def _trade_exit_day(trade: Dict[str, Any]) -> Optional[str]:
    """UTC calendar day (``YYYY-MM-DD``) a trade closed on, or ``None``."""
    stamp = trade.get("exit_time")
    if not stamp:
        exit_bar = trade.get("exit_bar") or {}
        stamp = exit_bar.get("timestamp") if isinstance(exit_bar, dict) else None
    if not stamp:
        return None
    parsed = None
    try:  # local import keeps metrics dependency-free at module load
        from trading_bot.backtest.engine import parse_bar_time
        parsed = parse_bar_time(stamp)
    except Exception:  # noqa: BLE001 - malformed timestamps are skipped
        parsed = None
    if parsed is None:
        return None
    return parsed.date().isoformat()


def daily_pnl(trades: Sequence[Dict[str, Any]]) -> Dict[str, float]:
    """Net P&L per exit day (``YYYY-MM-DD`` -> signed sum), oldest first."""
    by_day: Dict[str, float] = {}
    for trade in trades:
        day = _trade_exit_day(trade)
        if day is None:
            continue
        pnl = _as_floats([_pnl(trade)])
        if not pnl:
            continue
        by_day[day] = by_day.get(day, 0.0) + pnl[0]
    return {day: by_day[day] for day in sorted(by_day)}


def daily_performance_metrics(
    trades: Sequence[Dict[str, Any]],
) -> Dict[str, float]:
    """Daily-consistency metrics computed from closed trades.

    Requires trades with ``exit_time`` (or an ``exit_bar`` timestamp);
    trades without any timestamp are excluded from the daily aggregates.
    """
    by_day = daily_pnl(trades)
    day_pnls = list(by_day.values())
    days = len(day_pnls)
    profitable = sum(1 for value in day_pnls if value > 0)
    losing = sum(1 for value in day_pnls if value < 0)
    flat = days - profitable - losing
    total_trades = sum(
        1 for trade in trades if _trade_exit_day(trade) is not None
    )
    return {
        "daily_days": float(days),
        "daily_profitable_days": float(profitable),
        "daily_losing_days": float(losing),
        "daily_flat_days": float(flat),
        "daily_profitable_day_pct": profitable / days if days else 0.0,
        "daily_losing_day_pct": losing / days if days else 0.0,
        "daily_avg_pnl": sum(day_pnls) / days if days else 0.0,
        "daily_best_pnl": max(day_pnls, default=0.0),
        "daily_worst_pnl": min(day_pnls, default=0.0),
        "daily_max_loss": abs(min(day_pnls, default=0.0)) if losing else 0.0,
        "daily_trades_per_day": total_trades / days if days else 0.0,
    }


def streak_metrics(trades: Sequence[Dict[str, Any]]) -> Dict[str, float]:
    """Consecutive win/loss streaks across closed trades (exit order)."""
    pnls = [p for p in (_pnl(t) for t in trades) if p is not None]
    max_wins = max_losses = current = 0
    current_kind = 0  # 1 winning, -1 losing, 0 other
    for pnl in pnls:
        kind = 1 if pnl > 0 else (-1 if pnl < 0 else 0)
        if kind == 0:
            current = 0
            current_kind = 0
            continue
        if kind == current_kind:
            current += 1
        else:
            current = 1
            current_kind = kind
        if kind > 0:
            max_wins = max(max_wins, current)
        else:
            max_losses = max(max_losses, current)
    return {
        "max_consecutive_wins": float(max_wins),
        "max_consecutive_losses": float(max_losses),
        "current_streak": float(current_kind * current),
    }


def _group_metrics(trades: Sequence[Dict[str, Any]]) -> Dict[str, float]:
    """Aggregate one group of trades: count, net P&L, win rate, expectancy."""
    pnls = _as_floats(_pnl(t) for t in trades)
    wins = sum(1 for p in pnls if p > 0)
    losses = sum(1 for p in pnls if p < 0)
    gross_profit = sum(p for p in pnls if p > 0)
    gross_loss = sum(-p for p in pnls if p < 0)
    return {
        "trade_count": float(len(pnls)),
        "net_pnl": sum(pnls),
        "win_rate": wins / len(pnls) if pnls else 0.0,
        "expectancy": sum(pnls) / len(pnls) if pnls else 0.0,
        "profit_factor": (
            gross_profit / gross_loss
            if gross_loss > 0
            else (float("inf") if gross_profit > 0 else 0.0)
        ),
        "losing_trade_count": float(losses),
    }


def by_regime_metrics(
    trades: Sequence[Dict[str, Any]],
) -> Dict[str, Dict[str, float]]:
    """Attribute performance per market regime state at entry.

    Trades without a regime tag (the tag is recorded when the regime filter
    produces one) are grouped under ``""``. This makes "which regime does
    this strategy actually make money in" measurable instead of assumed.
    """
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for trade in trades:
        state = str(trade.get("regime_state") or "")
        groups.setdefault(state, []).append(trade)
    return {state: _group_metrics(group) for state, group in sorted(groups.items())}


def by_exit_reason_metrics(
    trades: Sequence[Dict[str, Any]],
) -> Dict[str, Dict[str, float]]:
    """Attribute performance per exit reason (stop, target, signal, ...)."""
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for trade in trades:
        reason = str(trade.get("exit_reason") or "unspecified")
        groups.setdefault(reason, []).append(trade)
    return {reason: _group_metrics(group) for reason, group in sorted(groups.items())}


def by_quality_bucket_metrics(
    trades: Sequence[Dict[str, Any]],
) -> Dict[str, Dict[str, float]]:
    """Attribute performance by signal-quality score bucket at entry.

    Buckets are quartiles of the [0, 1] quality score; trades without a
    score (the score is recorded on every signal by the strategies, so this
    only happens for external trade lists) are grouped under ``unscored``.
    This is the evidence used to pick or reject a minimum-quality filter.
    """
    buckets: Dict[str, List[Dict[str, Any]]] = {}
    for trade in trades:
        score = trade.get("quality_score")
        if not isinstance(score, (int, float)) or not math.isfinite(float(score)):
            key = "unscored"
        else:
            value = _close_score(float(score))
            if value < 0.25:
                key = "0.00-0.25"
            elif value < 0.50:
                key = "0.25-0.50"
            elif value < 0.75:
                key = "0.50-0.75"
            else:
                key = "0.75-1.00"
        buckets.setdefault(key, []).append(trade)
    order = ["unscored", "0.00-0.25", "0.25-0.50", "0.50-0.75", "0.75-1.00"]
    return {
        key: _group_metrics(buckets[key])
        for key in order
        if key in buckets
    }


def _close_score(value: float) -> float:
    return max(0.0, min(1.0, value))
