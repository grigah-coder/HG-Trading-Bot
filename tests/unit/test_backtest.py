"""Unit tests for the Phase 9 backtesting engine and metrics."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import pytest

from trading_bot.backtest.engine import (
    BacktestConfig,
    BacktestEngine,
    parse_bar_time,
    periods_per_year_for_timeframe,
)
from trading_bot.backtest.metrics import (
    by_exit_reason_metrics,
    by_regime_metrics,
    cagr,
    daily_performance_metrics,
    daily_pnl,
    expectancy,
    max_drawdown,
    profit_factor,
    returns_from_equity,
    sharpe_ratio,
    sortino_ratio,
    streak_metrics,
    summary_metrics,
    total_return,
    win_rate,
)
from trading_bot.config.settings import Settings
from trading_bot.risk.engine import RiskEngine

# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class FakeStrategy:
    """Emits a buy when the latest close rises above a threshold, sell below."""

    def __init__(self, buy_threshold: float = 100.0, sell_threshold: float = 90.0):
        self.buy_threshold = buy_threshold
        self.sell_threshold = sell_threshold
        self.calls = 0

    def generate_signals(self, bars: Dict[str, List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
        self.calls += 1
        signals: List[Dict[str, Any]] = []
        for symbol, symbol_bars in bars.items():
            if not symbol_bars:
                continue
            close = float(symbol_bars[-1].get("close", 0))
            if close > self.buy_threshold:
                signals.append({
                    "symbol": symbol,
                    "side": "buy",
                    "price": close,
                    "quantity": 10.0,
                    "stop_loss_pct": 0.05,
                    "take_profit_pct": 0.10,
                    "signal_id": f"sig-{symbol}-buy",
                })
            elif close < self.sell_threshold:
                signals.append({
                    "symbol": symbol,
                    "side": "sell",
                    "price": close,
                    "quantity": 10.0,
                    "stop_loss_pct": 0.05,
                    "take_profit_pct": 0.10,
                    "signal_id": f"sig-{symbol}-sell",
                })
        return signals


class FakeRiskEngine:
    """Approves every signal unless the account is 'halted'."""

    def __init__(self, halt: bool = False, resize_qty: Optional[float] = None):
        self.halt = halt
        self.resize_qty = resize_qty
        self.assessed = 0

    def is_halted(self) -> bool:
        return self.halt

    def assess(
        self,
        signal: Dict[str, Any],
        account: Dict[str, Any],
        positions: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        self.assessed += 1
        if self.halt:
            return {"approved": False, "rejection_reason": "halted"}
        qty = self.resize_qty if self.resize_qty is not None else float(
            signal.get("quantity", 10.0)
        )
        price = float(signal.get("price", 0))
        stop_pct = float(signal.get("stop_loss_pct", 0.02))
        take_pct = float(signal.get("take_profit_pct", 0.04))
        side = str(signal.get("side", "buy"))
        if side == "buy":
            stop_price = price * (1 - stop_pct)
            limit_price = price * (1 + take_pct)
        else:
            stop_price = price * (1 + stop_pct)
            limit_price = price * (1 - take_pct)
        return {
            "approved": True,
            "qty": qty,
            "stop_price": round(stop_price, 4),
            "limit_price": round(limit_price, 4),
            "reason": "approved",
        }


# ---------------------------------------------------------------------------
# Bar helpers
# ---------------------------------------------------------------------------


def _bar(close: float, high: float, low: float, open_price: float,
         index: int) -> Dict[str, Any]:
    ts = (datetime(2024, 1, 1, tzinfo=timezone.utc)
          + timedelta(minutes=5 * index)).isoformat()
    return {
        "timestamp": ts,
        "open": open_price,
        "high": high,
        "low": low,
        "close": close,
        "volume": 1000.0,
        "symbol": "AAPL",
        "timeframe": "5 minutes",
    }


def _trending_bars(n: int, start: float = 90.0, step: float = 2.0) -> List[Dict[str, Any]]:
    """Bars that trend upward so the strategy buys near the end."""
    bars = []
    for i in range(n):
        c = start + step * i
        bars.append(_bar(c, c + 1, c - 1, c, i))
    return bars


# ---------------------------------------------------------------------------
# Metrics tests
# ---------------------------------------------------------------------------


class TestReturns:
    def test_returns_from_equity(self):
        eq = [100.0, 110.0, 121.0]
        rets = returns_from_equity(eq)
        assert len(rets) == 2
        assert rets[0] == pytest.approx(0.1)
        assert rets[1] == pytest.approx(0.1)

    def test_returns_single_point(self):
        assert returns_from_equity([100.0]) == []


class TestTotalReturnCAGR:
    def test_total_return(self):
        assert total_return([100.0, 150.0]) == pytest.approx(0.5)
        assert total_return([100.0]) == 0.0

    def test_cagr(self):
        # 100 -> 200 over 2 years (504 bars at 252/year)
        eq = [100.0] + [100.0] * 503 + [200.0]
        c = cagr(eq, periods_per_year=252.0)
        assert c == pytest.approx(2 ** 0.5 - 1, abs=1e-6)


class TestMaxDrawdown:
    def test_mdd(self):
        eq = [100.0, 120.0, 90.0, 110.0, 80.0]
        # peak 120, trough 80 -> dd = 40/120 = 0.3333
        assert max_drawdown(eq) == pytest.approx(40.0 / 120.0)

    def test_mdd_no_drawdown(self):
        assert max_drawdown([100.0, 110.0, 120.0]) == 0.0


class TestSharpeSortino:
    def test_sharpe_positive(self):
        rets = [0.01, -0.005, 0.02, -0.001, 0.015] * 20
        assert sharpe_ratio(rets) > 0

    def test_sharpe_zero_vol(self):
        assert sharpe_ratio([0.01] * 100) == 0.0

    def test_sortino(self):
        rets = [0.01, -0.005, 0.02, -0.001, 0.015]
        s = sortino_ratio(rets)
        assert s >= 0


class TestTradeMetrics:
    def test_win_rate(self):
        trades = [
            {"realized_pl": 10.0}, {"realized_pl": -5.0},
            {"realized_pl": 20.0}, {"realized_pl": 0.0},
        ]
        assert win_rate(trades) == pytest.approx(0.5)

    def test_profit_factor(self):
        trades = [
            {"realized_pl": 10.0}, {"realized_pl": 20.0},
            {"realized_pl": -5.0}, {"realized_pl": -5.0},
        ]
        assert profit_factor(trades) == pytest.approx(30.0 / 10.0)

    def test_profit_factor_no_loss(self):
        trades = [{"realized_pl": 10.0}, {"realized_pl": 5.0}]
        assert profit_factor(trades) == float("inf")

    def test_expectancy(self):
        trades = [{"realized_pl": 10.0}, {"realized_pl": -10.0}, {"realized_pl": 0.0}]
        assert expectancy(trades) == pytest.approx(0.0)

    def test_summary_metrics(self):
        eq = [100.0, 110.0, 105.0, 120.0]
        trades = [{"realized_pl": 10.0}, {"realized_pl": -5.0}]
        m = summary_metrics(eq, trades)
        for key in ("total_return", "cagr", "max_drawdown", "sharpe", "sortino",
                    "calmar", "win_rate", "expectancy", "profit_factor", "trade_count"):
            assert key in m
        assert m["trade_count"] == 2.0


# ---------------------------------------------------------------------------
# Engine tests
# ---------------------------------------------------------------------------


class TestBacktestEngine:
    def test_no_bars_returns_empty(self):
        engine = BacktestEngine()
        result = engine.run({}, FakeStrategy(), FakeRiskEngine())
        assert result.equity_curve == []
        assert result.trades == []
        # With no data, all metrics are zeroed.
        assert result.metrics["total_return"] == 0.0
        assert result.metrics["max_drawdown"] == 0.0
        assert result.metrics["sharpe"] == 0.0

    def test_uptrend_buy_then_take_profit(self):
        # Strong uptrend: price crosses buy threshold, then keeps rising to hit TP.
        bars = {"AAPL": _trending_bars(40, start=90.0, step=3.0)}
        strategy = FakeStrategy(buy_threshold=100.0, sell_threshold=90.0)
        risk = FakeRiskEngine()
        engine = BacktestEngine(BacktestConfig(initial_capital=10000.0))
        result = engine.run(bars, strategy, risk)

        assert result.signals_generated >= 1
        assert result.signals_approved >= 1
        assert result.final_equity > 0
        assert "sharpe" in result.metrics
        assert result.metrics["trade_count"] >= 0

    def test_flat_no_signal(self):
        # Price never crosses thresholds -> no trades.
        bars = {"AAPL": [_bar(95.0, 96.0, 94.0, 95.0, i) for i in range(20)]}
        strategy = FakeStrategy(buy_threshold=100.0, sell_threshold=90.0)
        risk = FakeRiskEngine()
        engine = BacktestEngine()
        result = engine.run(bars, strategy, risk)
        assert result.signals_generated == 0
        assert result.metrics["trade_count"] == 0

    def test_halted_rejects_all(self):
        bars = {"AAPL": _trending_bars(30, start=90.0, step=3.0)}
        strategy = FakeStrategy(buy_threshold=100.0)
        risk = FakeRiskEngine(halt=True)
        engine = BacktestEngine()
        result = engine.run(bars, strategy, risk)
        assert result.signals_approved == 0
        assert result.signals_rejected >= 1

    def test_resize_qty_applied(self):
        bars = {"AAPL": _trending_bars(30, start=90.0, step=3.0)}
        strategy = FakeStrategy(buy_threshold=100.0)
        risk = FakeRiskEngine(resize_qty=2.0)
        engine = BacktestEngine(BacktestConfig(initial_capital=10000.0))
        result = engine.run(bars, strategy, risk)
        if result.trades:
            assert result.trades[0].quantity == pytest.approx(2.0)

    def test_deterministic(self):
        bars = {"AAPL": _trending_bars(30, start=90.0, step=3.0)}
        r1 = BacktestEngine().run(bars, FakeStrategy(100.0), FakeRiskEngine())
        r2 = BacktestEngine().run(bars, FakeStrategy(100.0), FakeRiskEngine())
        assert r1.total_return == r2.total_return
        assert r1.metrics == r2.metrics

    def test_stop_loss_triggers(self):
        # Price rises above buy threshold then drops sharply below stop.
        bars = {
            "AAPL": [
                _bar(90, 91, 89, 90, 0),
                _bar(101, 102, 100, 101, 1),  # crosses buy threshold
                _bar(94, 95, 93, 94, 2),      # below stop (101*0.95=95.95... actually 95.95)
            ]
        }
        # stop = 101 * 0.95 = 95.95; bar 2 low=93 <= 95.95 -> stop triggers
        strategy = FakeStrategy(buy_threshold=100.0)
        risk = FakeRiskEngine()
        engine = BacktestEngine(BacktestConfig(initial_capital=10000.0))
        result = engine.run(bars, strategy, risk)
        assert result.orders_filled >= 1
        # At least the entry filled; the stop should exit with a loss.
        assert result.metrics["trade_count"] >= 1 or result.trades

    def test_config_costs_reduce_return(self):
        bars = {"AAPL": _trending_bars(30, start=90.0, step=3.0)}
        strategy = FakeStrategy(buy_threshold=100.0)
        risk = FakeRiskEngine()
        free = BacktestEngine(BacktestConfig(initial_capital=10000.0)).run(
            bars, strategy, risk
        )
        costly = BacktestEngine(
            BacktestConfig(initial_capital=10000.0, commission_per_trade=1.0)
        ).run(bars, strategy, risk)
        # With costs, final equity should not be higher (usually lower or equal).
        assert costly.final_equity <= free.final_equity + 1e-6


# ---------------------------------------------------------------------------
# Backtest correctness regressions
# ---------------------------------------------------------------------------


class ScriptedStrategy:
    """Emit fixed signals on selected history lengths (bar indexes)."""

    def __init__(self, signals_by_index: Dict[int, List[Dict[str, Any]]]):
        """Store the signal script keyed by history length."""
        self.signals_by_index = signals_by_index

    def generate_signals(
        self, bars: Dict[str, List[Dict[str, Any]]]
    ) -> List[Dict[str, Any]]:
        """Return the signals scripted for each symbol's current history."""
        out: List[Dict[str, Any]] = []
        for symbol, symbol_bars in bars.items():
            for signal in self.signals_by_index.get(len(symbol_bars), []):
                if signal.get("symbol") in (None, symbol):
                    out.append(dict(signal))
        return out


class PassThroughRisk:
    """Approve every signal and honour explicit qty/stop/limit fields."""

    def __init__(
        self,
        decisions: Optional[Dict[str, Dict[str, Any]]] = None,
        reject_ids: Optional[List[str]] = None,
    ):
        """Configure per-signal overrides and rejected signal ids."""
        self.decisions = decisions or {}
        self.reject_ids = set(reject_ids or [])
        self.assessed = 0

    def is_halted(self) -> bool:
        """Never halted, so every signal is assessed."""
        return False

    def assess(
        self,
        signal: Dict[str, Any],
        account: Dict[str, Any],
        positions: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Approve the signal with its own qty/stop/limit or an override."""
        self.assessed += 1
        signal_id = signal.get("signal_id")
        if signal_id in self.reject_ids:
            return {"approved": False, "reason": "rejected"}
        decision = {
            "approved": True,
            "qty": float(signal.get("quantity", 1.0)),
            "stop_price": signal.get("stop_price"),
            "limit_price": signal.get("limit_price"),
        }
        decision.update(self.decisions.get(signal_id, {}))
        return decision


def _signal(
    symbol: str = "AAPL",
    side: str = "buy",
    quantity: float = 10.0,
    price: float = 100.0,
    stop_price: Optional[float] = None,
    limit_price: Optional[float] = None,
) -> Dict[str, Any]:
    return {
        "symbol": symbol,
        "side": side,
        "price": price,
        "quantity": quantity,
        "stop_loss_pct": 0.01,
        "take_profit_pct": 0.04,
        "stop_price": stop_price,
        "limit_price": limit_price,
        "signal_id": f"sig-{symbol}-{side}",
    }


def _tbar(
    symbol: str, close: float, high: float, low: float, open_price: float,
    index: int,
) -> Dict[str, Any]:
    ts = (datetime(2024, 1, 1, tzinfo=timezone.utc)
          + timedelta(minutes=5 * index)).isoformat()
    return {
        "timestamp": ts,
        "open": open_price,
        "high": high,
        "low": low,
        "close": close,
        "volume": 1000.0,
        "symbol": symbol,
        "timeframe": "5 minutes",
    }


def _single_symbol_outcome(
    third_bar: Dict[str, Any],
    stop_price: float,
    limit_price: float,
) -> Any:
    """Buy on bar 1, then evaluate a scripted third bar."""
    bars = {"AAPL": [
        _tbar("AAPL", 100, 101, 99.5, 100, 0),
        _tbar("AAPL", 100, 101, 99.5, 100, 1),
        third_bar,
    ]}
    strategy = ScriptedStrategy({
        1: [_signal(stop_price=stop_price, limit_price=limit_price)],
    })
    engine = BacktestEngine(BacktestConfig(
        initial_capital=100_000.0,
        commission_per_trade=0.0,
        slippage_pct=0.0,
        spread_pct=0.0,
    ))
    return engine.run(bars, strategy, PassThroughRisk())


def test_gap_through_stop_fills_at_the_open():
    """A bar gapping below the stop fills at the open, not the stop price."""
    result = _single_symbol_outcome(
        _tbar("AAPL", 91, 95, 88, 90, 2), stop_price=99.0,
        limit_price=120.0,
    )
    assert len(result.trades) == 1
    trade = result.trades[0]
    assert trade.exit_reason == "stop_loss"
    assert trade.exit_price == pytest.approx(90.0)


def test_stop_wins_when_stop_and_target_hit_in_the_same_bar():
    """Both protective levels touched -> conservative stop-first fill."""
    result = _single_symbol_outcome(
        _tbar("AAPL", 102, 106, 98, 100, 2), stop_price=99.0,
        limit_price=105.0,
    )
    assert len(result.trades) == 1
    trade = result.trades[0]
    assert trade.exit_reason == "stop_loss"
    assert trade.exit_price == pytest.approx(99.0)


def test_take_profit_fills_at_the_target_price():
    """A target touched intraday fills at the target, not the bar high."""
    result = _single_symbol_outcome(
        _tbar("AAPL", 108, 110, 100, 101, 2), stop_price=90.0,
        limit_price=105.0,
    )
    assert len(result.trades) == 1
    trade = result.trades[0]
    assert trade.exit_reason == "take_profit"
    assert trade.exit_price == pytest.approx(105.0)


def test_gap_through_target_fills_at_the_open():
    """A bar gapping above the target fills at the open."""
    result = _single_symbol_outcome(
        _tbar("AAPL", 112, 115, 108, 110, 2), stop_price=90.0,
        limit_price=105.0,
    )
    assert len(result.trades) == 1
    trade = result.trades[0]
    assert trade.exit_reason == "take_profit"
    assert trade.exit_price == pytest.approx(110.0)


def test_sell_signal_never_opens_a_short():
    """Long-only baseline (allow_short=False): a sell flat is a no-op."""
    bars = {"AAPL": [
        _tbar("AAPL", 100, 101, 99, 100, index) for index in range(3)
    ]}
    strategy = ScriptedStrategy({1: [_signal(side="sell")]})
    engine = BacktestEngine(BacktestConfig(
        initial_capital=10_000.0, allow_short=False,
    ))
    result = engine.run(bars, strategy, PassThroughRisk())

    assert result.orders_submitted == 0
    assert result.orders_filled == 0
    assert result.trades == []
    assert result.final_equity == pytest.approx(10_000.0)


def test_sell_signal_closes_an_existing_long():
    """A sell signal exits a held long at the next bar open (with costs)."""
    bars = {"AAPL": [
        _tbar("AAPL", 100, 101, 99, 100, 0),
        _tbar("AAPL", 100, 101, 99, 100, 1),
        _tbar("AAPL", 110, 111, 109, 110, 2),
    ]}
    strategy = ScriptedStrategy({
        1: [_signal(stop_price=50.0, limit_price=200.0)],
        2: [_signal(side="sell")],
    })
    engine = BacktestEngine(BacktestConfig(
        initial_capital=100_000.0,
        slippage_pct=0.0005,
        spread_pct=0.0002,
        allow_short=False,
    ))
    result = engine.run(bars, strategy, PassThroughRisk())

    assert len(result.trades) == 1
    trade = result.trades[0]
    assert trade.exit_reason == "sell_signal"
    assert trade.exit_price == pytest.approx(
        110.0 * (1 - 0.0005) * (1 - 0.0002)
    )
    assert trade.side == "buy"


def test_each_order_uses_its_own_risk_decision():
    """Two approved signals must not share the last decision's qty."""
    prices = [_tbar("AAPL", 100, 101, 99, 100, i) for i in range(3)]
    other = [_tbar("MSFT", 100, 101, 99, 100, i) for i in range(3)]
    bars = {"AAPL": prices, "MSFT": other}
    strategy = ScriptedStrategy({
        1: [
            _signal("AAPL", quantity=10.0),
            _signal("MSFT", quantity=10.0),
        ],
    })
    risk = PassThroughRisk(decisions={
        "sig-AAPL-buy": {"qty": 2.0},
        "sig-MSFT-buy": {"qty": 7.0},
    })
    result = BacktestEngine(BacktestConfig(
        initial_capital=100_000.0, periods_per_year=252.0,
    )).run(bars, strategy, risk)

    quantities = sorted(trade.quantity for trade in result.trades)
    assert quantities == [2.0, 7.0]


def test_exit_bar_belongs_to_the_exited_symbol():
    """Closing one symbol must not stamp another symbol's bar on the trade."""
    bars = {
        "AAPL": [
            _tbar("AAPL", 100, 101, 99.5, 100, 0),
            _tbar("AAPL", 100, 101, 99.5, 100, 1),
            _tbar("AAPL", 91, 95, 88, 90, 2),
        ],
        "MSFT": [
            _tbar("MSFT", 100, 101, 99, 100, 0),
            _tbar("MSFT", 100, 101, 99, 100, 1),
            _tbar("MSFT", 100, 101, 99, 100, 2),
        ],
    }
    strategy = ScriptedStrategy({
        1: [
            _signal("AAPL", stop_price=99.0, limit_price=200.0),
            _signal("MSFT", stop_price=50.0, limit_price=200.0),
        ],
    })
    result = BacktestEngine(BacktestConfig(
        initial_capital=100_000.0, periods_per_year=252.0,
    )).run(bars, strategy, PassThroughRisk())

    aapl_trades = [t for t in result.trades if t.symbol == "AAPL"]
    assert aapl_trades
    assert aapl_trades[0].exit_reason == "stop_loss"
    assert aapl_trades[0].exit_bar["symbol"] == "AAPL"
    assert aapl_trades[0].exit_bar["low"] == pytest.approx(88.0)


class TestPeriodsPerYear:
    """Annualisation periods derived from bar timeframe."""

    def test_timeframe_derivation(self):
        """Intraday timeframes map to session bars per year."""
        assert periods_per_year_for_timeframe("5 minutes") == pytest.approx(
            78 * 252
        )
        assert periods_per_year_for_timeframe("1 hour") == pytest.approx(
            6.5 * 252
        )
        assert periods_per_year_for_timeframe("1 day") == pytest.approx(252.0)
        assert periods_per_year_for_timeframe("1 week") == pytest.approx(52.0)
        assert periods_per_year_for_timeframe("bogus") == pytest.approx(252.0)

    def test_config_override(self):
        """An explicit config value beats timeframe derivation."""
        result = BacktestEngine(
            BacktestConfig(periods_per_year=100.0)
        ).run({}, FakeStrategy(), FakeRiskEngine())
        assert result.periods_per_year == pytest.approx(100.0)

    def test_settings_timeframe_is_used(self):
        """The configured indicator timeframe drives the default."""
        settings = Settings(
            binance_api_key="key",
            binance_api_secret="secret",
            binance_testnet=True,
            risk_state_file="",
            indicator_timeframe="5 minutes",
        )
        result = BacktestEngine(settings=settings).run(
            {}, FakeStrategy(), FakeRiskEngine()
        )
        assert result.periods_per_year == pytest.approx(78 * 252)


def test_supervisor_tightened_trailing_stop_exits_intrabar():
    """A supervisor stop tightened at a close acts intrabar from the next bar."""
    from trading_bot.supervisor.trade_supervisor import TradeSupervisor

    bars = {
        "AAPL": [
            _bar(90.0, 91.0, 89.0, 90.0, 0),
            _bar(101.0, 102.0, 100.0, 101.0, 1),  # buy signal at this close
            # Entry fills at 102.0; rally to 110 sets breakeven + trail stop
            # at 109.45 (110 - 0.5% trail) at the close.
            _bar(110.0, 110.5, 101.5, 102.0, 2),
            # Wick below 109.45 but closes above it: the exchange-side stop
            # (mirrored from the supervisor) must still fire.
            _bar(109.8, 110.2, 108.0, 110.0, 3),
            _bar(109.8, 110.2, 108.0, 109.8, 4),
        ]
    }
    supervisor = TradeSupervisor(
        early_exit_stop_fraction=0.0, breakeven_r=1.0, min_profit_r=0.5,
        trail_pct=0.005, trail_r=0.0, state_file="",
    )
    engine = BacktestEngine(BacktestConfig(
        initial_capital=10000.0, spread_usd=0.0, slippage_pct=0.0,
        commission_pct=0.0,
    ))
    result = engine.run(
        bars, FakeStrategy(buy_threshold=100.0), FakeRiskEngine(),
        supervisor=supervisor,
    )
    assert result.trades
    first = result.trades[0]
    assert first.exit_reason == "supervisor_trailing_stop"
    assert first.exit_index == 3
    assert first.exit_price == pytest.approx(109.45)


def test_supervisor_early_exit_closes_losing_trade_at_bar_close():
    from trading_bot.supervisor.trade_supervisor import TradeSupervisor

    bars = {
        "AAPL": [
            _bar(90.0, 91.0, 89.0, 90.0, 0),
            _bar(101.0, 102.0, 100.0, 101.0, 1),
            # Entry at 102; close 98 is ~0.66R of the 6.05 risk, past the
            # configured 0.5R early exit, while the 95.95 hard stop is intact.
            _bar(98.0, 102.0, 97.5, 102.0, 2),
            _bar(99.0, 100.0, 98.0, 99.0, 3),
        ]
    }
    supervisor = TradeSupervisor(
        early_exit_stop_fraction=0.5, breakeven_r=0.0, min_profit_r=99.0,
        trail_pct=0.0, state_file="",
    )
    engine = BacktestEngine(BacktestConfig(
        initial_capital=10000.0, spread_usd=0.0, slippage_pct=0.0,
        commission_pct=0.0,
    ))
    result = engine.run(
        bars, FakeStrategy(buy_threshold=100.0), FakeRiskEngine(),
        supervisor=supervisor,
    )
    assert result.trades
    first = result.trades[0]
    assert first.exit_reason == "supervisor_early_exit"
    assert first.exit_index == 2
    assert first.exit_price == pytest.approx(98.0)


def test_supervisor_uses_planned_entry_stop_not_default():
    from trading_bot.supervisor.trade_supervisor import TradeSupervisor

    class RecordingSupervisor(TradeSupervisor):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.registered_stops = {}

        def _register(self, symbol, position):
            tracked = super()._register(symbol, position)
            if tracked is not None:
                self.registered_stops[symbol] = tracked.initial_stop
            return tracked

    bars = {
        "AAPL": [
            _bar(90.0, 91.0, 89.0, 90.0, 0),
            _bar(101.0, 102.0, 100.0, 101.0, 1),
            _bar(101.0, 102.0, 100.0, 101.0, 2),
        ]
    }
    supervisor = RecordingSupervisor(
        early_exit_stop_fraction=0.0, breakeven_r=0.0, min_profit_r=99.0,
        trail_pct=0.0, state_file="", default_stop_pct=0.5,
    )
    engine = BacktestEngine(BacktestConfig(
        initial_capital=10000.0, spread_usd=0.0, slippage_pct=0.0,
        commission_pct=0.0,
    ))
    engine.run(
        bars, FakeStrategy(buy_threshold=100.0), FakeRiskEngine(),
        supervisor=supervisor,
    )
    # The planned 5% stop (101 * 0.95) was used, not the 50% fallback. The
    # end-of-data force-close then drops the tracked position.
    assert supervisor.registered_stops["AAPL"] == pytest.approx(95.95)
    assert supervisor.tracked_count == 0


def test_backtest_flip_is_sized_after_the_realized_loss():
    """The new side of a flip sees the loss of the position it replaces."""

    class BudgetRisk(PassThroughRisk):
        lost = 0.0

        def record_loss(self, usd, **_kwargs):
            self.lost += usd

        def assess(self, signal, account, positions):
            decision = super().assess(signal, account, positions)
            decision["qty"] = 4.0 if self.lost else 10.0
            return decision

    bars = {"AAPL": [
        _tbar("AAPL", 100, 101, 99, 100, 0),
        _tbar("AAPL", 100, 101, 99, 100, 1),
        _tbar("AAPL", 95, 96, 94, 95, 2),
        _tbar("AAPL", 95, 96, 94, 95, 3),
        _tbar("AAPL", 95, 96, 94, 95, 4),
    ]}
    strategy = ScriptedStrategy({1: [_signal()], 3: [_signal(side="sell")]})
    result = BacktestEngine(BacktestConfig(slippage_pct=0.0, spread_pct=0.0)).run(
        bars, strategy, BudgetRisk(),
    )
    assert [(t.side, t.quantity) for t in result.trades] == [("buy", 10.0), ("sell", 4.0)]


def test_exit_only_signal_closes_but_never_opens():
    bars = {"AAPL": [_tbar("AAPL", 100, 101, 99, 100, i) for i in range(5)]}
    strategy = ScriptedStrategy({
        1: [_signal()], 2: [{**_signal(side="sell"), "exit_only": True}],
        4: [{**_signal(), "exit_only": True}],
    })
    result = BacktestEngine().run(bars, strategy, PassThroughRisk())
    assert [t.side for t in result.trades] == ["buy"]
    assert result.trades[0].exit_reason == "sell_signal"


def test_backtest_allows_sunday_evening_entries_like_the_live_bot():
    engine = BacktestEngine(settings=Settings(risk_state_file=""))
    for stamp, blocked in (
        ("2026-12-13T22:30:00+00:00", True),   # Sunday 17:30 New York
        ("2026-12-13T23:30:00+00:00", False),  # Sunday 18:30 New York
        ("2026-12-12T15:00:00+00:00", True),   # Saturday
    ):
        assert engine._entry_filter_blocks({"timestamp": stamp, "close": 3600.0}) is blocked


@pytest.mark.parametrize(
    ("epoch", "expected"),
    [
        (1_766_620_800, "2025-12-25T00:00:00+00:00"),
        (1_766_620_800_000, "2025-12-25T00:00:00+00:00"),
        (1_766_620_800_000_000, "2025-12-25T00:00:00+00:00"),
        (1_766_620_800_000_000_000, "2025-12-25T00:00:00+00:00"),
    ],
)
def test_parse_bar_time_accepts_epoch_units(epoch, expected):
    assert parse_bar_time(epoch) == datetime.fromisoformat(expected)


@pytest.mark.parametrize(
    "stamp, expected",
    [
        ("1766620800000", "2025-12-25T00:00:00+00:00"),
        (" 1766620800000 ", "2025-12-25T00:00:00+00:00"),
    ],
)
def test_parse_bar_time_accepts_numeric_epoch_strings(stamp, expected):
    """JSON/CSV rows carry epochs as strings; they must parse too."""
    assert parse_bar_time(stamp) == datetime.fromisoformat(expected)


def test_parse_bar_time_keeps_fractional_epoch_precision():
    parsed = parse_bar_time("1766620800000.5")
    assert parsed is not None
    assert parsed.date().isoformat() == "2025-12-25"
    assert parsed.microsecond == 500


def test_parse_bar_time_still_rejects_non_date_strings():
    assert parse_bar_time("not-a-date") is None
    assert parse_bar_time("") is None


@pytest.mark.parametrize("epoch", [float("nan"), float("inf"), 1e30, -1e30])
def test_parse_bar_time_rejects_invalid_numeric_epochs(epoch):
    assert parse_bar_time(epoch) is None



def test_summary_metrics_reports_trade_quality_and_holding_periods():
    """Trade diagnostics expose wins, losses, break-evens and duration."""
    trades = [
        {"realized_pl": 30.0, "entry_index": 2, "exit_index": 5},
        {"realized_pl": -10.0, "entry_index": 6, "exit_index": 8},
        {"realized_pl": 0.0, "entry_index": 9, "exit_index": 10},
    ]
    metrics = summary_metrics([100.0, 110.0, 105.0], trades)

    assert metrics["gross_profit"] == pytest.approx(30.0)
    assert metrics["gross_loss"] == pytest.approx(10.0)
    assert metrics["average_win"] == pytest.approx(30.0)
    assert metrics["average_loss"] == pytest.approx(-10.0)
    assert metrics["largest_win"] == pytest.approx(30.0)
    assert metrics["largest_loss"] == pytest.approx(-10.0)
    assert metrics["breakeven_count"] == 1.0
    assert metrics["average_holding_bars"] == pytest.approx(2.0)
    assert metrics["trade_count"] == 3.0


# ---------------------------------------------------------------------------
# Daily performance rules inside the backtest (real risk engine, simulated time)
# ---------------------------------------------------------------------------

def _oscillating_bars(n: int) -> List[Dict[str, Any]]:
    """Repeating 4-bar cycles: buy signal -> fill -> take-profit -> signal."""
    bars: List[Dict[str, Any]] = []
    for i in range(n):
        phase = i % 4
        if phase in (0, 3):
            bars.append(_bar(101.0, 102.0, 100.0, 101.0, i))
        elif phase == 1:
            bars.append(_bar(100.0, 100.5, 99.0, 100.0, i))
        else:
            bars.append(_bar(106.0, 112.0, 99.5, 100.0, i))
    return bars


def _loss_cycle_bars(cycles: int) -> List[Dict[str, Any]]:
    """Repeating 4-bar cycles: buy signal -> fill -> stop-out -> recovery."""
    bars: List[Dict[str, Any]] = []
    for i in range(cycles * 4):
        phase = i % 4
        if phase == 0:
            bars.append(_bar(101.0, 102.0, 100.0, 101.0, i))
        elif phase == 1:
            bars.append(_bar(100.0, 101.0, 99.0, 100.0, i))
        elif phase == 2:
            bars.append(_bar(92.0, 99.5, 91.0, 99.0, i))
        else:
            bars.append(_bar(101.0, 101.5, 92.5, 93.0, i))
    return bars


def test_profit_target_stops_new_entries_after_a_winning_trade():
    settings = Settings(
        risk_state_file="",
        daily_profit_target_enabled=True,
        daily_profit_target_usd=25.0,
        daily_loss_limit_pct=0.0,
        stop_loss_max_pct=0.10,  # the fake strategy uses a 5% synthetic stop
    )
    bars = {"AAPL": _trending_bars(40, start=90.0, step=3.0)}
    result = BacktestEngine(BacktestConfig(initial_capital=10000.0)).run(
        bars, FakeStrategy(buy_threshold=100.0), RiskEngine(settings),
    )

    assert result.trades, "the first trade should have completed"
    assert result.trades[0].realised_pl > 0
    assert result.entries_blocked_by_daily_rules >= 1
    assert result.metrics["trade_count"] == 1  # no re-entry after the target


def test_max_trades_per_day_caps_backtest_entries():
    settings = Settings(
        risk_state_file="",
        max_trades_per_day=1,
        daily_loss_limit_pct=0.0,
        stop_loss_max_pct=0.10,  # the fake strategy uses a 5% synthetic stop
    )
    bars = {"AAPL": _oscillating_bars(18)}  # six cycles, one market day
    result = BacktestEngine(BacktestConfig(initial_capital=10000.0)).run(
        bars, FakeStrategy(buy_threshold=100.0), RiskEngine(settings),
    )

    assert result.trades, "the first entry should have filled"
    assert result.entries_blocked_by_daily_rules >= 1
    assert result.metrics["trade_count"] == 1


def test_consecutive_loss_cooldown_blocks_backtest_entries():
    settings = Settings(
        risk_state_file="",
        max_consecutive_losses=1,
        # Longer than the 5-minute bar series so the pause covers it all.
        consecutive_loss_cooldown_minutes=600,
        daily_loss_limit_pct=0.0,
        stop_loss_max_pct=0.10,  # the fake strategy uses a 5% synthetic stop
    )
    bars = {"AAPL": _loss_cycle_bars(5)}
    result = BacktestEngine(BacktestConfig(initial_capital=10000.0)).run(
        bars, FakeStrategy(buy_threshold=100.0), RiskEngine(settings),
    )

    assert result.trades, "the first entry should have filled"
    assert result.trades[0].realised_pl < 0
    assert result.entries_blocked_by_daily_rules >= 1
    assert result.metrics["trade_count"] == 1  # cooldown blocks the re-entry


def test_daily_rules_disabled_republishes_baseline_behavior():
    """With every daily rule off, the oscillating series trades repeatedly."""
    settings = Settings(
        risk_state_file="",
        daily_loss_limit_pct=0.0,
        stop_loss_max_pct=0.10,  # the fake strategy uses a 5% synthetic stop
    )
    bars = {"AAPL": _oscillating_bars(24)}  # six full cycles
    result = BacktestEngine(BacktestConfig(initial_capital=10000.0)).run(
        bars, FakeStrategy(buy_threshold=100.0), RiskEngine(settings),
    )

    assert result.entries_blocked_by_daily_rules == 0
    assert result.metrics["trade_count"] >= 2


# ---------------------------------------------------------------------------
# Daily performance metrics, streaks, and attribution
# ---------------------------------------------------------------------------

def _trade_dict(pnl: float, exit_time: str, **overrides) -> Dict[str, Any]:
    trade: Dict[str, Any] = {
        "realized_pl": pnl,
        "exit_time": exit_time,
        "exit_reason": "stop_loss",
        "regime_state": "TREND",
    }
    trade.update(overrides)
    return trade


class TestDailyPerformanceMetrics:
    def test_daily_pnl_groups_by_exit_day(self):
        trades = [
            _trade_dict(10.0, "2026-12-21T15:00:00+00:00"),
            _trade_dict(-4.0, "2026-12-21T18:00:00+00:00"),
            _trade_dict(6.0, "2026-12-22T10:00:00+00:00"),
        ]
        by_day = daily_pnl(trades)
        assert by_day == {
            "2026-12-21": pytest.approx(6.0),
            "2026-12-22": pytest.approx(6.0),
        }

    def test_daily_metrics_counts_profitable_and_losing_days(self):
        trades = [
            # 2026-12-21 nets to -4: a losing day (10 - 8 - 6).
            _trade_dict(10.0, "2026-12-21T15:00:00+00:00"),
            _trade_dict(-8.0, "2026-12-21T18:00:00+0000"),
            _trade_dict(-6.0, "2026-12-21T18:00:00+00:00"),
            _trade_dict(6.0, "2026-12-22T10:00:00+00:00"),
            _trade_dict(6.0, "2026-12-23T10:00:00+00:00"),
            _trade_dict(0.0, "2026-12-24T10:00:00+00:00"),
        ]
        m = daily_performance_metrics(trades)
        assert m["daily_days"] == 4
        assert m["daily_profitable_days"] == 2
        assert m["daily_losing_days"] == 1
        assert m["daily_flat_days"] == 1
        assert m["daily_profitable_day_pct"] == pytest.approx(0.5)
        assert m["daily_losing_day_pct"] == pytest.approx(0.25)
        assert m["daily_avg_pnl"] == pytest.approx(2.0)
        assert m["daily_best_pnl"] == pytest.approx(6.0)
        assert m["daily_worst_pnl"] == pytest.approx(-4.0)
        assert m["daily_max_loss"] == pytest.approx(4.0)
        assert m["daily_trades_per_day"] == pytest.approx(1.5)

    def test_daily_metrics_without_timestamps_is_zeroed(self):
        m = daily_performance_metrics([{"realized_pl": 5.0}])
        assert m["daily_days"] == 0
        assert m["daily_profitable_day_pct"] == 0.0

    def test_daily_metrics_accept_epoch_millisecond_timestamps(self):
        """Regression: Binance bars carry epoch-ms timestamps.

        A run once reported losing_days=1 out of 82 trades because
        epoch strings were silently unparseable; every trade must count.
        """
        trades = [
            _trade_dict(30.0, "1795254600000"),
            _trade_dict(-50.0, "1795276200000"),  # same UTC day, later
            _trade_dict(5.0, "1795341000000"),  # the next UTC day
        ]
        m = daily_performance_metrics(trades)
        assert m["daily_days"] == 2
        assert m["daily_profitable_days"] == 1
        assert m["daily_losing_days"] == 1
        assert m["daily_trades_per_day"] == pytest.approx(1.5)

    def test_daily_metrics_accept_epoch_in_exit_bar(self):
        trades = [_trade_dict(-8.0, "", exit_bar={"timestamp": 1795254600000})]
        m = daily_performance_metrics(trades)
        assert m["daily_days"] == 1
        assert m["daily_max_loss"] == pytest.approx(8.0)

    def test_streak_metrics(self):
        trades = [
            _trade_dict(5.0, "2026-12-21T15:00:00+00:00"),
            _trade_dict(5.0, "2026-12-21T16:00:00+00:00"),
            _trade_dict(-3.0, "2026-12-21T17:00:00+00:00"),
            _trade_dict(-3.0, "2026-12-21T18:00:00+00:00"),
            _trade_dict(-3.0, "2026-12-21T19:00:00+00:00"),
            _trade_dict(2.0, "2026-12-21T20:00:00+00:00"),
        ]
        s = streak_metrics(trades)
        assert s["max_consecutive_wins"] == 2
        assert s["max_consecutive_losses"] == 3
        assert s["current_streak"] == 1

    def test_backtest_result_carries_daily_metrics_and_trade_times(self):
        bars = {"AAPL": _oscillating_bars(12)}
        settings = Settings(
            risk_state_file="", daily_loss_limit_pct=0.0,
            stop_loss_max_pct=0.10,
        )
        result = BacktestEngine(BacktestConfig(initial_capital=10000.0)).run(
            bars, FakeStrategy(buy_threshold=100.0), RiskEngine(settings),
        )
        assert result.trades
        trade = result.trades[0]
        assert trade.entry_time and trade.exit_time
        assert "daily_profitable_day_pct" in result.metrics
        assert "max_consecutive_wins" in result.metrics
        assert trade.to_dict()["exit_time"] == trade.exit_time


class TestAttributionMetrics:
    def test_by_regime_metrics_groups_and_aggregates(self):
        trades = [
            _trade_dict(10.0, "2026-12-21T15:00:00+00:00", regime_state="TREND"),
            _trade_dict(-2.0, "2026-12-21T16:00:00+00:00", regime_state="TREND"),
            _trade_dict(-5.0, "2026-12-21T17:00:00+00:00", regime_state="RANGE"),
        ]
        by_regime = by_regime_metrics(trades)
        assert set(by_regime) == {"RANGE", "TREND"}
        assert by_regime["TREND"]["trade_count"] == 2
        assert by_regime["TREND"]["net_pnl"] == pytest.approx(8.0)
        assert by_regime["TREND"]["win_rate"] == pytest.approx(0.5)
        assert by_regime["RANGE"]["expectancy"] == pytest.approx(-5.0)

    def test_by_exit_reason_metrics(self):
        trades = [
            _trade_dict(10.0, "2026-12-21T15:00:00+00:00", exit_reason="take_profit"),
            _trade_dict(-2.0, "2026-12-21T16:00:00+00:00", exit_reason="stop_loss"),
        ]
        by_reason = by_exit_reason_metrics(trades)
        assert set(by_reason) == {"stop_loss", "take_profit"}
        assert by_reason["take_profit"]["net_pnl"] == pytest.approx(10.0)

    def test_backtest_trades_carry_exit_reason_attribution(self):
        bars = {"AAPL": _loss_cycle_bars(2)}
        settings = Settings(
            risk_state_file="", daily_loss_limit_pct=0.0,
            stop_loss_max_pct=0.10,
        )
        result = BacktestEngine(BacktestConfig(initial_capital=10000.0)).run(
            bars, FakeStrategy(buy_threshold=100.0), RiskEngine(settings),
        )
        assert result.trades
        assert result.trades[0].exit_reason == "stop_loss"
        assert result.trades[0].to_dict()["exit_reason"] == "stop_loss"
