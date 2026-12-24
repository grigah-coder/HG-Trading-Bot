"""The news file written by ExportUSDEvents.mq5 must really block entries."""

import os
from datetime import datetime, time, timedelta, timezone

import pytest

from tests.unit.test_engine import _engine, _make_settings, _MockDataProvider
from trading_bot.data.events import UsdEventCalendar, is_entry_session_open

HEADER = "timestamp_utc\tserver_time\tcurrency\tevent_id\tevent\timpact\n"


def _export(path, *moments, impact="high", style="%Y-%m-%d %H:%M:%S"):
    path.write_text(HEADER + "".join(
        f"{m.strftime(style)}\t{m.strftime(style)}\tUSD\t1\tCPI, m/m\t{impact}\n"
        for m in moments
    ), encoding="utf-8")
    return str(path)


@pytest.mark.parametrize("style", ["%Y-%m-%d %H:%M:%S", "%Y.%m.%d %H:%M:%S"])
def test_tab_separated_export_is_read(tmp_path, style):
    event = datetime(2026, 12, 10, 13, 30, tzinfo=timezone.utc)
    calendar = UsdEventCalendar.from_csv(_export(tmp_path / "e.csv", event, style=style))
    assert len(calendar) == 1
    assert calendar.in_blackout(event - timedelta(minutes=10))
    assert not calendar.in_blackout(event + timedelta(hours=2))


def _filter(path):
    engine, _ = _engine(
        settings=_make_settings(news_events_file=path, max_spread_pct=0),
        data=_MockDataProvider(),
    )
    return engine


def test_entry_is_blocked_around_an_event_and_allowed_away_from_it(tmp_path):
    now = datetime.now(timezone.utc)
    path = tmp_path / "e.csv"
    near = _filter(_export(path, now + timedelta(minutes=5)))
    assert "news window" in near._entry_filter_reason("XAUUSD")
    far = _filter(_export(path, now + timedelta(days=2)))
    assert far._entry_filter_reason("XAUUSD") is None


def test_file_without_upcoming_events_blocks_entries(tmp_path):
    now = datetime.now(timezone.utc)
    path = tmp_path / "e.csv"
    for moments in ((), (now - timedelta(days=3),)):
        engine = _filter(_export(path, *moments))
        assert "no upcoming events" in engine._entry_filter_reason("XAUUSD")


def test_new_export_is_picked_up_while_running(tmp_path):
    now = datetime.now(timezone.utc)
    path = tmp_path / "e.csv"
    engine = _filter(_export(path, now - timedelta(days=3)))
    assert engine._entry_filter_reason("XAUUSD") is not None
    _export(path, now + timedelta(days=2))
    later = os.path.getmtime(path) + 5
    os.utime(path, (later, later))
    assert engine._entry_filter_reason("XAUUSD") is None


@pytest.mark.parametrize(("day", "clock", "expected"), [
    (12, time(12, 0), False),   # Saturday
    (13, time(17, 59), False),  # Sunday before the open
    (13, time(18, 0), True),    # Sunday evening: gold is trading
    (14, time(12, 0), True),
    (14, time(17, 10), False),  # daily rollover
    (18, time(16, 0), True),
    (18, time(17, 0), False),   # Friday close
])
def test_entry_session(day, clock, expected):
    moment = datetime.combine(datetime(2026, 12, day), clock)
    assert is_entry_session_open(
        moment, friday_cutoff=time(17, 0), rollover=time(17, 0),
        blackout_minutes=15,
    ) is expected
