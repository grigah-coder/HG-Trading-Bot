"""Unit tests for configuration management (Phase 2)."""

import os

import pytest

from trading_bot.config.settings import (
    Settings,
    TradingMode,
    _load_dotenv,
    load_settings,
)


def test_defaults_are_paper_only():
    settings = Settings()
    assert settings.trading_mode == TradingMode.PAPER
    assert settings.live_trading_enabled is False


def test_live_trading_enabled_is_rejected():
    with pytest.raises(ValueError, match="LIVE_TRADING_ENABLED"):
        Settings(live_trading_enabled=True)


def test_trading_mode_live_is_rejected():
    with pytest.raises(ValueError, match="TRADING_MODE=live"):
        Settings(trading_mode=TradingMode.LIVE)


def test_binance_demo_trading_defaults_true():
    settings = Settings()
    assert settings.binance_testnet is True
    assert settings.is_demo() is True


def test_binance_mainnet_trading_is_rejected():
    with pytest.raises(ValueError, match="mainnet trading is disabled"):
        Settings(binance_testnet=False)


def test_supervisor_state_file_default_and_env(monkeypatch):
    assert Settings().supervisor_state_file == "logs/supervisor_state.json"
    monkeypatch.setenv("SUPERVISOR_STATE_FILE", "state/supervisor.json")
    assert load_settings().supervisor_state_file == "state/supervisor.json"


def test_binance_defaults():
    settings = Settings()
    assert settings.binance_api_key == ""
    assert settings.binance_api_secret == ""
    assert settings.binance_symbol == "BTCUSDT"
    assert settings.binance_futures is True
    assert settings.watchlist == ["BTCUSDT"]
    assert settings.state_api_host == "127.0.0.1"
    assert settings.strategy == "ma_cross"
    assert settings.regime_filter_enabled is True
    assert settings.regime_lookback == 50


def test_binance_config_returns_connection_dict():
    settings = Settings(
        binance_api_key="key",
        binance_api_secret="secret",
        binance_symbol="BTCUSDT",
    )
    assert settings.binance_config() == {
        "api_key": "key",
        "secret": "secret",
        "demo_trading": True,
        "symbol": "BTCUSDT",
        "futures": True,
    }


def test_binance_env_loading(monkeypatch):
    monkeypatch.setenv("BINANCE_API_KEY", "key123")
    monkeypatch.setenv("BINANCE_API_SECRET", "secret123")
    monkeypatch.setenv("BINANCE_SYMBOL", "BTCUSDT")
    monkeypatch.setenv("BINANCE_FUTURES", "false")
    settings = load_settings()
    assert settings.binance_api_key == "key123"
    assert settings.binance_api_secret == "secret123"
    assert settings.binance_symbol == "BTCUSDT"
    assert settings.binance_futures is False
    assert settings.is_demo() is True


def test_stop_band_validation():
    with pytest.raises(ValueError, match="STOP_LOSS_MIN_PCT must not exceed"):
        Settings(stop_loss_min_pct=0.02, stop_loss_max_pct=0.01)


def test_pct_values_are_fractions_between_zero_and_one():
    """Defaults and validators enforce the fraction convention."""
    settings = Settings()
    assert 0.0 < settings.stop_loss_pct < 1.0
    assert 0.0 < settings.take_profit_pct < 1.0
    assert settings.stop_loss_min_pct <= settings.stop_loss_pct
    assert settings.stop_loss_pct <= settings.stop_loss_max_pct

    for field in ("stop_loss_min_pct", "stop_loss_max_pct",
                  "stop_loss_pct", "take_profit_pct"):
        with pytest.raises(ValueError):
            Settings(**{field: 1.0})
        with pytest.raises(ValueError):
            Settings(**{field: 0.0})


def test_env_file_is_not_overwritten_by_existing_env(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("BINANCE_SYMBOL=EURUSDT\n", encoding="utf-8")
    monkeypatch.setenv("BINANCE_SYMBOL", "BTCUSDT")
    # Ensure the file value can load: delete any polluted env from prior tests.
    monkeypatch.delenv("WATCHLIST", raising=False)
    applied = _load_dotenv(env_file)
    assert "BINANCE_SYMBOL" not in applied  # existing env wins
    assert os.environ["BINANCE_SYMBOL"] == "BTCUSDT"
    # key not in env gets loaded from file
    monkeypatch.delenv("BINANCE_SYMBOL", raising=False)
    _load_dotenv(env_file)
    assert os.environ["BINANCE_SYMBOL"] == "EURUSDT"


def test_load_settings_uses_env(monkeypatch):
    monkeypatch.setenv("WATCHLIST", "AAPL,TSLA")
    monkeypatch.setenv("MAX_CONCURRENT_POSITIONS", "5")
    # Keep the test hermetic: do not inherit pct values from the host env.
    for key in ("STOP_LOSS_MIN_PCT", "STOP_LOSS_MAX_PCT",
                "STOP_LOSS_PCT", "TAKE_PROFIT_PCT"):
        monkeypatch.delenv(key, raising=False)
    settings = load_settings()
    assert settings.watchlist == ["AAPL", "TSLA"]
    assert settings.max_concurrent_positions == 5


def test_load_settings_defaults_when_no_env(monkeypatch):
    # Clear relevant env
    for k in ["WATCHLIST", "BINANCE_SYMBOL",
              "STOP_LOSS_MIN_PCT", "STOP_LOSS_MAX_PCT",
              "STOP_LOSS_PCT", "TAKE_PROFIT_PCT"]:
        monkeypatch.delenv(k, raising=False)
    settings = load_settings()
    assert settings.watchlist == ["BTCUSDT"]


def test_filter_time_validation():
    # Rollover / Friday no-entry times are validated and normalized.
    assert Settings(rollover_time="17:00").rollover_time == "17:00"
    assert Settings(friday_no_entry_time="17:00").friday_no_entry_time == "17:00"
    with pytest.raises(ValueError):
        Settings(rollover_time="25:00")
    with pytest.raises(ValueError):
        Settings(rollover_time="abc")
    with pytest.raises(ValueError):
        Settings(friday_no_entry_time="9:30:00")


def test_default_dotenv_path_is_the_repo_root():
    """The default ``.env`` is resolved at the repository root."""
    from pathlib import Path

    from trading_bot.config import settings as settings_module

    assert settings_module._REPO_ROOT == Path(
        settings_module.__file__
    ).resolve().parents[3]
    assert (settings_module._REPO_ROOT / "pyproject.toml").exists()


def test_load_settings_reads_explicit_tmp_env_file(monkeypatch, tmp_path):
    """An explicit env file is loaded without touching the repo ``.env``."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "MAX_CONCURRENT_POSITIONS=7\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("MAX_CONCURRENT_POSITIONS", raising=False)
    # The host shell may export legacy multiplier-style values; keep this
    # test independent of the ambient environment.
    for key in ("STOP_LOSS_PCT", "TAKE_PROFIT_PCT",
                "STOP_LOSS_MIN_PCT", "STOP_LOSS_MAX_PCT"):
        monkeypatch.delenv(key, raising=False)

    settings = load_settings(env_file=env_file)
    assert settings.max_concurrent_positions == 7


def test_logging_helpers_use_module_names():
    """``get_logger`` is a name-based helper, not a config entry point."""
    from trading_bot.logging_config import configure_logging, get_logger

    assert get_logger("trading_bot.engine").name == "trading_bot.engine"
    # A module name must never be accepted as the positional ``level``.
    with pytest.raises(TypeError):
        configure_logging("trading_bot.engine")


def test_log_file_default_matches_env_example():
    """The code default for ``LOG_FILE`` matches ``.env.example``."""
    from pathlib import Path

    repo = Path(__file__).resolve().parents[2]
    env_example = (repo / ".env.example").read_text(encoding="utf-8")
    assert f"LOG_FILE={Settings().log_file}" in env_example


def test_strategy_and_language_defaults():
    settings = Settings()
    assert settings.strategy == "ma_cross"
    assert settings.bot_language == "en"
    assert settings.donchian_period == 20
    assert settings.donchian_ema_period == 200
    assert settings.donchian_atr_period == 14
    assert settings.donchian_reward_risk == 3.0


def test_invalid_strategy_rejected():
    with pytest.raises(ValueError, match="STRATEGY"):
        Settings(strategy="magic")


def test_invalid_bot_language_rejected():
    with pytest.raises(ValueError, match="BOT_LANGUAGE"):
        Settings(bot_language="fr")


def test_bot_language_normalizes_arabic_variants():
    assert Settings(bot_language="AR").bot_language == "ar"
    assert Settings(bot_language="ar-MA").bot_language == "ar"
    assert Settings(bot_language="EN").bot_language == "en"


def test_strategy_env_loading(monkeypatch):
    monkeypatch.setenv("STRATEGY", "donchian")
    monkeypatch.setenv("BOT_LANGUAGE", "ar")
    monkeypatch.setenv("DONCHIAN_PERIOD", "33")
    monkeypatch.setenv("DONCHIAN_EMA_PERIOD", "150")
    settings = load_settings()
    assert settings.strategy == "donchian"
    assert settings.bot_language == "ar"
    assert settings.donchian_period == 33
    assert settings.donchian_ema_period == 150


def test_mean_reversion_env_loading(monkeypatch):
    monkeypatch.setenv("STRATEGY", "mean_reversion")
    monkeypatch.setenv("MR_RSI_PERIOD", "7")
    monkeypatch.setenv("MR_RSI_OVERSOLD", "25")
    monkeypatch.setenv("MR_RSI_OVERBOUGHT", "75")
    monkeypatch.setenv("MR_BB_PERIOD", "15")
    monkeypatch.setenv("MR_BB_STDDEV", "2.5")
    monkeypatch.setenv("MR_ATR_PERIOD", "10")
    monkeypatch.setenv("MR_STOP_ATR_MULTIPLE", "2.0")
    monkeypatch.setenv("MR_TAKE_PROFIT_ATR_MULTIPLE", "3.0")
    settings = load_settings()
    assert settings.strategy == "mean_reversion"
    assert settings.mr_rsi_period == 7
    assert settings.mr_rsi_oversold == 25.0
    assert settings.mr_rsi_overbought == 75.0
    assert settings.mr_bb_period == 15
    assert settings.mr_bb_stddev == 2.5
    assert settings.mr_atr_period == 10
    assert settings.mr_stop_atr_multiple == 2.0
    assert settings.mr_take_profit_atr_multiple == 3.0


def test_mr_rsi_band_order_is_validated():
    with pytest.raises(ValueError, match="mr_rsi_oversold"):
        Settings(mr_rsi_oversold=80.0, mr_rsi_overbought=70.0)


def test_load_settings_reads_news_sentiment_env(monkeypatch):
    monkeypatch.setenv("NEWS_SENTIMENT_ENABLED", "true")
    monkeypatch.setenv("NEWS_FEED_URL", "https://example.invalid/feed.xml")
    monkeypatch.setenv("NEWS_SENTIMENT_BLOCK_THRESHOLD", "0.5")
    monkeypatch.setenv("NEWS_SENTIMENT_FAIL_CLOSED", "true")
    monkeypatch.setenv("NEWS_SENTIMENT_CACHE_SECONDS", "120")
    monkeypatch.setenv("NEWS_SENTIMENT_MAX_ITEMS", "10")
    settings = load_settings()
    assert settings.news_sentiment_enabled is True
    assert settings.news_feed_url == "https://example.invalid/feed.xml"
    assert settings.news_sentiment_block_threshold == 0.5
    assert settings.news_sentiment_fail_closed is True
    assert settings.news_sentiment_cache_seconds == 120
    assert settings.news_sentiment_max_items == 10



def test_supabase_requires_valid_owner_uuid_when_enabled():
    with pytest.raises(ValueError, match="SUPABASE_OWNER_ID"):
        Settings(supabase_enabled=True)
    with pytest.raises(ValueError, match="valid Auth user UUID"):
        Settings(
            supabase_enabled=True,
            supabase_owner_id="not-a-uuid",
        )
    settings = Settings(
        supabase_enabled=True,
        supabase_owner_id="11111111-1111-4111-8111-111111111111",
    )
    assert settings.supabase_config()["owner_id"] == (
        "11111111-1111-4111-8111-111111111111"
    )



def test_binance_demo_env_takes_precedence_over_legacy_testnet(monkeypatch):
    monkeypatch.setenv("BINANCE_TESTNET", "false")
    monkeypatch.setenv("BINANCE_DEMO_TRADING", "true")
    assert load_settings().binance_testnet is True
