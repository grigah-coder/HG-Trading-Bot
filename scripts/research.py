"""Research harness for reproducible, cost-aware strategy backtests.

One command runs the same deterministic strategy and risk components over
user-supplied OHLCV CSV data with UTC timestamps. The simulation includes
spread, slippage, commission, swap, lot-step rounding, daily loss limits and
entry filters. It reports walk-forward results and a buy-and-hold benchmark
on the same capital. The CSV must match the selected instrument and venue.

Examples
--------
    # Shipped hourly BTCUSDT history: singles, attribution and per-year table
    python scripts/research.py --data data/btcusdt_h1_full.csv \
        --strategy donchian --per-year --out report.json

    # Walk-forward grid selection uses pre-2025 folds only (2022-2024 here)
    python scripts/research.py --data data/btcusdt_h1_full.csv \
        --walk-forward --baseline

    # Optional extras when the CSVs exist: --events <calendar.csv> and
    # --htf-data <higher_timeframe.csv> --htf "4 hour" --atr-period 14

Rules
-----
* Walk-forward uses 2018-2024 data only and refuses anything later.
* ``*_test.csv`` (the held-out 2025-2026 set) is refused unless
  ``--allow-test-set`` is passed (Step 5's single final evaluation).
* Every variant tried is appended to ``--log`` (JSON lines) when given.

"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from trading_bot.backtest.engine import (  # noqa: E402
    GOLD_MINUTES_PER_SESSION,
    BacktestConfig,
    BacktestEngine,
    parse_bar_time,
    periods_per_year_for_timeframe,
)
from trading_bot.backtest.metrics import (  # noqa: E402
    by_exit_reason_metrics,
    by_quality_bucket_metrics,
    by_regime_metrics,
    summary_metrics,
)
from trading_bot.config.settings import Settings  # noqa: E402
from trading_bot.data.events import UsdEventCalendar  # noqa: E402
from trading_bot.instrument import InstrumentSpec  # noqa: E402
from trading_bot.risk.engine import RiskEngine  # noqa: E402
from trading_bot.strategy.signals import (  # noqa: E402
    DonchianBreakoutStrategy,
    MeanReversionStrategy,
    MovingAverageCrossStrategy,
)

UTC = timezone.utc

# Contract defaults for the instruments this project actually trades. They
# mirror what the live Binance adapter reads from the exchange filters, so a
# research run sizes and rounds lots exactly like Demo Trading. BTCUSDT is a
# 1 BTC contract with a 0.001 BTC step; the legacy gold defaults stay for
# XAUUSD. Unknown symbols fall back to BTCUSDT (the CLI's default symbol).
# Passing CLI overrides always wins.
_SYMBOL_DEFAULTS: Dict[str, Dict[str, Any]] = {
    "BTCUSDT": {
        "contract_size": 1.0,
        "volume_min": 0.001,
        "volume_step": 0.001,
        "digits": 1,
        # Binance USD-M Futures standard taker fee (0.05% of notional/fill).
        "commission_pct": 0.0005,
    },
    "XAUUSD": {
        "contract_size": 100.0,
        "volume_min": 0.01,
        "volume_step": 0.01,
        "digits": 2,
        "commission_pct": 0.0,
    },
}
_DEFAULT_SPEC: Dict[str, Any] = _SYMBOL_DEFAULTS["BTCUSDT"]


def symbol_defaults(symbol: str) -> Dict[str, Any]:
    """Return the research cost/sizing defaults for ``symbol`` (a copy)."""
    return dict(_SYMBOL_DEFAULTS.get(str(symbol or "").upper(), _DEFAULT_SPEC))


def load_bars_csv(path: str, symbol: str = "BTCUSDT") -> List[Dict[str, Any]]:
    """Load OHLCV bars from a CSV with UTC ISO timestamps, oldest-first."""
    bars: List[Dict[str, Any]] = []
    with open(path, newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            try:
                bars.append({
                    "timestamp": row["timestamp"],
                    "open": float(row["open"]),
                    "high": float(row["high"]),
                    "low": float(row["low"]),
                    "close": float(row["close"]),
                    "volume": float(row.get("volume") or 0),
                    "symbol": symbol,
                })
            except (KeyError, TypeError, ValueError):
                continue
    bars.sort(key=lambda b: str(b["timestamp"]))
    return bars


def slice_bars(
    bars: Sequence[Dict[str, Any]],
    start: Optional[datetime] = None,
    end: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Return bars with ``start <= ts < end`` (either bound optional)."""
    out = []
    for bar in bars:
        moment = parse_bar_time(bar.get("timestamp"))
        if moment is None:
            continue
        if start is not None and moment < start:
            continue
        if end is not None and moment >= end:
            continue
        out.append(bar)
    return out


def buy_and_hold_curve(
    bars: Sequence[Dict[str, Any]],
    capital: float,
    *,
    spread_pct: float,
    slippage_pct: float,
) -> List[Dict[str, Any]]:
    """Fully-invested buy-and-hold equity starting at the first close.

    Entry pays half-spread + slippage once; the position is then marked at
    each close (no exit cost, matching a still-open holding).
    """
    if not bars:
        return []
    closes = [float(b["close"]) for b in bars]
    entry = closes[0] * (1.0 + spread_pct) * (1.0 + slippage_pct)
    if entry <= 0:
        return []
    return [
        {
            "timestamp": str(b.get("timestamp")),
            "equity": capital * close / entry,
        }
        for b, close in zip(bars, closes, strict=False)
    ]


def per_year_returns(
    equity_curve: Sequence[Dict[str, Any]],
) -> Dict[str, float]:
    """Calendar-year returns from an equity curve with timestamps."""
    years: Dict[str, float] = {}
    current_year: Optional[str] = None
    year_start_equity: Optional[float] = None
    previous_equity: Optional[float] = None
    for point in equity_curve:
        moment = parse_bar_time(point.get("timestamp"))
        if moment is None:
            continue
        year = str(moment.year)
        equity = float(point.get("equity", 0.0))
        if current_year is None:
            current_year = year
            year_start_equity = equity
        elif year != current_year:
            if year_start_equity and previous_equity is not None:
                years[current_year] = previous_equity / year_start_equity - 1.0
            current_year = year
            year_start_equity = previous_equity
        previous_equity = equity
    if current_year and year_start_equity and previous_equity is not None:
        years[current_year] = previous_equity / year_start_equity - 1.0
    return years


def _report(
    result: Any,
    bars: Sequence[Dict[str, Any]],
    capital: float,
    *,
    spread_pct: float,
    slippage_pct: float,
    periods_per_year: float,
) -> Dict[str, Any]:
    curve = buy_and_hold_curve(
        bars, capital, spread_pct=spread_pct, slippage_pct=slippage_pct,
    )
    bh_metrics = summary_metrics(
        [p["equity"] for p in curve], [], periods_per_year,
    )
    bh_years = per_year_returns(curve)
    trades = [t.to_dict() for t in result.trades]
    return {
        "net_return": result.total_return,
        "final_equity": result.final_equity,
        "max_drawdown": result.metrics.get("max_drawdown", 0.0),
        "sharpe": result.metrics.get("sharpe", 0.0),
        "profit_factor": result.metrics.get("profit_factor", 0.0),
        "trade_count": len(trades),
        "avg_trade_after_costs": result.metrics.get("expectancy", 0.0),
        "exposure": result.exposure,
        "per_year": per_year_returns(result.equity_curve),
        "signals_generated": result.signals_generated,
        "signals_rejected": result.signals_rejected,
        "entries_blocked_by_filter": result.entries_blocked_by_filter,
        "entries_blocked_by_daily_rules": result.entries_blocked_by_daily_rules,
        "daily": {
            key: result.metrics.get(key, 0.0)
            for key in (
                "daily_days", "daily_profitable_days", "daily_losing_days",
                "daily_flat_days", "daily_profitable_day_pct",
                "daily_losing_day_pct", "daily_avg_pnl", "daily_best_pnl",
                "daily_worst_pnl", "daily_max_loss", "daily_trades_per_day",
                "max_consecutive_wins", "max_consecutive_losses",
                "current_streak",
            )
        },
        "by_regime": by_regime_metrics(trades),
        "by_exit_reason": by_exit_reason_metrics(trades),
        "by_quality_bucket": by_quality_bucket_metrics(trades),
        "buy_and_hold": {
            "net_return": bh_metrics.get("total_return", 0.0),
            "max_drawdown": bh_metrics.get("max_drawdown", 0.0),
            "sharpe": bh_metrics.get("sharpe", 0.0),
            "per_year": bh_years,
        },
    }


def run_once(
    bars: List[Dict[str, Any]],
    *,
    symbol: str,
    capital: float,
    fast: int,
    slow: int,
    stop_pct: float,
    take_profit_pct: float,
    atr_period: int,
    atr_stop_multiple: float,
    atr_take_profit_multiple: float,
    htf_timeframe: str,
    htf_period: int,
    htf_bars: Optional[List[Dict[str, Any]]],
    allow_short: bool,
    spread_usd: float,
    slippage_pct: float,
    commission_per_lot: float,
    swap_long: float,
    swap_short: float,
    swap_rollover_weekday: int,
    contract_size: float,
    timeframe: str,
    events: Any,
    max_spread_pct: float,
    warmup_bars: Optional[List[Dict[str, Any]]] = None,
    regime_filter_enabled: bool = False,
    regime_lookback: int = 50,
    regime_min_efficiency: float = 0.28,
    regime_high_volatility_ratio: float = 2.5,
    regime_max_atr_pct: float = 0.05,
    strategy_name: str = "ma_cross",
    donchian_period: int = 20,
    donchian_ema_period: int = 200,
    donchian_atr_period: int = 14,
    donchian_stop_atr_multiple: float = 2.0,
    donchian_reward_risk: float = 3.0,
    mr_rsi_period: int = 14,
    mr_rsi_oversold: float = 30.0,
    mr_rsi_overbought: float = 70.0,
    mr_bb_period: int = 20,
    mr_bb_stddev: float = 2.0,
    mr_atr_period: int = 14,
    mr_stop_atr_multiple: float = 1.5,
    mr_take_profit_atr_multiple: float = 2.0,
    min_signal_quality: float = 0.0,
    commission_pct: float = 0.0,
    volume_min: float = 0.01,
    volume_step: float = 0.01,
    digits: int = 2,
    supervisor_config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Run one backtest on ``bars`` and return the report dict."""
    if not bars:
        return {"error": "no bars"}
    settings = Settings(
        risk_state_file="",
        indicator_timeframe=timeframe,
        indicator_lookback=max(500, slow * 4, atr_period * 4),
        allow_short=allow_short,
        max_spread_pct=max_spread_pct,
        atr_period=atr_period,
        htf_timeframe=htf_timeframe,
        htf_trend_period=htf_period,
        regime_filter_enabled=regime_filter_enabled,
        regime_lookback=regime_lookback,
        regime_min_efficiency=regime_min_efficiency,
        regime_high_volatility_ratio=regime_high_volatility_ratio,
        regime_max_atr_pct=regime_max_atr_pct,
        signal_quality_filter_enabled=min_signal_quality > 0,
        min_signal_quality=min_signal_quality,
    )
    # Buy-and-hold enters once, at the first price.
    first_close = float(bars[0]["close"])
    spread_pct = (spread_usd / 2.0) / first_close if first_close > 0 else 0.0
    spec = InstrumentSpec(
        symbol=symbol,
        value_per_lot=contract_size,
        volume_min=volume_min,
        volume_step=volume_step,
        volume_max=100.0,
        digits=digits,
        spread=spread_usd,
        swap_long=swap_long,
        swap_short=swap_short,
        swap_rollover_weekday=swap_rollover_weekday,
        commission_per_lot=commission_per_lot,
    )
    if strategy_name == "donchian":
        strategy = DonchianBreakoutStrategy(
            settings=settings,
            channel_period=donchian_period,
            ema_period=donchian_ema_period,
            stop_loss_pct=stop_pct,
            take_profit_pct=take_profit_pct,
            atr_period=donchian_atr_period,
            atr_stop_multiple=donchian_stop_atr_multiple,
            reward_risk=donchian_reward_risk,
        )
    elif strategy_name == "mean_reversion":
        strategy = MeanReversionStrategy(
            settings=settings,
            rsi_period=mr_rsi_period,
            rsi_oversold=mr_rsi_oversold,
            rsi_overbought=mr_rsi_overbought,
            bb_period=mr_bb_period,
            bb_stddev=mr_bb_stddev,
            stop_loss_pct=stop_pct,
            take_profit_pct=take_profit_pct,
            atr_period=mr_atr_period,
            atr_stop_multiple=mr_stop_atr_multiple,
            atr_take_profit_multiple=mr_take_profit_atr_multiple,
        )
    else:
        strategy = MovingAverageCrossStrategy(
            settings=settings,
            fast_period=fast,
            slow_period=slow,
            stop_loss_pct=stop_pct,
            take_profit_pct=take_profit_pct,
            atr_period=atr_period,
            atr_stop_multiple=atr_stop_multiple,
            atr_take_profit_multiple=atr_take_profit_multiple,
            htf_timeframe=htf_timeframe,
            htf_trend_period=htf_period,
            htf_bars={symbol: htf_bars} if htf_bars is not None else None,
        )
    periods_per_year = periods_per_year_for_timeframe(timeframe, GOLD_MINUTES_PER_SESSION)
    engine = BacktestEngine(
        config=BacktestConfig(
            initial_capital=capital,
            slippage_pct=slippage_pct,
            spread_usd=spread_usd,
            commission_pct=commission_pct,
            periods_per_year=periods_per_year,
            allow_short=allow_short,
            events=events,
            max_spread_pct=max_spread_pct,
        ),
        settings=settings,
        instruments=lambda _s: spec,
    )
    risk_engine = RiskEngine(settings=settings, instruments=lambda _s: spec)
    supervisor = None
    if supervisor_config is not None:
        from trading_bot.supervisor.trade_supervisor import TradeSupervisor
        supervisor = TradeSupervisor(state_file="", **supervisor_config)
    result = engine.run(
        {symbol: bars},
        strategy,
        risk_engine,
        higher_timeframe_bars={symbol: htf_bars} if htf_bars is not None else None,
        warmup_bars={symbol: warmup_bars} if warmup_bars else None,
        supervisor=supervisor,
    )
    report = _report(
        result, bars, capital,
        spread_pct=spread_pct,
        slippage_pct=slippage_pct,
        periods_per_year=periods_per_year,
    )
    report["regime_filter"] = {
        "enabled": settings.regime_filter_enabled,
        "lookback": settings.regime_lookback,
        "min_efficiency": settings.regime_min_efficiency,
        "high_volatility_ratio": settings.regime_high_volatility_ratio,
        "max_atr_pct": settings.regime_max_atr_pct,
    }
    report["signal_quality_filter"] = {
        "enabled": settings.signal_quality_filter_enabled,
        "min_score": settings.min_signal_quality,
    }
    report["supervisor"] = (
        {"enabled": True, **supervisor_config}
        if supervisor_config is not None else {"enabled": False}
    )
    report["trades"] = [t.to_dict() for t in result.trades]
    if not result.trades and result.signals_rejected:
        report["warning"] = (
            f"no trades: all {result.signals_rejected} entries were rejected by "
            f"the risk engine. {settings.max_portfolio_risk_pct:.2%} of "
            f"${capital:,.0f} is ${capital * settings.max_portfolio_risk_pct:,.2f} "
            f"at risk per trade; if the smallest lot risks more, raise --capital"
        )
        print(f"WARNING: {report['warning']}", file=sys.stderr)
    return report


def _parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", required=True, help="Entry-timeframe CSV (UTC).")
    parser.add_argument("--htf-data", default="", help="Higher-timeframe CSV (closed bars).")
    parser.add_argument("--symbol", default="BTCUSDT")
    parser.add_argument("--capital", type=float, default=10_000.0)
    parser.add_argument("--timeframe", default="1 hour")
    parser.add_argument("--fast", type=int, default=10)
    parser.add_argument("--slow", type=int, default=30)
    parser.add_argument("--stop-pct", type=float, default=0.012)
    parser.add_argument("--take-profit-pct", type=float, default=0.04)
    parser.add_argument("--atr-period", type=int, default=0)
    parser.add_argument("--atr-stop-multiple", type=float, default=1.5)
    parser.add_argument("--atr-take-profit-multiple", type=float, default=3.0)
    parser.add_argument("--htf", default="", help='Trend-filter timeframe, e.g. "4 hour".')
    parser.add_argument("--htf-period", type=int, default=30)
    parser.add_argument("--long-only", action="store_true", help="Disable shorts (baseline).")
    parser.add_argument(
        "--disable-regime-filter", action="store_true",
        help="Disable the directional/range/volatility entry filter (not the runtime default).",
    )
    parser.add_argument("--regime-lookback", type=int, default=50)
    parser.add_argument("--regime-min-efficiency", type=float, default=0.28)
    parser.add_argument(
        "--min-quality", type=float, default=0.0,
        help=(
            "Minimum signal-quality score for new entries (0 disables the "
            "filter; scores are always recorded in trades/by_quality_bucket)"
        ),
    )
    parser.add_argument("--regime-high-volatility-ratio", type=float, default=2.5)
    parser.add_argument("--regime-max-atr-pct", type=float, default=0.05)
    parser.add_argument("--baseline", action="store_true",
                        # %% renders as a single % in --help (argparse %-formats
                        # help strings; Python 3.14 validates them eagerly).
                        help="Original MA crossover: 10/30, fixed %% stops, long-only, no HTF/ATR.")
    parser.add_argument("--strategy", choices=["ma_cross", "donchian", "mean_reversion"],
                        default="ma_cross",
                        help="Signal strategy: MA crossover, Donchian breakout with EMA trend filter, or Bollinger/RSI mean reversion.")
    parser.add_argument("--donchian-period", type=int, default=20,
                        help="Donchian channel period in bars.")
    parser.add_argument("--donchian-ema-period", type=int, default=200,
                        help="EMA trend-filter period in bars for Donchian entries.")
    parser.add_argument("--donchian-atr-period", type=int, default=14,
                        help="ATR period for Donchian stops.")
    parser.add_argument("--donchian-stop-atr-multiple", type=float, default=2.0,
                        help="Donchian stop distance in ATR multiples.")
    parser.add_argument("--donchian-reward-risk", type=float, default=3.0,
                        help="Donchian target as a multiple of the stop distance.")
    parser.add_argument("--mr-rsi-period", type=int, default=14,
                        help="Mean-reversion RSI period in bars.")
    parser.add_argument("--mr-rsi-oversold", type=float, default=30.0,
                        help="Mean-reversion oversold RSI ceiling.")
    parser.add_argument("--mr-rsi-overbought", type=float, default=70.0,
                        help="Mean-reversion overbought RSI floor.")
    parser.add_argument("--mr-bb-period", type=int, default=20,
                        help="Mean-reversion Bollinger band period in bars.")
    parser.add_argument("--mr-bb-stddev", type=float, default=2.0,
                        help="Mean-reversion Bollinger band width in standard deviations.")
    parser.add_argument("--mr-atr-period", type=int, default=14,
                        help="Mean-reversion ATR period for stops (0 = fixed %% stops).")
    parser.add_argument("--mr-stop-atr-multiple", type=float, default=1.5,
                        help="Mean-reversion stop distance in ATR multiples.")
    parser.add_argument("--mr-take-profit-atr-multiple", type=float, default=2.0,
                        help="Mean-reversion target distance in ATR multiples.")
    parser.add_argument("--spread-usd", type=float, default=0.25, help="Full spread in price units.")
    parser.add_argument("--max-spread-pct", type=float, default=0.0)
    parser.add_argument("--slippage-pct", type=float, default=0.00005)
    parser.add_argument("--commission-per-lot", type=float, default=0.0)
    parser.add_argument("--swap-long", type=float, default=0.0, help="USD/lot/night (signed).")
    parser.add_argument("--swap-short", type=float, default=0.0, help="USD/lot/night (signed).")
    parser.add_argument("--swap-rollover-weekday", type=int, default=2, help="Python weekday, Mon=0.")
    parser.add_argument("--contract-size", type=float, default=None,
                        help="Account value of a 1.00 price move per lot "
                             "(default: symbol spec, 1.0 for BTCUSDT, 100 for XAUUSD).")
    parser.add_argument("--volume-min", type=float, default=None,
                        help="Broker minimum lot (default: symbol spec, 0.001 BTCUSDT).")
    parser.add_argument("--volume-step", type=float, default=None,
                        help="Broker lot step (default: symbol spec, 0.001 BTCUSDT).")
    parser.add_argument("--digits", type=int, default=None,
                        help="Price decimals for rounded stops/targets (default: symbol spec).")
    parser.add_argument("--commission-pct", type=float, default=None,
                        help="Commission as a fraction of notional per fill "
                             "(default: 0.0005 for BTCUSDT taker, 0 for XAUUSD).")
    parser.add_argument(
        "--disable-supervisor", action="store_true",
        help="Simulate bracket exits only, without the live Trade Supervisor "
             "(early-exit, breakeven, trailing stop).",
    )
    parser.add_argument("--supervisor-early-exit", type=float, default=0.5,
                        help="Early-exit a loser at this fraction of planned risk (0 disables).")
    parser.add_argument("--supervisor-breakeven-r", type=float, default=1.0,
                        help="Move the stop to breakeven at this R multiple (0 disables).")
    parser.add_argument("--supervisor-min-profit-r", type=float, default=0.5,
                        help="Start trailing only after this R multiple of profit.")
    parser.add_argument("--supervisor-trail-pct", type=float, default=0.005,
                        help="Trail distance as a fraction of price when trail-R is 0.")
    parser.add_argument("--supervisor-trail-r", type=float, default=0.0,
                        help="Trail distance as an R multiple (0 uses trail-pct).")
    parser.add_argument("--events", default="", help="High-impact USD events CSV (news-calendar export).")
    parser.add_argument("--news-before-minutes", type=int, default=15)
    parser.add_argument("--news-after-minutes", type=int, default=30)
    parser.add_argument("--per-year", action="store_true", help="Run each calendar year separately.")
    parser.add_argument("--walk-forward", action="store_true", help="Walk-forward over test years <=2024.")
    parser.add_argument("--wf-test-years", default="2021,2022,2023,2024")
    parser.add_argument("--grid", default="10x30,10x50,20x50",
                        help="fastxslow grid selected on each train window.")
    parser.add_argument("--out", default="", help="Write JSON report here.")
    parser.add_argument("--log", default="", help="Append every variant tried (JSON lines).")
    parser.add_argument("--allow-test-set", action="store_true",
                        help="Permit *_test.csv (Step 5 final evaluation only).")
    return parser.parse_args(argv)


def _log_variant(path: str, record: Dict[str, Any]) -> None:
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\n")


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Run the research harness from CLI arguments."""
    args = _parse_args(argv)
    if "_test.csv" in args.data and not args.allow_test_set:
        print(
            "Refusing to analyse the held-out *_test.csv set. It is reserved "
            "for the single Step-5 final run (--allow-test-set).",
            file=sys.stderr,
        )
        return 2

    bars = load_bars_csv(args.data, symbol=args.symbol.upper())
    if not bars:
        print(f"No bars loaded from {args.data}", file=sys.stderr)
        return 2
    htf_bars = load_bars_csv(args.htf_data, symbol=args.symbol.upper()) if args.htf_data else None
    spec_defaults = symbol_defaults(args.symbol)
    for option, key in (
        ("contract_size", "contract_size"),
        ("volume_min", "volume_min"),
        ("volume_step", "volume_step"),
        ("digits", "digits"),
        ("commission_pct", "commission_pct"),
    ):
        if getattr(args, option) is None:
            setattr(args, option, spec_defaults[key])

    if args.baseline:
        args.fast, args.slow = 10, 30
        args.atr_period = 0
        args.htf = ""
        args.long_only = True
        args.strategy = "ma_cross"
        args.disable_regime_filter = True
        args.disable_supervisor = True

    events = None
    if args.events:
        events = UsdEventCalendar.load(
            args.events,
            before_minutes=args.news_before_minutes,
            after_minutes=args.news_after_minutes,
        )
        if events is None:
            print(f"Could not load events file {args.events}", file=sys.stderr)
            return 2

    common: Dict[str, Any] = dict(
        symbol=args.symbol.upper(),
        capital=args.capital,
        stop_pct=args.stop_pct,
        take_profit_pct=args.take_profit_pct,
        atr_period=args.atr_period,
        atr_stop_multiple=args.atr_stop_multiple,
        atr_take_profit_multiple=args.atr_take_profit_multiple,
        htf_timeframe=args.htf,
        htf_period=args.htf_period,
        allow_short=not args.long_only,
        spread_usd=args.spread_usd,
        slippage_pct=args.slippage_pct,
        commission_per_lot=args.commission_per_lot,
        swap_long=args.swap_long,
        swap_short=args.swap_short,
        swap_rollover_weekday=args.swap_rollover_weekday,
        contract_size=args.contract_size,
        volume_min=args.volume_min,
        volume_step=args.volume_step,
        digits=int(args.digits),
        commission_pct=args.commission_pct,
        timeframe=args.timeframe,
        events=events,
        max_spread_pct=args.max_spread_pct,
        regime_filter_enabled=not args.disable_regime_filter,
        regime_lookback=args.regime_lookback,
        regime_min_efficiency=args.regime_min_efficiency,
        regime_high_volatility_ratio=args.regime_high_volatility_ratio,
        regime_max_atr_pct=args.regime_max_atr_pct,
        strategy_name=args.strategy,
        donchian_period=args.donchian_period,
        donchian_ema_period=args.donchian_ema_period,
        donchian_atr_period=args.donchian_atr_period,
        donchian_stop_atr_multiple=args.donchian_stop_atr_multiple,
        donchian_reward_risk=args.donchian_reward_risk,
        mr_rsi_period=args.mr_rsi_period,
        mr_rsi_oversold=args.mr_rsi_oversold,
        mr_rsi_overbought=args.mr_rsi_overbought,
        mr_bb_period=args.mr_bb_period,
        mr_bb_stddev=args.mr_bb_stddev,
        mr_atr_period=args.mr_atr_period,
        mr_stop_atr_multiple=args.mr_stop_atr_multiple,
        mr_take_profit_atr_multiple=args.mr_take_profit_atr_multiple,
        min_signal_quality=args.min_quality,
        supervisor_config=None if args.disable_supervisor else {
            "early_exit_stop_fraction": args.supervisor_early_exit,
            "breakeven_r": args.supervisor_breakeven_r,
            "min_profit_r": args.supervisor_min_profit_r,
            "trail_pct": args.supervisor_trail_pct,
            "trail_r": args.supervisor_trail_r,
        },
    )

    def _run(slice_bars_, fast, slow, label, warmup_bars_=None):
        report = run_once(
            slice_bars_, fast=fast, slow=slow,
            warmup_bars=warmup_bars_,
            htf_bars=slice_bars(htf_bars) if htf_bars else None,
            **common,
        )
        _log_variant(args.log, {
            "label": label, "strategy": args.strategy,
            "fast": fast, "slow": slow,
            "atr_period": args.atr_period, "htf": args.htf,
            "allow_short": not args.long_only,
            "net_return": report.get("net_return"),
            "sharpe": report.get("sharpe"),
            "trade_count": report.get("trade_count"),
        })
        return report

    output: Dict[str, Any] = {"params": {
        "strategy": args.strategy,
        "fast": args.fast, "slow": args.slow, "atr_period": args.atr_period,
        "htf": args.htf, "allow_short": not args.long_only,
        "capital": args.capital, "spread_usd": args.spread_usd,
        "commission_per_lot": args.commission_per_lot,
        "commission_pct": args.commission_pct,
        "contract_size": args.contract_size,
        "volume_min": args.volume_min,
        "volume_step": args.volume_step,
        "swap_long": args.swap_long, "swap_short": args.swap_short,
        "supervisor": None if args.disable_supervisor else {
            "early_exit_stop_fraction": args.supervisor_early_exit,
            "breakeven_r": args.supervisor_breakeven_r,
            "min_profit_r": args.supervisor_min_profit_r,
            "trail_pct": args.supervisor_trail_pct,
            "trail_r": args.supervisor_trail_r,
        },
    }}

    if args.walk_forward:
        end_2024 = datetime(2025, 1, 1, tzinfo=UTC)
        wf_bars = slice_bars(bars, end=end_2024)
        if not wf_bars:
            print(
                "Walk-forward skipped: the dataset has no bars before 2025-01-01. "
                "This tool reserves 2025+ data as the held-out final-evaluation "
                "window and only walks test years <= 2024 (--wf-test-years). "
                "Export a longer history (e.g. --bars 40000) and pass "
                "--wf-test-years 2022,2023,2024, or rerun without --walk-forward "
                "for a single held-out evaluation.",
                file=sys.stderr,
            )
        grid = []
        for item in args.grid.split(","):
            item = item.strip()
            if not item:
                continue
            f_text, s_text = item.split("x")
            grid.append((int(f_text), int(s_text)))
        folds = []
        # With no pre-2025 bars the loop cannot produce a single fold; the
        # hint above already explains why, so skip the per-year noise.
        requested_years = args.wf_test_years.split(",") if wf_bars else []
        for year_text in requested_years:
            year = int(year_text.strip())
            if year > 2024:
                print(f"Walk-forward test year {year} skipped (>2024).", file=sys.stderr)
                continue
            test_start = datetime(year, 1, 1, tzinfo=UTC)
            test_end = datetime(year + 1, 1, 1, tzinfo=UTC)
            train = slice_bars(wf_bars, end=test_start)
            test = slice_bars(wf_bars, start=test_start, end=test_end)
            if not train or not test:
                print(
                    f"Walk-forward year {year} skipped (no train/test bars).",
                    file=sys.stderr,
                )
                continue
            best = None
            for fast, slow in grid:
                candidate = _run(train, fast, slow, f"train<{year} {fast}x{slow}")
                score = candidate.get("sharpe", 0.0)
                if best is None or score > best[0]:
                    best = (score, fast, slow)
            assert best is not None
            _, fast, slow = best
            # Supply pre-test closed bars as indicator context only. The
            # backtest engine excludes them from fills and performance data.
            warmup_count = max(
                500, args.slow * 4, args.donchian_ema_period * 4,
                args.atr_period * 4, args.donchian_atr_period * 4,
            )
            warmup = slice_bars(wf_bars, end=test_start)[-warmup_count:]
            test_report = _run(
                test, fast, slow, f"test {year} {fast}x{slow}",
                warmup_bars_=warmup,
            )
            test_report.pop("trades", None)
            folds.append({
                "test_year": year, "selected": f"{fast}x{slow}",
                "report": test_report,
            })
            print(
                f"[walk-forward] {year}: selected {fast}x{slow} on train "
                f"-> net {test_report.get('net_return', 0):.2%} "
                f"sharpe {test_report.get('sharpe', 0):.2f} "
                f"trades {test_report.get('trade_count')} "
                f"(buy&hold {test_report.get('buy_and_hold', {}).get('net_return', 0):.2%})"
            )
        output["walk_forward"] = folds
    elif args.per_year:
        years: Dict[int, List[Dict[str, Any]]] = {}
        for bar in bars:
            moment = parse_bar_time(bar.get("timestamp"))
            if moment is not None:
                years.setdefault(moment.year, []).append(bar)
        output["per_year"] = {
            str(year): _run(year_bars, args.fast, args.slow, f"year {year}")
            for year, year_bars in sorted(years.items())
        }
        for year, rep in output["per_year"].items():
            rep.pop("trades", None)
            print(
                f"[{year}] net {rep.get('net_return', 0):.2%} "
                f"sharpe {rep.get('sharpe', 0):.2f} trades {rep.get('trade_count')} "
                f"buy&hold {rep.get('buy_and_hold', {}).get('net_return', 0):.2%}"
            )
    else:
        report = _run(bars, args.fast, args.slow, "single")
        report.pop("trades", None)
        output["report"] = report
        print(
            f"net {report.get('net_return', 0):.2%} "
            f"maxDD {report.get('max_drawdown', 0):.2%} "
            f"sharpe {report.get('sharpe', 0):.2f} "
            f"PF {report.get('profit_factor', 0):.2f} "
            f"trades {report.get('trade_count')} "
            f"avg {report.get('avg_trade_after_costs', 0):.2f} "
            f"exposure {report.get('exposure', 0):.1%} "
            f"buy&hold {report.get('buy_and_hold', {}).get('net_return', 0):.2%}"
        )

    if args.out:
        Path(args.out).write_text(json.dumps(output, indent=2), encoding="utf-8")
        print(f"Wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
