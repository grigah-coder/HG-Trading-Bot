"""Application settings.

Validated configuration loaded from environment variables (optionally from a
``.env`` file). Every operational value lives here; nothing is hardcoded in
trading logic.

Default operating mode is paper trading only on **Binance Demo Trading**.
Live/mainnet trading is disabled and the settings validator rejects attempts
to enable it.
"""

from __future__ import annotations

import os
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import UUID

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
    # Operating mode (paper / Demo Trading only)
    # ------------------------------------------------------------------
    trading_mode: TradingMode = Field(default=TradingMode.PAPER)
    live_trading_enabled: bool = Field(default=False)

    # ------------------------------------------------------------------
    # Broker: Binance USD-M Futures (Demo Trading only).
    # binance_testnet is retained as a backwards-compatible field name.
    # ------------------------------------------------------------------
    binance_api_key: str = Field(default="")
    binance_api_secret: str = Field(default="")
    binance_testnet: bool = Field(default=True)
    binance_symbol: str = Field(default="BTCUSDT")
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
    # Supabase Auth UUID allowed to read this bot's published rows via RLS.
    supabase_owner_id: str = Field(default="")
    supabase_publish_state: bool = Field(default=True)
    supabase_publish_signals: bool = Field(default=True)
    supabase_publish_trades: bool = Field(default=True)

    # Phase C: built-in HTTP state API (fallback/polling channel).
    state_api_enabled: bool = Field(default=False)
    state_api_host: str = Field(default="127.0.0.1")
    state_api_port: int = Field(default=8787, ge=1, le=65535)

    # ------------------------------------------------------------------
    # Watchlist
    # ------------------------------------------------------------------
    watchlist: List[str] = Field(
        default_factory=lambda: ["BTCUSDT"]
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
    # Bars requested by ``--backtest``.
    backtest_bars: int = Field(default=100000, ge=100)
    # Commission charged by ``--backtest``, in account currency per lot per
    # fill. ``None``: whatever the contract specification says, normally 0.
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
    # Strategy selection: "ma_cross" (dual-SMA baseline), "donchian"
    # (Donchian channel breakout with an EMA trend filter), or
    # "mean_reversion" (Bollinger bounce with RSI confirmation).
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
    # Mean-reversion parameters (used when strategy="mean_reversion"):
    # enter long when a close that breached the lower Bollinger band
    # re-enters it while RSI turns up from oversold territory; mirror for
    # shorts at the upper band. Unlike the trend strategies, this one is
    # designed for range/scalp conditions on short timeframes, so the
    # regime filter only blocks entries in UNKNOWN/ABNORMAL/
    # HIGH_VOLATILITY states (see MeanReversionStrategy).
    mr_rsi_period: int = Field(default=14, ge=2)
    mr_rsi_oversold: float = Field(default=30.0, gt=0, lt=50)
    mr_rsi_overbought: float = Field(default=70.0, gt=50, lt=100)
    mr_bb_period: int = Field(default=20, ge=2)
    mr_bb_stddev: float = Field(default=2.0, gt=0)
    mr_atr_period: int = Field(default=14, ge=0)
    mr_stop_atr_multiple: float = Field(default=1.5, gt=0)
    mr_take_profit_atr_multiple: float = Field(default=2.0, gt=0)

    # New entries require a directional, non-abnormal market regime.
    # Exit signals are never suppressed by this filter.
    regime_filter_enabled: bool = Field(default=True)
    regime_lookback: int = Field(default=50, ge=20, le=500)
    regime_min_efficiency: float = Field(default=0.28, ge=0, le=1)
    regime_high_volatility_ratio: float = Field(default=2.5, gt=1)
    regime_max_atr_pct: float = Field(default=0.05, gt=0, lt=1)

    # Signal quality (strategy/quality.py): a deterministic [0, 1] score of
    # the independent evidence behind a crossover (EMA alignment + slope,
    # ADX/DI agreement, RSI momentum band, ATR sanity). The score is always
    # recorded on signal metadata for research; the *entry filter* is off by
    # default — enable it only after out-of-sample validation (research
    # harness --min-quality). MIN_SIGNAL_QUALITY of 0 disables the filter
    # even when enabled, and entries lacking enough history to score are
    # treated as low-quality (blocked) while the filter is active.
    signal_quality_filter_enabled: bool = Field(default=False)
    min_signal_quality: float = Field(default=0.0, ge=0, le=1)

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
    # High-impact USD news blackout. ``news_events_file`` is a CSV of
    # scheduled USD events; entries are blocked around those events.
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
    # Notional caps are full contract value (contracts * contract size *
    # price). Sizing is primarily by risk: quantity = (equity * per-trade
    # risk) / stop distance, rounded down to the contract step (see risk
    # rules). The notional caps remain as secondary ceilings; a
    # max_position_notional of 0 means "no absolute cap".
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
    max_contracts_per_trade: Optional[float] = Field(default=None, ge=0)
    max_concurrent_positions: int = Field(default=1, ge=0)
    # All percentage values are fractions of price (0.012 == 1.2%). The band
    # is a sanity guard against absurd stops; it must stay wide enough for
    # ATR-based stops on the timeframe.
    stop_loss_min_pct: float = Field(default=0.0005, gt=0, lt=1)
    stop_loss_max_pct: float = Field(default=0.03, gt=0, lt=1)
    stop_loss_pct: float = Field(default=0.012, gt=0, lt=1)
    take_profit_pct: float = Field(default=0.04, gt=0, lt=1)
    min_reward_risk_ratio: float = Field(default=1.0, ge=0)
    daily_loss_limit_enabled: bool = Field(default=True)
    daily_loss_limit_usd: float = Field(default=250.0, ge=0)
    daily_loss_limit_pct: float = Field(default=0.0025, ge=0, le=1)

    # ------------------------------------------------------------------
    # Daily performance management (entry-only restrictions; exits are
    # never blocked). Reaching the profit target stops new entries for the
    # rest of the market day while existing positions keep being managed.
    # Both target forms can be set; the lower one binds. A value of 0
    # disables that form; the whole target is off unless
    # daily_profit_target_enabled is true. max_trades_per_day /
    # max_consecutive_losses of 0 disable those rules. The cooldown is a
    # time-based pause after the consecutive-loss limit is hit; 0 minutes
    # pauses entries until the next market day. Position size is never
    # increased after losses (no martingale / recovery sizing).
    # ------------------------------------------------------------------
    daily_profit_target_enabled: bool = Field(default=False)
    daily_profit_target_usd: float = Field(default=0.0, ge=0)
    daily_profit_target_pct: float = Field(default=0.0, ge=0, le=1)
    max_trades_per_day: int = Field(default=0, ge=0)
    max_consecutive_losses: int = Field(default=0, ge=0)
    consecutive_loss_cooldown_minutes: int = Field(default=60, ge=0)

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
    supervisor_state_file: str = Field(default="logs/supervisor_state.json")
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
        return _parse_hhmm("HH:MM filter time", value)

    @field_validator("daily_summary_time")
    @classmethod
    def _validate_daily_summary(cls, value: str) -> str:
        if not value.strip():
            return ""
        return _parse_hhmm("DAILY_SUMMARY_TIME", value)

    @field_validator("strategy")
    @classmethod
    def _validate_strategy(cls, value: str) -> str:
        normalized = str(value).strip().lower()
        if normalized not in {"ma_cross", "donchian", "mean_reversion"}:
            raise ValueError(
                "STRATEGY must be 'ma_cross', 'donchian', or 'mean_reversion'"
            )
        return normalized

    @field_validator("supabase_owner_id")
    @classmethod
    def _validate_supabase_owner_id(cls, value: str) -> str:
        normalized = str(value or "").strip()
        if not normalized:
            return ""
        try:
            return str(UUID(normalized))
        except (TypeError, ValueError, AttributeError) as exc:
            raise ValueError("SUPABASE_OWNER_ID must be a valid Auth user UUID") from exc

    @field_validator("bot_language")
    @classmethod
    def _validate_bot_language(cls, value: str) -> str:
        normalized = str(value).strip().lower()
        if normalized.startswith("ar"):
            return "ar"
        if normalized.startswith("en"):
            return "en"
        raise ValueError("BOT_LANGUAGE must be 'en' or 'ar'")

    @model_validator(mode="after")
    def _enforce_safe_mode(self) -> "Settings":
        """Refuse live / mainnet trading; Demo Trading only.

        Binance must stay on the Demo Trading. Real-money trading is never
        enabled by this repository.
        """
        if self.supabase_enabled and not self.supabase_owner_id:
            raise ValueError(
                "SUPABASE_OWNER_ID is required when SUPABASE_ENABLED=true"
            )
        if self.live_trading_enabled:
            raise ValueError(
                "LIVE_TRADING_ENABLED is true; live trading is disabled by design"
            )
        if self.trading_mode == TradingMode.LIVE:
            raise ValueError(
                "TRADING_MODE=live; live trading is disabled by design"
            )
        if not self.binance_testnet:
            raise ValueError(
                "BINANCE_DEMO_TRADING is false; Binance mainnet trading is disabled "
                "by design (use Demo Trading)"
            )
        return self

    @model_validator(mode="after")
    def _validate_stop_band(self) -> "Settings":
        if self.stop_loss_min_pct > self.stop_loss_max_pct:
            raise ValueError(
                "STOP_LOSS_MIN_PCT must not exceed STOP_LOSS_MAX_PCT"
            )
        if self.mr_rsi_oversold >= self.mr_rsi_overbought:
            raise ValueError(
                "MR_RSI_OVERSOLD must be below MR_RSI_OVERBOUGHT"
            )
        return self

    def is_demo(self) -> bool:
        """Return True when restricted to a Demo Trading account."""
        return bool(self.binance_testnet)

    def is_paper(self) -> bool:
        """Return True when only simulated money can be traded."""
        return (
            self.is_demo()
            and not self.live_trading_enabled
            and self.trading_mode == TradingMode.PAPER
        )

    def binance_config(self) -> Dict[str, Any]:
        """Return the Binance connection configuration dict."""
        return {
            "api_key": self.binance_api_key,
            "secret": self.binance_api_secret,
            "demo_trading": self.binance_testnet,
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
            "owner_id": self.supabase_owner_id,
            "publish_state": self.supabase_publish_state,
            "publish_signals": self.supabase_publish_signals,
            "publish_trades": self.supabase_publish_trades,
        }


def _env_bool(name: str, default: bool = False) -> bool:
    text = os.getenv(name, "").strip().lower()
    if not text:
        return default
    return text in {"1", "true", "yes", "y", "on"}


def _parse_hhmm(name: str, value: str) -> str:
    """Validate and normalize an ``HH:MM`` time string."""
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
        trading_mode=TradingMode(
            os.getenv("TRADING_MODE", "paper").strip().lower()
        ),
        live_trading_enabled=os.getenv("LIVE_TRADING_ENABLED", "false").strip().lower() in {
            "1", "true", "yes", "y", "on",
        },
        binance_api_key=os.getenv("BINANCE_API_KEY", ""),
        binance_api_secret=os.getenv("BINANCE_API_SECRET", ""),
        binance_testnet=os.getenv(
            "BINANCE_DEMO_TRADING", os.getenv("BINANCE_TESTNET", "true")
        ).strip().lower() in {"1", "true", "yes", "y", "on"},
        binance_symbol=os.getenv("BINANCE_SYMBOL", "BTCUSDT").strip().upper(),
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
        supabase_owner_id=os.getenv("SUPABASE_OWNER_ID", "").strip(),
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
        state_api_host=os.getenv("STATE_API_HOST", "127.0.0.1").strip(),
        state_api_port=int(os.getenv("STATE_API_PORT", "8787")),
        watchlist=_env_list(os.getenv("WATCHLIST"), None)
        or [os.getenv("BINANCE_SYMBOL", "BTCUSDT").strip().upper()],
        sleep_time=os.getenv("SLEEPTIME", "1M"),
        indicator_timeframe=os.getenv("INDICATOR_TIMEFRAME", "5 minutes"),
        indicator_lookback=int(os.getenv("INDICATOR_LOOKBACK", "200")),
        backtest_bars=int(os.getenv("BACKTEST_BARS", "100000")),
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
        mr_rsi_period=int(os.getenv("MR_RSI_PERIOD", "14")),
        mr_rsi_oversold=float(os.getenv("MR_RSI_OVERSOLD", "30")),
        mr_rsi_overbought=float(os.getenv("MR_RSI_OVERBOUGHT", "70")),
        mr_bb_period=int(os.getenv("MR_BB_PERIOD", "20")),
        mr_bb_stddev=float(os.getenv("MR_BB_STDDEV", "2.0")),
        mr_atr_period=int(os.getenv("MR_ATR_PERIOD", "14")),
        mr_stop_atr_multiple=float(os.getenv("MR_STOP_ATR_MULTIPLE", "1.5")),
        mr_take_profit_atr_multiple=float(
            os.getenv("MR_TAKE_PROFIT_ATR_MULTIPLE", "2.0")
        ),
        regime_filter_enabled=_env_bool("REGIME_FILTER_ENABLED", True),
        regime_lookback=int(os.getenv("REGIME_LOOKBACK", "50")),
        regime_min_efficiency=float(os.getenv("REGIME_MIN_EFFICIENCY", "0.28")),
        regime_high_volatility_ratio=float(os.getenv("REGIME_HIGH_VOLATILITY_RATIO", "2.5")),
        regime_max_atr_pct=float(os.getenv("REGIME_MAX_ATR_PCT", "0.05")),
        signal_quality_filter_enabled=_env_bool(
            "SIGNAL_QUALITY_FILTER_ENABLED", False
        ),
        min_signal_quality=float(os.getenv("MIN_SIGNAL_QUALITY", "0")),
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
        max_contracts_per_trade=_env_optional_float("MAX_CONTRACTS_PER_TRADE"),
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
        daily_profit_target_enabled=_env_bool("DAILY_PROFIT_TARGET_ENABLED", False),
        daily_profit_target_usd=float(os.getenv("DAILY_PROFIT_TARGET_USD", "0")),
        daily_profit_target_pct=float(os.getenv("DAILY_PROFIT_TARGET_PCT", "0")),
        max_trades_per_day=int(os.getenv("MAX_TRADES_PER_DAY", "0")),
        max_consecutive_losses=int(os.getenv("MAX_CONSECUTIVE_LOSSES", "0")),
        consecutive_loss_cooldown_minutes=int(
            os.getenv("CONSECUTIVE_LOSS_COOLDOWN_MINUTES", "60")
        ),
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
        supervisor_state_file=os.getenv(
            "SUPERVISOR_STATE_FILE", "logs/supervisor_state.json"
        ),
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
