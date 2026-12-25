"""Unit tests for the research harness (scripts/research.py).

Uses only synthetic bars generated here - never real market data, and never
the held-out ``*_test.csv`` set (unless asserting the harness refuses it).
"""

from __future__ import annotations

import importlib.util
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import pytest

_REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "research_harness", _REPO / "scripts" / "research.py"
)
assert _spec is not None and _spec.loader is not None
research = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(research)


def _bars(count: int = 1200, seed: int = 7) -> List[Dict[str, Any]]:
    """Deterministic trending random-walk bars (dict form)."""
    rng = random.Random(seed)
    start = datetime(2020, 1, 1, tzinfo=timezone.utc)
    price = 2000.0
    bars = []
    for i in range(count):
        price += rng.uniform(-1.5, 1.9)
        bars.append({
            "timestamp": (start + timedelta(hours=i)).isoformat(),
            "open": price - 0.5,
            "high": price + 1.5,
            "low": price - 1.5,
            "close": price,
            "volume": 100.0,
            "symbol": "XAUUSD",
        })
    return bars


def _run(bars, **overrides):
    kwargs: Dict[str, Any] = dict(
        symbol="XAUUSD",
        capital=10_000.0,
        fast=10,
        slow=30,
        stop_pct=0.012,
        take_profit_pct=0.04,
        atr_period=0,
        atr_stop_multiple=1.5,
        atr_take_profit_multiple=3.0,
        htf_timeframe="",
        htf_period=30,
        htf_bars=None,
        allow_short=True,
        spread_usd=0.25,
        slippage_pct=0.00005,
        commission_per_lot=0.0,
        swap_long=0.0,
        swap_short=0.0,
        swap_rollover_weekday=2,
        contract_size=100.0,
        timeframe="1 hour",
        events=None,
        max_spread_pct=0.0,
    )
    kwargs.update(overrides)
    return research.run_once(bars, **kwargs)


def test_run_once_trades_and_reports_buy_and_hold():
    report = _run(_bars())
    assert report["trade_count"] > 0
    assert "buy_and_hold" in report
    assert report["buy_and_hold"]["net_return"] == pytest.approx(
        _bars()[-1]["close"] / _bars()[0]["close"] * 0.9998 - 1, abs=0.01
    )


def test_no_look_ahead_future_bars_do_not_change_past_trades():
    """Trades closed inside the prefix are identical when future bars follow.

    This is the look-ahead failure test: if the engine peeked at forming or
    future bars, extending the series would rewrite already-closed trades.
    """
    bars = _bars(1500)
    cut = 1000
    short = _run(bars[:cut])
    full = _run(bars)
    # The prefix run force-closes any open trade at its last bar
    # (end_of_data); that synthetic exit is not comparable.
    short_trades = [
        (t["entry_index"], t["exit_index"], t["side"], t["entry_price"],
         t["exit_price"], t["exit_reason"])
        for t in short["trades"]
        if t["exit_reason"] != "end_of_data"
    ]
    assert short_trades, "prefix run produced no trades to compare"
    full_prefix = [
        (t["entry_index"], t["exit_index"], t["side"], t["entry_price"],
         t["exit_price"], t["exit_reason"])
        for t in full["trades"]
        if t["exit_index"] < cut - 1
    ]
    assert full_prefix[: len(short_trades)] == short_trades


def test_slice_bars_bounds():
    bars = _bars(48)
    start = datetime(2020, 1, 2, tzinfo=timezone.utc)
    end = datetime(2020, 1, 3, tzinfo=timezone.utc)
    sliced = research.slice_bars(bars, start=start, end=end)
    assert len(sliced) == 24


def test_per_year_returns():
    curve = [
        {"timestamp": "2020-01-01T00:00:00+00:00", "equity": 100.0},
        {"timestamp": "2020-12-31T00:00:00+00:00", "equity": 110.0},
        {"timestamp": "2021-06-01T00:00:00+00:00", "equity": 99.0},
        {"timestamp": "2021-12-31T00:00:00+00:00", "equity": 121.0},
    ]
    years = research.per_year_returns(curve)
    assert years["2020"] == pytest.approx(0.10)
    assert years["2021"] == pytest.approx(0.10)


def test_load_bars_csv_skips_bad_rows(tmp_path):
    path = tmp_path / "bars.csv"
    path.write_text(
        "timestamp,open,high,low,close,volume\n"
        "2020-01-01T01:00:00+00:00,10,11,9,10,5\n"
        "2020-01-01T00:00:00+00:00,10,11,9,11,5\n"
        "not-a-row,,,,,\n",
        encoding="utf-8",
    )
    bars = research.load_bars_csv(str(path))
    assert [b["timestamp"] for b in bars] == [
        "2020-01-01T00:00:00+00:00",
        "2020-01-01T01:00:00+00:00",
    ]


def test_main_refuses_test_set():
    assert research.main(["--data", "data/xauusd_h1_test.csv"]) == 2


def test_walk_forward_explains_held_out_window(tmp_path, capsys):
    """A dataset with no pre-2025 bars gets one clear hint, not four skips.

    The research CLI reserves 2025+ as the held-out evaluation window and
    walks test years <= 2024 only; freshly exported data (e.g. a rolling
    1-year Binance window) therefore has no eligible folds, and the user
    must be told why and what to run instead.
    """
    start = datetime(2025, 6, 1, tzinfo=timezone.utc)
    bars = _bars(count=900, seed=11)
    for i, bar in enumerate(bars):
        bar["timestamp"] = (start + timedelta(hours=i)).isoformat()
    path = tmp_path / "btcusdt_h1_train.csv"
    rows = ["timestamp,open,high,low,close,volume"]
    for bar in bars:
        rows.append(
            f"{bar['timestamp']},{bar['open']},{bar['high']},"
            f"{bar['low']},{bar['close']},{bar['volume']}"
        )
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")

    assert research.main(["--data", str(path), "--walk-forward"]) == 0
    err = capsys.readouterr().err
    assert "no bars before 2025-01-01" in err
    assert "no train/test bars" not in err


def test_parser_help_renders(capsys):
    """--help must render even with a literal % in a help string.

    argparse %-formats help text, so a bare % needs escaping (%%); Python
    3.14 validates help strings eagerly at add_argument time.
    """
    with pytest.raises(SystemExit) as excinfo:
        research._parse_args(["--help"])
    assert excinfo.value.code == 0
    assert "fixed % stops" in capsys.readouterr().out


def test_spread_stays_constant_in_money_when_the_price_moves():
    """A $0.25 spread costs $0.25 at any price, not a share of the first one."""
    config = research.BacktestConfig(slippage_pct=0.0, spread_usd=0.25)
    engine = research.BacktestEngine(config=config)
    for price in (1200.0, 3900.0):
        bar = {"open": price}
        ask = engine._market_fill_price(bar, "buy")
        bid = engine._market_fill_price(bar, "sell")
        assert ask - bid == pytest.approx(0.25)


def test_account_too_small_to_trade_is_explained(capsys):
    bars = _bars()
    for bar in bars:
        for key in ("open", "high", "low", "close"):
            bar[key] += 1600.0
    report = _run(bars, capital=10_000.0)
    assert report["trade_count"] == 0
    assert "raise --capital" in report["warning"]
    assert "WARNING" in capsys.readouterr().err


def test_parser_strategy_defaults():
    args = research._parse_args(["--data", "data/x.csv"])
    assert args.strategy == "ma_cross"
    assert args.donchian_period == 20
    assert args.donchian_ema_period == 200
    assert args.donchian_reward_risk == 3.0
    assert args.mr_rsi_period == 14
    assert args.mr_bb_period == 20
    assert args.mr_bb_stddev == 2.0
    assert args.disable_regime_filter is False


def test_donchian_run_once_trades_on_trend():
    report = _run(
        _bars(2500, seed=7),
        strategy_name="donchian",
        donchian_period=20,
        donchian_ema_period=200,
        donchian_atr_period=14,
        donchian_stop_atr_multiple=2.0,
        donchian_reward_risk=3.0,
    )
    assert report["trade_count"] > 0
    assert all(t["side"] in {"buy", "sell"} for t in report["trades"])


def test_mean_reversion_run_once_trades_on_random_walk():
    report = _run(
        _bars(1200, seed=7),
        strategy_name="mean_reversion",
        mr_rsi_period=7,
        mr_bb_period=20,
        mr_bb_stddev=2.0,
        mr_atr_period=14,
        mr_stop_atr_multiple=1.5,
        mr_take_profit_atr_multiple=2.0,
    )
    assert report["trade_count"] > 0
    assert all(t["side"] in {"buy", "sell"} for t in report["trades"])


def test_symbol_defaults_mirror_binance_instrument_filters():
    btc = research.symbol_defaults("BTCUSDT")
    assert btc == {
        "contract_size": 1.0,
        "volume_min": 0.001,
        "volume_step": 0.001,
        "digits": 1,
        "commission_pct": 0.0005,
    }
    xau = research.symbol_defaults("XAUUSD")
    assert xau["contract_size"] == 100.0
    assert xau["volume_min"] == 0.01
    assert xau["commission_pct"] == 0.0
    # Unknown symbols use the CLI's default symbol (BTCUSDT) floor, never the
    # 100x gold contract by accident.
    assert research.symbol_defaults("ETHUSDT") == btc


def test_main_resolves_symbol_spec_and_supervisor_defaults(tmp_path, capsys):
    import json

    start = datetime(2023, 1, 1, tzinfo=timezone.utc)
    bars = _bars(900, seed=7)
    for i, bar in enumerate(bars):
        bar["timestamp"] = (start + timedelta(hours=i)).isoformat()
    data = tmp_path / "btcusdt_h1.csv"
    rows = ["timestamp,open,high,low,close,volume"]
    for bar in bars:
        rows.append(
            f"{bar['timestamp']},{bar['open']},{bar['high']},"
            f"{bar['low']},{bar['close']},{bar['volume']}"
        )
    data.write_text("\n".join(rows) + "\n", encoding="utf-8")
    out = tmp_path / "out.json"

    assert research.main([
        "--data", str(data), "--disable-regime-filter", "--out", str(out),
    ]) == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    params = payload["params"]
    assert params["contract_size"] == pytest.approx(1.0)
    assert params["volume_min"] == pytest.approx(0.001)
    assert params["volume_step"] == pytest.approx(0.001)
    assert params["commission_pct"] == pytest.approx(0.0005)
    assert params["supervisor"] is not None
    report = payload["report"]
    assert report["supervisor"]["enabled"] is True
    assert report["supervisor"]["trail_pct"] == pytest.approx(0.005)


def test_run_once_reports_whether_supervisor_is_simulated():
    bars = _bars(1200)
    off = _run(bars)
    on = _run(bars, supervisor_config={"early_exit_stop_fraction": 0.5})
    assert off["supervisor"] == {"enabled": False}
    assert on["supervisor"] == {
        "enabled": True, "early_exit_stop_fraction": 0.5,
    }
    assert off["trade_count"] > 0


def test_research_can_run_with_runtime_regime_filter_enabled():
    report = _run(_bars(1200), regime_filter_enabled=True)
    assert report["regime_filter"]["enabled"] is True
    assert report["regime_filter"]["lookback"] == 50
