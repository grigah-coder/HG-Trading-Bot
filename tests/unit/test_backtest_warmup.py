"""Walk-forward backtests use pre-test bars for indicators, never for trading."""
from datetime import datetime, timedelta, timezone

from trading_bot.backtest.engine import BacktestEngine
from trading_bot.config.settings import Settings


def _bar(index: int, close: float) -> dict:
    timestamp = (
        datetime(2024, 1, 1, tzinfo=timezone.utc)
        + timedelta(minutes=5 * index)
    ).isoformat()
    return {
        "timestamp": timestamp,
        "open": close,
        "high": close + 1,
        "low": close - 1,
        "close": close,
        "volume": 10,
    }


class _HistoryProbe:
    def __init__(self):
        self.first_history = None

    def generate_signals(self, bars):
        if self.first_history is None:
            self.first_history = list(bars["BTCUSDT"])
        return []


def test_warmup_bars_are_context_only_and_excluded_from_metrics():
    warmup = [_bar(i, 100 + i) for i in range(5)]
    test_bars = [_bar(i + 5, 105 + i) for i in range(3)]
    strategy = _HistoryProbe()
    engine = BacktestEngine(settings=Settings(indicator_lookback=20))

    result = engine.run(
        {"BTCUSDT": test_bars},
        strategy,
        risk_engine=object(),
        warmup_bars={"BTCUSDT": warmup},
    )

    assert len(strategy.first_history) == 6
    assert strategy.first_history[0]["timestamp"] == warmup[0]["timestamp"]
    assert strategy.first_history[-1]["timestamp"] == test_bars[0]["timestamp"]
    assert result.total_bars == len(test_bars)
    assert len(result.equity_curve) == len(test_bars)


def test_warmup_bars_after_test_start_are_discarded():
    warmup = [_bar(i, 100 + i) for i in range(5)]
    future = _bar(8, 108)
    test_bars = [_bar(5, 105), _bar(6, 106)]
    strategy = _HistoryProbe()
    engine = BacktestEngine(settings=Settings(indicator_lookback=20))

    engine.run(
        {"BTCUSDT": test_bars},
        strategy,
        risk_engine=object(),
        warmup_bars={"BTCUSDT": warmup + [future]},
    )

    assert all(
        row["timestamp"] < test_bars[0]["timestamp"]
        for row in strategy.first_history[:-1]
    )
