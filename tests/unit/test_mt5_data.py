"""Unit tests for the MetaTrader5 market data provider.

No live MT5 terminal or credentials are used; the ``mt5`` module is mocked.
The provider clock is fixed so timestamp/freshness assertions are deterministic.
"""

import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

import MetaTrader5 as mt5  # pyright: ignore[reportMissingImports]  # noqa: N813
import pytest

from trading_bot.config.settings import Settings
from trading_bot.data.mt5_provider import Mt5DataProvider
from trading_bot.exceptions import MarketDataError
from trading_bot.mt5_time import ServerClock


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------
def _make_settings(**overrides):
    data = dict(
        mt5_login=123456,
        mt5_password="pw",
        mt5_server="MetaQuotes-Demo",
        mt5_demo_only=True,
        mt5_symbol="XAUUSD",
        mt5_timeframe="5 minutes",
        mt5_deviation=10,
        mt5_timeout_ms=60000,
        indicator_cache_ttl=300.0,
        cache_maxsize=1000,
        mt5_server_utc_offset=0,
    )
    data.update(overrides)
    return Settings(**data)


def _rate(ts, open_, high, low, close, volume=100):
    return SimpleNamespace(
        time=int(ts.timestamp()),
        open=open_,
        high=high,
        low=low,
        close=close,
        tick_volume=volume,
        real_volume=volume,
    )


def _tick(bid=1999.5, ask=2000.5, last=2000.0, volume=50, ts=None):
    return SimpleNamespace(
        bid=bid,
        ask=ask,
        last=last,
        volume=volume,
        time=int((ts or datetime.now(timezone.utc)).timestamp()),
    )


def _fixed_clock():
    base = datetime(2026, 1, 5, 14, 0, 0, tzinfo=timezone.utc)  # Monday
    return lambda: base


# ---------------------------------------------------------------------------
# Construction / timeframe parsing
# ---------------------------------------------------------------------------
def test_constructor_defaults_symbol_and_timeframe():
    fake_mt = _build_fake_mt()
    with patch("trading_bot.data.mt5_provider.mt5", new=fake_mt):
        provider = Mt5DataProvider(_make_settings(), clock=_fixed_clock())
        assert provider._symbol == "XAUUSD"
        assert provider._timeframe == "5 minutes"


def test_parse_timeframe_unsupported_raises():
    fake_mt = _build_fake_mt()
    with patch("trading_bot.data.mt5_provider.mt5", new=fake_mt):
        provider = Mt5DataProvider(_make_settings(), clock=_fixed_clock())
        with pytest.raises(MarketDataError, match="unsupported timeframe"):
            provider.get_historical_bars("XAUUSD", 10, "3 minutes")


# ---------------------------------------------------------------------------
# Historical bars
# ---------------------------------------------------------------------------
def test_get_historical_bars_normalizes_and_excludes_forming_bar():
    fake_mt = _build_fake_mt()
    base = datetime(2026, 1, 5, 13, 0, 0, tzinfo=timezone.utc)  # Monday
    rates = tuple(
        _rate(base - timedelta(minutes=5 * i), 2000.0 + i, 2001.0 + i, 1999.0 + i, 2000.5 + i)
        for i in range(6)
    )  # 6 bars (limit 5 + 1 forming)
    fake_mt.copy_rates_from_pos.return_value = rates
    with patch("trading_bot.data.mt5_provider.mt5", new=fake_mt):
        provider = Mt5DataProvider(_make_settings(), clock=_fixed_clock())
        bars = provider.get_historical_bars("XAUUSD", limit=5, timeframe="5 minutes")
        assert bars is not None
        assert len(bars) == 5  # forming bar dropped
        # oldest-first
        for b in bars:
            assert b["symbol"] == "XAUUSD"
            assert b["timeframe"] == "5 minutes"
        fake_mt.copy_rates_from_pos.assert_called_once_with("XAUUSD", mt5.TIMEFRAME_M5, 0, 6)


def test_get_historical_bars_empty_when_no_data():
    fake_mt = _build_fake_mt()
    fake_mt.copy_rates_from_pos.return_value = ()
    with patch("trading_bot.data.mt5_provider.mt5", new=fake_mt):
        provider = Mt5DataProvider(_make_settings(), clock=_fixed_clock())
        assert provider.get_historical_bars("XAUUSD", limit=10) == []


def test_get_historical_bars_none_on_mt5_error():
    fake_mt = _build_fake_mt()
    fake_mt.copy_rates_from_pos.side_effect = RuntimeError("terminal busy")
    with patch("trading_bot.data.mt5_provider.mt5", new=fake_mt):
        provider = Mt5DataProvider(_make_settings(), clock=_fixed_clock())
        assert provider.get_historical_bars("XAUUSD", limit=10) is None


# ---------------------------------------------------------------------------
# Latest bar / tick / quote
# ---------------------------------------------------------------------------
def test_get_latest_bar_synthesizes_from_tick():
    fake_mt = _build_fake_mt()
    clock = _fixed_clock()
    fake_mt.symbol_info_tick.return_value = _tick(bid=2000.0, ask=2000.2)
    with patch("trading_bot.data.mt5_provider.mt5", new=fake_mt):
        provider = Mt5DataProvider(_make_settings(), clock=clock)
        bar = provider.get_latest_bar("XAUUSD")
        assert bar is not None
        assert bar["symbol"] == "XAUUSD"
        assert bar["timeframe"] == "1 minute"
        assert bar["close"] == 2000.0
        assert bar["open"] == 2000.0
        # anchored at previous completed minute
        ts = datetime.fromisoformat(bar["timestamp"])
        expected = clock().replace(second=0, microsecond=0) - timedelta(minutes=1)
        assert ts == expected


def test_get_latest_bar_none_when_no_tick():
    fake_mt = _build_fake_mt()
    fake_mt.symbol_info_tick.return_value = None
    with patch("trading_bot.data.mt5_provider.mt5", new=fake_mt):
        provider = Mt5DataProvider(_make_settings(), clock=_fixed_clock())
        assert provider.get_latest_bar("XAUUSD") is None


def test_get_latest_tick_and_quote():
    fake_mt = _build_fake_mt()
    fake_mt.symbol_info_tick.return_value = _tick()
    with patch("trading_bot.data.mt5_provider.mt5", new=fake_mt):
        provider = Mt5DataProvider(_make_settings(), clock=_fixed_clock())
        tick = provider.get_latest_tick("XAUUSD")
        assert tick is not None
        assert tick["price"] == 2000.0
        assert tick["bid"] == 1999.5
        quote = provider.get_latest_quote("XAUUSD")
        assert quote is not None
        assert quote["bid"] == 1999.5
        assert quote["ask"] == 2000.5


# ---------------------------------------------------------------------------
# Market open / freshness
# ---------------------------------------------------------------------------
def test_is_market_open_weekday():
    fake_mt = _build_fake_mt()
    clock = _fixed_clock()  # Monday
    with patch("trading_bot.data.mt5_provider.mt5", new=fake_mt):
        provider = Mt5DataProvider(_make_settings(), clock=clock)
        assert provider.is_market_open() is True


def test_is_market_open_closed_weekend():
    fake_mt = _build_fake_mt()
    saturday = datetime(2026, 1, 10, 14, 0, 0, tzinfo=timezone.utc)

    def _saturday_clock():
        return saturday

    clock = _saturday_clock
    with patch("trading_bot.data.mt5_provider.mt5", new=fake_mt):
        provider = Mt5DataProvider(_make_settings(), clock=clock)
        assert provider.is_market_open() is False


def test_is_data_fresh_recent():
    fake_mt = _build_fake_mt()
    clock = _fixed_clock()
    bar_time = clock() - timedelta(minutes=1)
    fake_mt.symbol_info_tick.return_value = _tick(ts=bar_time)
    with patch("trading_bot.data.mt5_provider.mt5", new=fake_mt):
        provider = Mt5DataProvider(_make_settings(), clock=clock)
        assert provider.is_data_fresh("XAUUSD", max_age_minutes=5.0) is True


def test_is_data_fresh_stale():
    fake_mt = _build_fake_mt()
    clock = _fixed_clock()
    bar_time = clock() - timedelta(minutes=30)
    fake_mt.symbol_info_tick.return_value = _tick(ts=bar_time)
    with patch("trading_bot.data.mt5_provider.mt5", new=fake_mt):
        provider = Mt5DataProvider(_make_settings(), clock=clock)
        assert provider.is_data_fresh("XAUUSD", max_age_minutes=5.0) is False


def _unresolved_provider(fake_mt, clock):
    """Provider whose broker clock offset must be detected from ticks."""
    return Mt5DataProvider(
        _make_settings(mt5_server_utc_offset=None), clock=clock,
    )


def test_unknown_clock_no_tick_is_reported_precisely(caplog):
    fake_mt = _build_fake_mt()  # symbol_info_tick -> None
    with patch("trading_bot.data.mt5_provider.mt5", new=fake_mt):
        provider = _unresolved_provider(fake_mt, _fixed_clock())
        with caplog.at_level(
            logging.WARNING, logger="trading_bot.data.mt5_provider",
        ):
            assert provider.is_data_fresh("XAUUSD") is False
    assert "returns no tick for XAUUSD" in caplog.text
    assert "Market Watch" in caplog.text


def test_unknown_clock_frozen_tick_is_reported_precisely(caplog):
    fake_mt = _build_fake_mt()
    frozen = _fixed_clock()() - timedelta(hours=3)
    fake_mt.symbol_info_tick.return_value = _tick(ts=frozen)
    with patch("trading_bot.data.mt5_provider.mt5", new=fake_mt):
        provider = _unresolved_provider(fake_mt, _fixed_clock())
        provider._get_latest_tick("XAUUSD")
        provider._get_latest_tick("XAUUSD")  # same tick: never advances
        with caplog.at_level(
            logging.WARNING, logger="trading_bot.data.mt5_provider",
        ):
            assert provider.is_data_fresh("XAUUSD") is False
    assert "frozen at broker-server time" in caplog.text
    assert "market closed or price feed stalled" in caplog.text


def test_unknown_clock_advancing_ticks_blame_pc_clock_skew(caplog):
    fake_mt = _build_fake_mt()
    base = _fixed_clock()()
    # Advancing ticks, but 10 minutes of residual skew: the offset stays
    # unresolved (detection tolerates only ~2 minutes of PC clock error).
    start = base + timedelta(hours=2, minutes=10)
    fake_mt.symbol_info_tick.side_effect = [
        _tick(ts=start + timedelta(seconds=i)) for i in range(4)
    ]
    with patch("trading_bot.data.mt5_provider.mt5", new=fake_mt):
        provider = _unresolved_provider(fake_mt, _fixed_clock())
        provider._get_latest_tick("XAUUSD")
        provider._get_latest_tick("XAUUSD")
        assert provider.server_clock.tick_advancing is True
        assert provider.server_clock.is_known is False
        with caplog.at_level(
            logging.WARNING, logger="trading_bot.data.mt5_provider",
        ):
            assert provider.is_data_fresh("XAUUSD") is False
    assert "ticks are advancing" in caplog.text
    assert "MT5_SERVER_UTC_OFFSET" in caplog.text


def test_server_clock_tracks_tick_advancement():
    clock = ServerClock()
    assert clock.tick_advancing is False
    assert clock.last_tick_epoch is None
    clock.observe(1_700_000_100.0)
    clock.observe(1_700_000_100.0)  # frozen
    assert clock.tick_advancing is False
    clock.observe(1_700_000_105.0)  # advanced
    assert clock.tick_advancing is True
    assert clock.last_tick_epoch == 1_700_000_105.0


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _build_fake_mt():
    fake = SimpleNamespace(
        ACCOUNT_TRADE_MODE_DEMO=mt5.ACCOUNT_TRADE_MODE_DEMO,
        TIMEFRAME_M1=mt5.TIMEFRAME_M1,
        TIMEFRAME_M5=mt5.TIMEFRAME_M5,
        TIMEFRAME_M15=mt5.TIMEFRAME_M15,
        TIMEFRAME_M30=mt5.TIMEFRAME_M30,
        TIMEFRAME_H1=mt5.TIMEFRAME_H1,
        TIMEFRAME_H4=mt5.TIMEFRAME_H4,
        TIMEFRAME_D1=mt5.TIMEFRAME_D1,
        copy_rates_from_pos=Mock(),
        symbol_info_tick=Mock(return_value=None),
        last_error=Mock(),
    )
    return fake
