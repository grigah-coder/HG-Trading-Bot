"""Application entry point.

Usage::

    python -m trading_bot                       # runs the Binance Demo Trading engine
    python -m trading_bot --backtest            # one historical simulation
    python -m trading_bot --telegram-test       # checks the Telegram settings
    python -m trading_bot --reset-circuit-breaker  # clear a tripped breaker
    python -m trading_bot --reset-daily-state      # clear day-scoped risk pauses

Defaults to **Binance Demo Trading** trading only. Live/mainnet trading is
disabled by configuration.

Wires every phase component together:

    settings -> state ->
      data provider, broker adapter, risk engine, strategy,
      order manager, database, monitoring ->
        TradingEngine.run_forever()
"""

from __future__ import annotations

import sys
import time
import uuid
from typing import Any

from trading_bot.analysts import (
    Analyst,
    ATRAnalyst,
    BollingerAnalyst,
    MomentumAnalyst,
    SentimentAnalyst,
)
from trading_bot.api.publisher import HotReloadStatePublisher, StatePublisher
from trading_bot.api.server import StateAPIServer
from trading_bot.backtest.engine import (
    BacktestConfig,
    BacktestEngine,
    periods_per_year_for_timeframe,
)
from trading_bot.broker.binance_adapter import BinanceBrokerAdapter
from trading_bot.committee.engine import Committee
from trading_bot.config.settings import Settings, default_env_file, load_settings
from trading_bot.data.binance_provider import BinanceDataProvider
from trading_bot.data.news_sentiment import NewsSentimentProvider
from trading_bot.db.repository import Repository
from trading_bot.engine import TradingEngine
from trading_bot.exceptions import TradingBotError
from trading_bot.lifecycle import Lifecycle
from trading_bot.llm import build_gemini_client
from trading_bot.logging_config import configure_logging, get_logger
from trading_bot.monitoring.health import HealthMonitor
from trading_bot.monitoring.notifier import build_notifier, check_telegram
from trading_bot.order.manager import OrderManager
from trading_bot.risk.engine import RiskEngine
from trading_bot.scheduler import Scheduler
from trading_bot.state import AppState
from trading_bot.strategy.signals import MeanReversionStrategy
from trading_bot.supervisor.trade_supervisor import TradeSupervisor

logger = get_logger(__name__)

# Default scheduler cadence when SLEEPTIME is missing or unparseable.
_DEFAULT_SLEEP_SECONDS = 60.0
# Assumed slippage per fill in the backtest (about $0.20 on $4,000 gold).
_BACKTEST_SLIPPAGE_PCT = 0.00005
_SLEEP_UNITS = {"s": 1.0, "m": 60.0, "h": 3600.0}


def _parse_sleep_time(value: Any) -> float:
    """Parse a ``SLEEPTIME`` value such as ``"1M"``/``"30S"`` into seconds.

    A bare number is treated as seconds. Unknown or invalid values fall back
    to one minute so a typo cannot spin the loop at full speed.
    """
    if isinstance(value, (int, float)):
        return max(0.05, float(value))
    text = str(value or "").strip().lower()
    if not text:
        return _DEFAULT_SLEEP_SECONDS
    suffix = text[-1]
    try:
        if suffix in _SLEEP_UNITS:
            return max(0.05, float(text[:-1]) * _SLEEP_UNITS[suffix])
        return max(0.05, float(text))
    except ValueError:
        logger.warning(
            "Invalid SLEEPTIME %r; falling back to %.0fs",
            value, _DEFAULT_SLEEP_SECONDS,
        )
        return _DEFAULT_SLEEP_SECONDS


def _build_strategy(settings: Settings):
    """Build the bot's strategy: mean reversion (Bollinger + RSI bounce)."""
    return MeanReversionStrategy(
        settings=settings,
        rsi_period=settings.mr_rsi_period,
        rsi_oversold=settings.mr_rsi_oversold,
        rsi_overbought=settings.mr_rsi_overbought,
        bb_period=settings.mr_bb_period,
        bb_stddev=settings.mr_bb_stddev,
        stop_loss_pct=settings.stop_loss_pct,
        take_profit_pct=settings.take_profit_pct,
        atr_period=settings.mr_atr_period,
        atr_stop_multiple=settings.mr_stop_atr_multiple,
        atr_take_profit_multiple=settings.mr_take_profit_atr_multiple,
    )


def _build_committee(settings: Settings, news_provider):
    """Build the analyst committee (Gemini director, risk-gated).

    Returns ``None`` when the committee is disabled so the engine keeps its
    original single-strategy flow. The Gemini client is the default path; when
    no API key is present the committee falls back to deterministic weighted
    voting internally.
    """
    cfg = settings.committee_config()
    if not cfg.get("enabled", False):
        logger.info("Analyst committee disabled; using strategy signals only")
        return None

    allow_short = bool(getattr(settings, "allow_short", True))
    analysts: list[Analyst] = [
        BollingerAnalyst(
            bb_period=settings.mr_bb_period,
            bb_stddev=settings.mr_bb_stddev,
            rsi_period=settings.mr_rsi_period,
            rsi_oversold=settings.mr_rsi_oversold,
            rsi_overbought=settings.mr_rsi_overbought,
            allow_short=allow_short,
        ),
        MomentumAnalyst(allow_short=allow_short),
        ATRAnalyst(
            atr_period=settings.mr_atr_period,
            allow_short=allow_short,
        ),
        SentimentAnalyst(
            provider=news_provider, allow_short=allow_short,
        ),
    ]

    gemini_cfg = settings.gemini_config()
    llm = build_gemini_client(
        api_key=gemini_cfg.get("api_key", ""),
        model=gemini_cfg.get("model", "gemini-2.0-flash"),
    )
    if llm is not None:
        logger.info(
            "Analyst committee enabled with Gemini director (%s)",
            gemini_cfg.get("model"),
        )
    else:
        logger.warning(
            "Analyst committee enabled but GEMINI_API_KEY is not set; "
            "using weighted-vote fallback"
        )

    return Committee(
        analysts=analysts,
        llm=llm,
        min_confidence=cfg.get("min_confidence", 0.5),
        allow_short=allow_short,
        require_consensus=cfg.get("require_consensus", False),
    )


def _build_supervisor(settings: Settings):
    """Build the Phase B Trade Supervisor, or ``None`` when disabled."""
    if not getattr(settings, "supervisor_enabled", True):
        logger.warning("Trade supervisor disabled; verify protection at the broker")
        return None
    return TradeSupervisor(
        early_exit_stop_fraction=settings.supervisor_early_exit_stop_fraction,
        breakeven_r=settings.supervisor_breakeven_r,
        min_profit_r=settings.supervisor_min_profit_r,
        trail_pct=settings.supervisor_trail_pct,
        trail_r=settings.supervisor_trail_r,
        default_stop_pct=settings.stop_loss_pct,
        state_file=settings.supervisor_state_file,
    )


def _build_state_publisher(settings: Settings):
    """Build the Phase C Supabase state publisher (hot-reloadable).

    Always returns a publisher object: when Supabase is disabled or
    incomplete at startup it stays a no-op but re-reads ``.env`` while the
    bot runs, so fixing ``SUPABASE_*`` in ``.env`` reconnects the dashboard
    without stopping/restarting the trading process.
    """
    cfg = settings.supabase_config()
    initial: StatePublisher | None = None
    if not cfg.get("enabled", False):
        logger.info(
            "Supabase state publishing disabled at startup; edit SUPABASE_* "
            "in .env while the bot runs and publishing will auto-enable "
            "(no restart needed)"
        )
    elif not cfg.get("url") or not cfg.get("service_key") or not cfg.get("owner_id"):
        logger.warning(
            "SUPABASE_ENABLED=true requires SUPABASE_URL, SUPABASE_SERVICE_KEY "
            "and SUPABASE_OWNER_ID; publishing inactive until .env is fixed "
            "(hot-reload will enable it without a restart)"
        )
    else:
        initial = StatePublisher(
            url=cfg["url"],
            service_key=cfg["service_key"],
            owner_id=cfg["owner_id"],
            publish_state=cfg.get("publish_state", True),
            publish_signals=cfg.get("publish_signals", True),
            publish_trades=cfg.get("publish_trades", True),
        )
        logger.info(
            "Supabase state publishing enabled -> %s (auto-reloads if .env "
            "changes; no restart needed)",
            cfg["url"],
        )
    return HotReloadStatePublisher(default_env_file(), initial=initial)


def _build_components(settings, state: AppState):
    """Instantiate and wire all trading components.

    Returns a dict of component instances ready for injection into
    :class:`TradingEngine`.
    """
    # --- Broker: Binance USD-M Futures (Demo Trading) ------------------------
    cfg = settings.binance_config()
    broker_adapter = BinanceBrokerAdapter(
        api_key=cfg["api_key"],
        secret=cfg["secret"],
        demo_trading=cfg["demo_trading"],
        symbol=cfg["symbol"],
        futures=cfg["futures"],
    )
    data_provider = BinanceDataProvider(
        symbol=cfg["symbol"], futures=cfg["futures"],
        demo_trading=cfg["demo_trading"], timeframe=settings.indicator_timeframe,
    )
    logger.info(
        "Broker: Binance %s (%s)",
        "USD-M Futures" if cfg["futures"] else "Spot",
        "Demo Trading" if cfg["demo_trading"] else "LIVE DISABLED",
    )

    # --- Risk engine (sizes trades from the broker's contract specs) -----
    risk_engine = RiskEngine(
        settings=settings, state=state,
        instruments=broker_adapter.get_instrument,
    )

    # --- Strategy -------------------------------------------------------
    strategy = _build_strategy(settings)

    # --- News sentiment (shared by the engine and the sentiment analyst) --
    news_sentiment_provider = None
    if getattr(settings, "news_sentiment_enabled", False):
        news_sentiment_provider = NewsSentimentProvider(
            settings.news_feed_url,
            cache_seconds=settings.news_sentiment_cache_seconds,
            max_items=settings.news_sentiment_max_items,
            timeout=settings.news_feed_timeout_seconds,
        )

    # --- Phase A: analyst committee (Gemini director, risk-gated) ---------
    committee = _build_committee(settings, news_sentiment_provider)

    # --- Phase B: Trade Supervisor (active exit management) --------------
    supervisor = _build_supervisor(settings)

    # --- Phase C: State publisher (Supabase real-time) ------------------
    state_publisher = _build_state_publisher(settings)

    # --- Order manager --------------------------------------------------
    order_manager = OrderManager(broker_adapter=broker_adapter)

    # --- Database / persistence -----------------------------------------
    database = Repository(settings=settings)

    # --- Monitoring / alerting ------------------------------------------
    notifier = build_notifier(settings)
    monitoring = HealthMonitor(notifier=notifier)

    def _data_health() -> dict:
        """Report data health as freshness, not whether the market is open."""
        stale: list[str] = []
        for symbol in settings.watchlist:
            try:
                if not data_provider.is_data_fresh(symbol):
                    stale.append(symbol)
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": str(exc)}
        return {"ok": not stale, "stale_symbols": stale}

    monitoring.add_component("broker", broker_adapter.is_connected)
    monitoring.add_component("data", _data_health)
    monitoring.add_component("risk", lambda: not risk_engine.is_halted())
    # The risk engine loads its persisted breaker state on construction;
    # mirror that onto the monitor so health is correct before iteration 1.
    if risk_engine.is_halted():
        monitoring.set_circuit_breaker(True, "risk engine halted at startup")

    # Attach to state for cross-component visibility.
    state.data_provider = data_provider
    state.broker_adapter = broker_adapter
    state.risk_engine = risk_engine
    state.strategy = strategy
    state.order_manager = order_manager
    state.database = database
    state.monitoring = monitoring
    state.committee = committee
    state.supervisor = supervisor
    state.state_publisher = state_publisher

    return {
        "data_provider": data_provider,
        "broker_adapter": broker_adapter,
        "risk_engine": risk_engine,
        "strategy": strategy,
        "order_manager": order_manager,
        "database": database,
        "monitoring": monitoring,
        "committee": committee,
        "supervisor": supervisor,
        "state_publisher": state_publisher,
        "news_sentiment_provider": news_sentiment_provider,
    }


def main(backtest: bool = False) -> int:
    """Run the Binance Demo Trading engine (or a backtest when ``backtest`` is true)."""
    configure_logging()
    settings = load_settings()
    logger.info(
        "Starting HG Trading Bot (mode=%s, demo_trading=%s, backtest=%s)",
        settings.trading_mode,
        settings.is_demo(),
        backtest,
    )

    # Validate broker credentials before constructing any broker/data
    # components so we fail fast with a clear message. The broker adapter
    # additionally refuses to send orders unless it is in Demo Trading.
    if (
        not str(getattr(settings, "binance_api_key", "") or "").strip()
        or not str(getattr(settings, "binance_api_secret", "") or "").strip()
    ):
        logger.critical(
            "Binance credentials are missing in .env. Copy .env.example to "
            ".env and fill in BINANCE_API_KEY / BINANCE_API_SECRET from your "
            "Binance Demo Trading account (BINANCE_DEMO_TRADING=true). Mainnet trading "
            "is disabled by design."
        )
        return 2

    state = AppState()

    try:
        if backtest:
            # Backtest mode: run a single historical simulation and exit.
            return _run_backtest(settings)
        components = _build_components(settings, state)
    except TradingBotError as exc:
        logger.critical("Could not start: %s", exc)
        return 1

    broker_adapter = components["broker_adapter"]
    news_sentiment_provider = components.get("news_sentiment_provider")
    engine = TradingEngine(
        settings=settings,
        state=state,
        data_provider=components["data_provider"],
        broker_adapter=components["broker_adapter"],
        risk_engine=components["risk_engine"],
        strategy=components["strategy"],
        order_manager=components["order_manager"],
        database=components["database"],
        monitoring=components["monitoring"],
        news_sentiment_provider=news_sentiment_provider,
        committee=components.get("committee"),
        supervisor=components.get("supervisor"),
        state_publisher=components.get("state_publisher"),
    )

    try:
        engine.validate()
        broker_adapter.verify_connection()
    except Exception as exc:  # noqa: BLE001
        logger.critical("Validation failed: %s", exc)
        broker_adapter.close()
        return 2

    monitoring = components["monitoring"]
    scheduler = Scheduler(
        state,
        interval_seconds=_parse_sleep_time(settings.sleep_time),
    )
    lifecycle = Lifecycle(state)
    lifecycle.on_stop(monitoring.close)
    lifecycle.on_stop(broker_adapter.close)
    # Hooks run in reverse order: report first, while the broker can answer.
    lifecycle.on_stop(engine.reporter.stopped)
    lifecycle.install_signal_handlers()

    # Phase C: optional built-in HTTP state API (fallback/polling channel).
    state_api: StateAPIServer | None = None
    if getattr(settings, "state_api_enabled", False):
        state_api = StateAPIServer(
            engine,
            host=settings.state_api_host,
            port=settings.state_api_port,
        )
        try:
            state_api.start()
        except Exception as exc:  # noqa: BLE001
            logger.warning("State API server failed to start: %s", exc)
            state_api = None

    try:
        # Recover fills/positions/orders before the first trading decision.
        engine.reconcile_startup()
        lifecycle.start(f"session-{uuid.uuid4().hex[:8]}")
        engine.reporter.started()
        scheduler.start(engine.run_iteration)
        while state.is_running() and scheduler.is_running():
            time.sleep(1.0)
    except KeyboardInterrupt:
        logger.info("Interrupted by user")
    finally:
        scheduler.stop()
        if state_api is not None:
            try:
                state_api.stop()
            except Exception as exc:  # noqa: BLE001
                logger.warning("State API stop reported: %s", exc)
        try:
            lifecycle.stop()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Lifecycle stop reported: %s", exc)
        lifecycle.restore_signal_handlers()
    return 0


def _run_backtest(settings: Settings) -> int:
    """Run a one-off backtest over the last ``BACKTEST_BARS`` closed bars."""
    # Simulated trades must not read or change the live bot's risk state.
    settings = settings.model_copy(update={"risk_state_file": ""})
    cfg = settings.binance_config()
    broker = BinanceBrokerAdapter(
        api_key=cfg["api_key"],
        secret=cfg["secret"],
        demo_trading=cfg["demo_trading"],
        symbol=cfg["symbol"],
        futures=cfg["futures"],
    )
    data_provider = BinanceDataProvider(
        symbol=cfg["symbol"], futures=cfg["futures"],
        demo_trading=cfg["demo_trading"], timeframe=settings.indicator_timeframe,
    )
    try:
        broker.verify_connection()
        bars: dict[str, list[dict]] = {}
        specs = {}
        for symbol in settings.watchlist:
            symbol_bars = data_provider.get_historical_bars(
                symbol, settings.backtest_bars, settings.indicator_timeframe,
            )
            if symbol_bars:
                bars[symbol] = symbol_bars
                specs[symbol] = broker.get_instrument(symbol)
    finally:
        broker.close()

    if not bars:
        logger.critical(
            "Backtest aborted: the broker returned no bars for the watchlist."
        )
        return 1

    if settings.backtest_commission_per_lot is None and not any(
        spec.commission_per_lot or spec.commission_per_fill for spec in specs.values()
    ):
        logger.warning(
            "Backtest charges no commission: Binance reports none. If your "
            "setup pays commission, set BACKTEST_COMMISSION_PER_LOT in .env"
        )
    engine = BacktestEngine(
        config=BacktestConfig(
            initial_capital=100_000.0,
            slippage_pct=_BACKTEST_SLIPPAGE_PCT,
            commission_per_lot=settings.backtest_commission_per_lot,
            spread_usd=max(spec.spread for spec in specs.values()),
            # Binance crypto markets trade 24/7, unlike the 23-hour gold
            # session used by the instrument-specific CFD backtest defaults.
            periods_per_year=periods_per_year_for_timeframe(
                settings.indicator_timeframe, 1440.0,
            ),
        ),
        settings=settings,
        instruments=specs.__getitem__,
    )
    risk_engine = RiskEngine(settings=settings, instruments=specs.__getitem__)
    result = engine.run(bars, _build_strategy(settings), risk_engine)
    for symbol, symbol_bars in bars.items():
        logger.info(
            "Backtest data: %s, %d bars, %s to %s", symbol, len(symbol_bars),
            symbol_bars[0]["timestamp"], symbol_bars[-1]["timestamp"],
        )
        if len(symbol_bars) < settings.backtest_bars:
            logger.warning(
                "Historical data shortfall for %s: requested %d closed bars, "
                "received %d. The exchange may not expose the full requested "
                "history on this Demo market endpoint.",
                symbol, settings.backtest_bars, len(symbol_bars),
            )
    logger.info(
        "Backtest costs: full spread and slippage on every fill, plus "
        "commission, funding from the broker spec and the simulated daily "
        "loss limit"
    )
    logger.info(
        "Backtest complete: final_equity=%.2f total_return=%.4f "
        "trades=%d sharpe=%.3f max_drawdown=%.4f",
        result.final_equity,
        result.total_return,
        result.metrics.get("trade_count", 0),
        result.metrics.get("sharpe", 0.0),
        result.metrics.get("max_drawdown", 0.0),
    )
    logger.info(
        "Trade quality: win_rate=%.1f%% profit_factor=%s expectancy=%.2f "
        "gross_profit=%.2f gross_loss=%.2f avg_win=%.2f avg_loss=%.2f "
        "breakeven=%d avg_holding_bars=%.1f",
        result.metrics.get("win_rate", 0.0) * 100.0,
        (
            f"{result.metrics['profit_factor']:.3f}"
            if result.metrics.get("profit_factor", 0.0) != float("inf")
            else "inf"
        ),
        result.metrics.get("expectancy", 0.0),
        result.metrics.get("gross_profit", 0.0),
        result.metrics.get("gross_loss", 0.0),
        result.metrics.get("average_win", 0.0),
        result.metrics.get("average_loss", 0.0),
        int(result.metrics.get("breakeven_count", 0.0)),
        result.metrics.get("average_holding_bars", 0.0),
    )
    logger.info(
        "Daily consistency: profitable_days=%d losing_days=%d "
        "profitable_day_pct=%.1f%% avg_daily_pnl=%.2f best_day=%.2f "
        "worst_day=%.2f max_daily_loss=%.2f trades_per_day=%.2f "
        "max_consec_wins=%d max_consec_losses=%d",
        int(result.metrics.get("daily_profitable_days", 0.0)),
        int(result.metrics.get("daily_losing_days", 0.0)),
        result.metrics.get("daily_profitable_day_pct", 0.0) * 100.0,
        result.metrics.get("daily_avg_pnl", 0.0),
        result.metrics.get("daily_best_pnl", 0.0),
        result.metrics.get("daily_worst_pnl", 0.0),
        result.metrics.get("daily_max_loss", 0.0),
        result.metrics.get("daily_trades_per_day", 0.0),
        int(result.metrics.get("max_consecutive_wins", 0.0)),
        int(result.metrics.get("max_consecutive_losses", 0.0)),
    )
    if len(result.trades) < 30:
        logger.warning(
            "Backtest sample is too small for reliable strategy evaluation "
            "(%d completed trades; aim for at least 30, preferably 100+).",
            len(result.trades),
        )
    return 0


def _reset_risk_cli(action: str) -> int:
    """Apply a risk-state reset without starting the trading loop."""
    configure_logging()
    settings = load_settings()
    risk = RiskEngine(settings=settings)
    if action == "circuit-breaker":
        risk.reset_circuit_breaker()
        logger.info(
            "Circuit breaker cleared (halt_reason was %r)",
            risk.halt_reason,
        )
        return 0
    if action == "daily-state":
        risk.reset_daily_state()
        logger.info("Daily risk/performance state reset")
        return 0
    logger.error("Unknown risk reset action: %s", action)
    return 1


if __name__ == "__main__":
    if "--telegram-test" in sys.argv:
        configure_logging()
        sys.exit(0 if check_telegram(load_settings()) else 1)
    if "--reset-circuit-breaker" in sys.argv:
        sys.exit(_reset_risk_cli("circuit-breaker"))
    if "--reset-daily-state" in sys.argv:
        sys.exit(_reset_risk_cli("daily-state"))
    backtest = "--backtest" in sys.argv
    sys.exit(main(backtest=backtest))
