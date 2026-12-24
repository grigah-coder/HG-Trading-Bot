"""Application settings.

Validated configuration loaded from environment variables (optionally from a
``.env`` file). Every operational value lives here; nothing is hardcoded in
trading logic.

Default operating mode is paper trading only. Live trading is disabled and the
settings validator rejects any attempt to enable it.
"""

from __future__ import annotations

import os
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator, model_validator

# Repo root: <root>/src/trading_bot/config/settings.py -> parents[3].
_REPO_ROOT = Path(__file__).resolve().parents[3]


class TradingMode(str, Enum):
    """Operating mode (paper only; live is rejected by validation)."""

    PAPER = "paper"
    LIVE = "live"


def _load_dotenv(path: Optional[str | Path] = None) -> Dict[str, str]:
    """Load ``KEY=value`` pairs from a ``.env`` file into ``os.environ``.

    Defaults to the repo-root ``.env`` (not ``src/.env``). Existing
    environment variables are never overwritten. Returns the mapping that was
    applied (only keys not already present in the environment).
    """
    if path is None:
        path = _REPO_ROOT / ".env"
    path = Path(path)
    if not path.exists():
        return {}

    before = set(os.environ)
    try:
        load_dotenv(dotenv_path=path, override=False, encoding="utf-8")
    except Exception:  # noqa: BLE001 - unreadable .env is non-fatal
        return {}
    return {
        key: os.environ[key]
        for key in os.environ.keys() - before
    }


def _env_list(value: Optional[str], default: Optional[List[str]]) -> List[str]:
    if default is None:
        default = []
    if not value:
        return list(default)
    items = [item.strip().upper() for item in value.replace(";", ",").split(",")]
    return [item for item in items if item] or list(default)


class Settings(BaseModel):
    """Validated application configuration.

    All fields are populated from environment variables. Use
    :func:`load_settings` to construct an instance (it also loads ``.env``).
    """

    # ------------------------------------------------------------------
    # MetaTrader5 credentials (DEMO accounts only)
    # ------------------------------------------------------------------
    mt5_login: int = Field(default=0)
    mt5_password: str = Field(default="")
    mt5_server: str = Field(default="")
    mt5_demo_only: bool = Field(default=True)
    mt5_symbol: str = Field(default="XAUUSD")
    mt5_timeframe: str = Field(default="5 minutes")
    mt5_deviation: int = Field(default=10, ge=0)
    mt5_timeout_ms: int = Field(default=60000, ge=0)
    # Broker server time minus UTC, in hours. ``None`` detects it from ticks.
    mt5_server_utc_offset: Optional[float] = Field(default=None, ge=-12, le=14)

    # ------------------------------------------------------------------
    # Operating mode (demo-only enforced)
    # ------------------------------------------------------------------
    trading_mode: TradingMode = Field(default=TradingMode.PAPER)
    live_trading_enabled: bool = Field(default=False)

    # ------------------------------------------------------------------
    # Broker selection
    # ------------------------------------------------------------------
    # ``mt5`` = MetaTrader5 DEMO (XAUUSD). ``binance`` = Binance Futures
    # testnet (XAUUSDT). Real-money / mainnet trading is refused by
    # validation for either broker.
    broker: str = Field(default="mt5")
    binance_api_key: str = Field(default="")
    binance_api_secret: str = Field(default="")
    binance_testnet: bool = Field(default=True)
    binance_symbol: str = Field(default="XAUUSDT")
    binance_futures: bool = Field(default=True)

    # ------------------------------------------------------------------
    # AI director (Gemini free tier) + analyst committee (Phase A)
    # ------------------------------------------------------------------
    gemini_api_key: str = Field(default="")
    gemini_model: str = Field(default="gemini-2.0-flash")
    committee_enabled: bool = Field(default=False)
    committee_min_confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    committee_require_consensus: bool = Field(default=False)

    # ------------------------------------------------------------------
    # Phase C: State/API layer (Supabase real-time)
    # The bot publishes its live state to Supabase each iteration; the
    # web front-end subscribes via Supabase Realtime. Writes use the
    # service key (bypasses RLS); the dashboard reads with the anon key.
    # ------------------------------------------------------------------
    supabase_enabled: bool = Field(default=False)
    supabase_url: str = Field(default="")
    supabase_service_key: str = Field(default="")
    supabase_publish_state: bool = Field(default=True)
    supabase_publish_signals: bool = Field(default=True)
    supabase_publish_trades: bool = Field(default=True)

    # Phase C: built-in HTTP state API (fallback/polling channel).
    state_api_enabled: bool = Field(default=False)
    state_api_host: str = Field(default="0.0.0.0")
    state_api_port: int = Field(default=8787, ge=1, le=65535)

    # ------------------------------------------------------------------
    # Watchlist (MetaTrader5 target: XAUUSD only)
    # ------------------------------------------------------------------
    watchlist: List[str] = Field(
        default_factory=lambda: ["XAUUSD"]
    )

    # ------------------------------------------------------------------
    # Scheduling
    # ------------------------------------------------------------------
    sleep_time: str = Field(default="1M")

    # ------------------------------------------------------------------
    # Strategy / indicators
    # ------------------------------------------------------------------
    indicator_timeframe: str = Field(default="5 minutes")
    indicator_lookback: int = Field(default=200, ge=1)
    # Bars requested by ``--backtest`` (20000 M5 bars is about 14 weeks).
    backtest_bars: int = Field(default=20000, ge=100)
    # Commission charged by ``--backtest``, in account currency per lot per
    # fill. MT5's symbol info has no commission, so on a commission account
    # copy it from the broker's price list. ``None``: whatever the contract
    # specification says, normally 0.
    backtest_commission_per_lot: Optional[float] = Field(default=None, ge=0)
    # Dual-SMA crossover periods (baseline strategy).
    ma_fast_period: int = Field(default=10, ge=1)
    ma_slow_period: int = Field(default=30, ge=2)
    # Long and short trading. When False the sell signal is an exit only
    # (the original long-only baseline).
    allow_short: bool = Field(default=True)
    # ATR stops: 0 disables ATR stops (fixed stop_loss_pct/take_profit_pct).
    atr_period: int = Field(default=0, ge=0)
    atr_stop_multiple: float = Field(default=1.5, gt=0)
    atr_take_profit_multiple: float = Field(default=3.0, gt=0)
    # Higher-timeframe trend filter (closed bars only). Empty disables it.
    htf_timeframe: str = Field(default="")
    htf_trend_period: int = Field(default=30, ge=1)
    # Strategy selection: "ma_cross" (dual-SMA baseline) or "donchian"
    # (Donchian channel breakout with an EMA trend filter).
    strategy: str = Field(default="ma_cross")
    # Donchian breakout parameters (used when strategy="donchian"): enter
    # on a close beyond the prior channel_period-bar high/low, only with
    # the EMA trend (close vs the ema_period EMA). Stops are
    # donchian_stop_atr_multiple x ATR(donchian_atr_period) with the target
    # donchian_reward_risk times the stop distance (default 3R).
    donchian_period: int = Field(default=20, ge=2)
    donchian_ema_period: int = Field(default=200, ge=2)
    donchian_atr_period: int = Field(default=14, ge=0)
    donchian_stop_atr_multiple: float = Field(default=2.0, gt=0)
    donchian_reward_risk: float = Field(default=3.0, gt=0)

    # ------------------------------------------------------------------
    # Entry filters (new entries only; exits are never filtered)
    # ------------------------------------------------------------------
    time_filter_enabled: bool = Field(default=True)
    market_timezone: str = Field(default="America/New_York")
    # Daily rollover blackout (market_timezone local time, e.g. 17:00 ET).
    rollover_time: str = Field(default="17:00")
    rollover_blackout_minutes: int = Field(default=15, ge=0)
    # No new entries on Friday at/after this market-local time.
    friday_no_entry_time: str = Field(default="17:00")
    # Wide-spread filter: refuse entries when (ask-bid)/mid exceeds this
    # fraction of price. 0 disables it.
    max_spread_pct: float = Field(default=0.0005, ge=0)
    # High-impact USD news blackout. ``news_events_file`` is the CSV written
    # by mql5/ExportUSDEvents.mq5 (the Python MT5 package has no calendar
    # API, so live events come from that export; re-run it weekly).
    news_events_file: str = Field(default="")
    news_blackout_before_minutes: int = Field(default=15, ge=0)
    news_blackout_after_minutes: int = Field(default=30, ge=0)
    # Live headline sentiment (opt-in): an RSS/Atom feed is scored for
    # gold-supportive (+1) vs gold-hostile (-1) headlines; entries running
    # strongly against the score are blocked. Unavailable feed fails open
    # unless news_sentiment_fail_closed is set.
    news_sentiment_enabled: bool = Field(default=False)
    news_feed_url: str = Field(default="")
    news_sentiment_cache_seconds: int = Field(default=900, ge=0)
    news_sentiment_max_items: int = Field(default=25, ge=1, le=200)
    news_sentiment_block_threshold: float = Field(default=0.35, ge=0.0, le=1.0)
    news_sentiment_fail_closed: bool = Field(default=False)
    news_feed_timeout_seconds: float = Field(default=5.0, gt=0)

    # ------------------------------------------------------------------
    # Risk controls
    # ------------------------------------------------------------------
    # Notional caps are full contract value (lots * contract size * price).
    # Sizing is primarily by risk: quantity = (equity * per-trade risk) /
    # stop distance, rounded down to the lot step (see risk rules). The
    # notional caps remain as secondary ceilings; a max_position_notional
    # of 0 means "no absolute cap".
    position_size_pct: float = Field(default=1.0, ge=0, le=1)
    max_position_notional: float = Field(default=0.0, ge=0)
    # Largest loss at the stop for one trade, as a fraction of equity.
    # The default matches the daily loss limit percentage below (0.25%):
    # a single trade planned at 1% could stop out beyond the whole daily
    # budget. The risk engine additionally caps every trade's planned loss
    # at the daily budget remaining after realized losses and the planned
    # risk of positions already open, so even a larger configured value
    # cannot breach the daily limit (see risk rules).
    max_portfolio_risk_pct: float = Field(default=0.0025, gt=0, le=1)
    max_shares_per_trade: int = Field(default=100, ge=0)
    max_lots_per_trade: Optional[float] = Field(default=None, ge=0)
    max_concurrent_positions: int = Field(default=1, ge=0)
    # All percentage values are fractions of price (0.012 == 1.2%). The band
    # is a sanity guard against absurd stops; it must stay wide enough for
    # ATR-based stops on M5 gold (well under the old 1% floor).
    stop_loss_min_pct: float = Field(default=0.0005, gt=0, lt=1)
    stop_loss_max_pct: float = Field(default=0.03, gt=0, lt=1)
    stop_loss_pct: float = Field(default=0.012, gt=0, lt=1)
    take_profit_pct: float = Field(default=0.04, gt=0, lt=1)
    min_reward_risk_ratio: float = Field(default=1.0, ge=0)
    daily_loss_limit_enabled: bool = Field(default=True)
    daily_loss_limit_usd: float = Field(default=250.0, ge=0)
    daily_loss_limit_pct: float = Field(default=0.0025, ge=0, le=1)

    # ------------------------------------------------------------------
    # Phase B: Trade Supervisor (active exit management)
    # Watches open trades every engine pass: trails winners, early-exits
    # losers, and lets runners run. Broker-agnostic — it submits market
    # closes against positions still reported open, reconciling each pass.
    # ------------------------------------------------------------------
    supervisor_enabled: bool = Field(default=True)
    # Exit a loser once its loss reaches this fraction of the planned risk
    # (full stop distance). 0.5 = exit at half the stop distance.
    supervisor_early_exit_stop_fraction: float = Field(default=0.5, ge=0, le=1)
    # Move the stop to breakeven once profit reaches this many R
    # (R = full stop distance). 0 disables breakeven moves.
    supervisor_breakeven_r: float = Field(default=1.0, ge=0)
    # Begin trailing only after profit reaches this many R, so trades can
    # breathe ("let runners run") before the stop is pulled up.
    supervisor_min_profit_r: float = Field(default=0.5, ge=0)
    # Trail the stop this fraction of price below the peak (long) / above
    # the trough (short). Used when supervisor_trail_r is 0.
    supervisor_trail_pct: float = Field(default=0.005, gt=0, lt=1)
    # If > 0, trail by this R-multiple instead of supervisor_trail_pct.
    supervisor_trail_r: float = Field(default=0.0, ge=0)

    # ------------------------------------------------------------------
    # Caching (seconds / entries)
    # ------------------------------------------------------------------
    indicator_cache_ttl: float = Field(default=30.0, gt=0)
    cache_maxsize: int = Field(default=512, ge=1)

    # ------------------------------------------------------------------
    # Alerting
    # ------------------------------------------------------------------
    telegram_token: str = Field(default="")
    telegram_chat_id: str = Field(default="")
    telegram_enabled: bool = Field(default=False)
    telegram_timeout: float = Field(default=5.0, gt=0)
    # Which real events are worth a Telegram message. Trade messages are
    # only ever sent for broker-confirmed events (deals), never for signals
    # or submissions alone. All of these require TELEGRAM_ENABLED=true.
    telegram_notify_signals: bool = Field(default=True)
    telegram_notify_trades: bool = Field(default=True)
    telegram_notify_risk_rejections: bool = Field(default=True)
    telegram_notify_order_failures: bool = Field(default=True)
    # Heartbeat is off by default: it repeats on a fixed cadence whether or
    # not anything happened. Local heartbeat log lines are always written.
    telegram_notify_heartbeat: bool = Field(default=False)
    telegram_heartbeat_interval_minutes: int = Field(default=5, gt=0, le=1440)
    # Minimum minutes between identical TRADE BLOCKED messages (same symbol,
    # side and reason), so a persistent rejection cannot spam the chat.
    telegram_risk_rejection_cooldown_minutes: int = Field(default=30, ge=0)
    # Language for Telegram messages only: "en" or "ar" (Arabic).
    # Terminal/log output always stays in English so one-line log layouts
    # are never garbled by right-to-left text.
    bot_language: str = Field(default="en")
    # Local time (HH:MM) of the daily summary; empty turns it off.
    daily_summary_time: str = Field(default="22:00")

    # ------------------------------------------------------------------
    # Persistence file paths (relative to project dir)
    # ------------------------------------------------------------------
    risk_state_file: str = Field(default="logs/risk_state.json")
    pending_exits_file: str = Field(default="logs/pending_exits.json")
    # Broker deal ids already reported to Telegram; persisted so a restart
    # or a history backfill never resends old trade notifications. Empty
    # disables the file (in-memory tracking only).
    telegram_state_file: str = Field(default="logs/notified_deals.json")
    trade_ledger_file: str = Field(default="logs/trade_ledger.json")
    db_path: str = Field(default="data/trading_bot.sqlite")

    # ------------------------------------------------------------------
    # Logging
    # ------------------------------------------------------------------
    log_level: str = Field(default="INFO")
    log_dir: str = Field(default="logs")
    log_file: str = Field(default="hg-trading-bot.log")
    log_max_bytes: int = Field(default=5_000_000, gt=0)
    log_backup_count: int = Field(default=5, ge=0)

    # ------------------------------------------------------------------
    # Validators
    # ------------------------------------------------------------------
    @field_validator("rollover_time", "friday_no_entry_time")
    @classmethod
    def _validate_filter_times(cls, value: str) -> str:
        return cls._parse_hhmm("HH:MM filter time", value)

    @field_validator("daily_summary_time")
    @classmethod
    def _validate_daily_summary(cls, value: str) -> str:
        if not value.strip():
            return ""
        return cls._parse_hhmm("DAILY_SUMMARY_TIME", value)

    @field_validator("strategy")
    @classmethod
    def _validate_strategy(cls, value: str) -> str:
        normalized = str(value).strip().lower()
        if normalized not in {"ma_cross", "donchian"}:
            raise ValueError("STRATEGY must be 'ma_cross' or 'donchian'")
        return normalized

    @field_validator("bot_language")
    @classmethod
    def _validate_bot_language(cls, value: str) -> str:
        normalized = str(value).strip().lower()
        if normalized.startswith("ar"):
            return "ar"
        if normalized.startswith("en"):
            return "en"
        raise ValueError("BOT_LANGUAGE must be 'en' or 'ar'")

    @field_validator("broker")
    @classmethod
    def _validate_broker(cls, value: str) -> str:
        normalized = str(value).strip().lower()
        if normalized not in {"mt5", "binance"}:
            raise ValueError("BROKER must be 'mt5' or 'binance'")
        return normalized

    @staticmethod
    def _parse_hhmm(name: str, value: str) -> str:
        parts = value.strip().split(":")
        if len(parts) != 2:
            raise ValueError(f"{name} must be HH:MM, got {value!r}")
        try:
            hour, minute = int(parts[0]), int(parts[1])
        except ValueError as exc:
            raise ValueError(f"{name} must be HH:MM, got {value!r}") from exc
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError(f"{name} out of range: {value!r}")
        return f"{hour:02d}:{minute:02d}"

    @model_validator(mode="after")
    def _enforce_safe_mode(self) -> "Settings":
        """Refuse live / mainnet trading for every broker; demo/testnet only.

        MetaTrader5 must stay on a DEMO account and Binance must stay on the
        testnet. Real-money trading is never enabled by this repository.
        """
        if self.live_trading_enabled:
            raise ValueError(
                "LIVE_TRADING_ENABLED is true; live trading is disabled by design"
            )
        if self.trading_mode == TradingMode.LIVE:
            raise ValueError(
                "TRADING_MODE=live; live trading is disabled by design"
            )
        if self.broker == "mt5" and not self.mt5_demo_only:
            raise ValueError(
                "MT5_DEMO_ONLY is false; MetaTrader5 live trading is disabled "
                "(DEMO accounts only)"
            )
        if self.broker == "binance" and not self.binance_testnet:
            raise ValueError(
                "BINANCE_TESTNET is false; Binance mainnet trading is disabled "
                "by design (use the testnet)"
            )
        return self

    @model_validator(mode="after")
    def _validate_stop_band(self) -> "Settings":
        if self.stop_loss_min_pct > self.stop_loss_max_pct:
            raise ValueError(
                "STOP_LOSS_MIN_PCT must not exceed STOP_LOSS_MAX_PCT"
            )
        return self

    def is_demo(self) -> bool:
        """Return True when restricted to a demo/testnet account."""
        if self.broker == "mt5":
            return bool(self.mt5_demo_only)
        if self.broker == "binance":
            return bool(self.binance_testnet)
        return True

    def is_paper(self) -> bool:
        """Return True when only simulated money can be traded."""
        return (
            self.is_demo()
            and not self.live_trading_enabled
            and self.trading_mode == TradingMode.PAPER
        )

    def mt5_config(self) -> Dict[str, Any]:
        """Return the MetaTrader5 connection configuration dict."""
        return {
            "login": self.mt5_login,
            "password": self.mt5_password,
            "server": self.mt5_server,
        }

    def binance_config(self) -> Dict[str, Any]:
        """Return the Binance connection configuration dict."""
        return {
            "api_key": self.binance_api_key,
            "secret": self.binance_api_secret,
            "testnet": self.binance_testnet,
            "symbol": self.binance_symbol,
            "futures": self.binance_futures,
        }

    def gemini_config(self) -> Dict[str, Any]:
        """Return the Gemini LLM configuration dict."""
        return {
            "api_key": self.gemini_api_key,
            "model": self.gemini_model,
        }

    def committee_config(self) -> Dict[str, Any]:
        """Return the analyst-committee configuration dict."""
        return {
            "enabled": self.committee_enabled,
            "min_confidence": self.committee_min_confidence,
            "require_consensus": self.committee_require_consensus,
        }

    def supabase_config(self) -> Dict[str, Any]:
        """Return the Supabase state-publishing configuration dict."""
        return {
            "enabled": self.supabase_enabled,
            "url": self.supabase_url,
            "service_key": self.supabase_service_key,
            "publish_state": self.supabase_publish_state,
            "publish_signals": self.supabase_publish_signals,
            "publish_trades": self.supabase_publish_trades,
        }


def _env_bool(name: str, default: bool = False) -> bool:
    text = os.getenv(name, "").strip().lower()
    if not text:
        return default
    return text in {"1", "true", "yes", "y", "on"}


def _env_login(value: Optional[str]) -> int:
    """Parse ``MT5_LOGIN``; blank or placeholder text means "not set" (0)."""
    text = str(value or "").strip()
    return int(text) if text.isdigit() else 0


def _env_optional_float(name: str) -> Optional[float]:
    text = os.getenv(name, "").strip()
    return float(text) if text else None


def load_settings(env_file: Optional[str | Path] = None) -> Settings:
    """Load settings from environment (and optional ``.env`` file).

    Loads ``.env`` first so environment variables take precedence, then builds
    and validates the :class:`Settings` model.
    """
    _load_dotenv(env_file)
    return Settings(
        mt5_login=_env_login(os.getenv("MT5_LOGIN")),
        mt5_password=os.getenv("MT5_PASSWORD", ""),
        mt5_server=os.getenv("MT5_SERVER", ""),
        mt5_demo_only=os.getenv("MT5_DEMO_ONLY", "true").strip().lower() in {
            "1", "true", "yes", "y", "on",
        },
        mt5_symbol=os.getenv("MT5_SYMBOL", "XAUUSD"),
        mt5_timeframe=os.getenv("MT5_TIMEFRAME", "5 minutes"),
        mt5_deviation=int(os.getenv("MT5_DEVIATION", "10")),
        mt5_timeout_ms=int(os.getenv("MT5_TIMEOUT_MS", "60000")),
        mt5_server_utc_offset=_env_optional_float("MT5_SERVER_UTC_OFFSET"),
        trading_mode=TradingMode(
            os.getenv("TRADING_MODE", "paper").strip().lower()
        ),
        live_trading_enabled=os.getenv("LIVE_TRADING_ENABLED", "false").strip().lower() in {
            "1", "true", "yes", "y", "on",
        },
        broker=os.getenv("BROKER", "mt5").strip().lower() or "mt5",
        binance_api_key=os.getenv("BINANCE_API_KEY", ""),
        binance_api_secret=os.getenv("BINANCE_API_SECRET", ""),
        binance_testnet=os.getenv("BINANCE_TESTNET", "true").strip().lower() in {
            "1", "true", "yes", "y", "on",
        },
        binance_symbol=os.getenv("BINANCE_SYMBOL", "XAUUSDT").strip().upper(),
        binance_futures=os.getenv("BINANCE_FUTURES", "true").strip().lower() in {
            "1", "true", "yes", "y", "on",
        },
        gemini_api_key=os.getenv("GEMINI_API_KEY", ""),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.0-flash"),
        committee_enabled=os.getenv("COMMITTEE_ENABLED", "false").strip().lower() in {
            "1", "true", "yes", "y", "on",
        },
        committee_min_confidence=float(os.getenv("COMMITTEE_MIN_CONFIDENCE", "0.5")),
        committee_require_consensus=os.getenv(
            "COMMITTEE_REQUIRE_CONSENSUS", "false"
        ).strip().lower() in {"1", "true", "yes", "y", "on"},
        supabase_enabled=os.getenv("SUPABASE_ENABLED", "false").strip().lower() in {
            "1", "true", "yes", "y", "on",
        },
        supabase_url=os.getenv("SUPABASE_URL", "").strip(),
        supabase_service_key=os.getenv("SUPABASE_SERVICE_KEY", "").strip(),
        supabase_publish_state=os.getenv("SUPABASE_PUBLISH_STATE", "true").strip().lower() in {
            "1", "true", "yes", "y", "on",
        },
        supabase_publish_signals=os.getenv("SUPABASE_PUBLISH_SIGNALS", "true").strip().lower() in {
            "1", "true", "yes", "y", "on",
        },
        supabase_publish_trades=os.getenv("SUPABASE_PUBLISH_TRADES", "true").strip().lower() in {
            "1", "true", "yes", "y", "on",
        },
        state_api_enabled=os.getenv("STATE_API_ENABLED", "false").strip().lower() in {
            "1", "true", "yes", "y", "on",
        },
        state_api_host=os.getenv("STATE_API_HOST", "0.0.0.0").strip(),
        state_api_port=int(os.getenv("STATE_API_PORT", "8787")),
        watchlist=_env_list(os.getenv("WATCHLIST"), None)
        or [
            os.getenv("BINANCE_SYMBOL", "XAUUSDT").strip().upper()
            if os.getenv("BROKER", "mt5").strip().lower() == "binance"
            else os.getenv("MT5_SYMBOL", "XAUUSD").strip().upper()
        ],
        sleep_time=os.getenv("SLEEPTIME", "1M"),
        indicator_timeframe=os.getenv("INDICATOR_TIMEFRAME", "5 minutes"),
        indicator_lookback=int(os.getenv("INDICATOR_LOOKBACK", "200")),
        backtest_bars=int(os.getenv("BACKTEST_BARS", "20000")),
        backtest_commission_per_lot=_env_optional_float("BACKTEST_COMMISSION_PER_LOT"),
        ma_fast_period=int(os.getenv("MA_FAST_PERIOD", "10")),
        ma_slow_period=int(os.getenv("MA_SLOW_PERIOD", "30")),
        allow_short=os.getenv("ALLOW_SHORT", "true").strip().lower() in {
            "1", "true", "yes", "y", "on",
        },
        atr_period=int(os.getenv("ATR_PERIOD", "0")),
        atr_stop_multiple=float(os.getenv("ATR_STOP_MULTIPLE", "1.5")),
        atr_take_profit_multiple=float(os.getenv("ATR_TAKE_PROFIT_MULTIPLE", "3.0")),
        htf_timeframe=os.getenv("HTF_TIMEFRAME", "").strip(),
        htf_trend_period=int(os.getenv("HTF_TREND_PERIOD", "30")),
        strategy=os.getenv("STRATEGY", "ma_cross").strip().lower() or "ma_cross",
        donchian_period=int(os.getenv("DONCHIAN_PERIOD", "20")),
        donchian_ema_period=int(os.getenv("DONCHIAN_EMA_PERIOD", "200")),
        donchian_atr_period=int(os.getenv("DONCHIAN_ATR_PERIOD", "14")),
        donchian_stop_atr_multiple=float(
            os.getenv("DONCHIAN_STOP_ATR_MULTIPLE", "2.0")
        ),
        donchian_reward_risk=float(os.getenv("DONCHIAN_REWARD_RISK", "3.0")),
        time_filter_enabled=os.getenv("TIME_FILTER_ENABLED", "true").strip().lower() in {
            "1", "true", "yes", "y", "on",
        },
        market_timezone=os.getenv("MARKET_TIMEZONE", "America/New_York"),
        rollover_time=os.getenv("ROLLOVER_TIME", "17:00"),
        rollover_blackout_minutes=int(os.getenv("ROLLOVER_BLACKOUT_MINUTES", "15")),
        friday_no_entry_time=os.getenv("FRIDAY_NO_ENTRY_TIME", "17:00"),
        max_spread_pct=float(os.getenv("MAX_SPREAD_PCT", "0.0005")),
        news_events_file=os.getenv("NEWS_EVENTS_FILE", "").strip(),
        news_blackout_before_minutes=int(os.getenv("NEWS_BLACKOUT_BEFORE_MINUTES", "15")),
        news_blackout_after_minutes=int(os.getenv("NEWS_BLACKOUT_AFTER_MINUTES", "30")),
        news_sentiment_enabled=_env_bool("NEWS_SENTIMENT_ENABLED", False),
        news_feed_url=os.getenv("NEWS_FEED_URL", "").strip(),
        news_sentiment_cache_seconds=int(
            os.getenv("NEWS_SENTIMENT_CACHE_SECONDS", "900")
        ),
        news_sentiment_max_items=int(os.getenv("NEWS_SENTIMENT_MAX_ITEMS", "25")),
        news_sentiment_block_threshold=float(
            os.getenv("NEWS_SENTIMENT_BLOCK_THRESHOLD", "0.35")
        ),
        news_sentiment_fail_closed=_env_bool(
            "NEWS_SENTIMENT_FAIL_CLOSED", False
        ),
        news_feed_timeout_seconds=float(
            os.getenv("NEWS_FEED_TIMEOUT_SECONDS", "5.0")
        ),
        position_size_pct=float(os.getenv("POSITION_SIZE_PCT", "1.0")),
        max_position_notional=float(os.getenv("MAX_POSITION_NOTIONAL", "0")),
        max_portfolio_risk_pct=float(os.getenv("MAX_PORTFOLIO_RISK_PCT", "0.0025")),
        max_shares_per_trade=int(os.getenv("MAX_SHARES_PER_TRADE", "100")),
        max_lots_per_trade=_env_optional_float("MT5_MAX_LOTS_PER_TRADE"),
        max_concurrent_positions=int(os.getenv("MAX_CONCURRENT_POSITIONS", "1")),
        stop_loss_min_pct=float(os.getenv("STOP_LOSS_MIN_PCT", "0.0005")),
        stop_loss_max_pct=float(os.getenv("STOP_LOSS_MAX_PCT", "0.03")),
        stop_loss_pct=float(os.getenv("STOP_LOSS_PCT", "0.012")),
        take_profit_pct=float(os.getenv("TAKE_PROFIT_PCT", "0.04")),
        min_reward_risk_ratio=float(os.getenv("MIN_REWARD_RISK_RATIO", "1.0")),
        daily_loss_limit_enabled=os.getenv("DAILY_LOSS_LIMIT_ENABLED", "true").strip().lower() in {
            "1", "true", "yes", "y", "on",
        },
        daily_loss_limit_usd=float(os.getenv("DAILY_LOSS_LIMIT_USD", "250")),
        daily_loss_limit_pct=float(os.getenv("DAILY_LOSS_LIMIT_PCT", "0.0025")),
        supervisor_enabled=os.getenv("SUPERVISOR_ENABLED", "true").strip().lower() in {
            "1", "true", "yes", "y", "on",
        },
        supervisor_early_exit_stop_fraction=float(
            os.getenv("SUPERVISOR_EARLY_EXIT_STOP_FRACTION", "0.5")
        ),
        supervisor_breakeven_r=float(os.getenv("SUPERVISOR_BREAK_EVEN_R", "1.0")),
        supervisor_min_profit_r=float(os.getenv("SUPERVISOR_MIN_PROFIT_R", "0.5")),
        supervisor_trail_pct=float(os.getenv("SUPERVISOR_TRAIL_PCT", "0.005")),
        supervisor_trail_r=float(os.getenv("SUPERVISOR_TRAIL_R", "0.0")),
        indicator_cache_ttl=float(os.getenv("INDICATOR_CACHE_TTL", "30")),
        cache_maxsize=int(os.getenv("CACHE_MAXSIZE", "512")),
        telegram_token=os.getenv("TELEGRAM_TOKEN", ""),
        telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", ""),
        telegram_enabled=os.getenv("TELEGRAM_ENABLED", "false").strip().lower() in {
            "1", "true", "yes", "y", "on",
        },
        telegram_timeout=float(os.getenv("TELEGRAM_TIMEOUT", "5")),
        telegram_notify_signals=_env_bool("TELEGRAM_NOTIFY_SIGNALS", True),
        telegram_notify_trades=_env_bool("TELEGRAM_NOTIFY_TRADES", True),
        telegram_notify_risk_rejections=_env_bool(
            "TELEGRAM_NOTIFY_RISK_REJECTIONS", True,
        ),
        telegram_notify_order_failures=_env_bool(
            "TELEGRAM_NOTIFY_ORDER_FAILURES", True,
        ),
        telegram_notify_heartbeat=_env_bool("TELEGRAM_NOTIFY_HEARTBEAT", False),
        telegram_heartbeat_interval_minutes=int(
            os.getenv("TELEGRAM_HEARTBEAT_INTERVAL_MINUTES", "5"),
        ),
        telegram_risk_rejection_cooldown_minutes=int(
            os.getenv("TELEGRAM_RISK_REJECTION_COOLDOWN_MINUTES", "30"),
        ),
        daily_summary_time=os.getenv("DAILY_SUMMARY_TIME", "22:00"),
        bot_language=os.getenv("BOT_LANGUAGE", "en").strip().lower() or "en",
        risk_state_file=os.getenv("RISK_STATE_FILE", "logs/risk_state.json"),
        pending_exits_file=os.getenv("PENDING_EXITS_FILE", "logs/pending_exits.json"),
        telegram_state_file=os.getenv(
            "TELEGRAM_STATE_FILE", "logs/notified_deals.json",
        ),
        trade_ledger_file=os.getenv("TRADE_LEDGER_FILE", "logs/trade_ledger.json"),
        db_path=os.getenv("DB_PATH", "data/trading_bot.sqlite"),
        log_level=os.getenv("LOG_LEVEL", "INFO"),
        log_dir=os.getenv("LOG_DIR", "logs"),
        log_file=os.getenv("LOG_FILE", "tradingbot.log"),
        log_max_bytes=int(os.getenv("LOG_MAX_BYTES", "5000000")),
        log_backup_count=int(os.getenv("LOG_BACKUP_COUNT", "5")),
    )
