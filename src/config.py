"""
Central configuration using Pydantic Settings.
Reads all environment variables from .env and provides typed, validated config.
"""
from pathlib import Path
from typing import List, Optional
from pydantic_settings import BaseSettings
from pydantic import Field

_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


class Settings(BaseSettings):
    """All configuration for Moonshot-CEX trading bot."""

    # ── Exchange ────────────────────────────────────────────────────────────
    exchange_name: str = Field(default="gateio", alias="EXCHANGE_NAME")
    exchange_mode: str = Field(default="paper", alias="EXCHANGE_MODE", description="paper | demo | live")

    gateio_api_key: Optional[str] = Field(default=None, alias="GATEIO_API_KEY")
    gateio_api_secret: Optional[str] = Field(default=None, alias="GATEIO_API_SECRET")

    gateio_testnet_api_key: Optional[str] = Field(default=None, alias="GATEIO_TESTNET_API_KEY")
    gateio_testnet_secret_key: Optional[str] = Field(default=None, alias="GATEIO_TESTNET_SECRET_KEY")
    gateio_testnet_url: str = Field(default="https://api-testnet.gateapi.io/api/v4", alias="GATEIO_TESTNET_URL_Endpoint")

    binance_api_key: Optional[str] = Field(default=None, alias="BINANCE_API_KEY")
    binance_api_secret: Optional[str] = Field(default=None, alias="BINANCE_API_SECRET")

    binance_demo_api_key: Optional[str] = Field(default=None, alias="BINANCE_DEMO_API_KEY")
    binance_demo_api_secret: Optional[str] = Field(default=None, alias="BINANCE_DEMO_API_SECRET")
    binance_demo_url: str = Field(default="https://demo-api.binance.com", alias="BINANCE_DEMO_URL")

    # ── Binance Futures Testnet ──────────────────────────────────────────
    binance_futures_testnet_api_key: Optional[str] = Field(default=None, alias="BINANCE_FUTURES_TESTNET_API_KEY")
    binance_futures_testnet_api_secret: Optional[str] = Field(default=None, alias="BINANCE_FUTURES_TESTNET_API_SECRET")
    binance_futures_testnet_url: str = Field(default="https://testnet.binancefuture.com", alias="BINANCE_FUTURES_TESTNET_URL")

    # ── Binance Futures Live (USDⓈ-M mainnet) ────────────────────────────
    # Live futures endpoint. Used when EXCHANGE_MODE=live and TRADING_MODE=futures.
    # Falls back to binance_api_key / binance_api_secret declared above.
    binance_futures_url: str = Field(default="https://fapi.binance.com", alias="BINANCE_FUTURES_URL")

    # ── Futures / Leverage ───────────────────────────────────────────────
    trading_mode: str = Field(default="spot", alias="TRADING_MODE", description="spot | futures")
    futures_default_leverage: int = Field(default=3, alias="FUTURES_DEFAULT_LEVERAGE")
    futures_max_leverage: int = Field(default=10, alias="FUTURES_MAX_LEVERAGE")
    futures_min_leverage: int = Field(default=1, alias="FUTURES_MIN_LEVERAGE")
    futures_margin_type: str = Field(default="isolated", alias="FUTURES_MARGIN_TYPE", description="isolated | crossed")
    circuit_breaker_pct: float = Field(default=0.03, alias="CIRCUIT_BREAKER_PCT", description="Day loss % to trigger emergency close. 0.03=3% for spot, use 0.08+ for leveraged futures")

    kucoin_api_key: Optional[str] = Field(default=None, alias="KUCOIN_API_KEY")
    kucoin_api_secret: Optional[str] = Field(default=None, alias="KUCOIN_API_SECRET")
    kucoin_passphrase: Optional[str] = Field(default=None, alias="KUCOIN_PASSPHRASE")

    # ── Database ────────────────────────────────────────────────────────────
    mongo_url: str = Field(default="mongodb://localhost:27017", alias="MONGO_URL")
    db_name: str = Field(default="moonshot_cex", alias="DB_NAME")
    redis_url: str = Field(default="redis://localhost:6379/0", alias="REDIS_URL")
    redis_password: Optional[str] = Field(default=None, alias="REDIS_PASSWORD")

    # ── LLM ─────────────────────────────────────────────────────────────────
    llm_provider: str = Field(default="openrouter", alias="LLM_PROVIDER")
    openrouter_api_key: Optional[str] = Field(default=None, alias="OPENROUTER_API_KEY")
    # Accept both OPENROUTER_BASE_URL (set in .env) and legacy OPENROUTER_API_BASE_URL
    openrouter_base_url: str = Field(default="https://openrouter.ai/api/v1", alias="OPENROUTER_BASE_URL")
    # Primary chat model — used by ContextAgent and BigBrother
    openrouter_primary_model: str = Field(default="google/gemini-2.5-flash-lite-preview-09-2025", alias="OPENROUTER_MODEL")
    openrouter_secondary_model: str = Field(default="deepseek/deepseek-v3.2-exp", alias="OPENROUTER_SECONDARY_MODEL")
    openrouter_fallback_model: str = Field(default="google/gemini-2.5-flash-lite-preview-09-2025", alias="OPENROUTER_FALLBACK_MODEL")

    chiron_enabled: bool = Field(default=True, alias="CHIRON_ENABLED")
    chiron_llm_enabled: bool = Field(default=True, alias="CHIRON_LLM_ENABLED")
    chiron_interval_hours: int = Field(default=6, alias="CHIRON_INTERVAL_HOURS")
    chiron_lookback_hours: int = Field(default=72, alias="CHIRON_LOOKBACK_HOURS")
    chiron_override_ttl_hours: int = Field(default=12, alias="CHIRON_OVERRIDE_TTL_HOURS")
    chiron_min_trades_per_bucket: int = Field(default=15, alias="CHIRON_MIN_TRADES_PER_BUCKET")
    chiron_min_total_trades: int = Field(default=30, alias="CHIRON_MIN_TOTAL_TRADES")
    chiron_param_cooldown_hours: int = Field(default=24, alias="CHIRON_PARAM_COOLDOWN_HOURS")
    chiron_max_proposals_per_run: int = Field(default=6, alias="CHIRON_MAX_PROPOSALS_PER_RUN")
    chiron_auto_apply_low_risk: bool = Field(default=False, alias="CHIRON_AUTO_APPLY_LOW_RISK")
    chiron_require_consecutive_runs: int = Field(default=2, alias="CHIRON_REQUIRE_CONSECUTIVE_RUNS")
    chiron_promotion_enabled: bool = Field(default=True, alias="CHIRON_PROMOTION_ENABLED")
    chiron_promotion_file_path: str = Field(default="config/chiron_promotions.json", alias="CHIRON_PROMOTION_FILE_PATH")
    chiron_promotion_min_occurrences: int = Field(default=3, alias="CHIRON_PROMOTION_MIN_OCCURRENCES")
    chiron_promotion_lookback_runs: int = Field(default=8, alias="CHIRON_PROMOTION_LOOKBACK_RUNS")
    chiron_git_auto_commit: bool = Field(default=False, alias="CHIRON_GIT_AUTO_COMMIT")
    chiron_git_auto_push: bool = Field(default=False, alias="CHIRON_GIT_AUTO_PUSH")
    chiron_git_remote: str = Field(default="origin", alias="CHIRON_GIT_REMOTE")
    chiron_git_branch: str = Field(default="main", alias="CHIRON_GIT_BRANCH")
    chiron_git_committer_name: str = Field(default="Chiron Bot", alias="CHIRON_GIT_COMMITTER_NAME")
    chiron_git_committer_email: str = Field(default="chiron@moonshot.local", alias="CHIRON_GIT_COMMITTER_EMAIL")

    # ── Watcher ─────────────────────────────────────────────────────────────
    watcher_min_volume_24h_usd: float = Field(default=2_000_000.0, alias="WATCHER_MIN_VOLUME_24H_USD")
    watcher_top_n: int = Field(default=30, alias="WATCHER_TOP_N")  # was 20 — wider universe for dual-side

    # ── Analyzer ────────────────────────────────────────────────────────────
    analyzer_min_score: float = Field(default=40.0, alias="ANALYZER_MIN_SCORE")  # sideways=45, bear=50 after regime boost
    analyzer_top_n: int = Field(default=12, alias="ANALYZER_TOP_N")  # was 5 — need more pipeline for 6-10 positions
    analyzer_timeframes: List[str] = Field(default=["5m", "15m", "1h", "4h"], alias="ANALYZER_TIMEFRAMES")

    # ── Context Agent ────────────────────────────────────────────────────────
    context_agent_enabled: bool = Field(default=True, alias="CONTEXT_AGENT_ENABLED")
    context_cache_ttl: int = Field(default=900, alias="CONTEXT_CACHE_TTL")

    # ── Bayesian ────────────────────────────────────────────────────────────
    # Calibrated thresholds — each must be REACHABLE given priors 0.48-0.62.
    # CRITICAL: volatile/bear threshold must be HIGHER than normal, not lower.
    # Lower volatile threshold = easier to enter in bear = direct cause of bleeding.
    bayesian_threshold_normal: float = Field(default=0.45, alias="BAYESIAN_THRESHOLD_NORMAL")
    bayesian_threshold_volatile: float = Field(default=0.52, alias="BAYESIAN_THRESHOLD_VOLATILE")  # was 0.38 (inverted!)
    bayesian_threshold_safety: float = Field(default=0.58, alias="BAYESIAN_THRESHOLD_SAFETY")

    # ── Risk Management ─────────────────────────────────────────────────────
    max_positions: int = Field(default=3, alias="MAX_POSITIONS")
    max_portfolio_exposure_pct: float = Field(default=0.50, alias="MAX_PORTFOLIO_EXPOSURE_PCT")
    max_single_exposure_pct: float = Field(default=0.15, alias="MAX_SINGLE_EXPOSURE_PCT")
    max_risk_per_trade_pct: float = Field(default=0.08, alias="MAX_RISK_PER_TRADE_PCT")
    max_drawdown_pct: float = Field(default=0.15, alias="MAX_DRAWDOWN_PCT")
    daily_loss_limit_pct: float = Field(default=0.05, alias="DAILY_LOSS_LIMIT_PCT")
    max_daily_trades: int = Field(default=999, alias="MAX_DAILY_TRADES")
    # Whether to adopt exchange positions the bot didn't open. DEFAULT FALSE — adopting
    # creates phantom -$2249 ghost-close losses (DEGEN bug, $22K of accounting noise).
    # If you have manual positions, close them yourself; bot manages only what bot opens.
    adopt_orphan_positions: bool = Field(default=False, alias="ADOPT_ORPHAN_POSITIONS")
    consecutive_loss_threshold: int = Field(default=3, alias="CONSECUTIVE_LOSS_THRESHOLD")
    consecutive_loss_pause_minutes: int = Field(default=30, alias="CONSECUTIVE_LOSS_PAUSE_MINUTES")
    # DEPRECATED: initial_equity_usd is ignored at runtime.
    # Real equity is always fetched from the exchange before the swarm starts.
    # Keeping this field so .env files that set INITIAL_EQUITY_USD don't error.
    initial_equity_usd: float = Field(default=0.0, alias="INITIAL_EQUITY_USD")

    # ── Position Sizing ─────────────────────────────────────────────────────
    position_sizing_method: str = Field(default="half_kelly", alias="POSITION_SIZING_METHOD")
    kelly_fraction: float = Field(default=0.5, alias="KELLY_FRACTION")
    max_kelly_fraction: float = Field(default=0.40, alias="MAX_KELLY_FRACTION")                 # allow larger Kelly fractions
    min_trades_for_kelly: int = Field(default=10, alias="MIN_TRADES_FOR_KELLY")                 # Kelly kicks in after 10 trades

    # ── Exit Rules ──────────────────────────────────────────────────────────
    min_rr_ratio: float = Field(default=1.5, alias="MIN_RR_RATIO")
    stop_loss_pct: float = Field(default=-6.0, alias="STOP_LOSS_PCT")
    # Floor for strategy-emitted dynamic stop losses. Strategies that compute
    # SL from ATR can produce values like -0.7% in low-volatility chop, which
    # gets killed by normal noise. This caps how tight a strategy SL can go.
    min_strategy_stop_loss_pct: float = Field(default=-2.0, alias="MIN_STRATEGY_STOP_LOSS_PCT")
    trailing_stop_activate_pct: float = Field(default=0.6, alias="TRAILING_STOP_ACTIVATE_PCT")
    trailing_stop_distance_pct: float = Field(default=4.0, alias="TRAILING_STOP_DISTANCE_PCT")
    tier1_r_multiple: float = Field(default=2.0, alias="TIER1_R_MULTIPLE")
    tier1_exit_pct: float = Field(default=0.33, alias="TIER1_EXIT_PCT")
    tier2_r_multiple: float = Field(default=3.0, alias="TIER2_R_MULTIPLE")
    tier2_exit_pct: float = Field(default=0.30, alias="TIER2_EXIT_PCT")
    runner_trailing_stop_pct: float = Field(default=0.03, alias="RUNNER_TRAILING_STOP_PCT")
    time_exit_hours: float = Field(default=4.0, alias="TIME_EXIT_HOURS")
    max_sell_retries: int = Field(default=3, alias="MAX_SELL_RETRIES")
    momentum_recheck_interval_minutes: int = Field(default=30, alias="MOMENTUM_RECHECK_INTERVAL_MINUTES")  # was 5 — stop the 15-min chop
    symbol_cooldown_minutes: float = Field(default=30.0, alias="SYMBOL_COOLDOWN_MINUTES")  # min wait before re-entering same symbol after any non-TP exit
    exit_limit_poll_seconds: int = Field(default=3, alias="EXIT_LIMIT_POLL_SECONDS")
    exit_limit_initial_markup_bps: float = Field(default=8.0, alias="EXIT_LIMIT_INITIAL_MARKUP_BPS")
    exit_limit_reprice_step_bps: float = Field(default=6.0, alias="EXIT_LIMIT_REPRICE_STEP_BPS")
    exit_limit_final_cross_bps: float = Field(default=2.0, alias="EXIT_LIMIT_FINAL_CROSS_BPS")

    # ── Pyramiding ──────────────────────────────────────────────────────────
    pyramid_enabled: bool = Field(default=True, alias="PYRAMID_ENABLED")
    pyramid_max_adds: int = Field(default=2, alias="PYRAMID_MAX_ADDS")
    pyramid_min_r_to_add: float = Field(default=1.5, alias="PYRAMID_MIN_R_TO_ADD")
    shorts_enabled: bool = Field(default=False, alias="SHORTS_ENABLED")

    # ── Position Scaling ─────────────────────────────────────────────────────
    # When a signal fires for a symbol already held, scale instead of sell+rebuy.
    # If existing size is within ±N% of desired size → hold (no txn).
    # Outside that band → buy or sell only the delta.
    # Set to 0.0 to disable smart scaling (always re-enters as before).
    position_scale_tolerance_pct: float = Field(default=10.0, alias="POSITION_SCALE_TOLERANCE_PCT")

    # ── Symbol Whitelist (v7.5 — profitability-data-driven) ──────────────
    # Comma-separated list of base assets (e.g. "BTC,ETH,BNB,BCH,SOL").
    # Empty string = no restriction (legacy behavior).
    # Data (231 trades): majors 26% WR / alts 5% WR. Restricting to majors
    # changes EV from -$19.93/trade to ~+$4.40/trade.
    symbol_whitelist: str = Field(default="", alias="SYMBOL_WHITELIST")

    # ── Regime ──────────────────────────────────────────────────────────────
    regime_detection_interval_cycles: int = Field(default=10, alias="REGIME_DETECTION_INTERVAL_CYCLES")
    regime_bull_threshold: float = Field(default=3.0, alias="REGIME_BULL_THRESHOLD")
    regime_bear_threshold: float = Field(default=-3.0, alias="REGIME_BEAR_THRESHOLD")

    # ── Quant Mutator ────────────────────────────────────────────────────────
    quant_mutator_every_n_cycles: int = Field(default=5, alias="QUANT_MUTATOR_EVERY_N_CYCLES")
    mutator_high_win_rate: float = Field(default=0.65, alias="MUTATOR_HIGH_WIN_RATE")
    mutator_low_win_rate: float = Field(default=0.40, alias="MUTATOR_LOW_WIN_RATE")
    mutator_min_closed_trades: int = Field(default=5, alias="MUTATOR_MIN_CLOSED_TRADES")
    mutator_score_raise_step: float = Field(default=5.0, alias="MUTATOR_SCORE_RAISE_STEP")
    mutator_score_lower_step: float = Field(default=3.0, alias="MUTATOR_SCORE_LOWER_STEP")
    mutator_min_score_floor: float = Field(default=35.0, alias="MUTATOR_MIN_SCORE_FLOOR")  # raised from 15 — score can never drop below meaningful threshold
    mutator_min_score_ceiling: float = Field(default=60.0, alias="MUTATOR_MIN_SCORE_CEILING")

    # ── Agent / Swarm (Vibe-Trading uplift) ─────────────────────────────────
    agent_provider: str = Field(default="openrouter", alias="AGENT_PROVIDER")
    agent_model: Optional[str] = Field(default=None, alias="AGENT_MODEL")
    agent_token_budget: int = Field(default=40_000, alias="AGENT_TOKEN_BUDGET")
    agent_max_run_usd: float = Field(default=0.50, alias="AGENT_MAX_RUN_USD")
    agent_daily_usd_cap: float = Field(default=20.0, alias="AGENT_DAILY_USD_CAP")
    swarm_enabled: bool = Field(default=False, alias="SWARM_ENABLED")
    swarm_preset_path: str = Field(default="src/swarm/presets", alias="SWARM_PRESET_PATH")
    swarm_weight: float = Field(default=0.0, alias="SWARM_WEIGHT")
    swarm_veto_honored: bool = Field(default=True, alias="SWARM_VETO_HONORED")
    swarm_min_score: float = Field(default=60.0, alias="SWARM_MIN_SCORE")
    swarm_min_posterior: float = Field(default=0.55, alias="SWARM_MIN_POSTERIOR")
    swarm_max_per_cycle: int = Field(default=3, alias="SWARM_MAX_PER_CYCLE")
    swarm_task_timeout_ms: int = Field(default=8000, alias="SWARM_TASK_TIMEOUT_MS")
    swarm_max_run_usd: float = Field(default=0.50, alias="SWARM_MAX_RUN_USD")
    swarm_timeout_seconds: int = Field(default=30, alias="SWARM_TIMEOUT_SECONDS")
    # Per-symbol cooldown — don't re-evaluate the same symbol within this window.
    # Prevents the cycle (every ~30s) from hammering the LLM with the same setup.
    # Default 30 min: a setup that's still valid 30 min later is worth re-checking.
    swarm_per_symbol_cooldown_sec: int = Field(default=1800, alias="SWARM_PER_SYMBOL_COOLDOWN_SEC")
    # Global hourly rate limit — hard cap regardless of setups
    swarm_max_calls_per_hour: int = Field(default=8, alias="SWARM_MAX_CALLS_PER_HOUR")
    # Daily cost kill-switch — stop calling swarm if today's spend exceeds this
    swarm_daily_cost_cap_usd: float = Field(default=1.0, alias="SWARM_DAILY_COST_CAP_USD")
    memory_dir: str = Field(default="data/memory", alias="MEMORY_DIR")
    sessions_db_path: str = Field(default="data/sessions.db", alias="SESSIONS_DB_PATH")
    chiron_skill_writer: bool = Field(default=False, alias="CHIRON_SKILL_WRITER")
    shadow_engines_enabled: bool = Field(default=True, alias="SHADOW_ENGINES_ENABLED")  # v9.1: enabled by default for RS/carry shadow logging
    carry_min_apr: float = Field(default=0.20, alias="CARRY_MIN_APR")
    regime_oracle_version: str = Field(default="v1", alias="REGIME_ORACLE_VERSION")

    # ── v9.1 Funding Gate (Rec #2) ───────────────────────────────────────────
    # Maximum funding APR before entry is blocked (crowded = stop-hunt risk).
    # 40% APR = 0.000365 per 8h. Previous threshold was 164% APR (0.0015/8h) — too loose.
    funding_max_apr: float = Field(default=0.40, alias="FUNDING_MAX_APR")

    # ── v9.1 VWAP SL Cap (Rec #1) ────────────────────────────────────────────
    # Hard stop-loss ceiling for VWAP momentum breakout trades.
    # Avg loss was -$2.07; capping at -2.0% trims outlier losses.
    vwap_max_sl_pct: float = Field(default=-2.0, alias="VWAP_MAX_SL_PCT")

    # ── v9.1 Nightly Postmortem (Rec #8) ─────────────────────────────────────
    postmortem_enabled: bool = Field(default=True, alias="POSTMORTEM_ENABLED")
    # How many recent trades to evaluate in the walk-forward check
    postmortem_wf_lookback_trades: int = Field(default=20, alias="POSTMORTEM_WF_LOOKBACK_TRADES")
    # Minimum win rate gate: below this triggers circuit-breaker alert
    postmortem_min_wr_gate: float = Field(default=0.55, alias="POSTMORTEM_MIN_WR_GATE")

    # ── Timing ──────────────────────────────────────────────────────────────
    cycle_interval_seconds: int = Field(default=30, alias="SWARM_CYCLE_INTERVAL_SECONDS")
    network_error_wait_seconds: int = Field(default=45, alias="NETWORK_ERROR_WAIT_SECONDS")

    # ── Alerts ──────────────────────────────────────────────────────────────
    discord_webhook: Optional[str] = Field(default=None, alias="DISCORD_WEBHOOK")
    telegram_bot_token: Optional[str] = Field(default=None, alias="TELEGRAM_BOT_TOKEN")
    telegram_chat_id: Optional[str] = Field(default=None, alias="TELEGRAM_CHAT_ID")

    # ── Server ──────────────────────────────────────────────────────────────
    api_host: str = Field(default="0.0.0.0", alias="API_HOST")
    api_port: int = Field(default=8000, alias="API_PORT")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    model_config = {
        "env_file": str(_ENV_FILE),
        "env_file_encoding": "utf-8",
        "extra": "ignore",
        "populate_by_name": True,
    }


_settings: Optional[Settings] = None


def get_settings() -> Settings:
    """Get or create the global Settings singleton."""
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings
