"""Published state must not invent a flat portfolio or retain closed rows."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from trading_bot.api.publisher import StatePublisher
from trading_bot.api.server import _StateRequestHandler
from trading_bot.committee.decision import Decision, DecisionAction
from trading_bot.state import AppState


class Http:
    def __init__(self):
        self.posts = []
        self.deletes = []
        self.fail_positions = False
    def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        return SimpleNamespace(status_code=500 if self.fail_positions and "/positions?" in url else 201)
    def delete(self, url, **kwargs):
        self.deletes.append((url, kwargs))
        return SimpleNamespace(status_code=204)


def make_engine(positions):
    broker = SimpleNamespace(get_account=lambda: {"balance": 1000, "free": 900}, get_positions=lambda: positions)
    return SimpleNamespace(broker_adapter=broker, state=AppState(), settings=SimpleNamespace(trading_mode="paper", broker="binance"), committee=None, supervisor=None)


def publisher(http):
    return StatePublisher(url="https://example.test", service_key="test", owner_id="11111111-1111-4111-8111-111111111111", client=http)


def test_unavailable_portfolio_does_not_publish_or_delete():
    http = Http()
    publisher(http).publish(make_engine(None))
    assert not http.posts
    assert not http.deletes
    assert _StateRequestHandler._positions(make_engine(None))["positions"] is None


def test_state_upsert_and_positions_cleanup_use_complete_snapshot():
    http = Http()
    positions = [{"symbol": "BTCUSDT", "side": "short", "qty": 1, "entry_price": 100, "mark_price": 90, "unrealized_pnl": 10}]
    publisher(http).publish(make_engine(positions))
    assert len(http.posts) == 2
    assert "resolution=merge-duplicates" in http.posts[0][1]["headers"]["Prefer"]
    row = http.posts[1][1]["json"][0]
    assert row["pnl_pct"] == pytest.approx(0.1)
    assert row["owner_id"] == "11111111-1111-4111-8111-111111111111"
    assert "owner_id=eq.11111111-1111-4111-8111-111111111111" in http.deletes[0][0]
    assert "symbol=not.in.(BTCUSDT)" in http.deletes[0][0]


def test_empty_confirmed_portfolio_clears_published_rows():
    http = Http()
    publisher(http).publish(make_engine([]))
    assert len(http.posts) == 1
    assert "symbol=not.is.null" in http.deletes[0][0]


def test_failed_position_upsert_does_not_prune():
    http = Http()
    http.fail_positions = True
    publisher(http).publish(make_engine([{"symbol": "BTCUSDT", "qty": 1, "entry_price": 100, "mark_price": 101}]))
    assert not http.deletes


def test_signal_includes_its_symbol():
    http = Http()
    publisher(http).publish_signal(Decision(DecisionAction.HOLD), symbol="BTCUSDT")
    assert http.posts[0][1]["json"][0]["symbol"] == "BTCUSDT"
    assert http.posts[0][1]["json"][0]["owner_id"] == "11111111-1111-4111-8111-111111111111"


def test_publisher_logs_supabase_error_body_for_diagnosis(caplog):
    class BadHttp(Http):
        def post(self, url, **kwargs):
            self.posts.append((url, kwargs))
            return SimpleNamespace(
                status_code=400,
                text='{"code":"PGRST204","message":"Could not find the \'owner_id\' column of \'bot_state\'"}',
            )

    http = BadHttp()
    publisher(http).publish(make_engine([]))
    assert "PGRST204" in caplog.text
    assert "HTTP 400" in caplog.text


def test_publisher_includes_only_bounded_valid_chart_candles():
    http = Http()
    engine = make_engine([])
    engine.settings.indicator_timeframe = "5 minutes"
    now = datetime.now(timezone.utc)
    rows = []
    for i in range(105):
        timestamp = int((now - timedelta(minutes=5 * (105 - i))).timestamp() * 1000)
        rows.append({"timestamp": timestamp, "open": 100, "high": 102, "low": 99, "close": 101, "volume": 5})
    rows[-1] = {**rows[-1], "high": 90}  # malformed
    engine._latest_market_bars = {"BTCUSDT": rows}
    publisher(http).publish(engine)
    market = http.posts[0][1]["json"][0]["raw"]["market_bars"]
    assert market["timeframe"] == "5 minutes"
    assert len(market["symbols"]["BTCUSDT"]) == 99
    assert all(candle["high"] >= candle["close"] for candle in market["symbols"]["BTCUSDT"])


def test_income_publication_uses_stable_id_and_event_time():
    http = Http()
    event_time = datetime.now(timezone.utc)
    deal = {"deal_id": "binance:COMMISSION:123", "symbol": "BTCUSDT", "net": -1.5,
            "time": event_time, "record_type": "income", "income_type": "COMMISSION"}
    assert publisher(http).publish_trade(deal)
    url, request = http.posts[0]
    assert "on_conflict=broker_deal_id" in url
    assert "resolution=ignore-duplicates" in request["headers"]["Prefer"]
    assert request["json"][0]["broker_deal_id"] == deal["deal_id"]
    assert request["json"][0]["event_time"] == event_time.isoformat()
    assert request["json"][0]["reason"] == "COMMISSION"
    assert not publisher(http).publish_trade({"symbol": "BTCUSDT"})
