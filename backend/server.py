"""
Moonshot-CEX — FastAPI backend + autonomous trading swarm.
All agents are initialized here and run in a background async loop.
"""

import asyncio
import json
import sys
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import uvicorn
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from loguru import logger
from motor.motor_asyncio import AsyncIOMotorClient
import numpy as np
import pandas as pd
from prometheus_client import generate_latest

# ── Path setup so src/ is importable ─────────────────────────────────────────
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.config import get_settings
from src.logger import setup_logging
from src.redis_client import RedisClient
from src.exchange_ccxt import ExchangeConnector, FuturesExchangeConnector
from src.watcher import WatcherAgent
from src.analyzer import AnalyzerAgent
from src.context_agent import ContextAgent
from src.bayesian_engine import BayesianDecisionEngine
from src.execution_core import ExecutionCore, FuturesExecutionCore
from src.position_manager import PositionManager, Position
from src.risk_manager import RiskManager
from src.quant_mutator import QuantMutator
from src.bigbrother import BigBrotherAgent
from src.alerts import AlertManager
from src.metrics import account_equity, portfolio_value
from src.performance_tracker import PerformanceTracker
from src.strategy_manager import StrategyManager, compute_old_strategy_merge_cap
from src.strategies.regime_engine import RegimeEngine
from src.leverage_engine import LeverageEngine
from src.chiron import ChironCoach
from src.agent.providers import build_provider
from src.agent.skills import SkillLoader
from src.agent.persistent_memory import PersistentMemory
from src.agent.tools import ToolRegistry
from src.swarm.engine import SwarmEngine
from src.swarm.preset_loader import PresetLoader
from src.swarm.advice import SwarmAdvice
from src.tools.moonshot_data_tool import MoonshotDataTool
from src.tools.remember_tool import RememberTool
from src.tools.load_skill_tool import LoadSkillTool
from src.engines.carry_engine import FundingCarryEngine, FundingOpportunity
from src.engines.live_carry_engine import LiveFundingCarryEngine
from src.engines.live_stat_arb_engine import LiveStatArbEngine
from src.engines.relative_strength_engine import RelativeStrengthAsset, RelativeStrengthEngine
from src.engines.stat_arb_engine import PairCandidate, StatArbEngine
from src.portfolio.shadow_logger import ShadowIntentLogger
from src.portfolio.regime_oracle import RegimeOracleV2
from src.portfolio.regime_features import compute_features
from src.research.warehouse import Warehouse
from src.entry_confluence import (
    choppy_pause_breadth_threshold,
    effective_regime_for_breadth,
    is_mean_rev_setup,
    is_vwap_long_setup,
    passes_choppy_pause_bypass,
    passes_short_live_gates,
    score_symbol_confluence,
    should_block_vwap_long,
)
from src.tradfi_filter import is_tradfi_blocked_symbol
from src.position_sizing import (
    apply_deferred_size_adjustments,
    format_size_multipliers,
    is_live_playbook_blocked,
    should_apply_margin_floor,
)
from src.live_playbook import (
    filter_shadow_blocked_from_queue,
    is_green_tape_rocket,
    passes_directional_funding_gate,
)

def _rocket_confluence_macro_half_ok(
    conf_score: float, regime: str, breadth_pct_up5: float, cfg
) -> bool:
    """Green tape: macro misalignment → half-size, not hard block."""
    if not is_green_tape_rocket(regime, breadth_pct_up5, cfg):
        return False
    return conf_score >= float(getattr(cfg, "green_tape_confluence_half_min", 65.0))
from src.restart_pnl import try_backfill_restart_pnl
from src.signal_merge import merge_pipeline_setups

# ── Global state ──────────────────────────────────────────────────────────────
cfg = get_settings()
setup_logging(
    debug=cfg.log_level == "DEBUG",
    log_file=cfg.log_level and "backend/backend.log" or "backend/backend.log",
)

STATE: dict = {
    "running": False,
    "paused": False,
    "emergency_stop": False,
    "cycle_count": 0,
    "mode": "paper",
    "regime": "sideways",
    "regime_params": {},
    "regime_capital": {
        "max_exposure_pct": 0.82,
        "size_mult": 0.92,
        "max_single_pct": 0.15,
        "max_positions": 6,
    },
    # NOTE: 0.0 = equity not yet known. Will be set from exchange at startup.
    # NEVER use a hardcoded value here — position sizing must be based on real account size.
    "current_equity": 0.0,
    "peak_equity": 0.0,
    "day_pnl_usd": 0.0,
    "day_pnl_pct": 0.0,
    "total_pnl_usd": 0.0,
    "_cb_day_start_equity": 0.0,
    "_cb_day_date": "",
    "last_cycle_at": 0,
    "last_watcher_candidates": [],
    "last_setups": [],
    "last_decisions": [],
    "recent_events": [],
    "start_time": 0.0,
    "equity_history": [],
    "confirmed_issues": [],
    "chiron": {},
    "chiron_active_overrides": {},
    "chiron_promoted_overrides": {},
}

_ws_clients: list[WebSocket] = []
_mongo_client: Optional[AsyncIOMotorClient] = None
_db = None

# ── Agent instances (set in lifespan) ────────────────────────────────────────
_exchange: Optional[ExchangeConnector] = None
_redis: Optional[RedisClient] = None
_watcher: Optional[WatcherAgent] = None
_analyzer: Optional[AnalyzerAgent] = None
_context: Optional[ContextAgent] = None
_bayesian: Optional[BayesianDecisionEngine] = None
_execution: Optional[ExecutionCore] = None
_position_manager: Optional[PositionManager] = None
_risk_manager: Optional[RiskManager] = None
_quant_mutator: Optional[QuantMutator] = None
_bigbrother: Optional[BigBrotherAgent] = None
_alerts: Optional[AlertManager] = None
_chiron: Optional[ChironCoach] = None
_min_score_live: float = cfg.analyzer_min_score
_bayesian_threshold_live: float = cfg.bayesian_threshold_normal
_swarm_task: Optional[asyncio.Task] = None
_chiron_task: Optional[asyncio.Task] = None
_consecutive_zero_setups: int = (
    0  # cycles with 0 setups; drought relief triggers at 200
)
_strategy_manager: Optional[StrategyManager] = None
_regime_engine: Optional[RegimeEngine] = None
_futures_exchange: Optional[FuturesExchangeConnector] = None
_futures_execution: Optional[FuturesExecutionCore] = None
_leverage_engine: Optional[LeverageEngine] = None
_carry_engine: Optional[FundingCarryEngine] = None
_live_carry_engine: Optional[LiveFundingCarryEngine] = None
_live_stat_arb_engine: Optional[LiveStatArbEngine] = None
_rs_engine: Optional[RelativeStrengthEngine] = None
_stat_arb_engine: Optional[StatArbEngine] = None
_shadow_logger: Optional[ShadowIntentLogger] = None
_regime_oracle_v2: Optional[RegimeOracleV2] = None
_warehouse: Optional[Warehouse] = None
_regime_v2_cache: dict = {"cycle": 0, "ts": 0, "label": "unknown", "features": {}}

# ── Intelligence layer (swarm/agent) ─────────────────────────────────────────
_skill_loader: Optional[SkillLoader] = None
_persistent_memory: Optional[PersistentMemory] = None
_tool_registry: Optional[ToolRegistry] = None
_swarm_engine: Optional[SwarmEngine] = None
_preset_loader: Optional[PresetLoader] = None
_last_swarm_advice: Optional[SwarmAdvice] = None
_swarm_latency_ms_recent: deque[int] = deque(maxlen=50)
_swarm_timeout_recent: deque[int] = deque(maxlen=50)
# Per-symbol cooldown timestamps {symbol: monotonic_ts_of_last_call}
_swarm_last_call_per_symbol: dict[str, float] = {}
# Sliding window of all swarm call timestamps (monotonic) for rate limit
_swarm_call_timestamps: deque[float] = deque(maxlen=500)
# Sliding window of (utc_epoch, cost_usd) tuples for daily cost cap
_swarm_call_costs: deque[tuple[float, float]] = deque(maxlen=2000)
_nightly_research_task: Optional[asyncio.Task] = None
# Cached set of symbols with LIVE exchange positions — updated at startup + every
# orphan sweep. Used as a safety net to prevent duplicate opens when crash recovery
# misses a position (the BTR 3× bug: transient API → bot lost track → re-entered).
_exchange_open_symbols: set[str] = set()

# ── v6.0 OVERHAUL: dynamic symbol blacklist ──────────────────────────────────
# Symbols with 0% win rate across 4+ closed trades are blacklisted.
# Refreshed at startup and every 50 swarm cycles from MongoDB trade history.
_symbol_blacklist: set[str] = set()
_blacklist_refresh_cycle: int = 0
_BLACKLIST_REFRESH_INTERVAL = 50  # refresh every 50 cycles (~25 min)
_BLACKLIST_MIN_TRADES = (
    4  # v7.6: raised 3→4 to avoid false-positive (BTC had 8 trades, some wins)
)


async def _refresh_symbol_blacklist():
    """Scan closed trades in MongoDB and blacklist symbols with 0% win rate (4+ trades)."""
    global _symbol_blacklist
    if _db is None:
        return
    try:
        pipeline = [
            {"$match": {"status": "closed"}},
            {
                "$group": {
                    "_id": "$symbol",
                    "total": {"$sum": 1},
                    "wins": {"$sum": {"$cond": [{"$gt": ["$pnl_usd", 0]}, 1, 0]}},
                }
            },
            {"$match": {"total": {"$gte": _BLACKLIST_MIN_TRADES}, "wins": 0}},
        ]
        cursor = _db.trades.aggregate(pipeline)
        bad_symbols = set()
        async for doc in cursor:
            sym = doc["_id"]
            if sym:
                bad_symbols.add(sym)
        if bad_symbols != _symbol_blacklist:
            logger.info(
                f"[Blacklist] Updated: {len(bad_symbols)} symbols with 0% WR "
                f"({', '.join(sorted(bad_symbols)[:10])}{'...' if len(bad_symbols) > 10 else ''})"
            )
        _symbol_blacklist = bad_symbols
    except Exception as e:
        logger.warning(f"[Blacklist] Refresh error: {e}")


def _apply_chiron_overrides(overrides: dict):
    STATE["chiron_active_overrides"] = dict(overrides)
    _sync_chiron_overrides()


def _clear_chiron_overrides():
    STATE["chiron_active_overrides"] = {}
    _sync_chiron_overrides()


def _extract_promoted_overrides(artifact: dict | None) -> dict:
    promotions = (artifact or {}).get("promotions") or {}
    return {
        "source": "chiron_promotions",
        "updated_at": (artifact or {}).get("updated_at"),
        "setup_size_mult": dict(promotions.get("setup_size_mult") or {}),
        "setup_pause_minutes": {},
        "regime_weight_mult": dict(promotions.get("regime_weight_mult") or {}),
        "proposal_keys": list(((artifact or {}).get("metadata") or {}).get("promoted_keys") or []),
    }


def _merge_regime_weights(base: dict | None, overlay: dict | None) -> dict:
    merged: dict[str, dict[str, float]] = {
        str(regime): {str(strategy): float(mult) for strategy, mult in weights.items()}
        for regime, weights in (base or {}).items()
        if isinstance(weights, dict)
    }
    for regime, weights in (overlay or {}).items():
        if not isinstance(weights, dict):
            continue
        merged.setdefault(str(regime), {}).update(
            {str(strategy): float(mult) for strategy, mult in weights.items()}
        )
    return merged


def _sync_chiron_overrides():
    promoted = STATE.get("chiron_promoted_overrides") or {}
    active = STATE.get("chiron_active_overrides") or {}
    merged_setup_size = dict(promoted.get("setup_size_mult") or {})
    merged_setup_size.update(active.get("setup_size_mult") or {})
    merged_regime_weights = _merge_regime_weights(
        promoted.get("regime_weight_mult"),
        active.get("regime_weight_mult"),
    )
    if _risk_manager:
        _risk_manager.set_runtime_setup_overrides(
            size_mult=merged_setup_size,
            pause_minutes=active.get("setup_pause_minutes"),
        )
    if _regime_engine:
        _regime_engine.set_runtime_weight_overrides(merged_regime_weights)


def _set_chiron_promoted_overrides(artifact: dict | None):
    STATE["chiron_promoted_overrides"] = _extract_promoted_overrides(artifact)
    _sync_chiron_overrides()


def _record_swarm_advice(advice: SwarmAdvice, timed_out: bool = False) -> None:
    _swarm_latency_ms_recent.append(int(max(0, advice.latency_ms)))
    _swarm_timeout_recent.append(1 if timed_out else 0)


def _swarm_should_call(symbol: str) -> tuple[bool, str]:
    """Return (allowed, reason). Enforces 3-layer rate limit before LLM call:

    1. Per-symbol cooldown (default 30 min) — same setup keeps re-appearing
       on every 30s cycle; no need to ask the LLM the same question.
    2. Hourly cap — hard ceiling on calls/hour regardless of setups.
    3. Daily cost cap — kill switch when today's spend exceeds budget.
    """
    now_mono = time.monotonic()
    now_utc = time.time()

    # Layer 3: daily cost cap (cheapest check first)
    cost_cap = float(getattr(cfg, "swarm_daily_cost_cap_usd", 1.0))
    if cost_cap > 0:
        day_start = now_utc - 86400.0
        spent = sum(c for ts, c in _swarm_call_costs if ts >= day_start)
        if spent >= cost_cap:
            return False, f"daily_cost_cap_hit:${spent:.4f}>=${cost_cap:.2f}"

    # Layer 2: hourly call limit
    hourly_cap = int(getattr(cfg, "swarm_max_calls_per_hour", 8))
    if hourly_cap > 0:
        hour_ago = now_mono - 3600.0
        recent = sum(1 for t in _swarm_call_timestamps if t >= hour_ago)
        if recent >= hourly_cap:
            return False, f"hourly_cap_hit:{recent}/{hourly_cap}"

    # Layer 1: per-symbol cooldown
    cooldown_sec = float(getattr(cfg, "swarm_per_symbol_cooldown_sec", 1800))
    if cooldown_sec > 0:
        last = _swarm_last_call_per_symbol.get(symbol, 0.0)
        elapsed = now_mono - last if last else 1e9
        if elapsed < cooldown_sec:
            remaining = int(cooldown_sec - elapsed)
            return False, f"per_symbol_cooldown:{remaining}s_remaining"

    return True, "ok"


def _swarm_record_call(symbol: str, cost_usd: float) -> None:
    """Record a swarm call for rate-limit accounting."""
    now_mono = time.monotonic()
    _swarm_last_call_per_symbol[symbol] = now_mono
    _swarm_call_timestamps.append(now_mono)
    if cost_usd > 0:
        _swarm_call_costs.append((time.time(), float(cost_usd)))


def _swarm_rate_limit_snapshot() -> dict:
    """Stats for /api/intelligence/status."""
    now_mono = time.monotonic()
    now_utc = time.time()
    hour_ago = now_mono - 3600.0
    day_start = now_utc - 86400.0
    return {
        "calls_last_hour": sum(1 for t in _swarm_call_timestamps if t >= hour_ago),
        "cost_last_24h_usd": round(
            sum(c for ts, c in _swarm_call_costs if ts >= day_start), 4
        ),
        "symbols_in_cooldown": len(_swarm_last_call_per_symbol),
    }


def _swarm_latency_snapshot() -> dict:
    if not _swarm_latency_ms_recent:
        return {
            "last_latency_ms": 0,
            "p50_latency_ms_last_50": 0,
            "p95_latency_ms_last_50": 0,
            "timeouts_last_50": 0,
        }
    latencies = list(_swarm_latency_ms_recent)
    return {
        "last_latency_ms": int(latencies[-1]),
        "p50_latency_ms_last_50": int(np.percentile(latencies, 50)),
        "p95_latency_ms_last_50": int(np.percentile(latencies, 95)),
        "timeouts_last_50": int(sum(_swarm_timeout_recent)),
    }


def _refresh_chiron_overrides():
    active = STATE.get("chiron_active_overrides") or {}
    expires_at = int(active.get("expires_at") or 0)
    if active and expires_at and time.time() >= expires_at:
        logger.info("[Chiron] Active runtime overrides expired")
        _clear_chiron_overrides()


async def _run_chiron_review(manual: bool = False) -> dict:
    if not _chiron:
        return {"ok": False, "status": "not_ready", "manual": manual}
    result = await _chiron.review(
        current_regime=STATE.get("regime", "sideways"),
        current_equity=STATE.get("current_equity", 0.0),
        current_min_score=_min_score_live,
        current_bayesian_threshold=_bayesian_threshold_live,
    )
    if result.get("promotion"):
        _set_chiron_promoted_overrides(result["promotion"].get("artifact"))
    if result.get("applied_overrides"):
        _apply_chiron_overrides(result["applied_overrides"])
        if _alerts:
            try:
                await _alerts.send(
                    f"🧠 CHIRON applied {len(result['applied_overrides'].get('proposal_keys', []))} low-risk override(s).",
                    priority="low",
                )
            except Exception:
                pass
    _refresh_chiron_overrides()
    result["active_overrides"] = dict(STATE.get("chiron_active_overrides") or {})
    result["promoted_overrides"] = dict(STATE.get("chiron_promoted_overrides") or {})
    STATE["chiron"] = result
    return result


async def _chiron_loop():
    logger.info("[Chiron] Loop started.")
    await asyncio.sleep(min(60, max(5, cfg.cycle_interval_seconds)))
    while STATE["running"]:
        try:
            await _run_chiron_review()
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"[Chiron] Cycle error: {e}")
        await asyncio.sleep(max(300, cfg.chiron_interval_hours * 3600))
    logger.info("[Chiron] Loop ended.")


async def _run_nightly_postmortem() -> dict:
    """Nightly walk-forward circuit breaker + optional LLM postmortem (Rec #8 — v9.1).

    Runs once per day at ~midnight UTC. Checks last N closed trades for
    performance degradation. If WR < cfg.postmortem_min_wr_gate, halts new entries
    by setting emergency_stop and fires an alert. Also logs structured summary.
    """
    if _db is None:
        return {"status": "skipped", "reason": "db_not_ready"}

    lookback = int(getattr(cfg, "postmortem_wf_lookback_trades", 20))
    min_wr = float(getattr(cfg, "postmortem_min_wr_gate", 0.55))

    try:
        cursor = _db.trades.find({"status": "closed"}).sort("closed_at", -1).limit(lookback)
        recent_trades = await cursor.to_list(length=lookback)
    except Exception as e:
        logger.warning(f"[Postmortem] DB query failed: {e}")
        return {"status": "error", "reason": str(e)}

    if len(recent_trades) < 5:
        logger.info(f"[Postmortem] Only {len(recent_trades)} recent trades — skipping WF gate")
        return {"status": "skipped", "reason": "insufficient_trades"}

    wins = sum(1 for t in recent_trades if float(t.get("pnl_usd", 0)) > 0)
    losses = len(recent_trades) - wins
    wr = wins / len(recent_trades)
    total_pnl = sum(float(t.get("pnl_usd", 0)) for t in recent_trades)
    avg_win = (
        sum(float(t["pnl_usd"]) for t in recent_trades if float(t.get("pnl_usd", 0)) > 0) / max(wins, 1)
    )
    avg_loss = (
        sum(float(t["pnl_usd"]) for t in recent_trades if float(t.get("pnl_usd", 0)) <= 0) / max(losses, 1)
    )
    pf = abs(avg_win * wins / (avg_loss * losses)) if losses > 0 and avg_loss != 0 else float("inf")

    logger.info(
        f"[Postmortem] Last {len(recent_trades)} trades: WR={wr:.1%} PF={pf:.2f} "
        f"PnL=${total_pnl:.2f} wins={wins} losses={losses}"
    )

    # Walk-forward circuit breaker
    if wr < min_wr and len(recent_trades) >= lookback:
        logger.warning(
            f"[Postmortem] CIRCUIT BREAKER: WR={wr:.1%} < {min_wr:.0%} threshold "
            f"in last {len(recent_trades)} trades. Flagging for review."
        )
        if _alerts:
            await _alerts.send(
                f"⚠️ Postmortem Circuit Breaker\\n"
                f"Last {len(recent_trades)} trades: WR={wr:.1%} (min={min_wr:.0%})\\n"
                f"PF={pf:.2f} | PnL=${total_pnl:.2f}\\n"
                f"ACTION: Review strategy performance before deploying more capital.",
                priority="high",
            )

    # Optional LLM postmortem swarm
    postmortem_enabled = bool(getattr(cfg, "postmortem_enabled", True))
    if postmortem_enabled and _swarm_engine and cfg.swarm_enabled and _preset_loader:
        try:
            pm_preset = _preset_loader.load("postmortem_review")
            pm_advice = await _swarm_engine.run(
                preset=pm_preset,
                inputs={
                    "lookback_hours": 24,
                    "focus_area": "exit_timing,entry_quality,regime_alignment",
                },
                budget_usd=0.30,
                timeout_seconds=120,
            )
            logger.info(
                f"[Postmortem] LLM review complete: verdict={pm_advice.verdict} "
                f"cost=${pm_advice.cost_usd:.4f}"
            )
        except Exception as e:
            logger.warning(f"[Postmortem] LLM review failed (non-blocking): {e}")

    return {
        "status": "ok",
        "trades_reviewed": len(recent_trades),
        "win_rate": wr,
        "profit_factor": pf,
        "total_pnl_usd": total_pnl,
        "circuit_breaker_triggered": wr < min_wr and len(recent_trades) >= lookback,
    }


async def _postmortem_loop():
    """Schedule nightly postmortem at ~00:05 UTC daily (Rec #8 — v9.1)."""
    logger.info("[Postmortem] Nightly loop started.")
    # Wait until first midnight UTC
    import datetime as _dt
    await asyncio.sleep(30)  # brief startup delay
    while STATE["running"]:
        now_utc = _dt.datetime.now(_dt.timezone.utc)
        # Next midnight UTC + 5 min
        next_run = now_utc.replace(hour=0, minute=5, second=0, microsecond=0)
        if next_run <= now_utc:
            next_run = next_run + _dt.timedelta(days=1)
        sleep_secs = (next_run - now_utc).total_seconds()
        logger.info(f"[Postmortem] Next run in {sleep_secs/3600:.1f}h at {next_run.strftime('%Y-%m-%d %H:%M UTC')}")
        await asyncio.sleep(sleep_secs)
        if not STATE["running"]:
            break
        try:
            result = await _run_nightly_postmortem()
            logger.info(f"[Postmortem] Nightly run complete: {result}")
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"[Postmortem] Nightly run error: {e}")
    logger.info("[Postmortem] Loop ended.")


# ── Lifespan ──────────────────────────────────────────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    await _startup()
    yield
    await _shutdown()


async def _startup():
    global _mongo_client, _db, _exchange, _redis, _watcher, _analyzer, _context
    global _bayesian, _execution, _position_manager, _risk_manager, _quant_mutator
    global _bigbrother, _alerts, _swarm_task, _chiron, _chiron_task
    global _futures_exchange, _futures_execution, _leverage_engine
    global _live_carry_engine, _live_stat_arb_engine
    global _carry_engine, _rs_engine, _stat_arb_engine, _shadow_logger
    global _regime_oracle_v2, _warehouse

    logger.info("=" * 60)
    logger.info("  MOONSHOT-CEX  starting up")
    logger.info(f"  Exchange: {cfg.exchange_name} | Mode: {cfg.exchange_mode}")
    logger.info(f"  Initial equity: ${cfg.initial_equity_usd:,.2f}")
    logger.info("=" * 60)

    # v7.8.1: Startup smoke test. Catches deploy-drift where the running process
    # loaded an older module version (e.g. stale __pycache__ or half-deployed
    # file) that no longer exposes methods backend/server.py depends on. The
    # error is loud and fatal — better to fail startup than to silently crash
    # every cycle as happened during v7.8 with `get_all_positions`.
    _required_pm_methods = (
        "get_all_positions",
        "get_position_for_symbol",
        "get_bot_exposure_usd",
    )
    from src.position_manager import PositionManager as _PM_CLS

    _missing_pm = [m for m in _required_pm_methods if not hasattr(_PM_CLS, m)]
    if _missing_pm:
        raise RuntimeError(
            f"[Startup] PositionManager is missing required methods: {_missing_pm}. "
            "Clear __pycache__ and redeploy — this is a stale-bytecode regression."
        )
    logger.info(
        f"[Startup] PositionManager surface OK ({len(_required_pm_methods)} methods verified)"
    )

    # MongoDB
    _mongo_client = AsyncIOMotorClient(cfg.mongo_url)
    _db = _mongo_client[cfg.db_name]
    logger.info(f"MongoDB connected: {cfg.mongo_url} db={cfg.db_name}")

    # Redis
    _redis = RedisClient(cfg.redis_url, cfg.redis_password)
    await _redis.connect()

    # Alerts
    _alerts = AlertManager(
        discord_webhook=cfg.discord_webhook,
        telegram_token=cfg.telegram_bot_token,
        telegram_chat_id=cfg.telegram_chat_id,
    )

    # Exchange connector
    _exchange = _build_exchange()
    await _exchange.initialize()

    # Agents
    _watcher = WatcherAgent(
        exchange=_exchange,
        redis=_redis,
        min_volume_24h_usd=cfg.watcher_min_volume_24h_usd,
        min_volume_bull_usd=cfg.watcher_min_volume_bull_usd,
        top_n=cfg.watcher_top_n,
        shorts_enabled=cfg.shorts_enabled,
    )
    _analyzer = AnalyzerAgent(
        exchange=_exchange,
        redis=_redis,
        timeframes=cfg.analyzer_timeframes,
        min_score=cfg.analyzer_min_score,
        top_n=cfg.analyzer_top_n,
    )
    _context = ContextAgent(
        openrouter_api_key=cfg.openrouter_api_key or "",
        model=cfg.openrouter_primary_model,  # Gemini Flash — works with standard chat API
        base_url=cfg.openrouter_base_url,
        redis=_redis,
        cache_ttl=cfg.context_cache_ttl,
        enabled=cfg.context_agent_enabled and bool(cfg.openrouter_api_key),
    )
    _bayesian = BayesianDecisionEngine(
        mode="normal",
        threshold_normal=cfg.bayesian_threshold_normal,
        threshold_volatile=cfg.bayesian_threshold_volatile,
        threshold_safety=cfg.bayesian_threshold_safety,
    )
    _execution = ExecutionCore(
        exchange=_exchange,
        exchange_mode=cfg.exchange_mode,
        max_retries=cfg.max_sell_retries,
    )
    _position_manager = PositionManager(
        execution=_execution,
        trailing_activate_pct=cfg.trailing_stop_activate_pct,
        trailing_distance_pct=cfg.trailing_stop_distance_pct,
        tier1_exit_pct=cfg.tier1_exit_pct,
        tier2_exit_pct=cfg.tier2_exit_pct,
        time_exit_hours=cfg.time_exit_hours,
        pyramid_enabled=cfg.pyramid_enabled,
        pyramid_max_adds=cfg.pyramid_max_adds,
        pyramid_min_r=cfg.pyramid_min_r_to_add,
        max_sell_retries=cfg.max_sell_retries,
        stop_loss_pct=cfg.stop_loss_pct,
        momentum_recheck_interval_minutes=cfg.momentum_recheck_interval_minutes,
        symbol_cooldown_minutes=cfg.symbol_cooldown_minutes,
        symbol_cooldown_stop_minutes=cfg.symbol_cooldown_stop_minutes,
        symbol_cooldown_stop_choppy_minutes=cfg.symbol_cooldown_stop_choppy_minutes,
        symbol_cooldown_trail_minutes=cfg.symbol_cooldown_trail_minutes,
        time_exit_early_loss_pct=cfg.time_exit_early_loss_pct,
        time_exit_early_loss_hours_choppy=cfg.time_exit_early_loss_hours_choppy,
        time_exit_early_loss_hours_sideways=cfg.time_exit_early_loss_hours_sideways,
        early_breakeven_mfe_pct=cfg.early_breakeven_mfe_pct,
        early_breakeven_mfe_pct_bull=cfg.early_breakeven_mfe_pct_bull,
        breakeven_r_multiple=cfg.breakeven_r_multiple,
        breakeven_r_multiple_bull=cfg.breakeven_r_multiple_bull,
        bull_trail_activate_pct=cfg.bull_trail_activate_pct,
        bull_tier1_r_multiple=cfg.bull_tier1_r_multiple,
        bull_tier1_exit_pct=cfg.bull_tier1_exit_pct,
        tier1_r_multiple=cfg.tier1_r_multiple,
    )
    _risk_manager = RiskManager(
        max_positions=cfg.max_positions,
        max_portfolio_exposure_pct=cfg.max_portfolio_exposure_pct,
        max_single_exposure_pct=cfg.max_single_exposure_pct,
        max_risk_per_trade_pct=cfg.max_risk_per_trade_pct,
        max_drawdown_pct=cfg.max_drawdown_pct,
        daily_loss_limit_pct=cfg.daily_loss_limit_pct,
        consecutive_loss_threshold=cfg.consecutive_loss_threshold,
        consecutive_loss_pause_minutes=cfg.consecutive_loss_pause_minutes,
        kelly_fraction=cfg.kelly_fraction,
        max_kelly_fraction=cfg.max_kelly_fraction,
        min_trades_for_kelly=cfg.min_trades_for_kelly,
        max_daily_trades=cfg.max_daily_trades,
        correlation_guard_max_alts_bull=cfg.correlation_guard_max_alts_bull,
        correlation_guard_max_alts_sideways=cfg.correlation_guard_max_alts_sideways,
        correlation_guard_max_alts_bear=cfg.correlation_guard_max_alts_bear,
        correlation_guard_max_alts_choppy=cfg.correlation_guard_max_alts_choppy,
        correlation_guard_bull_hot_breadth_pct=cfg.correlation_guard_bull_hot_breadth_pct,
        correlation_guard_max_alts_bull_hot=cfg.correlation_guard_max_alts_bull_hot,
        correlation_guard_weak_breadth_pct=cfg.correlation_guard_weak_breadth_pct,
        correlation_guard_max_alts_weak_breadth=cfg.correlation_guard_max_alts_weak_breadth,
        max_entries_per_cycle=cfg.max_entries_per_cycle,
        # Pass 0.0 — will be overridden with real exchange equity during startup.
        # This prevents the risk manager from using a stale/config-defined equity value.
        initial_equity=0.0,
    )
    _quant_mutator = QuantMutator(
        every_n_cycles=cfg.quant_mutator_every_n_cycles,
        high_win_rate=cfg.mutator_high_win_rate,
        low_win_rate=cfg.mutator_low_win_rate,
        min_closed_trades=cfg.mutator_min_closed_trades,
        score_raise_step=cfg.mutator_score_raise_step,
        score_lower_step=cfg.mutator_score_lower_step,
        min_score_floor=cfg.mutator_min_score_floor,
        min_score_ceiling=cfg.mutator_min_score_ceiling,
    )
    
    global _live_carry_engine
    _live_carry_engine = LiveFundingCarryEngine(cfg)
    
    _bigbrother = BigBrotherAgent(
        risk_manager=_risk_manager,
        bayesian_engine=_bayesian,
        alerts=_alerts,
        carry_engine=_live_carry_engine,
        regime_detection_interval_cycles=cfg.regime_detection_interval_cycles,
        bull_threshold=cfg.regime_bull_threshold,
        bear_threshold=cfg.regime_bear_threshold,
        max_drawdown_pct=cfg.max_drawdown_pct,
        daily_loss_limit_pct=cfg.daily_loss_limit_pct,
        stop_loss_pct=cfg.stop_loss_pct,
        trailing_activate_pct=cfg.trailing_stop_activate_pct,
        trailing_distance_pct=cfg.trailing_stop_distance_pct,
        time_exit_hours=cfg.time_exit_hours,
    )

    # ── Strategy Manager (multi-strategy YOLO engine) ────────────────────
    global _strategy_manager
    _strategy_manager = StrategyManager(
        exchange=_exchange,
        config={
            "max_total_positions": cfg.max_positions,
            "max_per_strategy": max(2, cfg.max_positions // 2),
            "signal_cooldown_seconds": 60,
            "scalper": {
                "scan_interval_seconds": 10,
                "min_volume_24h": 1_000_000,
                "tp1_pct": 0.5,
                "tp2_pct": 1.0,
                "sl_pct": -0.5,
                "trail_activate_pct": 0.6,
                "trail_distance_pct": 0.4,
                "max_hold_minutes": 15,
                "min_score": 55,
            },
            "breakout": {
                "scan_interval_seconds": 30,
                "min_volume_24h": 2_000_000,
                "tp1_pct": 1.5,
                "tp2_pct": 3.0,
                "sl_pct": -1.5,
                "trail_activate_pct": 1.5,
                "trail_distance_pct": 1.0,
                "max_hold_minutes_loser": 120,
                "max_hold_minutes_hard": 240,
                "min_score": 55,
            },
            "mean_reversion": {
                "scan_interval_seconds": 20,
                "min_volume_24h": 1_500_000,
                "tp1_pct": 1.0,
                "tp2_pct": 2.0,
                "sl_pct": -1.2,
                "trail_activate_pct": 1.0,
                "trail_distance_pct": 0.6,
                "max_hold_minutes_loser": 60,
                "max_hold_minutes_hard": 180,
                "min_score": 55,
            },
        },
    )
    logger.info(
        f"[Startup] StrategyManager initialized: {_strategy_manager.active_strategies}"
    )

    # ── Regime Engine v7.0 (adaptive multi-strategy) ──────────────────────
    global _regime_engine
    _regime_engine = RegimeEngine(exchange=_exchange)
    logger.info(
        f"[Startup] RegimeEngine v7.0 initialized: {_regime_engine.strategy_names}"
    )
    _chiron = ChironCoach(
        db=_db,
        risk_manager=_risk_manager,
        regime_engine=_regime_engine,
        openrouter_api_key=cfg.openrouter_api_key,
        openrouter_base_url=cfg.openrouter_base_url,
        openrouter_model=cfg.openrouter_primary_model,
        openrouter_fallback_model=cfg.openrouter_fallback_model,
        enabled=cfg.chiron_enabled,
        llm_enabled=cfg.chiron_llm_enabled,
        interval_hours=cfg.chiron_interval_hours,
        lookback_hours=cfg.chiron_lookback_hours,
        override_ttl_hours=cfg.chiron_override_ttl_hours,
        min_trades_per_bucket=cfg.chiron_min_trades_per_bucket,
        min_total_trades=cfg.chiron_min_total_trades,
        param_cooldown_hours=cfg.chiron_param_cooldown_hours,
        max_proposals_per_run=cfg.chiron_max_proposals_per_run,
        auto_apply_low_risk=cfg.chiron_auto_apply_low_risk,
        require_consecutive_runs=cfg.chiron_require_consecutive_runs,
        promotion_enabled=cfg.chiron_promotion_enabled,
        promotion_file_path=cfg.chiron_promotion_file_path,
        promotion_min_occurrences=cfg.chiron_promotion_min_occurrences,
        promotion_lookback_runs=cfg.chiron_promotion_lookback_runs,
        repo_path=str(Path(__file__).resolve().parent.parent),
        git_auto_commit=cfg.chiron_git_auto_commit,
        git_auto_push=cfg.chiron_git_auto_push,
        git_remote=cfg.chiron_git_remote,
        git_branch=cfg.chiron_git_branch,
        git_committer_name=cfg.chiron_git_committer_name,
        git_committer_email=cfg.chiron_git_committer_email,
    )
    _set_chiron_promoted_overrides(_chiron.load_promoted_overrides())

    if cfg.shadow_engines_enabled:
        _carry_engine = FundingCarryEngine(min_apr=cfg.carry_min_apr)
        _rs_engine = RelativeStrengthEngine()
        _stat_arb_engine = StatArbEngine()
        _shadow_logger = ShadowIntentLogger(Path("logs/shadow_intents"))
        logger.info("[Startup] Shadow engines enabled: carry/rs/stat_arb")

    _regime_oracle_v2 = RegimeOracleV2()
    _warehouse = Warehouse(Path("data/historical"))

    # ── Intelligence Layer (Swarm / Skills / Memory) ───────────────────────
    global _skill_loader, _persistent_memory, _tool_registry, _swarm_engine, _preset_loader
    try:
        _skill_loader = SkillLoader(skills_dir="src/skills")
        _persistent_memory = PersistentMemory(memory_dir=cfg.memory_dir)
        _preset_loader = PresetLoader(preset_dir=cfg.swarm_preset_path)

        _tool_registry = ToolRegistry()
        _tool_registry.register(MoonshotDataTool(
            risk_manager=_risk_manager,
            position_manager=_position_manager,
            bigbrother=_bigbrother,
            db=_db,
        ))
        _tool_registry.register(RememberTool(memory=_persistent_memory))
        _tool_registry.register(LoadSkillTool(loader=_skill_loader))

        if cfg.swarm_enabled:
            chat_provider = build_provider(cfg)
            _swarm_engine = SwarmEngine(
                chat=chat_provider,
                registry=_tool_registry,
                skill_loader=_skill_loader,
                base_trace_dir="data/agent_runs",
            )
            logger.info(f"[Intelligence] SwarmEngine ready — presets: {_preset_loader.list()}")
        else:
            logger.info("[Intelligence] Swarm disabled (SWARM_ENABLED=false). Skills+memory loaded.")
    except Exception as _ie:
        logger.warning(f"[Intelligence] Initialization warning: {_ie}")

    # ── Futures Mode Setup ─────────────────────────────────────────────────
    _is_futures = cfg.trading_mode.lower() == "futures"
    STATE["trading_mode"] = cfg.trading_mode
    if _is_futures:
        logger.info("=" * 40)
        logger.info("  FUTURES MODE ACTIVE")
        logger.info(f"  Default leverage: {cfg.futures_default_leverage}x")
        logger.info(f"  Max leverage: {cfg.futures_max_leverage}x")
        logger.info(f"  Margin type: {cfg.futures_margin_type}")
        logger.info("=" * 40)

        # Pick keys + endpoint based on EXCHANGE_MODE.
        # demo / paper → testnet keys + testnet URL
        # live         → live BINANCE_API_KEY/SECRET + mainnet futures URL
        _futures_mode = (cfg.exchange_mode or "demo").lower()
        if _futures_mode == "live":
            _futures_api_key = cfg.binance_api_key
            _futures_api_secret = cfg.binance_api_secret
            _futures_url = cfg.binance_futures_url
            if not _futures_api_key or not _futures_api_secret:
                raise RuntimeError(
                    "EXCHANGE_MODE=live requires BINANCE_API_KEY and "
                    "BINANCE_API_SECRET to be set in .env"
                )
            logger.info(
                f"[Startup] Futures connector → LIVE mainnet ({_futures_url})"
            )
        else:
            _futures_api_key = cfg.binance_futures_testnet_api_key
            _futures_api_secret = cfg.binance_futures_testnet_api_secret
            _futures_url = cfg.binance_futures_testnet_url
            logger.info(
                f"[Startup] Futures connector → TESTNET ({_futures_url}) "
                f"[mode={_futures_mode}]"
            )

        _futures_exchange = FuturesExchangeConnector(
            name="binance",
            api_key=_futures_api_key,
            api_secret=_futures_api_secret,
            futures_url=_futures_url,
            default_leverage=cfg.futures_default_leverage,
            margin_type=cfg.futures_margin_type,
        )
        await _futures_exchange.initialize()

        _futures_execution = FuturesExecutionCore(
            exchange=_futures_exchange,
            exchange_mode=cfg.exchange_mode,
            max_retries=cfg.max_sell_retries,
        )

        _live_stat_arb_engine = LiveStatArbEngine(
            execution_core=_futures_execution,
            exchange=_futures_exchange,
        )
        if _bigbrother:
            _bigbrother.stat_arb_engine = _live_stat_arb_engine

        _leverage_engine = LeverageEngine(
            default_leverage=cfg.futures_default_leverage,
            max_leverage=cfg.futures_max_leverage,
            min_leverage=cfg.futures_min_leverage,
        )

        # Re-wire: use futures exchange/execution as the primary connectors
        # so strategies, position manager, and watcher use futures markets
        _exchange = _futures_exchange
        _execution = _futures_execution
        _position_manager.execution = _futures_execution

        # Update watcher, analyzer, and strategy manager to use futures exchange
        _watcher.exchange = _futures_exchange
        _analyzer.exchange = _futures_exchange
        if _strategy_manager:
            _strategy_manager._exchange = _futures_exchange
            for strat in _strategy_manager._strategies.values():
                strat.exchange = _futures_exchange
        if _regime_engine:
            _regime_engine.exchange = _futures_exchange
            for strat in _regime_engine._strategies.values():
                strat.exchange = _futures_exchange

        logger.info(
            "[Startup] Futures wiring complete — all agents use futures exchange"
        )

    STATE["mode"] = cfg.exchange_mode
    STATE["start_time"] = time.time()

    # ── Fetch real account equity — REQUIRED before trading starts ──────────
    # Retry up to 5 times with 3s backoff. Do NOT start the swarm if equity
    # is unknown — all position sizing would be wrong on a $0 base.
    equity_fetched = False
    for attempt in range(1, 6):
        try:
            await _update_equity()
            eq = STATE["current_equity"]
            if eq > 0:
                _risk_manager.peak_equity = eq
                _risk_manager._day_start_equity = eq
                STATE["peak_equity"] = eq
                # v3.1: detect account size tier — sets Kelly fraction + per-tier caps
                tier = _risk_manager.detect_account_tier(eq)
                STATE["account_tier"] = tier
                logger.info(
                    f"[Startup] Real account equity fetched: ${eq:,.2f} (attempt {attempt}) | tier={tier}"
                )
                equity_fetched = True
                break
            else:
                logger.warning(
                    f"[Startup] Equity fetch returned 0 (attempt {attempt}/5), retrying..."
                )
        except Exception as e:
            logger.warning(f"[Startup] Equity fetch error (attempt {attempt}/5): {e}")
        if attempt < 5:
            await asyncio.sleep(3)

    if not equity_fetched:
        # Use paper balance as absolute last resort so bot can still function
        fallback = (
            float(cfg.paper_balance_usd)
            if hasattr(cfg, "paper_balance_usd")
            else 1000.0
        )
        STATE["current_equity"] = fallback
        STATE["peak_equity"] = fallback
        _risk_manager.peak_equity = fallback
        _risk_manager._day_start_equity = fallback
        logger.error(
            f"[Startup] Could not fetch real equity after 5 attempts. "
            f"Using paper_balance_usd=${fallback:,.2f} as fallback. "
            f"Bot will retry equity update each cycle."
        )

    # ── Crash Recovery: reload open positions from MongoDB ─────────────────
    await _recover_positions_from_db()

    # ── v6.0: Load symbol blacklist from trade history ───────────────────
    await _refresh_symbol_blacklist()

    # Auto-start swarm
    _swarm_task = asyncio.create_task(_swarm_loop())
    STATE["running"] = True
    logger.info("Swarm started automatically.")
    if cfg.chiron_enabled:
        _chiron_task = asyncio.create_task(_chiron_loop())
        logger.info("Chiron started automatically.")
    # Nightly postmortem (Rec #8 — v9.1)
    if bool(getattr(cfg, "postmortem_enabled", True)):
        asyncio.create_task(_postmortem_loop())
        logger.info("[Postmortem] Nightly postmortem loop started.")

    await _alerts.send(
        f"Moonshot-CEX started | exchange={cfg.exchange_name} | mode={cfg.exchange_mode}",
        priority="medium",
    )


async def _shutdown():
    global _swarm_task, _chiron_task
    STATE["running"] = False
    for _task in [_swarm_task, _chiron_task]:
        if _task and not _task.done():
            _task.cancel()
            try:
                await _task
            except asyncio.CancelledError:
                pass
    if _exchange:
        await _exchange.close()
    if _redis:
        await _redis.close()
    if _mongo_client:
        _mongo_client.close()
    logger.info("Moonshot-CEX shutdown complete.")


def _build_exchange() -> ExchangeConnector:
    name = cfg.exchange_name
    mode = cfg.exchange_mode

    if name == "gateio":
        if mode == "demo":
            return ExchangeConnector(
                name="gateio",
                api_key=cfg.gateio_testnet_api_key,
                api_secret=cfg.gateio_testnet_secret_key,
                demo_url=cfg.gateio_testnet_url,
            )
        else:
            return ExchangeConnector(
                name="gateio",
                api_key=cfg.gateio_api_key if mode == "live" else None,
                api_secret=cfg.gateio_api_secret if mode == "live" else None,
            )
    elif name == "binance":
        if mode == "demo":
            return ExchangeConnector(
                name="binance",
                api_key=cfg.binance_demo_api_key,
                api_secret=cfg.binance_demo_api_secret,
                demo_url=cfg.binance_demo_url,
            )
        else:
            return ExchangeConnector(
                name="binance",
                api_key=cfg.binance_api_key if mode == "live" else None,
                api_secret=cfg.binance_api_secret if mode == "live" else None,
            )
    elif name == "kucoin":
        extra = {}
        if cfg.kucoin_passphrase:
            extra["password"] = cfg.kucoin_passphrase
        return ExchangeConnector(
            name="kucoin",
            api_key=cfg.kucoin_api_key if mode == "live" else None,
            api_secret=cfg.kucoin_api_secret if mode == "live" else None,
            extra=extra if extra else None,
        )
    else:
        raise ValueError(f"Unknown exchange: {name}")


# ── Swarm trading loop ────────────────────────────────────────────────────────
async def _swarm_loop():
    global _min_score_live, _bayesian_threshold_live

    logger.info("[Swarm] Loop started.")
    while STATE["running"]:
        if STATE["paused"] or STATE["emergency_stop"]:
            # Auto-recover from risk-triggered pauses once the underlying pause expires.
            # Manual pauses (from /api/swarm/stop) are marked with _manual_pause and
            # are NOT auto-cleared — they require an explicit /api/swarm/resume call.
            if STATE["paused"] and not STATE["emergency_stop"] and not STATE.get("_manual_pause"):
                if _risk_manager:
                    _eq = STATE.get("current_equity") or _risk_manager.peak_equity
                    _h = _risk_manager.check_portfolio_health(_eq)
                    if not _h.get("paused"):
                        STATE["paused"] = False
                        logger.info(
                            "[Swarm] Risk pause expired — auto-resuming "
                            f"(drawdown={_h['drawdown']:.1%} consec_losses={_h['consecutive_losses']})"
                        )
                        continue  # fall through to run cycle immediately
            await asyncio.sleep(5)
            continue

        t0 = time.monotonic()
        try:
            await _run_cycle()
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"[Swarm] Cycle error: {e}")
            await asyncio.sleep(cfg.network_error_wait_seconds)
            continue

        elapsed = time.monotonic() - t0
        sleep_time = max(0, cfg.cycle_interval_seconds - elapsed)
        await asyncio.sleep(sleep_time)

    logger.info("[Swarm] Loop ended.")


def _liquidity_rank_mult(vol_usd: float, symbol: str) -> float:
    """v9.10: Prefer deep books + blue chips in slot ranking."""
    if vol_usd >= 50_000_000:
        liq = 1.10
    elif vol_usd >= 10_000_000:
        liq = 1.06
    elif vol_usd >= 5_000_000:
        liq = 1.03
    elif vol_usd >= 2_000_000:
        liq = 1.00
    else:
        liq = 0.92
    base = (symbol or "").split("/")[0].split(":")[0].upper()
    blue = 1.05 if _risk_manager and base in _risk_manager._top_200_blue_chips else 1.0
    return liq * blue


def _composite_rank_score(setup: dict) -> float:
    entry_regime = str(setup.get("_entry_regime") or "")
    posterior = float(
        setup.get("decision", {}).get("posterior", setup.get("confidence", 0.5))
    )
    ta = float(setup.get("ta_score", setup.get("score", 50.0)))
    vol_usd = float(setup.get("vol_usd", 0.0))
    symbol = str(setup.get("symbol") or "")
    score = posterior * ta * _liquidity_rank_mult(vol_usd, symbol)
    setup_type = str(setup.get("setup_type") or "")
    if setup_type in ("pullback", "ema_ribbon_pullback"):
        mult = float(cfg.pullback_rank_mult)
        if entry_regime == "bull":
            mult = max(mult, float(cfg.bull_pullback_rank_mult))
        score *= mult
    pct_up5 = float(setup.get("_pct_up5") or 0.0)
    base = (symbol or "").split("/")[0].split(":")[0].upper()
    if (
        entry_regime == "bull"
        and pct_up5 >= float(cfg.bull_capture_bluechip_breadth_pct)
        and (
            base in _bull_capture_majors(cfg)
            or (_risk_manager and base in _risk_manager._top_200_blue_chips)
        )
    ):
        score *= float(cfg.bull_capture_bluechip_rank_mult)
    strategy = str(setup.get("strategy") or "")
    if entry_regime == "sideways" and (
        strategy == "bb_mean_rev" or setup_type == "mean_reversion"
    ):
        score *= float(cfg.sideways_bb_mean_rev_rank_mult)
    # v9.21: Demote VWAP chase — historically negative expectancy vs pullback/trail path
    if setup_type in ("vwap_momentum_breakout", "momentum") or strategy in (
        "vwap_momentum",
        "breakout",
    ):
        score *= float(cfg.vwap_chase_rank_demote_mult)
    return score


def _get_setup_posterior(setup: dict) -> float:
    return float(
        setup.get("decision", {}).get("posterior", setup.get("confidence", 0.0)) or 0.0
    )


def _posterior_in_veto_band(setup: dict) -> bool:
    """Toxic confidence band: live data shows 0.70–0.89 posterior lost −$53.71."""
    if not cfg.posterior_veto_enabled:
        return False
    p = _get_setup_posterior(setup)
    return float(cfg.posterior_veto_low) <= p <= float(cfg.posterior_veto_high)


def _bull_capture_majors(cfg) -> frozenset[str]:
    raw = str(getattr(cfg, "bull_capture_majors", "") or "")
    return frozenset(s.strip().upper() for s in raw.split(",") if s.strip())


def _is_bull_capture_tape(regime: str, breadth_pct_up5: float, cfg) -> bool:
    if not cfg.bull_capture_mode:
        return False
    if regime != "bull":
        return False
    return breadth_pct_up5 >= float(cfg.bull_capture_min_breadth_pct)


def _bull_capture_waives_posterior_half(
    regime: str,
    breadth_pct_up5: float,
    setup: dict,
    cfg,
) -> bool:
    if not _is_bull_capture_tape(regime, breadth_pct_up5, cfg):
        return False
    if cfg.bull_capture_waive_toxic_half_size:
        return True
    return _get_setup_posterior(setup) >= float(cfg.bull_capture_posterior_full_min)


def _posterior_veto_allows_half_on_reversal(
    setup: dict,
    regime: str,
    breadth: Optional[dict],
    cfg,
) -> bool:
    """v9.15.1: High confluence reversal — halve size instead of hard block."""
    if not cfg.posterior_veto_reversal_half_size:
        return False
    from src.entry_confluence import _breadth_lagging_release_regime

    if not _breadth_lagging_release_regime(regime, breadth, cfg):
        return False
    conf = float(
        (setup.get("confluence") or {}).get("score")
        or setup.get("entry_confidence")
        or 0.0
    )
    return conf >= float(cfg.posterior_veto_half_min_confluence)


_CHOPPY_BLOCKED_LONG_SETUPS = frozenset(
    {
        "vwap_momentum_breakout",
        "momentum",
        "breakout",
        "breakout_orb",
        "consolidation_breakout",
    }
)


def _choppy_blocks_long_setup(setup: dict, regime: str, effective_regime: str, direction: str) -> bool:
    if direction != "long":
        return False
    return should_block_vwap_long(setup, regime, effective_regime, cfg)


def _regime_min_ta_score(regime: str) -> float:
    """Config-driven minimum ta_score for sideways/choppy entries."""
    if regime == "choppy":
        return float(cfg.regime_min_ta_choppy)
    if regime == "sideways":
        return float(cfg.regime_min_ta_sideways)
    return 0.0


def _min_entry_volume_usd(regime: str) -> float:
    """Global liquidity floor for entries (bull uses higher bar)."""
    floor = float(cfg.watcher_min_volume_24h_usd)
    if regime == "bull":
        floor = max(floor, float(cfg.watcher_min_volume_bull_usd))
    return floor


async def _attempt_rank_rotation(
    setup: dict,
    new_rank: float,
    current_regime: str,
    cycle: int,
    trace: dict,
) -> bool:
    """Close weakest eligible open alt to make room for a top-ranked bull signal."""
    if current_regime != "bull" or new_rank < cfg.rank_rotation_min_score:
        return False
    if not _position_manager or not _execution:
        return False

    bot_positions = [
        p
        for p in _position_manager.get_all_positions()
        if p.setup_type not in ("synced_holding", "exchange_holding")
        and "BTC" not in p.symbol.split("/")[0].split(":")[0]
    ]
    if not bot_positions:
        return False

    candidates: list[tuple] = []
    for pos in bot_positions:
        try:
            price = await _execution.get_current_price(pos.symbol)
            if price <= 0:
                continue
            pnl = pos.current_pnl_pct(price)
            vol_usd = float(getattr(pos, "vol_usd", 0) or 0)
            if vol_usd <= 0:
                vol_usd = cfg.watcher_min_volume_24h_usd
            weak = pnl < 0.3 or vol_usd < cfg.rank_rotation_weak_vol_usd
            if weak:
                candidates.append((pos, pnl, vol_usd))
        except Exception as exc:
            logger.debug(f"[Cycle {cycle}] rank_rotation skip {pos.symbol}: {exc}")

    if not candidates:
        return False

    weakest_pos, weakest_pnl, weakest_vol = min(candidates, key=lambda x: (x[1], x[2]))
    try:
        exit_price = await _execution.get_current_price(weakest_pos.symbol)
        if exit_price <= 0:
            return False
        logger.info(
            f"[Cycle {cycle}] RANK ROTATION: exit {weakest_pos.symbol} "
            f"(pnl={weakest_pnl:+.2f}% vol≈${weakest_vol/1e6:.1f}M) → "
            f"room for {setup.get('symbol')} rank={new_rank:.1f}"
        )
        await _position_manager._execute_exit(
            weakest_pos, exit_price, "rank_rotation_out", weakest_pos.amount
        )
        trace["steps"].append(
            f"rank_rotation:{weakest_pos.symbol}->{setup.get('symbol')}"
        )
        return True
    except Exception as exc:
        logger.warning(f"[Cycle {cycle}] rank_rotation failed: {exc}")
        return False


async def _run_cycle():
    global _min_score_live, _bayesian_threshold_live, _consecutive_zero_setups
    global _last_swarm_advice
    global _blacklist_refresh_cycle

    _refresh_chiron_overrides()
    STATE["cycle_count"] += 1
    STATE["last_cycle_at"] = int(time.time())
    cycle = STATE["cycle_count"]
    trace = {"cycle": cycle, "steps": []}

    # v6.0: periodic blacklist refresh
    _blacklist_refresh_cycle += 1
    if _blacklist_refresh_cycle >= _BLACKLIST_REFRESH_INTERVAL:
        _blacklist_refresh_cycle = 0
        await _refresh_symbol_blacklist()

    # ── CIRCUIT BREAKER: emergency stop if day loss exceeds threshold ──
    # Uses actual equity vs day-start equity (captures unrealized losses too).
    # Grace period: skip for first 5 cycles after startup — equity is stale
    # before futures margin is accounted for.
    #
    # BUG FIX (2026-04-04): CB used to re-anchor every grace cycle, so if a
    # position pumped +$477 in cycles 1-4 the anchor inflated to $5,353.
    # When the pump reversed, CB saw a "loss" of $455 (8.5%) and nuked
    # everything.  Now: anchor ONCE at cycle 1 (clean wallet balance before
    # any position PnL contaminates it).
    #
    # Futures mode: leverage amplifies equity swings.  7× leverage means a 1%
    # adverse move = 7% equity swing at full deployment.  Using 15% threshold
    # for futures (was 8%) to avoid false trips on normal volatility.
    _CB_GRACE_CYCLES = 5
    _is_futures_cb = STATE.get("trading_mode") == "futures"
    _CB_THRESHOLD = 0.15 if _is_futures_cb else cfg.circuit_breaker_pct
    equity = STATE.get("current_equity", 0)
    _today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if cycle <= _CB_GRACE_CYCLES:
        # Anchor at cycle 1 ONLY — before positions inflate equity with unrealized PnL.
        # Do NOT re-anchor on later grace cycles (that's what caused the $5,353 phantom).
        # Use cycle == 1 (not "key not in STATE") because STATE initializes the key to 0.0.
        if cycle == 1 and equity > 0:
            STATE["_cb_day_start_equity"] = equity
            STATE["_cb_day_date"] = _today_str
            STATE["_circuit_breaker_tripped"] = False
            logger.info(f"[CIRCUIT BREAKER] Anchored start equity ${equity:.2f}")
        if cycle == _CB_GRACE_CYCLES:
            _cb_anchor = STATE.get("_cb_day_start_equity", equity)
            logger.info(
                f"[CIRCUIT BREAKER] Armed after {_CB_GRACE_CYCLES} cycles — start equity ${_cb_anchor:.2f} threshold={_CB_THRESHOLD:.0%}"
            )
    elif STATE["_cb_day_date"] != _today_str and equity > 0:
        STATE["_cb_day_start_equity"] = equity
        STATE["_cb_day_date"] = _today_str
        STATE["_circuit_breaker_tripped"] = False
        logger.info(f"[CIRCUIT BREAKER] New day — start equity ${equity:.2f}")
    # v7.3 Graduated circuit breaker: 3 levels instead of nuclear close-all.
    # Old CB closed 72 positions at once (7% WR, -$988). Most were tiny losses.
    # Level 1 (-8%):  close positions losing > 2%, block new entries
    # Level 2 (-12%): close positions losing > 1%, block new entries
    # Level 3 (-15%): close everything (true emergency)
    cb_start = STATE.get("_cb_day_start_equity", 0)
    day_pnl = equity - cb_start if cb_start > 0 else 0
    _cb_loss_pct = abs(day_pnl) / cb_start if cb_start > 0 and day_pnl < 0 else 0.0
    _CB_L1 = 0.08  # 8% → graduated close (deep losers only)
    _CB_L2 = 0.12  # 12% → close all losing positions
    _CB_L3 = _CB_THRESHOLD  # 15% → nuclear close everything

    if (
        cycle > _CB_GRACE_CYCLES
        and equity > 0
        and cb_start > 0
        and _cb_loss_pct > _CB_L1
    ):
        _cb_level = (
            3 if _cb_loss_pct >= _CB_L3 else (2 if _cb_loss_pct >= _CB_L2 else 1)
        )
        _prev_level = STATE.get("_cb_level", 0)

        if _cb_level > _prev_level:
            STATE["_cb_level"] = _cb_level
            STATE["_circuit_breaker_tripped"] = True
            logger.warning(
                f"[CIRCUIT BREAKER] Level {_cb_level} — day loss ${day_pnl:.2f} ({_cb_loss_pct:.1%}). "
                f"Graduated close (level {_cb_level})."
            )
            if _position_manager:
                await _position_manager.emergency_close_all(level=_cb_level)
            if _alerts:
                await _alerts.send(
                    f"🚨 CB Level {_cb_level}: Day loss ${day_pnl:.2f} ({_cb_loss_pct:.1%}%). "
                    f"{'Deep losers closed' if _cb_level == 1 else 'All losers closed' if _cb_level == 2 else 'ALL positions closed'}.",
                    priority="critical",
                )

        trace["steps"].append(f"circuit_breaker_L{_cb_level}")
        # Level 1-2: block entries but still tick positions (trails can exit winners)
        if _cb_level < 3:
            await _tick_positions()
        else:
            await _tick_positions()
            return
    elif STATE.get("_circuit_breaker_tripped") and day_pnl >= 0:
        STATE["_circuit_breaker_tripped"] = False
        STATE["_cb_level"] = 0
        logger.info("[CIRCUIT BREAKER] Reset — day PnL back to positive.")

    # ── Step 1: Watcher scan + Strategy Manager scan (PARALLEL) ────────────
    current_regime = STATE.get("regime", "sideways")
    open_syms_pre = _position_manager.get_open_symbols()

    # Run legacy pipeline and strategy manager in parallel
    # Telemetry counters for supervisor
    _sv_watcher_count = 0
    _sv_analyzer_count = 0
    _sv_cycle_errors = 0

    async def _legacy_pipeline():
        """Legacy watcher → analyzer → context → bayesian pipeline."""
        nonlocal _sv_watcher_count, _sv_analyzer_count, _sv_cycle_errors
        _is_futures = STATE.get("trading_mode", "spot") == "futures"
        cands = await _watcher.scan(regime=current_regime, futures_mode=_is_futures)
        _sv_watcher_count = len(cands) if cands else 0
        if not cands:
            return []
        await asyncio.sleep(1)
        _analyzer.min_score = _min_score_live
        try:
            setups = await _analyzer.analyze(
                cands, regime=current_regime, breadth=_watcher.last_breadth
            )
        except Exception as exc:
            logger.error(f"[Cycle {cycle}] Analyzer error: {exc}")
            _sv_cycle_errors += 1
            return []
        _sv_analyzer_count = len(setups) if setups else 0
        if not setups:
            return []
        enriched = await _context.enrich(setups)
        _bayesian.mode = STATE.get("bigbrother_mode", "normal")
        return _bayesian.batch_decide(enriched)

    async def _strategy_pipeline():
        """Multi-strategy scanning (scalper + breakout + mean reversion)."""
        if not _strategy_manager:
            return []
        try:
            signals = await _strategy_manager.scan_all(
                regime=current_regime,
                open_positions=list(open_syms_pre),
            )
            # v8.0: Old pipeline — allow only setups with positive expectancy
            # per 7-day data (153 trades). Block known losers at the source.
            # v8.6 PRUNE (2026-05-12, 83 live trades): breakout_orb 33% WR -$2.99 (n=3),
            # consolidation_breakout 0% WR -$2.23 (n=2). Both pruned. vwap_momentum
            # only remaining setup — 81% WR, +$16.82 across 63 trades.
            _allowed_old = {"vwap_momentum"}
            _filtered = []
            for sig in signals:
                st = getattr(sig, "setup_type", "")
                if any(a in st for a in _allowed_old):
                    _filtered.append(sig)
                else:
                    continue  # silently drop — not worth logging noise
            return [sig.to_setup_dict() for sig in _filtered]
        except Exception as exc:
            logger.error(f"[Cycle {cycle}] Strategy manager error: {exc}")
            return []

    async def _regime_engine_pipeline():
        """v7.0 Regime-adaptive strategy engine — primary signal source."""
        if not _regime_engine:
            return []
        try:
            # Use watcher candidates that were already scanned by legacy pipeline
            _is_futures = STATE.get("trading_mode", "spot") == "futures"
            cands = await _watcher.scan(regime=current_regime, futures_mode=_is_futures)
            if not cands:
                return []
            signals = await _regime_engine.scan(
                candidates=cands,
                regime=current_regime,
                max_signals=5,
                breadth=getattr(_watcher, "last_breadth", None),
            )
            return [sig.to_setup_dict() for sig in signals]
        except Exception as exc:
            logger.error(f"[Cycle {cycle}] RegimeEngine error: {exc}")
            return []

    legacy_result, strategy_result, regime_result = await asyncio.gather(
        _legacy_pipeline(),
        _strategy_pipeline(),
        _regime_engine_pipeline(),
        return_exceptions=True,
    )

    # Handle exceptions from gather
    legacy_approved = legacy_result if isinstance(legacy_result, list) else []
    strategy_setups = strategy_result if isinstance(strategy_result, list) else []
    regime_setups = regime_result if isinstance(regime_result, list) else []
    if isinstance(legacy_result, Exception):
        _sv_cycle_errors += 1
    if isinstance(strategy_result, Exception):
        _sv_cycle_errors += 1
    if isinstance(regime_result, Exception):
        _sv_cycle_errors += 1

    # Feed telemetry to BigBrother supervisor
    _bigbrother.record_agent_stats(
        watcher_candidates=_sv_watcher_count,
        analyzer_setups=_sv_analyzer_count,
        cycle_errors=_sv_cycle_errors,
    )

    # Track pipeline stats
    candidates = STATE.get("last_watcher_candidates", [])
    trace["steps"].append(f"legacy:{len(legacy_approved)}")
    trace["steps"].append(f"strategies:{len(strategy_setups)}")
    trace["steps"].append(f"regime_engine:{len(regime_setups)}")

    if legacy_approved or regime_setups:
        _consecutive_zero_setups = 0
    else:
        _consecutive_zero_setups += 1

    # ── v7.0 / v9.24 Merge: RegimeEngine > old strategies > legacy ────────
    _live_gate_active = bool(
        cfg.live_playbook_merge_guard_enabled and cfg.live_bad_family_shadow_only
    )
    _breadth_for_merge = getattr(_watcher, "last_breadth", None) or {}
    _pct_up5_merge = float(_breadth_for_merge.get("pct_up5") or 0.0) * 100.0
    _merge_result = merge_pipeline_setups(
        regime_setups,
        strategy_setups,
        legacy_approved,
        current_regime=current_regime,
        live_gate_active=_live_gate_active,
        cfg=cfg,
        breadth_pct_up5=_pct_up5_merge,
    )
    approved = _merge_result["approved"]
    _merge_trace = _merge_result["trace"]
    _regime_added = _merge_trace["regime_added"]
    _old_added = _merge_trace["old_added"]
    _legacy_slots = _merge_trace["legacy_slots"]
    _merge_deferred = _merge_trace.get("merge_deferred_for_allowed_alt") or []
    _shadow_dropped = _merge_trace.get("shadow_dropped_from_queue") or []
    _rocket_mode = bool(_merge_trace.get("rocket_mode"))
    for _deferred in _merge_deferred:
        trace["steps"].append(
            f"merge_deferred_for_allowed_alt:{_deferred.get('symbol')}:"
            f"{_deferred.get('setup_type')}:{_deferred.get('source')}"
        )
    for _dropped in _shadow_dropped:
        trace["steps"].append(
            f"shadow_dropped_from_queue:{_dropped.get('symbol')}:"
            f"{_dropped.get('setup_type')}:{_dropped.get('source')}"
        )
    if _merge_deferred:
        logger.info(
            f"[Cycle {cycle}] v9.24 merge guard deferred {len(_merge_deferred)} "
            f"blocked signal(s) for allowed pullback alt(s): "
            f"{[d.get('symbol') for d in _merge_deferred]}"
        )
    if _shadow_dropped:
        logger.info(
            f"[Cycle {cycle}] v9.25 dropped {len(_shadow_dropped)} shadow-blocked "
            f"signal(s) from queue (no sizing waste): "
            f"{[d.get('symbol') for d in _shadow_dropped]}"
        )
    if _rocket_mode:
        logger.info(
            f"[Cycle {cycle}] v9.25 GREEN-TAPE ROCKET: breadth={_pct_up5_merge:.1f}% "
            f"legacy-first merge legacy_slots={_legacy_slots}"
        )

    approved, _queue_dropped = filter_shadow_blocked_from_queue(
        approved, cfg, regime=current_regime
    )
    for _dropped in _queue_dropped:
        trace["steps"].append(
            f"shadow_dropped_post_merge:{_dropped.get('symbol')}:"
            f"{_dropped.get('setup_type')}"
        )

    if regime_setups or strategy_setups or legacy_approved:
        logger.info(
            f"[Cycle {cycle}] v8.0 merge: {_regime_added} regime / "
            f"{_old_added} old-pipeline / {_legacy_slots} legacy "
            f"regime={current_regime} rocket={_rocket_mode}"
        )

    # ── v7.5 Symbol Whitelist (profitability-data-driven) ─────────────────
    # 231-trade analysis: majors (BTC/ETH/BNB/BCH/...) = 26% WR, -$37 total.
    # Alts/memes = 5% WR, -$4,565 total. Alts destroy capital.
    # If SYMBOL_WHITELIST is set, keep only setups whose base asset is on the list.
    _whitelist_raw = getattr(cfg, "symbol_whitelist", "") or ""
    _whitelist = {s.strip().upper() for s in _whitelist_raw.split(",") if s.strip()}
    if _whitelist and approved:
        _pre_wl = len(approved)
        _filtered = []
        _blocked_syms = []
        for _s in approved:
            _sym_full = _s.get("symbol", "")
            _base = (
                _sym_full.split("/")[0].upper()
                if "/" in _sym_full
                else _sym_full.upper()
            )
            if _base in _whitelist:
                _filtered.append(_s)
            else:
                _blocked_syms.append(_base)
        approved = _filtered
        if _blocked_syms:
            logger.info(
                f"[Cycle {cycle}] Whitelist: {_pre_wl}→{len(approved)} "
                f"(blocked: {','.join(_blocked_syms[:8])}{'...' if len(_blocked_syms) > 8 else ''})"
            )

    # ── Unified quality ranking — best opportunities fill limited slots first ──
    # v9.10: posterior × ta × liquidity_mult (deep books beat microcap at same confidence).
    def _rank_score(setup: dict) -> float:
        return _composite_rank_score(setup)

    _regime_for_rank = STATE.get("regime", "sideways")
    _breadth_for_rank = getattr(_watcher, "last_breadth", None) or {}
    _pct_up5_for_rank = float(_breadth_for_rank.get("pct_up5") or 0.0) * 100.0
    for setup in approved:
        setup["_entry_regime"] = _regime_for_rank
        setup["_pct_up5"] = _pct_up5_for_rank
    approved.sort(key=_rank_score, reverse=True)

    if approved and cfg.swarm_enabled and _swarm_engine and _preset_loader:
        preset = _preset_loader.get("pretrade_committee")
        if preset:
            swarm_calls = 0
            swarm_filtered: list[dict] = []
            for setup in approved:
                posterior = float(setup.get("decision", {}).get("posterior", 0.0))
                if (
                    swarm_calls >= int(cfg.swarm_max_per_cycle)
                    or posterior < float(cfg.swarm_min_posterior)
                ):
                    swarm_filtered.append(setup)
                    continue

                symbol = str(setup.get("symbol") or "")
                price = float(setup.get("price", setup.get("entry_price", 0.0)) or 0.0)
                ta_score = float(setup.get("ta_score", setup.get("score", 0.0)) or 0.0)
                setup_type = str(setup.get("setup_type") or "neutral")

                # Rate limit: per-symbol cooldown + hourly cap + daily cost cap.
                # When blocked, fall through with the setup still in approved
                # (no veto, no confidence adjust) so trades aren't silently killed.
                _allowed, _reason = _swarm_should_call(symbol)
                if not _allowed:
                    trace["steps"].append(f"swarm_rate_limit:{symbol}:{_reason}")
                    if _reason.startswith("daily_cost_cap_hit") or _reason.startswith("hourly_cap_hit"):
                        # Log loud — these mean the bot is calling too much
                        logger.warning(f"[Swarm] {symbol} rate-limited: {_reason}")
                    else:
                        logger.debug(f"[Swarm] {symbol} cooldown: {_reason}")
                    swarm_filtered.append(setup)
                    continue

                try:
                    advice = await _swarm_engine.run(
                        preset=preset,
                        inputs={
                            "symbol": symbol,
                            "price": price,
                            "setup_type": setup_type,
                            "score": ta_score,
                        },
                        budget_usd=cfg.swarm_max_run_usd,
                        timeout_seconds=cfg.swarm_timeout_seconds,
                    )
                    _last_swarm_advice = advice
                    _swarm_record_call(symbol, float(advice.cost_usd or 0.0))
                    timed_out = (
                        advice.verdict == "wait"
                        and (
                            "timeout" in (advice.thesis_long or "").lower()
                            or "timeout" in (advice.thesis_short or "").lower()
                        )
                    )
                    _record_swarm_advice(advice, timed_out=timed_out)
                    swarm_calls += 1

                    setup["swarm_advice"] = advice.to_dict()
                    decision = setup.get("decision")
                    if isinstance(decision, dict):
                        adjust = float(advice.confidence_adjust) * float(
                            max(0.0, min(1.0, cfg.swarm_weight))
                        )
                        decision["posterior"] = max(
                            0.0,
                            min(1.0, float(decision.get("posterior", 0.0)) + adjust),
                        )

                    if advice.verdict == "veto" and cfg.swarm_veto_honored:
                        trace["steps"].append(f"swarm_veto:{symbol}")
                        continue

                    if advice.verdict == "proceed_reduced":
                        setup["swarm_size_mult"] = 0.70

                    swarm_filtered.append(setup)
                except Exception as exc:
                    logger.debug(f"[Swarm] Advisory call failed for {symbol}: {exc}")
                    swarm_filtered.append(setup)

            approved = swarm_filtered
            trace["steps"].append(f"swarm_calls:{swarm_calls}")

    # Log the ranked leaderboard so we can see which tokens win slots
    if approved:
        _rank_lines = []
        for _ri, _rs in enumerate(approved):
            _rk = _rank_score(_rs)
            _sym = _rs.get("symbol", "?")
            _post = float(
                _rs.get("decision", {}).get("posterior", _rs.get("confidence", 0))
            )
            _ta = float(_rs.get("ta_score", _rs.get("score", 0)))
            _rank_lines.append(
                f"#{_ri + 1} {_sym} rank={_rk:.1f} (post={_post:.3f} ta={_ta:.0f})"
            )
        logger.info(f"[Cycle {cycle}] Opportunity ranking: {' | '.join(_rank_lines)}")

    STATE["last_decisions"] = approved[:5]
    trace["approved_syms"] = [s["symbol"] for s in approved]
    trace["ranking"] = [
        {"symbol": s.get("symbol"), "rank_score": round(_rank_score(s), 1)}
        for s in approved
    ]
    logger.info(
        f"[Cycle {cycle}] Signals: legacy={len(legacy_approved)} strategy={len(strategy_setups)} "
        f"merged={len(approved)} (ranked by posterior×ta_score)"
    )

    _skip_entries = not approved
    if _skip_entries:
        STATE["_cycle_trace"] = trace

    # ── Funding Rate Awareness (futures only) ──────────────────────────────
    # Fetch funding rates for approved symbols and inject into setups.
    # Skip trades where funding is extreme and direction is unfavorable.
    _funding_rates: dict[str, float] = {}
    if (
        not _skip_entries
        and STATE.get("trading_mode", "spot") == "futures"
        and _futures_exchange
    ):
        try:
            _approved_syms = [s["symbol"] for s in approved]
            _funding_rates = await _futures_exchange.fetch_funding_rates(_approved_syms)
            if _funding_rates:
                logger.info(
                    f"[Cycle {cycle}] Funding rates: { {k: f'{v:.6f}' for k, v in _funding_rates.items() if abs(v) > 0.0001} }"
                )
        except Exception as _fr_err:
            logger.debug(f"[Cycle {cycle}] Funding rate fetch failed: {_fr_err}")

    # Inject funding rates and apply funding gate
    _pre_funding_count = len(approved)
    _funding_filtered = []
    for setup in approved:
        sym = setup.get("symbol", "")
        fr = _funding_rates.get(sym, 0.0)
        setup["funding_rate"] = fr

        # v9.25: Directional funding gate — longs blocked only when PAYING funding.
        # Negative funding = longs receive payment (green-tape rocket friendly).
        _dir = setup.get("direction", "long")
        _funding_max_apr = float(getattr(cfg, "funding_max_apr", 0.40))
        if not passes_directional_funding_gate(_dir, fr, _funding_max_apr):
            _apr_pct = abs(fr) * 3 * 365 * 100
            trace["steps"].append(f"skip_funding_apr:{sym}:{_dir}:apr={_apr_pct:.0f}%")
            logger.info(
                f"[Swarm] {sym} SKIPPED: funding APR={_apr_pct:.0f}% adverse for {_dir} "
                f"(max {_funding_max_apr*100:.0f}%)"
            )
            continue
        _funding_filtered.append(setup)

    approved = _funding_filtered
    if _pre_funding_count > len(approved):
        logger.info(
            f"[Cycle {cycle}] Funding gate filtered {_pre_funding_count - len(approved)} signals"
        )

    if not approved:
        STATE["_cycle_trace"] = trace
        _skip_entries = True

    # ── Step 5: Risk gates + entry ─────────────────────────────────────────
    equity = STATE["current_equity"]
    open_syms = _position_manager.get_open_symbols()
    trace["open_syms"] = list(open_syms)
    entries = []

    # In demo/live mode: fetch real available USDT cash so we never send an
    # order larger than what the exchange account actually holds.
    # v8.1: removed hard $110 cash floor — risk manager + SL/cooldown/halt are
    # sufficient guardrails.  Keep a tiny dynamic minimum so Binance doesn't
    # reject sub-minimum orders.
    _eq = STATE.get("current_equity", equity)
    _MIN_POSITION_USD = max(30.0, _eq * 0.04) if STATE.get("trading_mode") == "futures" else 30.0
    available_cash_usd = equity  # paper fallback: treat full equity as available
    _is_futures_cycle = STATE.get("trading_mode") == "futures" and _futures_exchange
    if not _skip_entries and _uses_exchange_account_state():
        try:
            if _is_futures_cycle:
                _bal = await _futures_exchange.exchange.fetch_balance()
            elif _exchange:
                _bal = await _exchange.fetch_balance()
            else:
                _bal = {}
            _usdt = _bal.get("USDT", {})
            available_cash_usd = float(_usdt.get("free") or _usdt.get("total") or 0.0)
            logger.info(
                f"[Cycle {cycle}] Available USDT cash: ${available_cash_usd:.2f} ({'futures' if _is_futures_cycle else 'spot'})"
            )
        except Exception as _e:
            logger.warning(
                f"[Cycle {cycle}] Could not fetch cash balance, using equity: {_e}"
            )

    # v8.4: drop floor to $5 — isolated margin means each position's liquidation
    # is independent of free wallet cash. Keep a tiny buffer only to absorb
    # funding settlements + sub-cent fee spikes between cycles.
    _CASH_FLOOR_USD = 5.0
    if (
        not _skip_entries
        and _uses_exchange_account_state()
        and available_cash_usd < _CASH_FLOOR_USD
    ):
        trace["steps"].append(f"skip_entries:cash_too_low:${available_cash_usd:.0f}")
        logger.warning(
            f"[Cycle {cycle}] Only ${available_cash_usd:.2f} USDT free (floor=${_CASH_FLOOR_USD:.0f}) — "
            f"skipping new entries until positions close."
        )
        _skip_entries = True

    # ── Phase 1C: Block entries if any position has failed exits ─────────
    if not _skip_entries and _position_manager and _position_manager.has_failed_exits:
        trace["steps"].append("skip_entries:failed_exits_pending")
        logger.warning(
            f"[Cycle {cycle}] Blocked new entries — position(s) have failed exit attempts. "
            f"Waiting for ghost-close before deploying more capital."
        )
        _skip_entries = True

    # ── Pull regime capital params from BigBrother (set in Step 8 of previous cycle) ──
    _regime_capital = STATE.get("regime_capital", {})
    _raw_allowlist = STATE.get("regime_setup_allowlist")
    if _raw_allowlist is None:
        _regime_setup_allowlist: set[str] = set()
        _allowlist_empty_blocks = False
    else:
        _regime_setup_allowlist = set(_raw_allowlist)
        _allowlist_empty_blocks = bool(
            cfg.allowlist_empty_blocks and len(_regime_setup_allowlist) == 0
        )
    _regime_size_mult = float(_regime_capital.get("size_mult", 1.0))
    _regime_max_positions = _regime_capital.get("max_positions")
    _regime_max_exposure = _regime_capital.get("max_exposure_pct")
    _regime_max_single_pct = float(
        _regime_capital.get("max_single_pct", cfg.max_single_exposure_pct)
    )
    _choppy_min_ta = float(STATE.get("choppy_min_ta_score", 0.0))
    _current_regime = STATE.get("regime", "sideways")
    _breadth = getattr(_watcher, "last_breadth", None) or {}
    _pct_up5 = float(_breadth.get("pct_up5") or 0.0) * 100.0
    _rocket_tape_entry = is_green_tape_rocket(_current_regime, _pct_up5, cfg)
    if _rocket_tape_entry:
        _MIN_POSITION_USD = min(
            _MIN_POSITION_USD, float(cfg.green_tape_rocket_min_notional)
        )
    _effective_regime = effective_regime_for_breadth(_current_regime, _pct_up5, cfg)
    if _effective_regime != _current_regime:
        trace["steps"].append(
            f"breadth_weak_regime:{_current_regime}->{_effective_regime}:{_pct_up5:.1f}%"
        )
        logger.info(
            f"[Cycle {cycle}] Weak breadth pct_up5={_pct_up5:.1f}% "
            f"→ effective regime {_effective_regime} (was {_current_regime})"
        )

    # ── v9.4.1: Volatile+Choppy High-Conviction Gate ──────────────────────
    # v9.4 blocked ALL entries during volatile+choppy. But crypto is choppy
    # 52% of the time → bot sits idle for hours missing real setups.
    # v9.4.1: Allow ONLY safe-posterior high-conviction entries at half size.
    # v9.12: posterior 0.70–0.89 is toxic (−$53 live); require <0.70 OR ≥0.90.
    _bb_mode = STATE.get("bigbrother_mode", "normal")
    _volatile_choppy_gate = False
    if not _skip_entries and _bb_mode == "volatile" and _effective_regime == "choppy":
        _volatile_choppy_gate = True
        trace["steps"].append("volatile_choppy_gate:active")
        logger.info(
            f"[Cycle {cycle}] volatile+choppy — safe-posterior gate ACTIVE "
            f"(post<0.70 or post≥0.90, ta≥65, blue-chip or ta≥72, 50% size)"
        )

    # ── BTC Trend Master Switch (v5.0 Wave Rider) ──────────────────────────
    # CORE STRATEGY: "Hop on the uptrend, make money, close when done, repeat."
    # Binary decision: BTC trending up → trade aggressively. BTC NOT trending → CASH.
    # This replaces the graduated sizing approach that bled -$1,795 in choppy markets.
    # Existing positions keep riding their trailing stops regardless of this switch.
    #
    # ON (score >= 0.40): Full entries allowed, normal sizing
    # OFF (score < 0.40): ZERO new long entries. Shorts still allowed (profit from weakness).
    _btc_momentum = {"score": 0.7, "bullish": True}  # default: moderate
    _btc_size_scale = 1.0  # v7.4: graduated BTC sizing (replaces binary gate)
    _btc_score = 0.7  # default score
    _btc_trend_on = True  # master switch (True when _btc_size_scale > 0)
    if not _skip_entries:
        try:
            _btc_momentum = await _watcher.btc_momentum_score()
            STATE["btc_trend_bullish"] = _btc_momentum["bullish"]
            STATE["btc_momentum_score"] = _btc_momentum["score"]
            STATE["btc_price"] = float(
                _btc_momentum.get("price")
                or _btc_momentum.get("btc_price")
                or STATE.get("btc_price", 0.0)
            )
        except Exception as _btc_err:
            logger.warning(f"[Cycle {cycle}] BTC momentum check failed: {_btc_err}")

        # v7.4: Graduated BTC sizing replaces binary gate.
        # Binary gate blocked 36% of all cycles (BTC score 0.35-0.45 range is normal, not a crash).
        # Now: BTC score → size multiplier. Only hard-block when BTC < 0.25 (genuine crash).
        _btc_score = _btc_momentum.get("score", 0.5)
        if _btc_score >= 0.55:
            _btc_size_scale = 1.0
        elif _btc_score >= 0.50:
            _btc_size_scale = 0.80
        elif _btc_score >= 0.40:
            _btc_size_scale = 0.50  # Weak but not crashed — allow half-size entries
        elif _btc_score >= 0.25:
            _btc_size_scale = 0.25  # Struggling — allow quarter-size entries
        else:
            _btc_size_scale = 0.0  # HARD BLOCK: genuine BTC crash (< 0.25)
        STATE["btc_trend_master_switch"] = _btc_size_scale > 0
        STATE["btc_size_scale"] = _btc_size_scale

        if _btc_size_scale < 1.0:
            logger.info(
                f"[Cycle {cycle}] BTC scale={_btc_size_scale:.0%} (score={_btc_score:.2f}) "
                f"— {'HARD BLOCK' if _btc_size_scale == 0 else 'reduced sizing'}"
            )

        # v7.5: BTC CRASH SWEEP — when BTC score drops to critical level (≤ 0.30),
        # proactively close ALL open losing positions rather than waiting for the
        # time_exit clock to hit. Data: ARKM, FIL, POPCAT, LDO, AXL all bled for
        # 4 full hours before time_exit while BTC score was 0.28-0.33. This swept
        # an estimated -$300+ in slow-bleed losses that could have been -$80.
        _BTC_CRASH_SWEEP_THRESHOLD = 0.30
        if _btc_score <= _BTC_CRASH_SWEEP_THRESHOLD and _position_manager:
            _open_positions = list(_position_manager.get_all_positions())
            if _open_positions:
                logger.warning(
                    f"[Cycle {cycle}] BTC CRASH SWEEP: score={_btc_score:.2f} ≤ {_BTC_CRASH_SWEEP_THRESHOLD} "
                    f"— proactively closing all {len(_open_positions)} losing open positions"
                )
                for _crash_pos in _open_positions:
                    try:
                        _crash_price = await _execution.get_current_price(
                            _crash_pos.symbol
                        )
                        if _crash_price <= 0:
                            continue
                        _crash_pnl = _crash_pos.current_pnl_pct(_crash_price)
                        # Only sweep positions that are losing — let winners ride their trailing stop
                        if _crash_pnl < -0.5:
                            logger.warning(
                                f"[Cycle {cycle}] BTC CRASH SWEEP closing {_crash_pos.symbol} "
                                f"pnl={_crash_pnl:+.1f}% (btc_score={_btc_score:.2f})"
                            )
                            exit_result = await _position_manager._execute_exit(
                                _crash_pos,
                                _crash_price,
                                "btc_crash_sweep",
                                _crash_pos.amount,
                            )
                            if exit_result:
                                await _handle_position_exit(exit_result)
                    except Exception as _cse:
                        logger.warning(
                            f"[Cycle {cycle}] BTC crash sweep failed for {_crash_pos.symbol}: {_cse}"
                        )

    # v7.3: Reset per-cycle entry counter and compute dynamic entry quality bars
    _risk_manager.reset_cycle_entries()
    _dd_current = _risk_manager._compute_drawdown(equity)
    _dynamic_min_ta = _risk_manager.get_min_entry_score(_dd_current)
    _dynamic_min_posterior = _risk_manager.get_min_posterior(_dd_current)
    if _dd_current > 0.05:
        logger.info(
            f"[Cycle {cycle}] Drawdown {_dd_current:.1%} → min_ta={_dynamic_min_ta:.0f} min_post={_dynamic_min_posterior:.2f}"
        )

    # v9.11 / v9.13 / v9.15: Pause new longs on weak breadth (regime-aware in bull).
    _pause_breadth_pct = choppy_pause_breadth_threshold(_current_regime, _breadth, cfg)
    _choppy_entry_paused = False
    if cfg.choppy_pause_entries and not _skip_entries:
        if _pct_up5 > 0 and _pct_up5 < _pause_breadth_pct:
            _choppy_entry_paused = True
            trace["steps"].append(
                f"choppy_pause:breadth={_pct_up5:.1f}%<{_pause_breadth_pct:.0f}%"
            )
            logger.warning(
                f"[Cycle {cycle}] CHOPPY PAUSE: breadth pct_up5={_pct_up5:.1f}% "
                f"< {_pause_breadth_pct:.0f}% — blocking chase longs "
                f"(pullback/mean-rev bypass at half-size if enabled) "
                f"(regime={_current_regime} effective={_effective_regime})"
            )
        elif _pause_breadth_pct < float(cfg.choppy_pause_breadth_pct):
            logger.info(
                f"[Cycle {cycle}] Breadth release: pause threshold {_pause_breadth_pct:.0f}% "
                f"(regime={_current_regime} median_24h={float(_breadth.get('median_24h') or 0):.2f}%)"
            )

    for _slot_rank, setup in enumerate(approved if not _skip_entries else [], 1):
        symbol = setup["symbol"]
        _direction = setup.get("direction", "long")
        _setup_rank_score = _rank_score(setup)

        if is_tradfi_blocked_symbol(symbol, cfg):
            trace["steps"].append(f"skip_tradfi:{symbol}")
            logger.info(
                f"[Swarm] {symbol} skipped: TradFi/stock perp blocklist "
                f"(requires Binance agreement)"
            )
            continue

        # v7.3: Per-cycle entry cap — max 2 entries per cycle prevents scatter-shot
        _can_enter_cycle, _cycle_reason = _risk_manager.can_enter_this_cycle()
        if not _can_enter_cycle:
            trace["steps"].append(f"skip_cycle_cap:{symbol}:{_cycle_reason}")
            break  # no point checking remaining setups this cycle

        # v7.3: Drawdown-scaled entry quality gates
        _setup_ta = float(setup.get("ta_score", 0.0))
        _setup_posterior = float(setup.get("decision", {}).get("posterior", 0.0))
        if _setup_ta < _dynamic_min_ta and not bool(setup.get("strategy", "")):
            trace["steps"].append(
                f"skip_quality_ta:{symbol}:{_setup_ta:.0f}<{_dynamic_min_ta:.0f}"
            )
            logger.info(
                f"[Swarm] {symbol} skipped: ta_score {_setup_ta:.0f} < dynamic min {_dynamic_min_ta:.0f} (dd={_dd_current:.1%})"
            )
            continue
        if (
            _setup_posterior > 0
            and _setup_posterior < _dynamic_min_posterior
            and not bool(setup.get("strategy", ""))
        ):
            trace["steps"].append(
                f"skip_quality_post:{symbol}:{_setup_posterior:.2f}<{_dynamic_min_posterior:.2f}"
            )
            logger.info(
                f"[Swarm] {symbol} skipped: posterior {_setup_posterior:.2f} < dynamic min {_dynamic_min_posterior:.2f} (dd={_dd_current:.1%})"
            )
            continue

        # ── v9.12: Volatile+Choppy — safe posterior only (not 0.70–0.89 toxic band) ──
        if _volatile_choppy_gate:
            _base_sym = symbol.split("/")[0] if symbol else ""
            _is_blue = _base_sym in _risk_manager._top_200_blue_chips
            _post_hi_safe = float(cfg.posterior_veto_high) + 0.01
            _safe_post = _setup_posterior < float(cfg.posterior_veto_low) or _setup_posterior >= _post_hi_safe
            if not _safe_post or _setup_ta < 65 or not (_is_blue or _setup_ta >= 72):
                trace["steps"].append(
                    f"skip_vc_gate:{symbol}:post={_setup_posterior:.2f},ta={_setup_ta:.0f},blue={_is_blue}"
                )
                logger.info(
                    f"[Swarm] {symbol} skipped by volatile+choppy gate: "
                    f"posterior={_setup_posterior:.2f} safe={_safe_post} ta={_setup_ta:.0f} "
                    f"blue_chip={_is_blue}"
                )
                continue
            logger.info(
                f"[Swarm] {symbol} PASSED volatile+choppy gate: "
                f"posterior={_setup_posterior:.2f} ta={_setup_ta:.0f} (half-size)"
            )
            setup["volatile_choppy_pass"] = True

        # v9.13: Multi-TF confluence — fuse 1m→4H before sizing.
        if setup.get("direction", "long") == "long" and cfg.confluence_enabled and _exchange:
            try:
                from src.shadow_logger import log_confluence_decision

                _conf = await score_symbol_confluence(
                    _exchange,
                    symbol,
                    direction="long",
                    breadth=_breadth,
                    regime=_current_regime,
                )
                setup["confluence"] = _conf.to_dict()
                setup["entry_confidence"] = _conf.score
                _conf_ctx = {
                    "regime": _current_regime,
                    "effective_regime": _effective_regime,
                    "pct_up5": _pct_up5,
                }
                _macro_block = _conf.macro_veto and cfg.confluence_macro_veto
                _score_block = cfg.confluence_enforce and _conf.action in (
                    "block",
                    "skip",
                )
                log_confluence_decision(
                    symbol,
                    setup,
                    _conf.to_dict(),
                    market_ctx=_conf_ctx,
                    enforced=bool(_macro_block or _score_block),
                )
                if _macro_block:
                    if _rocket_confluence_macro_half_ok(
                        _conf.score, _current_regime, _pct_up5, cfg
                    ):
                        setup["confluence_half_size"] = True
                        setup["rocket_macro_half"] = True
                        trace["steps"].append(
                            f"rocket_confluence_macro_half:{symbol}:{_conf.score:.0f}"
                        )
                        logger.info(
                            f"[Swarm] {symbol} v9.27 rocket macro half-size: "
                            f"confluence={_conf.score:.0f} "
                            f"reasons={_conf.reasons[:2]} breadth={_pct_up5:.1f}%"
                        )
                    else:
                        trace["steps"].append(
                            f"skip_confluence_macro:{symbol}:{_conf.score:.0f}"
                        )
                        logger.info(
                            f"[Swarm] {symbol} skipped: 4H macro veto "
                            f"(confluence={_conf.score:.0f} reasons={_conf.reasons[:3]})"
                        )
                        continue
                if _score_block:
                    trace["steps"].append(
                        f"skip_confluence:{symbol}:{_conf.score:.0f}:{_conf.action}"
                    )
                    logger.info(
                        f"[Swarm] {symbol} skipped: confluence {_conf.score:.0f} "
                        f"action={_conf.action} tf={_conf.tf_scores}"
                    )
                    continue
                if cfg.confluence_enforce and _conf.action == "half":
                    setup["confluence_half_size"] = True
                    logger.info(
                        f"[Swarm] {symbol} confluence half-size: "
                        f"score={_conf.score:.0f} tf={_conf.tf_scores}"
                    )
            except Exception as _cf_err:
                logger.warning(f"[Confluence] {symbol} gate error: {_cf_err}")

        # v9.21: RS continuation needs proven multi-TF alignment (avoid FARTCOIN-class stops)
        if (
            _direction == "long"
            and str(setup.get("setup_type") or "") == "rs_continuation"
        ):
            _rs_conf = float(setup.get("entry_confidence") or 0.0)
            _rs_min = float(cfg.rs_continuation_min_confluence)
            if _rs_conf < _rs_min:
                trace["steps"].append(
                    f"skip_rs_continuation_conf:{symbol}:{_rs_conf:.0f}"
                )
                logger.info(
                    f"[Swarm] {symbol} skipped: rs_continuation needs confluence "
                    f">={_rs_min:.0f} (got {_rs_conf:.0f})"
                )
                continue

        # v9.14 Phase B: Short confluence + promotion gates (shadow or live).
        if _direction == "short" and cfg.shorts_enabled and _exchange:
            try:
                from src.shadow_logger import log_confluence_decision

                _sconf = await score_symbol_confluence(
                    _exchange,
                    symbol,
                    direction="short",
                    breadth=_breadth,
                    regime=_current_regime,
                )
                setup["confluence"] = _sconf.to_dict()
                setup["entry_confidence"] = _sconf.score
                _sconf_ctx = {
                    "regime": _current_regime,
                    "effective_regime": _effective_regime,
                    "pct_up5": _pct_up5,
                }
                log_confluence_decision(
                    symbol,
                    setup,
                    _sconf.to_dict(),
                    market_ctx=_sconf_ctx,
                    enforced=False,
                )
                _gate_ok, _gate_reason = passes_short_live_gates(
                    setup,
                    _sconf,
                    _current_regime,
                    _btc_score,
                    cfg,
                    breadth=_breadth,
                )
                setup["_short_gate_ok"] = _gate_ok
                setup["_short_gate_reason"] = _gate_reason
                if _gate_ok and cfg.shorts_live_enabled:
                    setup["short_live_half_size"] = True
            except Exception as _scf_err:
                logger.warning(f"[Confluence] {symbol} short gate error: {_scf_err}")
                setup["_short_gate_ok"] = False
                setup["_short_gate_reason"] = f"error:{_scf_err}"

        # v9.14 Phase A / v9.16.1: Sideways VWAP needs high confluence + low ADX.
        # v9.16.1: Half-size allowed at lower confluence when tape is improving.
        # v9.17: Bull regime skips this gate entirely (only applies when regime==sideways).
        if (
            _direction == "long"
            and _current_regime == "sideways"
            and _pct_up5 >= _pause_breadth_pct
            and is_vwap_long_setup(setup)
        ):
            _conf_score = float(setup.get("entry_confidence") or 0.0)
            _adx_1h = float((setup.get("confluence") or {}).get("adx_1h") or 99.0)
            _sw_full_min = float(cfg.sideways_vwap_min_confluence)
            _sw_half_min = float(cfg.sideways_vwap_half_min_confluence)
            _tape_improving = float((_breadth or {}).get("median_24h") or 0) > 0

            if _conf_score < _sw_full_min:
                # v9.16.1: Half-size path — allow 75-79 at half size when tape improving
                if (
                    cfg.sideways_vwap_half_size_on_improving_tape
                    and _tape_improving
                    and _conf_score >= _sw_half_min
                ):
                    setup["sideways_vwap_half_size"] = True
                    logger.info(
                        f"[Swarm] {symbol} sideways VWAP half-size: confluence "
                        f"{_conf_score:.0f} >= {_sw_half_min:.0f} (tape improving, "
                        f"full needs >={_sw_full_min:.0f})"
                    )
                else:
                    trace["steps"].append(
                        f"skip_sideways_vwap_conf:{symbol}:{_conf_score:.0f}"
                    )
                    logger.info(
                        f"[Swarm] {symbol} skipped: sideways VWAP needs confluence "
                        f">={_sw_full_min:.0f} (got {_conf_score:.0f})"
                    )
                    continue
            if _adx_1h > float(cfg.sideways_vwap_max_adx):
                trace["steps"].append(f"skip_sideways_vwap_adx:{symbol}:{_adx_1h:.0f}")
                logger.info(
                    f"[Swarm] {symbol} skipped: sideways VWAP needs ADX "
                    f"<={cfg.sideways_vwap_max_adx:.0f} (got {_adx_1h:.0f}, trending)"
                )
                continue

        # v9.23: Flag-setting gates BEFORE deferred sizing (late half-size bug fix).
        # v9.28: On green-tape rocket, skip stacking choppy/posterior half flags.
        if _choppy_entry_paused and _direction == "long":
            if passes_choppy_pause_bypass(setup, cfg):
                if cfg.choppy_pause_bypass_half_size and not _rocket_tape_entry:
                    setup["choppy_pause_bypass_half_size"] = True
                logger.info(
                    f"[Swarm] {symbol} choppy pause bypass "
                    f"({setup.get('setup_type') or setup.get('strategy')}) "
                    f"breadth={_pct_up5:.1f}%"
                    f"{' half-size' if setup.get('choppy_pause_bypass_half_size') else ' full-size(rocket)' if _rocket_tape_entry else ''}"
                )
            else:
                trace["steps"].append(f"skip_choppy_pause:{symbol}")
                logger.info(
                    f"[Swarm] {symbol} skipped: choppy breadth pause (weak tape)"
                )
                continue

        if _choppy_blocks_long_setup(
            setup, _current_regime, _effective_regime, _direction
        ):
            trace["steps"].append(f"skip_choppy_vwap:{symbol}")
            logger.info(
                f"[Swarm] {symbol} skipped: choppy vwap/momentum long block "
                f"(setup={setup.get('setup_type')})"
            )
            continue

        if _direction == "long" and _posterior_in_veto_band(setup):
            if _bull_capture_waives_posterior_half(
                _current_regime, _pct_up5, setup, cfg
            ):
                logger.info(
                    f"[Swarm] {symbol} bull-capture: posterior veto waived "
                    f"(post={_setup_posterior:.2f}, breadth={_pct_up5:.1f}%)"
                )
            else:
                _in_choppy = _current_regime == "choppy" or _effective_regime == "choppy"
                _reversal_half = _posterior_veto_allows_half_on_reversal(
                    setup, _current_regime, _breadth, cfg
                )
                _bull_half = (
                    cfg.posterior_veto_bull_half_size
                    and not _in_choppy
                    and _current_regime in ("bull", "sideways")
                )
                if (
                    str(cfg.posterior_veto_mode).lower() == "block"
                    and not _reversal_half
                    and not _bull_half
                ):
                    trace["steps"].append(
                        f"skip_posterior_veto:{symbol}:{_setup_posterior:.2f}"
                    )
                    logger.info(
                        f"[Swarm] {symbol} skipped: posterior veto band "
                        f"{_setup_posterior:.2f} ∈ [{cfg.posterior_veto_low},{cfg.posterior_veto_high}]"
                    )
                    continue
                setup["posterior_veto_half_size"] = True
                if _rocket_tape_entry and cfg.green_tape_waive_half_stacks:
                    # Flag kept for telemetry; sizing waive happens in apply_deferred.
                    logger.info(
                        f"[Swarm] {symbol} posterior veto flagged "
                        f"(post={_setup_posterior:.2f}) — green-tape will waive half"
                    )
                else:
                    logger.info(
                        f"[Swarm] {symbol} posterior veto half-size "
                        f"(post={_setup_posterior:.2f} conf="
                        f"{float((setup.get('confluence') or {}).get('score') or setup.get('entry_confidence') or 0):.0f})"
                    )

        # ── Pre-compute desired size (needed for both scale and new-entry paths) ──
        sl_pct = STATE.get("regime_params", {}).get("stop_loss_pct", cfg.stop_loss_pct)
        decision = setup.get("decision", {})
        _is_futures_mode = STATE.get("trading_mode", "spot") == "futures"

        # Compute dynamic leverage for futures mode
        _trade_leverage = 1
        if _is_futures_mode and _leverage_engine:
            _signal_score = float(setup.get("ta_score", setup.get("score", 50.0)))
            # Use Bayesian posterior as confidence — it actually varies per signal (0.45-0.90)
            # unlike the static 0.65 fallback which made all leverages identical
            _signal_conf = float(
                decision.get("posterior", setup.get("confidence", 0.50))
            )
            _trade_leverage = _leverage_engine.compute_leverage(
                signal_score=_signal_score,
                confidence=_signal_conf,
                regime=_current_regime,
                vol_usd_24h=float(setup.get("vol_usd", 0.0)),
                win_streak=_risk_manager._consecutive_wins,
                consecutive_losses=_risk_manager._consecutive_losses,
                drawdown_pct=_risk_manager._compute_drawdown(equity) * 100,
                funding_rate=float(setup.get("funding_rate", 0.0)),
                direction=_direction,
                btc_momentum=_btc_momentum.get("score", 0.7),
            )
            _trade_leverage = _leverage_engine.adjust_for_account_tier(
                _trade_leverage, equity
            )
            if _direction == "short" and cfg.shorts_live_enabled:
                _trade_leverage = min(_trade_leverage, int(cfg.short_max_leverage))
            # Inject leverage into setup so position_manager picks it up
            setup["leverage"] = _trade_leverage

        # Futures: leverage-aware sizing | Spot: standard sizing
        if _is_futures_mode and _trade_leverage > 1:
            size_usd = _risk_manager.compute_futures_position_size(
                symbol=symbol,
                current_equity=equity,
                stop_loss_pct=sl_pct,
                leverage=_trade_leverage,
                posterior=float(decision.get("posterior", 0.65)),
                threshold=float(
                    decision.get("threshold", cfg.bayesian_threshold_normal)
                ),
                vol_usd=float(setup.get("vol_usd", 0.0)),
                ta_score=float(setup.get("ta_score", 50.0)),
                regime_size_mult=_regime_size_mult,
                current_regime=_current_regime,
                setup_type=setup.get("setup_type"),
            )
        else:
            size_usd = _risk_manager.compute_position_size(
                symbol=symbol,
                current_equity=equity,
                stop_loss_pct=sl_pct,
                posterior=float(decision.get("posterior", 0.65)),
                threshold=float(
                    decision.get("threshold", cfg.bayesian_threshold_normal)
                ),
                vol_usd=float(setup.get("vol_usd", 0.0)),
                ta_score=float(setup.get("ta_score", 50.0)),
                regime_size_mult=_regime_size_mult,
                current_regime=_current_regime,
                setup_type=setup.get("setup_type"),
            )

        _is_strategy_signal = bool(setup.get("strategy", ""))
        _base_size_usd = size_usd
        size_usd, _size_mults = apply_deferred_size_adjustments(
            _base_size_usd,
            setup,
            cfg,
            volatile_choppy_gate=_volatile_choppy_gate,
            btc_size_scale=_btc_size_scale,
            direction=_direction,
            decision=decision,
            is_strategy_signal=_is_strategy_signal,
            green_tape_rocket=_rocket_tape_entry,
        )
        logger.info(
            f"[Sizing] {symbol} deferred multipliers: "
            f"{format_size_multipliers(_size_mults)} "
            f"base=${_base_size_usd:.2f} adj=${size_usd:.2f}"
        )

        # Cap: use regime-dynamic max_single_pct (from BigBrother) instead of static config.
        # For futures, size_usd is NOTIONAL so cap must be leverage-aware.
        # Margin cap = equity × regime_max_single_pct → notional cap = margin × leverage.
        _pre_cap = size_usd
        if _is_futures_mode and _trade_leverage > 1:
            _margin_cap = equity * _regime_max_single_pct
            size_usd = min(size_usd, _margin_cap * _trade_leverage)
            # Cash guard: don't exceed available margin × leverage
            if _uses_exchange_account_state():
                size_usd = min(size_usd, available_cash_usd * 0.92 * _trade_leverage)
            # v5.0 Wave Rider: minimum margin floor — positions below $150 margin
            # produce wins too small to offset losses ($5-20 wins vs $30-40 losses).
            # v8.3: scale floor with account size so small accounts aren't forced into
            # oversized trades that exceed available cash (e.g. $150 margin on $388
            # equity = 38%, way above the 12% max_single cap).
            _margin_usd = size_usd / _trade_leverage
            _MIN_MARGIN_FLOOR = min(150.0, max(30.0, equity * 0.10))
            logger.info(
                f"[Sizing] {symbol} equity=${equity:.2f} floor=${_MIN_MARGIN_FLOOR:.2f} margin=${_margin_usd:.2f}"
            )
            if _margin_usd < _MIN_MARGIN_FLOOR and (
                should_apply_margin_floor(_size_mults)
                or (
                    _rocket_tape_entry
                    and float(_size_mults.get("combined", 1.0) or 1.0) >= 0.25
                )
            ):
                _new_size = _MIN_MARGIN_FLOOR * _trade_leverage
                # Don't let the floor push us above available cash
                if _uses_exchange_account_state():
                    _new_size = min(_new_size, available_cash_usd * 0.92 * _trade_leverage)
                size_usd = _new_size
                logger.info(
                    f"[Sizing] {symbol} margin floor applied: ${_margin_usd:.0f} → {size_usd / _trade_leverage:.0f}"
                )
            elif _margin_usd < _MIN_MARGIN_FLOOR:
                logger.info(
                    f"[Sizing] {symbol} margin floor skipped after de-risking: "
                    f"margin=${_margin_usd:.0f} floor=${_MIN_MARGIN_FLOOR:.0f}"
                )
            logger.info(
                f"[Sizing] {symbol} FINAL notional=${size_usd:.0f} margin=${size_usd / _trade_leverage:.0f} "
                f"(lev={_trade_leverage}x cap={_regime_max_single_pct:.0%} regime={_current_regime})"
            )
        else:
            size_usd = min(size_usd, equity * _regime_max_single_pct)
            if _uses_exchange_account_state():
                size_usd = min(size_usd, available_cash_usd * 0.92)

        # ── Exchange-level duplicate guard ─────────────────────────────────
        # Even if crash recovery missed this position (transient API), block
        # re-entry if the exchange still has it open. Prevents BTR 3× bug.
        if symbol in _exchange_open_symbols and symbol not in open_syms:
            trace["steps"].append(f"skip_exchange_dup:{symbol}")
            logger.warning(
                f"[Swarm] {symbol} BLOCKED: exchange has open position but bot lost track "
                f"(crash recovery gap) — will sync on next orphan sweep"
            )
            continue

        # ── Already holding this symbol? → Scale instead of sell+rebuy ──────
        if symbol in open_syms:
            if cfg.position_scale_tolerance_pct > 0:
                # Cooldown gate applies to scaling too — a symbol that just stopped out
                # must not be immediately re-bought via scale_up (root cause of the
                # "death by a thousand cuts" loop with TAO/MOODENG).
                if _position_manager.is_symbol_on_cooldown(symbol):
                    trace["steps"].append(f"skip_scale_cooldown:{symbol}")
                    logger.info(
                        f"[Swarm] {symbol} scale skipped: symbol cooldown active after stop-loss"
                    )
                    continue

                existing_pos = _position_manager.get_position_for_symbol(symbol)
                if existing_pos and existing_pos.setup_type not in (
                    "synced_holding",
                    "exchange_holding",
                ):
                    if _choppy_blocks_long_setup(
                        setup, _current_regime, _effective_regime, _direction
                    ):
                        trace["steps"].append(f"skip_scale_choppy_vwap:{symbol}")
                        logger.info(
                            f"[Swarm] {symbol} scale blocked: choppy vwap/momentum long"
                        )
                        continue
                    try:
                        _scale_price = await _execution.get_current_price(symbol)
                        if _scale_price > 0 and size_usd >= _MIN_POSITION_USD:
                            scale_result = await _position_manager.scale_position(
                                existing_pos,
                                target_usd=size_usd,
                                current_price=_scale_price,
                                tolerance_pct=cfg.position_scale_tolerance_pct,
                            )
                            trace["steps"].append(f"scale_{scale_result}:{symbol}")
                            logger.info(
                                f"[Swarm] {symbol} already held → scale={scale_result}"
                            )
                            # Track committed cash so subsequent entries see accurate available
                            if scale_result == "scaled_up":
                                current_val = existing_pos.amount * _scale_price
                                delta_spent = max(0.0, size_usd - current_val)
                                available_cash_usd = max(
                                    0.0, available_cash_usd - delta_spent
                                )
                                # Persist updated position to DB so crash recovery has accurate amounts
                                await _save_position_to_db(existing_pos)
                    except Exception as _se:
                        logger.debug(f"[Swarm] Scale check failed for {symbol}: {_se}")
                else:
                    trace["steps"].append(f"skip_held:{symbol}")
            else:
                trace["steps"].append(f"skip_held:{symbol}")
            continue

        # ── Direction gate ─────────────────────────────────────────────────
        # v8.8: Shadow-log shorts when pipeline off or Phase B not promoted.
        # v9.14 Phase B: live shorts only when SHORTS_LIVE_ENABLED + promotion gates pass.
        if _direction == "short":
            _shorts_enabled = bool(getattr(cfg, "shorts_enabled", False))
            _shorts_live = bool(getattr(cfg, "shorts_live_enabled", False))
            _gate_ok = bool(setup.get("_short_gate_ok"))
            _gate_reason = str(setup.get("_short_gate_reason") or "not_scored")

            if not _shorts_enabled or not _shorts_live or not _gate_ok:
                trace["steps"].append(
                    f"shadow_short:{symbol}:live={_shorts_live}:gate={_gate_reason}"
                )
                try:
                    from src.shadow_logger import log_short_signal

                    log_short_signal(
                        symbol=symbol,
                        setup=setup,
                        market_ctx={
                            "regime": _current_regime,
                            "btc_score": _btc_score,
                            "btc_bullish": bool(_btc_momentum.get("bullish", False)),
                            "gate_ok": _gate_ok,
                            "gate_reason": _gate_reason,
                            "shorts_live": _shorts_live,
                        },
                    )
                except Exception as _e:
                    logger.debug(f"[ShadowShort] {symbol} log failed: {_e}")
                continue

            logger.info(
                f"[Swarm] {symbol} SHORT LIVE approved: gate={_gate_reason} "
                f"conf={float(setup.get('entry_confidence') or 0):.0f} "
                f"btc={_btc_score:.2f}"
            )

        # v9.12: Empty allowlist = block longs (unless volatile+choppy safe pass).
        if (
            _allowlist_empty_blocks
            and _direction == "long"
            and not setup.get("volatile_choppy_pass")
        ):
            trace["steps"].append(f"skip_empty_allowlist:{symbol}")
            logger.info(
                f"[Swarm] {symbol} skipped: regime {_current_regime} allowlist empty (block all longs)"
            )
            continue

        # v9.11: Enforce watcher volume floor on every entry (not just scan).
        _setup_vol = float(setup.get("vol_usd", 0) or 0)
        _vol_floor = _min_entry_volume_usd(_current_regime)
        if _setup_vol > 0 and _setup_vol < _vol_floor:
            trace["steps"].append(
                f"skip_vol_floor:{symbol}:${_setup_vol/1e6:.2f}M<{_vol_floor/1e6:.1f}M"
            )
            logger.info(
                f"[Swarm] {symbol} skipped: vol ${_setup_vol/1e6:.2f}M "
                f"< floor ${_vol_floor/1e6:.1f}M (regime={_current_regime})"
            )
            continue

        # v9.11: 5m dump gate — strategy/regime signals bypass analyzer; re-check here.
        if _direction == "long" and not setup.get("passed_5m_dump_gate"):
            try:
                if _analyzer and await _analyzer.is_long_dump_blocked(symbol):
                    trace["steps"].append(f"skip_5m_dump_gate:{symbol}")
                    logger.info(
                        f"[Swarm] {symbol} skipped: 5m dump gate (0/5 green candles)"
                    )
                    continue
            except Exception as _dg_err:
                logger.debug(f"[Swarm] dump gate error {symbol}: {_dg_err}")

        if _direction == "long":
            _base = symbol.replace("/USDT", "").replace(":USDT", "")
            _is_short_token = any(_base.endswith(sfx) for sfx in ("3S", "5S", "DOWN"))
            if not _is_short_token and _btc_size_scale == 0.0:
                trace["steps"].append(f"skip_btc_crash:{symbol}")
                logger.info(
                    f"[Swarm] {symbol} HARD BLOCKED: BTC crash "
                    f"(score={_btc_score:.2f} < 0.25). Protecting capital."
                )
                continue
            _btc_is_bearish = not _btc_momentum.get("bullish", True)
            if not _is_short_token and _btc_score < 0.50 and _btc_is_bearish:
                trace["steps"].append(f"skip_btc_weak_bearish:{symbol}")
                logger.info(
                    f"[Swarm] {symbol} SKIPPED: BTC weak+bearish "
                    f"(score={_btc_score:.2f}, bullish=False). Avoiding long entries in downtrend."
                )
                continue

        # Symbol cooldown gate — prevent revenge-trading after recent stop-loss
        if _position_manager.is_symbol_on_cooldown(symbol):
            trace["steps"].append(f"skip_cooldown:{symbol}")
            logger.info(f"[Swarm] {symbol} skipped: symbol cooldown active")
            continue

        # Session churn guard — block tokens entered 3+ times in last 4h
        # Prevents repeatedly re-entering the same failing token (TRX 16×, ANIME 14×).
        # v9.17: Bull-capture tape relaxes to 1 entry per 4h window for longs.
        if _direction == "long" and _is_bull_capture_tape(
            _current_regime, _pct_up5, cfg
        ):
            _churning = _position_manager.is_symbol_churning(
                symbol,
                window_hours=float(cfg.bull_capture_churn_window_hours),
                max_entries=int(cfg.bull_capture_churn_max_entries),
            )
            _churn_label = (
                f"{cfg.bull_capture_churn_max_entries}+ entries in "
                f"{cfg.bull_capture_churn_window_hours:.0f}h (bull-capture)"
            )
        else:
            _churning = _position_manager.is_symbol_churning(symbol)
            _churn_label = "3+ entries in 4h"
        if _churning:
            trace["steps"].append(f"skip_churn:{symbol}")
            logger.info(f"[Swarm] {symbol} skipped: churn guard ({_churn_label})")
            continue

        # v6.0 OVERHAUL: symbol blacklist — block 0% WR repeat losers
        if symbol in _symbol_blacklist:
            trace["steps"].append(f"skip_blacklist:{symbol}")
            logger.info(
                f"[Swarm] {symbol} BLACKLISTED: 0% win rate across {_BLACKLIST_MIN_TRADES}+ trades"
            )
            continue

        # v3.1 / v9.1: Setup allowlist gate — regime restricts which setup types are allowed.
        # v9.1 FIX: Strategy signals NO LONGER bypass this gate (arch issue #2 from review).
        # Both legacy and strategy signals must respect the allowlist. Single source of truth.
        setup_type = setup.get("setup_type", "neutral")
        if _regime_setup_allowlist and setup_type not in _regime_setup_allowlist:
            trace["steps"].append(f"skip_regime_setup:{symbol}:{setup_type}")
            logger.info(
                f"[Swarm] {symbol} skipped: setup_type '{setup_type}' not allowed in "
                f"{_current_regime} regime (allowlist={_regime_setup_allowlist})"
            )
            continue

        # v9.11: Regime-aware min ta_score (sideways/choppy) + legacy choppy gate.
        _regime_min_ta = _regime_min_ta_score(_effective_regime)
        _effective_min_ta = max(
            _regime_min_ta,
            _choppy_min_ta if _choppy_min_ta > 0 else 0.0,
            _dynamic_min_ta,
        )
        if _effective_min_ta > 0:
            ta_score_check = float(setup.get("ta_score", 0.0))
            rank_score = _composite_rank_score(setup)
            if ta_score_check < _effective_min_ta:
                trace["steps"].append(
                    f"skip_ta_gate:{symbol}:score={ta_score_check:.0f}<{_effective_min_ta:.0f}"
                )
                logger.info(
                    f"[Swarm] {symbol} skipped: min ta_score {_effective_min_ta:.0f} "
                    f"(got {ta_score_check:.0f}, rank={rank_score:.1f}, "
                    f"regime={_current_regime}, dd={_dd_current:.1%})"
                )
                continue

        # v9.5 R5: Minimum R:R gate — strategy signals only (analyzer has its own ≥1.8 gate).
        # Skips low-ATR entries where the TP2 potential doesn't justify the SL risk.
        # e.g. VWAP with ATR=0.8%: TP2=2%/SL=2% → R:R=1.0 → blocked.
        if _is_strategy_signal:
            _tp2_pct = float(setup.get("tp2_pct") or 0)
            _sl_abs_pct = abs(float(setup.get("stop_loss_pct") or 0))
            if _tp2_pct > 0 and _sl_abs_pct > 0:
                _rr = _tp2_pct / _sl_abs_pct
                if _rr < cfg.min_rr_ratio:
                    trace["steps"].append(f"skip_rr:{symbol}:rr={_rr:.2f}")
                    logger.info(
                        f"[Swarm] {symbol} skipped: R:R {_rr:.2f} < min {cfg.min_rr_ratio:.1f} "
                        f"(sl={_sl_abs_pct:.1f}% tp2={_tp2_pct:.1f}%)"
                    )
                    asyncio.create_task(
                        _save_rejected_setup_to_db(setup, f"rr={_rr:.2f}<{cfg.min_rr_ratio}", "rr_gate")
                    )
                    continue

        # Use bot-only exposure/count for risk gates (exclude synced holdings)
        # v3.1: pass regime-specific position + exposure limits from BigBrother
        can_open, gate_reason = _risk_manager.can_open_position(
            current_equity=equity,
            open_count=_position_manager.bot_open_count,
            current_exposure_usd=_position_manager.get_bot_exposure_usd(),
            symbol=symbol,
            open_symbols=open_syms,
            regime_max_positions=_regime_max_positions,
            regime_max_exposure_pct=_regime_max_exposure,
            setup_type=setup.get("setup_type"),
            regime=_current_regime,
            breadth_pct_up5=_pct_up5,
        )
        if not can_open and gate_reason.startswith("correlation_guard"):
            rotated = await _attempt_rank_rotation(
                setup, _setup_rank_score, _current_regime, cycle, trace
            )
            if rotated:
                open_syms = _position_manager.get_open_symbols()
                can_open, gate_reason = _risk_manager.can_open_position(
                    current_equity=equity,
                    open_count=_position_manager.bot_open_count,
                    current_exposure_usd=_position_manager.get_bot_exposure_usd(),
                    symbol=symbol,
                    open_symbols=open_syms,
                    regime_max_positions=_regime_max_positions,
                    regime_max_exposure_pct=_regime_max_exposure,
                    setup_type=setup.get("setup_type"),
                    regime=_current_regime,
                    breadth_pct_up5=_pct_up5,
                )
        if not can_open:
            trace["steps"].append(f"risk_block:{symbol}:{gate_reason}")
            logger.info(f"[Swarm] {symbol} blocked: {gate_reason}")
            asyncio.create_task(
                _save_rejected_setup_to_db(setup, gate_reason, "risk_gate")
            )
            continue

        # v9.23: Live playbook — block bleeding families (shadow-only, no live orders).
        if (
            _direction == "long"
            and cfg.live_bad_family_shadow_only
            and is_live_playbook_blocked(
                setup.get("setup_type", ""), cfg, regime=_current_regime
            )
        ):
            trace["steps"].append(
                f"bad_family_shadow_only:{symbol}:{setup.get('setup_type')}"
            )
            logger.info(
                f"[Swarm] {symbol} skipped: bad_family_shadow_only "
                f"setup={setup.get('setup_type')} (live playbook reset)"
            )
            continue

        # Cash sufficiency check for new entries
        if _uses_exchange_account_state() and size_usd < _MIN_POSITION_USD:
            trace["steps"].append(
                f"skip_{symbol}:cash_depleted:${available_cash_usd:.0f}"
            )
            logger.info(
                f"[Swarm] {symbol} skipped: only ${available_cash_usd:.2f} USDT left"
            )
            break

        trace["steps"].append(f"sizing:{symbol}:${size_usd:.0f}")

        # ── Pre-Trade Committee Swarm (Removed Duplicate) ──────────────
        # Note: The swarm is already called during the setup ranking phase (around line 1405).
        # Setups that were vetoed have already been filtered out of `approved`.
        # Setups that were 'proceed_reduced' already have `swarm_size_mult` applied.


        try:
            _tier1_r = (
                cfg.bull_tier1_r_multiple
                if str(_current_regime).lower() == "bull"
                else cfg.tier1_r_multiple
            )
            pos = await _position_manager.open_position(
                setup=setup,
                amount_usd=size_usd,
                tier1_r=_tier1_r,
                tier2_r=cfg.tier2_r_multiple,
            )
        except Exception as exc:
            trace["steps"].append(f"exec_error:{symbol}:{exc}")
            logger.error(f"[Swarm] Entry failed for {symbol}: {exc}")
            pos = None

        if pos:
            entries.append(symbol)
            _risk_manager.record_entry()  # count new entries only (not exits) toward daily limit
            # In futures, exchange deducts margin (not notional) from wallet
            _cash_committed = (
                size_usd / _trade_leverage
                if _is_futures_mode and _trade_leverage > 1
                else size_usd
            )
            available_cash_usd -= _cash_committed
            await _save_position_to_db(pos)
            # v9.0 SHADOW: audit vwap SL width for potential v9.1 cap rule
            try:
                log_vwap_sl_audit(
                    symbol=symbol,
                    setup_type=setup.get("setup_type", ""),
                    entry_price=float(setup.get("entry_price", 0) or setup.get("entry", 0)),
                    stop_loss=float(setup.get("stop_loss", 0) or 0),
                    regime=STATE.get("regime", "sideways"),
                    event="entry",
                )
            except Exception as _audit_err:
                logger.debug(f"[ShadowVWAP] entry audit error: {_audit_err}")
            # Register with strategy manager so exit logic uses correct strategy rules
            _strat_name = setup.get("strategy", "")
            if _strategy_manager and _strat_name:
                _strategy_manager.register_position(symbol, _strat_name)
            if _alerts:
                decision = setup.get("decision", {})
                strat_label = f" [{_strat_name}]" if _strat_name else ""
                _entry_emoji = "🔴 SHORT" if _direction == "short" else "🟢 ENTERED"
                await _alerts.send(
                    f"{_entry_emoji} {symbol}{strat_label} (Rank #{_slot_rank}/{len(approved)})\n"
                    f"Setup: {setup.get('setup_type')} | Score: {setup.get('ta_score'):.1f} | Rank={_setup_rank_score:.1f}\n"
                    f"Entry: {pos.entry_price:.6f} | Size: ${size_usd:.2f}\n"
                    f"Posterior: {decision.get('posterior', 0):.3f}",
                    priority="medium",
                )
            open_syms.add(symbol)

    trace["steps"].append(f"entries:{len(entries)}")
    trace["entries"] = entries
    STATE["_cycle_trace"] = trace

    # ── Step 6: Update open positions ──────────────────────────────────────
    exits = await _tick_positions()
    for exit_result in exits:
        if exit_result and exit_result.get("pnl_usd") is not None:
            pnl = float(exit_result["pnl_usd"])
            pnl_pct = float(exit_result.get("pnl_pct", 0))
            hold_h = float(exit_result.get("hold_time_hours", 0))
            await _handle_position_exit(exit_result)
            # v9.0 SHADOW: audit vwap SL width outcome for potential v9.1 cap rule
            try:
                log_vwap_sl_audit(
                    symbol=exit_result.get("symbol", ""),
                    setup_type=exit_result.get("setup_type", ""),
                    entry_price=float(exit_result.get("entry_price", 0) or 0),
                    stop_loss=float(exit_result.get("stop_loss", 0) or 0),
                    regime=exit_result.get("regime", STATE.get("regime", "sideways")),
                    event="exit",
                    pnl_usd=float(exit_result.get("pnl_usd") or 0),
                    close_reason=exit_result.get("close_reason", ""),
                    hold_hours=float(exit_result.get("hold_time_hours", 0) or 0),
                )
            except Exception as _audit_err:
                logger.debug(f"[ShadowVWAP] exit audit error: {_audit_err}")
            # Unregister from strategy manager
            _exit_sym = exit_result.get("symbol", "")
            if _strategy_manager and _exit_sym:
                _strategy_manager.unregister_position(_exit_sym)
            # Mark position closed in DB (so crash recovery skips it)
            if _db is not None:
                try:
                    await _db.positions.update_one(
                        {"id": exit_result.get("id")},
                        {
                            "$set": {
                                "status": "closed",
                                "close_reason": exit_result.get("close_reason"),
                            }
                        },
                    )
                except Exception:
                    pass
            _bayesian.update_prior(exit_result.get("setup_type", "neutral"), pnl > 0)
            # Feed losing trades into BigBrother learning log for self-improvement
            if pnl < 0 and _bigbrother:
                _bigbrother.log_losing_trade(
                    {
                        "symbol": exit_result.get("symbol", "?"),
                        "side": exit_result.get("side", "long"),
                        "setup_type": exit_result.get("setup_type", "unknown"),
                        "entry_price": float(exit_result.get("entry_price", 0)),
                        "exit_price": float(exit_result.get("exit_price", 0)),
                        "pnl_pct": pnl_pct,
                        "pnl_usd": pnl,
                        "hold_minutes": hold_h * 60,
                        "close_reason": exit_result.get("close_reason", "unknown"),
                        "regime": STATE.get("regime", "sideways"),
                        "mode": STATE.get("bigbrother_mode", "normal"),
                        "decision": exit_result.get("decision", {}),
                    }
                )
            if _alerts:
                emoji = "🟢" if pnl > 0 else "🔴"
                await _alerts.send(
                    f"{emoji} CLOSED {exit_result.get('symbol')} ({exit_result.get('close_reason')})\n"
                    f"PnL: ${pnl:+.2f} ({pnl_pct:+.1f}%) | Hold: {hold_h:.1f}h | Regime: {STATE['regime']}",
                    priority="medium",
                )

    # ── Step 7: Quant Mutator ──────────────────────────────────────────────
    closed_history = _position_manager.get_closed_history(50)
    day_pnl_pct = (
        STATE["day_pnl_usd"] / STATE["current_equity"]
        if STATE["current_equity"]
        else 0.0
    )
    mutation = _quant_mutator.maybe_mutate(
        current_min_score=_min_score_live,
        current_bayesian_threshold=_bayesian_threshold_live,
        closed_trades=closed_history,
        current_day_pnl_pct=day_pnl_pct,
        consecutive_zero_setups=_consecutive_zero_setups,
    )
    if mutation["mutated"]:
        _min_score_live = mutation["min_score"]
        _bayesian_threshold_live = mutation["bayesian_threshold"]
        # BUG FIX: actually push mutated threshold into Bayesian engine so self-tuning takes effect
        _bayesian._thresholds["normal"] = mutation["bayesian_threshold"]
        logger.info(
            f"[QuantMutator] Applied threshold {mutation['bayesian_threshold']:.3f} → Bayesian engine"
        )
        await _save_mutation_to_db(mutation)

    # ── Step 8: BigBrother supervision ─────────────────────────────────────
    btc_ticker = await _get_btc_ticker()
    bb_result = await _bigbrother.supervise(
        current_equity=equity,
        open_count=_position_manager.open_count,
        closed_trades=closed_history,
        btc_ticker=btc_ticker,
        alt_breadth=getattr(_watcher, "last_breadth", None),
    )
    old_regime = STATE.get("regime", "sideways")
    STATE["regime"] = bb_result["regime"]
    STATE["regime_params"] = bb_result["regime_params"]
    STATE["regime_capital"] = bb_result.get("regime_capital", {})
    STATE["regime_setup_allowlist"] = bb_result.get("regime_setup_allowlist", [])
    STATE["choppy_min_ta_score"] = bb_result.get("choppy_min_ta_score", 0.0)
    STATE["bigbrother_mode"] = bb_result["mode"]
    STATE["recent_events"].extend(bb_result.get("events", []))
    STATE["recent_events"] = STATE["recent_events"][-50:]

    # ── Smart regime downgrade protection ─────────────────────────────────
    # Old sweep was disabled because it nuked ALL positions on bear↔choppy
    # oscillation.  New approach: detect genuine DOWNGRADES only, then
    # tighten stops (not blanket close).  Deep losers (< -2%) get closed.
    _REGIME_SEVERITY = {"bull": 3, "sideways": 2, "bear": 1, "choppy": 0}
    if old_regime != STATE["regime"]:
        old_sev = _REGIME_SEVERITY.get(old_regime, 2)
        new_sev = _REGIME_SEVERITY.get(STATE["regime"], 2)
        if new_sev < old_sev and _position_manager.open_count > 0:
            logger.warning(
                f"[Swarm] Regime DOWNGRADE: {old_regime}({old_sev}) → {STATE['regime']}({new_sev}) "
                f"— tightening stops on {_position_manager.open_count} positions"
            )
            regime_protect_exits = await _position_manager.tighten_stops_for_regime(
                regime_params=STATE["regime_params"],
                close_threshold_pct=-2.0,
            )
            for rpe in regime_protect_exits:
                if rpe:
                    pnl = float(rpe.get("pnl_usd", 0))
                    pnl_pct = float(rpe.get("pnl_pct", 0))
                    r_mult = float(rpe.get("decision", {}).get("r_multiple", 0))
                    _risk_manager.record_trade(
                        pnl, pnl_pct, r_mult, setup_type=rpe.get("setup_type"), symbol=rpe.get("symbol")
                    )
                    STATE["total_pnl_usd"] += pnl
                    STATE["day_pnl_usd"] += pnl
                    await _save_trade_to_db(rpe)
        else:
            logger.info(f"[Swarm] Regime changed: {old_regime} → {STATE['regime']}")

    if bb_result["mode"] == "paused":
        if not STATE.get("paused"):
            logger.info("[Swarm] Risk manager pause triggered — blocking new entries")
        STATE["paused"] = True
        # Do NOT set _manual_pause — this is a risk-triggered pause that must auto-clear
    elif STATE.get("paused") and not STATE.get("_manual_pause"):
        # BigBrother recovered — proactively clear the flag here too (belt+suspenders
        # alongside the _swarm_loop auto-recovery check).
        STATE["paused"] = False
        logger.info(f"[Swarm] Risk pause cleared in-cycle — BigBrother mode: {bb_result['mode']}")

    # ── Step 9: Update equity and push to WebSocket ────────────────────────
    await _update_equity()
    STATE["last_cycle_at"] = int(time.time())
    await _broadcast_ws()

    # ── Step 10: Position health monitor (every 5 cycles) ────────────────────
    # Re-evaluate whether open positions still have momentum. If TA signals
    # have reversed, tighten trailing stops to protect gains. This prevents
    # holding positions whose original setup thesis is no longer valid.
    _HEALTH_CHECK_INTERVAL = 5
    if cycle % _HEALTH_CHECK_INTERVAL == 0 and _position_manager.open_count > 0:
        await _check_position_health()

    # ── Step 10.5: LLM Mid-Trade Emergency Monitor (every 60 cycles ≈ 15 min) ──
    # Parses unstructured data to detect black swan events (hacks, SEC lawsuits)
    # that invalidate a thesis before price TA catches it.
    _LLM_MONITOR_INTERVAL = 60
    if cycle % _LLM_MONITOR_INTERVAL == 0 and _position_manager.open_count > 0:
        if _intelligence_enabled:
            await _run_mid_trade_monitor()

    # ── Step 11: Periodic orphan algo order + position sync ──────────────────
    # Exchange data is golden — clean up any algo stop orders that don't match
    # real exchange positions, and ghost-close bot-tracked positions that the
    # exchange no longer has (e.g. exchange-side SL triggered).
    # v8.0: tightened from 10 to 3 cycles (~45s → 9s). Root cause of -$900 leak:
    # exchange-side SL fires, bot tries to close what's already flat → -2022
    # reject loop → force-ghost with PnL=0, losing the real loss from stats.
    # Running every 3 cycles catches stale state quickly; if any position is
    # tracked, run EVERY cycle as a belt-and-suspenders.
    _ORPHAN_SWEEP_INTERVAL = 3
    _has_open = _position_manager.open_count > 0 if _position_manager else False
    if cycle % _ORPHAN_SWEEP_INTERVAL == 0 or _has_open:
        await _sweep_orphan_algo_orders_and_positions()

    # ── Step 12: BigBrother Supervisor Loop (every 8 cycles ≈ 2 min) ──────────
    # Comprehensive health audit: agent output, strategy performance, position
    # validity, concentration risk, exchange API health. Self-heals stagnant
    # positions by tightening trailing stops.
    if _bigbrother.supervisor_due:
        try:
            _sv_positions = list(_position_manager._positions.values())
            _sv_report = await _bigbrother.supervisor_loop(
                positions=_sv_positions,
                closed_trades=closed_history,
                current_equity=equity,
                position_manager=_position_manager,
                exchange=_exchange,
                db=_db,
            )
            STATE["supervisor_report"] = _sv_report
            # Surface confirmed issues to STATE for dashboard
            STATE["confirmed_issues"] = _bigbrother.confirmed_issues
        except Exception as _sv_err:
            logger.warning(f"[Supervisor] Loop error: {_sv_err}")

    if _shadow_logger and _carry_engine and _rs_engine and _stat_arb_engine:
        try:
            await _run_shadow_engines(
                approved_setups=approved,
                equity=equity,
                regime=STATE.get("regime", "sideways"),
                funding_rates=_funding_rates,
            )
        except Exception as exc:
            logger.warning(f"[Shadow] cycle error: {exc}")

    if _regime_oracle_v2 and _warehouse and cycle % 5 == 0:
        try:
            now_ts = int(time.time())
            features = compute_features(_warehouse, as_of_ts=now_ts)
            label = _regime_oracle_v2.classify_v2(features)
            _regime_v2_cache.update(
                {
                    "cycle": cycle,
                    "ts": now_ts,
                    "label": label,
                    "features": features.__dict__,
                }
            )
        except Exception as exc:
            logger.debug(f"[RegimeV2] cache update error: {exc}")

    logger.info(
        f"[Swarm] Cycle {cycle} complete | "
        f"regime={bb_result['regime']} mode={bb_result['mode']} "
        f"open={_position_manager.open_count} "
        f"total_pnl=${STATE['total_pnl_usd']:+.2f}"
    )


async def _tick_positions() -> list[dict]:
    regime_params = dict(STATE.get("regime_params") or {})
    regime_params["regime"] = STATE.get(
        "regime", "sideways"
    )  # explicit name for is_aggressive check
    _breadth = getattr(_watcher, "last_breadth", None) or {}
    regime_params["breadth_pct_up5"] = float(_breadth.get("pct_up5") or 0.0) * 100.0
    exits = await _position_manager.update_all(regime_params=regime_params)
    # Persist all open positions to DB so trailing_stop, highest_price,
    # exchange_sl_order_id etc. survive restarts. With 8-10 positions max,
    # cost is ~10ms total per cycle — negligible vs. 15s cycle time.
    for pos in _position_manager._positions.values():
        if pos.status == "open":
            try:
                await _save_position_to_db(pos)
            except Exception:
                pass  # non-critical — next tick will retry
    return [e for e in exits if e is not None]


async def _run_shadow_engines(
    approved_setups: list[dict],
    equity: float,
    regime: str,
    funding_rates: dict[str, float],
) -> None:
    if not (_shadow_logger and _carry_engine and _rs_engine and _stat_arb_engine):
        return

    if not approved_setups:
        return

    equity_usd = float(max(equity, 1_000.0))

    carry_opps: list[FundingOpportunity] = []
    rs_assets: list[RelativeStrengthAsset] = []
    stat_prices: dict[str, float] = {}

    for setup in approved_setups:
        symbol = str(setup.get("symbol") or "")
        if not symbol:
            continue

        ta_score = float(setup.get("ta_score", 50.0) or 50.0)
        score01 = max(0.0, min(1.0, ta_score / 100.0))
        funding = float(funding_rates.get(symbol, setup.get("funding_rate", 0.0) or 0.0))
        quote_vol = float(setup.get("quote_volume_usd", 100_000_000.0) or 100_000_000.0)
        mark_price = float(setup.get("price", setup.get("entry_price", 100.0)) or 100.0)

        carry_opps.append(
            FundingOpportunity(
                symbol=symbol,
                funding_rate_8h=funding,
                quote_volume_usd=quote_vol,
                mark_price=mark_price,
                expected_windows=1,
            )
        )

        rs_assets.append(
            RelativeStrengthAsset(
                symbol=symbol,
                momentum_4h=(score01 - 0.5) * 0.06,
                momentum_24h=(score01 - 0.5) * 0.18,
                volatility_24h=max(0.02, float(setup.get("atr_pct", 0.05) or 0.05)),
                quote_volume_usd=quote_vol,
                funding_rate_8h=funding,
                spread_bps=8.0,
                sector="generic",
            )
        )
        stat_prices[symbol] = mark_price

    carry_intents = _carry_engine.generate_intents(carry_opps, equity_usd=equity_usd, regime=regime)
    for intent in carry_intents:
        _shadow_logger.log(intent, regime=regime, meta={"source": "cycle", "engine": "carry"})

    rs_intents = _rs_engine.generate_intents(rs_assets, equity_usd=equity_usd, regime=regime)
    for intent in rs_intents:
        _shadow_logger.log(intent, regime=regime, meta={"source": "cycle", "engine": "relative_strength"})

    symbols = list(stat_prices.keys())
    if len(symbols) >= 2:
        first, second = symbols[0], symbols[1]
        idx = pd.date_range(end=datetime.now(timezone.utc), periods=80, freq="h")
        p1 = float(stat_prices[first])
        p2 = float(stat_prices[second])
        s1 = pd.Series(np.linspace(max(1e-6, p1 * 0.95), p1, num=80), index=idx)
        s2 = pd.Series(np.linspace(max(1e-6, p2 * 0.95), p2, num=80), index=idx)
        pair = PairCandidate(y_symbol=first, x_symbol=second, y_prices=s1, x_prices=s2, min_correlation=0.2)
        stat_intents = _stat_arb_engine.generate_intents([pair], equity_usd=equity_usd, regime=regime)
        for intent in stat_intents:
            _shadow_logger.log(intent, regime=regime, meta={"source": "cycle", "engine": "stat_arb"})

async def _run_mid_trade_monitor():
    """Periodically triggers the mid_trade_monitor swarm agent to check for fundamental shock events."""
    positions = list(_position_manager._positions.values())
    if not positions:
        return
        
    for pos in positions:
        if pos.status != "open" or pos.setup_type in ("synced_holding", "exchange_holding"):
            continue
        # Only check positions older than 30 mins to avoid immediate API spam after entry
        if pos.hold_time_hours() < 0.5:
            continue

        preset = _preset_loader.get("mid_trade_monitor")
        if not preset:
            logger.warning("[MidTradeMonitor] 'mid_trade_monitor' preset not found.")
            return

        # Inject context into the LLM
        context = {
            "symbol": pos.symbol,
            "side": pos.side,
            "entry_price": str(pos.entry_price),
            "pnl_pct": f"{pos.current_pnl_pct(pos.current_price):.2f}%"
        }
        
        # Run Swarm
        try:
            advice = await _swarm_engine.advise(preset, dynamic_context=context)
            
            if advice.verdict == "wait" and "timeout" in (advice.thesis_long or "").lower():
                continue  # timeout
                
            if advice.risk_gates_triggered and "EMERGENCY_CLOSE" in [g.upper() for g in advice.risk_gates_triggered]:
                logger.error(f"[MidTradeMonitor] EMERGENCY KILL-SWITCH ACTIVATED for {pos.symbol}! Reason: {advice.thesis_short or advice.thesis_long}")
                asyncio.create_task(
                    _position_manager._execute_exit(
                        pos, pos.current_price, "EMERGENCY_CLOSE", pos.amount
                    )
                )
        except Exception as e:
            logger.error(f"[MidTradeMonitor] Error running monitor: {e}")



async def _check_position_health():
    """Re-evaluate open positions for continued momentum validity.

    Runs every N cycles. For each position, fetches fresh 5m candles and checks:
      - EMA9 vs EMA21 alignment (trend still valid?)
      - RSI direction (momentum fading?)
      - MACD histogram (acceleration still positive?)

    Health scoring:
      1.0 = strong momentum (all signals aligned)
      0.5 = neutral (mixed signals — hold but watch)
      0.0 = reversed (momentum gone — tighten trailing stop)

    Actions based on health:
      health >= 0.6: no action (thesis intact)
      health 0.3-0.6: tighten trailing stop to 75% of normal distance
      health < 0.3: set trailing stop at current price minus 0.5% (lock gains fast)
    """
    import numpy as np
    from src.watcher import _ema, _compute_rsi, _compute_macd_hist

    positions = list(_position_manager._positions.values())
    if not positions:
        return

    for pos in positions:
        if pos.status != "open":
            continue
        # Skip synced/exchange holdings — not our trade thesis
        if pos.setup_type in ("synced_holding", "exchange_holding"):
            continue
        # Only check positions older than 10 minutes (let new ones breathe)
        if pos.hold_time_hours() < 0.17:
            continue

        try:
            candles_5m = await _watcher._fetch_ohlcv_cached(pos.symbol, "5m", 60)
            candles_1h = await _watcher._fetch_ohlcv_cached(pos.symbol, "1h", 60)
            if not candles_5m or len(candles_5m) < 30:
                continue

            tf_data = {"5m": candles_5m, "1h": candles_1h or []}
            closes = np.array([c[4] for c in candles_5m], dtype=float)
            current_price = closes[-1]
            pnl_pct = pos.current_pnl_pct(current_price)

            # ── 1. Proactive Falsification via Strategy Overlay ──
            if _strategy_manager is not None:
                strat_name = _strategy_manager.get_position_strategy(pos.symbol)
                if strat_name:
                    strat = _strategy_manager.get_strategy(strat_name)
                    if strat:
                        is_dead, kill_reason = strat.check_falsification(
                            pos.to_dict(), tf_data
                        )
                        if is_dead:
                            logger.error(
                                f"[HealthCheck] THESIS FALSIFIED for {pos.symbol} [{strat_name}] "
                                f"Reason: {kill_reason} — Force exiting early at {pnl_pct:+.1f}%!"
                            )
                            # Create an async task to execute exit without blocking the check loop
                            asyncio.create_task(
                                _position_manager._execute_exit(
                                    pos, current_price, kill_reason, pos.amount
                                )
                            )
                            continue

            # ── 2. Standard Health Checks (Trailing Tightening) ──
            ema9 = _ema(closes, 9)
            ema21 = _ema(closes, 21)
            ema_gap_pct = (ema9 - ema21) / ema21 * 100 if ema21 > 0 else 0.0

            rsi = _compute_rsi(closes, 14)
            macd_hist = _compute_macd_hist(closes)

            health = 0.0

            if pos.side == "long":
                if ema_gap_pct > 0.3:
                    health += 0.4
                elif ema_gap_pct > -0.1:
                    health += 0.2
                if 40 <= rsi <= 70:
                    health += 0.3
                elif rsi > 70:
                    health += 0.2
                elif rsi > 35:
                    health += 0.1
                if macd_hist > 0:
                    health += 0.3
                elif macd_hist > -0.0001:
                    health += 0.1
            else:
                if ema_gap_pct < -0.3:
                    health += 0.4
                elif ema_gap_pct < 0.1:
                    health += 0.2
                if 30 <= rsi <= 55:
                    health += 0.3
                elif rsi < 30:
                    health += 0.2
                elif rsi < 60:
                    health += 0.1
                if macd_hist < 0:
                    health += 0.3
                elif macd_hist < 0.0001:
                    health += 0.1

            if health < 0.3 and pnl_pct > 0.3:
                # Momentum reversed but we're green — lock gains with tight trail
                if pos.side == "long":
                    tight_trail = current_price * 0.995  # 0.5% below current
                    if pos.trailing_stop is None or tight_trail > pos.trailing_stop:
                        logger.info(
                            f"[HealthCheck] {pos.symbol} WEAK health={health:.2f} "
                            f"(EMA={ema_gap_pct:+.2f}% RSI={rsi:.0f} MACD={'+' if macd_hist > 0 else ''}{macd_hist:.6f}) "
                            f"pnl={pnl_pct:+.1f}% → tightening trail to {tight_trail:.6f}"
                        )
                        pos.trailing_stop = tight_trail
                        await _position_manager._update_exchange_sl(pos, tight_trail)
                else:
                    tight_trail = current_price * 1.005
                    if pos.trailing_stop is None or tight_trail < pos.trailing_stop:
                        logger.info(
                            f"[HealthCheck] {pos.symbol} WEAK health={health:.2f} "
                            f"(EMA={ema_gap_pct:+.2f}% RSI={rsi:.0f}) "
                            f"pnl={pnl_pct:+.1f}% → tightening trail to {tight_trail:.6f}"
                        )
                        pos.trailing_stop = tight_trail
                        await _position_manager._update_exchange_sl(pos, tight_trail)

            elif health < 0.3 and pnl_pct <= 0.3:
                logger.info(
                    f"[HealthCheck] {pos.symbol} WEAK health={health:.2f} pnl={pnl_pct:+.1f}% "
                    f"(EMA={ema_gap_pct:+.2f}% RSI={rsi:.0f} MACD={'+' if macd_hist > 0 else ''}{macd_hist:.6f}) "
                    f"— SL/Falsification will protect"
                )
            elif health >= 0.6:
                logger.info(
                    f"[HealthCheck] {pos.symbol} HEALTHY health={health:.2f} pnl={pnl_pct:+.1f}% "
                    f"EMA={ema_gap_pct:+.2f}% RSI={rsi:.0f}"
                )
            else:
                logger.info(
                    f"[HealthCheck] {pos.symbol} NEUTRAL health={health:.2f} pnl={pnl_pct:+.1f}% "
                    f"EMA={ema_gap_pct:+.2f}% RSI={rsi:.0f}"
                )

        except Exception as e:
            logger.warning(f"[HealthCheck] {pos.symbol} check failed: {e}")
            continue


async def _sweep_orphan_algo_orders_and_positions():
    """Periodic sweep: cancel orphaned algo stop orders + sync bot positions with exchange.

    Exchange data is golden. This function:
    1. Fetches LIVE exchange positions → builds set of symbols actually open on exchange
    2. Fetches ALL open algo orders → cancels any for symbols NOT in exchange positions
    3. Ghost-closes bot-tracked positions that no longer exist on exchange
       (e.g. exchange-side SL triggered without bot knowing)
    """
    if not _futures_exchange or STATE.get("trading_mode") != "futures":
        return
    if not _uses_exchange_account_state():
        return

    try:
        global _exchange_open_symbols
        # Step 1: Get live exchange positions
        raw_positions = await _futures_exchange.exchange.fetch_positions()
        exchange_symbols = set()
        for pos in raw_positions:
            contracts = abs(float(pos.get("contracts", 0)))
            if contracts > 0:
                exchange_symbols.add(pos.get("symbol", ""))
        # Update global cache so entry loop can block duplicate opens
        _exchange_open_symbols = set(exchange_symbols)

        # Step 2: Cancel orphaned algo orders
        try:
            open_algo_orders = await _futures_exchange.exchange.request(
                "openAlgoOrders", "fapiPrivate", "GET", params={}
            )
            orders_list = (
                open_algo_orders
                if isinstance(open_algo_orders, list)
                else open_algo_orders.get("orders", [])
            )
            cancelled = 0
            for order in orders_list:
                order_symbol_raw = order.get("symbol", "")
                # Binance returns symbol without slash (e.g., "BTCUSDT"), normalize to CCXT format
                algo_id = order.get("algoId")
                # Match against exchange positions using raw symbol
                matched = False
                for ex_sym in exchange_symbols:
                    # CCXT format: "BTC/USDT:USDT" → raw: "BTCUSDT"
                    raw = ex_sym.replace("/", "").replace(":USDT", "")
                    if raw == order_symbol_raw:
                        matched = True
                        break
                if not matched and algo_id:
                    try:
                        await _futures_exchange.exchange.request(
                            "algoOrder",
                            "fapiPrivate",
                            "DELETE",
                            params={"algoId": str(algo_id)},
                        )
                        cancelled += 1
                        logger.info(
                            f"[OrphanSweep] Cancelled orphan algo order {algo_id} for {order_symbol_raw} (no exchange position)"
                        )
                    except Exception as ce:
                        logger.debug(
                            f"[OrphanSweep] Failed to cancel algo {algo_id}: {ce}"
                        )
            if cancelled > 0:
                logger.info(f"[OrphanSweep] Cancelled {cancelled} orphaned algo orders")
        except Exception as ae:
            logger.debug(f"[OrphanSweep] Algo order fetch error: {ae}")

        # Step 3: Ghost-close bot-tracked positions not on exchange
        if _position_manager:
            for pos_id, pos in list(_position_manager._positions.items()):
                if pos.status != "open":
                    continue
                if pos.symbol not in exchange_symbols:
                    logger.warning(
                        f"[OrphanSweep] Bot tracks {pos.symbol} but exchange has NO position "
                        f"→ reconciling via _execute_exit (no market order)"
                    )
                    try:
                        current_price = (
                            await _position_manager.execution.get_current_price(
                                pos.symbol
                            )
                        )
                        if current_price <= 0:
                            current_price = pos.entry_price
                        exit_result = await _position_manager._execute_exit(
                            pos,
                            current_price,
                            "stop_loss",
                            pos.amount,
                        )
                        if exit_result:
                            await _handle_position_exit(exit_result)
                            logger.info(
                                f"[OrphanSweep] Closed {pos.symbol}: "
                                f"pnl=${float(exit_result.get('pnl_usd', 0)):+.2f} "
                                f"reason={exit_result.get('close_reason')}"
                            )
                    except Exception as ge:
                        logger.warning(
                            f"[OrphanSweep] Ghost-close error for {pos.symbol}: {ge}"
                        )

        # Step 4: Adopt untracked exchange positions into PM for SL/TP/trailing protection.
        # Disabled by default (ADOPT_ORPHAN_POSITIONS=false) — adopting exchange positions
        # the bot didn't open creates phantom ghost-close losses when reconciliation fails
        # (DEGEN bug: $22K of -$2249 phantom trades from 10 ghost-closes against a stale
        # entry price). If you have manual positions, close them yourself; bot manages
        # only what bot opens.
        if _position_manager and not bool(getattr(cfg, "adopt_orphan_positions", False)):
            tracked_now = {
                p.symbol for p in _position_manager._positions.values() if p.status == "open"
            }
            untracked = [
                fp.get("symbol", "")
                for fp in raw_positions
                if abs(float(fp.get("contracts", 0))) > 0
                and fp.get("symbol", "") not in tracked_now
            ]
            if untracked:
                logger.warning(
                    f"[OrphanSweep] {len(untracked)} untracked exchange positions detected "
                    f"(adoption disabled): {untracked}. Close them manually or set "
                    f"ADOPT_ORPHAN_POSITIONS=true to let the bot manage them."
                )

        if _position_manager and bool(getattr(cfg, "adopt_orphan_positions", False)):
            tracked_symbols = {
                p.symbol
                for p in _position_manager._positions.values()
                if p.status == "open"
            }
            for fpos in raw_positions:
                contracts = abs(float(fpos.get("contracts", 0)))
                if contracts <= 0:
                    continue
                symbol = fpos.get("symbol", "")
                if symbol in tracked_symbols:
                    continue  # already tracked
                try:
                    side = fpos.get("side", "long")
                    entry_price = float(fpos.get("entryPrice", 0) or 0)
                    if entry_price <= 0:
                        continue
                    mark_price = float(
                        fpos.get("markPrice", 0)
                        or fpos.get("lastPrice", 0)
                        or entry_price
                    )
                    notional = abs(
                        float(fpos.get("notional", 0) or (contracts * mark_price))
                    )
                    _raw_lev = int(float(fpos.get("leverage", 0) or 0))
                    leverage = (
                        _raw_lev
                        if _raw_lev > 1
                        else (cfg.futures_default_leverage or 7)
                    )

                    # Compute SL/TP from global defaults
                    sl_pct = abs(_position_manager.stop_loss_pct) / 100.0
                    stop_loss = (
                        entry_price * (1 - sl_pct)
                        if side == "long"
                        else entry_price * (1 + sl_pct)
                    )
                    tp1 = (
                        entry_price * (1 + 0.04)
                        if side == "long"
                        else entry_price * (1 - 0.04)
                    )
                    tp2 = (
                        entry_price * (1 + 0.10)
                        if side == "long"
                        else entry_price * (1 - 0.10)
                    )

                    adopted = Position(
                        symbol=symbol,
                        entry_price=entry_price,
                        amount=contracts,
                        amount_usd=notional,
                        stop_loss=stop_loss,
                        take_profit_1=tp1,
                        take_profit_2=tp2,
                        setup_type="synced_holding",
                        decision={},
                        entry_fill={},
                        side=side,
                        leverage=leverage,
                    )
                    # Update highest/lowest to current price so trailing can activate
                    adopted.highest_price = max(entry_price, mark_price)
                    adopted.lowest_price = min(entry_price, mark_price)
                    _position_manager._positions[adopted.id] = adopted
                    active_positions.set(len(_position_manager._positions))

                    # Place exchange-side SL for crash protection
                    await _position_manager._place_exchange_sl(adopted)

                    logger.info(
                        f"[OrphanSweep] ADOPTED {symbol} {side} {leverage}x into PM: "
                        f"entry={entry_price:.6f} sl={stop_loss:.6f} tp1={tp1:.6f} "
                        f"amount=${notional:.2f} → now managed with SL/TP/trailing"
                    )

                    # Persist to DB
                    if _db is not None:
                        await _db.positions.update_one(
                            {"symbol": symbol, "status": "open"},
                            {"$set": adopted.to_dict()},
                            upsert=True,
                        )
                except Exception as ae:
                    logger.warning(f"[OrphanSweep] Failed to adopt {symbol}: {ae}")

    except Exception as e:
        logger.debug(f"[OrphanSweep] Sweep error: {e}")


async def _get_btc_ticker() -> Optional[dict]:
    try:
        btc_symbol = "BTC/USDT"
        markets = _exchange.exchange.markets or {}
        if btc_symbol not in markets:
            return None
        ticker = await _exchange.fetch_ticker(btc_symbol)
        
        # Add 5m return for emergency regime recheck
        try:
            klines = await _exchange.exchange.fetch_ohlcv(btc_symbol, timeframe="5m", limit=2)
            if klines and len(klines) >= 2:
                c_now = float(klines[-1][4])
                c_prev = float(klines[-2][1]) # open of the first 5m candle
                ret_5m = ((c_now - c_prev) / c_prev) * 100.0
                ticker["5m_return"] = ret_5m
        except Exception:
            pass
            
        return ticker
    except Exception:
        return None


async def _update_equity():
    """Compute total portfolio NAV: USDT balance + all coin holdings at current market prices."""
    try:
        # ── Futures mode: use futures wallet, not spot ──────────────────
        # The spot wallet and futures wallet are separate on Binance.
        # Reading from spot gives inflated equity (e.g. $10k spot vs $5k futures)
        # which causes the circuit breaker to false-trip.
        _is_futures_mode = STATE.get("trading_mode") == "futures" and _futures_exchange
        if _is_futures_mode:
            try:
                fut_balance = await _futures_exchange.exchange.fetch_balance()
                usdt_info = fut_balance.get("USDT", {})
                total_usd = float(usdt_info.get("total", 0.0) or 0.0)
                if total_usd == 0:
                    total_usd = float(usdt_info.get("free", 0.0) or 0.0)

                # ── Add non-USDT coin holdings in futures wallet ──────────
                coin_holdings: dict[str, float] = {}
                for currency, amounts in fut_balance.items():
                    if currency in (
                        "USDT",
                        "free",
                        "used",
                        "total",
                        "info",
                        "timestamp",
                        "datetime",
                    ):
                        continue
                    if not isinstance(amounts, dict):
                        continue
                    amount = float(
                        amounts.get("total", 0) or amounts.get("free", 0) or 0
                    )
                    if amount > 1e-8:
                        coin_holdings[currency] = amount

                if coin_holdings:
                    logger.info(
                        f"[Equity] Pricing futures coin holdings: {list(coin_holdings.keys())}"
                    )
                    for coin, amount in coin_holdings.items():
                        try:
                            fut_sym = f"{coin}/USDT:USDT"
                            ticker = await _futures_exchange.exchange.fetch_ticker(
                                fut_sym
                            )
                            price = float(
                                ticker.get("last") or ticker.get("close") or 0
                            )
                            if price > 0:
                                coin_usd = amount * price
                                total_usd += coin_usd
                                logger.info(
                                    f"[Equity]   {coin}: {amount} @ ${price:,.2f} = ${coin_usd:,.2f}"
                                )
                        except Exception as te:
                            logger.info(
                                f"[Equity]   Could not price {coin}: {te}"
                            )

                # Add unrealized PnL from open positions
                raw_positions = await _futures_exchange.exchange.fetch_positions()
                for fpos in raw_positions:
                    contracts = abs(float(fpos.get("contracts", 0)))
                    if contracts > 0:
                        total_usd += float(fpos.get("unrealizedPnl", 0) or 0)
                equity = total_usd
                if equity > 0:
                    STATE["current_equity"] = equity
                    if equity > STATE.get("peak_equity", 0):
                        STATE["peak_equity"] = equity
                    # Keep risk_manager peak in sync (only increases)
                    if _risk_manager:
                        _risk_manager.update_peak_equity(equity)
                    account_equity.set(equity)
                    STATE["equity_history"].append(
                        {"t": int(time.time()), "v": round(equity, 2)}
                    )
                    if len(STATE["equity_history"]) > 2000:
                        STATE["equity_history"] = STATE["equity_history"][-2000:]
                    if _db is not None:
                        ts_now = int(time.time())
                        try:
                            await _db.equity_snapshots.insert_one(
                                {"t": ts_now, "v": round(equity, 2)}
                            )
                            cutoff = ts_now - 30 * 86400
                            await _db.equity_snapshots.delete_many(
                                {"t": {"$lt": cutoff}}
                            )
                        except Exception as _dbe:
                            logger.debug(f"[Equity] DB snapshot error: {_dbe}")
                return
            except Exception as fe:
                # CRITICAL: Do NOT fall through to spot wallet in futures mode.
                # Spot wallet has ~$10k+ which inflates peak_equity permanently
                # and creates a drawdown death spiral (50%+ phantom drawdown).
                logger.warning(
                    f"[Equity] Futures balance error (NOT falling back to spot): {fe}"
                )
                return

        # ── Spot mode: USDT + coin holdings ─────────────────────────────
        balance = await _exchange.fetch_balance()

        # USDT base
        usdt = balance.get("USDT", {})
        total_usd = float(usdt.get("total", 0.0) or 0.0)
        if total_usd == 0:
            total_usd = float(usdt.get("free", 0.0) or 0.0)

        # Collect all non-zero non-USDT coin holdings
        coin_holdings: dict[str, float] = {}
        for currency, amounts in balance.items():
            if currency in (
                "USDT",
                "free",
                "used",
                "total",
                "info",
                "timestamp",
                "datetime",
            ):
                continue
            if not isinstance(amounts, dict):
                continue
            amount = float(amounts.get("total", 0) or amounts.get("free", 0) or 0)
            if amount > 1e-8:
                coin_holdings[currency] = amount

        # Price each coin holding via batch ticker fetch
        if coin_holdings and _exchange:
            markets = _exchange.exchange.markets or {}
            valid_symbols = [
                f"{c}/USDT" for c in coin_holdings if f"{c}/USDT" in markets
            ]
            if valid_symbols:
                try:
                    tickers = await _exchange.fetch_tickers(valid_symbols)
                    for sym, ticker in tickers.items():
                        coin = sym.split("/")[0]
                        if coin in coin_holdings:
                            price = float(
                                ticker.get("last") or ticker.get("close") or 0
                            )
                            if price > 0:
                                total_usd += coin_holdings[coin] * price
                except Exception as te:
                    logger.debug(f"[Equity] Ticker batch error: {te}")
                    # Fallback: add open position exposure as proxy
                    if _position_manager:
                        total_usd += _position_manager.get_total_exposure_usd()

        equity = total_usd
        if equity > 0:
            STATE["current_equity"] = equity
            if equity > STATE.get("peak_equity", 0):
                STATE["peak_equity"] = equity
            account_equity.set(equity)
            STATE["equity_history"].append(
                {"t": int(time.time()), "v": round(equity, 2)}
            )
            if len(STATE["equity_history"]) > 2000:
                STATE["equity_history"] = STATE["equity_history"][-2000:]
            # Persist snapshot to MongoDB for historical chart (fire-and-forget)
            if _db is not None:
                ts_now = int(time.time())
                try:
                    await _db.equity_snapshots.insert_one(
                        {"t": ts_now, "v": round(equity, 2)}
                    )
                    # Keep only last 30 days of data in the collection
                    cutoff = ts_now - 30 * 86400
                    await _db.equity_snapshots.delete_many({"t": {"$lt": cutoff}})
                except Exception as _dbe:
                    logger.debug(f"[Equity] DB snapshot error: {_dbe}")
    except Exception as e:
        logger.debug(f"Balance fetch error: {e}")


# ── MongoDB helpers ──────────────────────────────────────────────────────────
async def _handle_position_exit(exit_result: dict) -> None:
    """Persist closed trade, update position doc, and feed risk manager."""
    if not exit_result or exit_result.get("pnl_usd") is None:
        return
    pnl = float(exit_result["pnl_usd"])
    pnl_pct = float(exit_result.get("pnl_pct", 0))
    r_mult = float(exit_result.get("decision", {}).get("r_multiple", 0))
    _risk_manager.record_trade(
        pnl,
        pnl_pct,
        r_mult,
        setup_type=exit_result.get("setup_type"),
        symbol=exit_result.get("symbol"),
    )
    STATE["total_pnl_usd"] += pnl
    STATE["day_pnl_usd"] += pnl
    await _save_trade_to_db(exit_result)
    if _db is not None and exit_result.get("id"):
        try:
            await _db.positions.update_one(
                {"id": exit_result["id"]},
                {
                    "$set": {
                        "status": "closed",
                        "close_reason": exit_result.get("close_reason"),
                        "closed_at": exit_result.get("closed_at"),
                        "pnl_usd": pnl,
                        "pnl_pct": pnl_pct,
                        "exit_price": exit_result.get("exit_price"),
                    }
                },
            )
        except Exception as _pe:
            logger.debug(f"[DB] position close update failed: {_pe}")


async def _save_position_to_db(pos):
    """Upsert an open position document so we can recover it after a crash."""
    if _db is None:
        return
    try:
        doc = pos.to_dict()
        doc["exchange"] = cfg.exchange_name
        doc["exchange_mode"] = cfg.exchange_mode
        doc["status"] = "open"  # always mark live positions as open
        await _db.positions.update_one(
            {"id": pos.id},
            {"$set": doc},
            upsert=True,
        )
    except Exception as e:
        logger.warning(f"[DB] Failed to save position to DB: {e}")


async def _save_trade_to_db(trade: dict):
    if _db is None:
        return
    try:
        doc = dict(trade)
        doc["exchange"] = cfg.exchange_name
        doc["exchange_mode"] = cfg.exchange_mode
        doc["trading_mode"] = STATE.get("trading_mode", "spot")
        doc.setdefault("regime", STATE.get("regime", "unknown"))
        doc.setdefault("bigbrother_mode", STATE.get("bigbrother_mode", "normal"))
        if "status" not in doc and (
            doc.get("close_reason")
            or doc.get("exit_reason")
            or doc.get("closed_at")
        ):
            doc["status"] = "closed"
        doc.setdefault("posterior", doc.get("posterior"))
        if doc.get("posterior") is None and isinstance(doc.get("decision"), dict):
            doc["posterior"] = doc["decision"].get("posterior")
        doc.setdefault("ta_score", doc.get("ta_score"))
        doc.setdefault("btc_momentum_score_at_entry", float(STATE.get("btc_momentum_score", 0.0)))
        doc.setdefault("btc_trend_bullish_at_entry", bool(STATE.get("btc_trend_bullish", False)))
        doc.setdefault("btc_price_at_entry", float(STATE.get("btc_price", 0.0)))
        doc.setdefault("total_fees_usd", float(doc.get("fee_usd") or 0.0))
        doc.setdefault("fee_usd", float(doc.get("total_fees_usd") or 0.0))
        doc["saved_at"] = int(time.time())
        await _db.trades.insert_one(doc)
    except Exception as e:
        logger.debug(f"DB save trade error: {e}")


async def _save_mutation_to_db(mutation: dict):
    if _db is None:
        return
    try:
        await _db.quant_mutations.insert_one(dict(mutation))
    except Exception as e:
        logger.debug(f"DB save mutation error: {e}")


async def _save_rejected_setup_to_db(setup: dict, reason: str, gate: str):
    """Persist a rejected trade setup to MongoDB for missed-opportunity analysis."""
    if _db is None:
        return
    try:
        doc = {
            "timestamp": int(time.time()),
            "symbol": setup.get("symbol"),
            "setup_type": setup.get("setup_type"),
            "ta_score": setup.get("ta_score"),
            "posterior": setup.get("decision", {}).get("posterior"),
            "rejection_reason": reason,
            "rejection_gate": gate,  # "risk_gate" | "bayesian" | "cooldown"
            "regime": STATE.get("regime", "unknown"),
            "mode": STATE.get("bigbrother_mode", "normal"),
            "exchange": cfg.exchange_name,
        }
        await _db.rejected_setups.insert_one(doc)
    except Exception as e:
        logger.debug(f"DB save rejected setup error: {e}")


async def _recover_positions_from_db():
    """Crash recovery: reload open positions from MongoDB into PositionManager.
    Called once at startup, after agents are initialised.
    Reconciles each position's amount against the live exchange balance so we
    don't manage positions that were already closed on the exchange.
    """
    if _db is None or _position_manager is None:
        return
    try:
        cursor = _db.positions.find(
            {"status": "open", "exchange": cfg.exchange_name},
            {"_id": 0},
        )
        docs = await cursor.to_list(length=200)
        if not docs:
            return

        global _exchange_open_symbols
        # Fetch live exchange state for amount reconciliation
        live_balances: dict[str, float] = {}
        _is_futures_recovery = (
            STATE.get("trading_mode") == "futures" and _futures_exchange
        )
        _live_fetch_ok = False  # True = we successfully queried the exchange
        if _exchange and _uses_exchange_account_state():
            try:
                if _is_futures_recovery:
                    # Futures: fetch actual open positions from exchange
                    raw_positions = await _futures_exchange.exchange.fetch_positions()
                    for fpos in raw_positions:
                        contracts = abs(float(fpos.get("contracts", 0)))
                        if contracts > 0:
                            fsymbol = fpos.get("symbol", "")
                            live_balances[fsymbol] = contracts
                    # Seed _exchange_open_symbols at startup so the entry loop
                    # blocks duplicate opens even before the first orphan sweep.
                    _exchange_open_symbols = set(live_balances.keys())
                    logger.info(
                        f"[Recovery] Futures positions on exchange: {list(live_balances.keys())}"
                    )
                    _live_fetch_ok = True
                else:
                    # Spot: fetch wallet balances
                    raw_balance = await _exchange.fetch_balance()
                    for currency, amounts in raw_balance.items():
                        if isinstance(amounts, dict):
                            live_balances[currency] = float(
                                amounts.get("total", 0) or amounts.get("free", 0) or 0
                            )
                    _live_fetch_ok = True
            except Exception as e:
                logger.warning(f"[Recovery] Could not fetch live balances: {e}")

        recovered = 0
        seen_symbols: set = set()
        for doc in docs:
            symbol = doc.get("symbol", "")
            # Skip exchange_holding / synced_holding — these are the user's personal
            # holdings, not bot trades. Recovering them creates -$7000+ unrealized PnL
            # swings every restart and triggers exit loops through the wrong exchange.
            doc_setup_type = doc.get("setup_type", "")
            if doc_setup_type in ("exchange_holding", "synced_holding"):
                logger.debug(
                    f"[Recovery] Skipping {symbol} ({doc_setup_type}) — user holding, not bot trade"
                )
                continue
            # De-duplicate: only recover the first DB record per symbol.
            # Multiple records arise from partial fills updating in-memory but not DB.
            # Loading all = each gets reconciled to full exchange balance → total > held.
            if symbol in seen_symbols:
                logger.warning(f"[Recovery] Skipping duplicate {symbol} DB record")
                continue
            seen_symbols.add(symbol)
            # Skip dust positions — amount_usd < $5 OR estimated current value < $20.
            # BUG: doc_amount_usd = ORIGINAL position size (e.g., TAO $1392), not remaining.
            # TAO with 0.002 tokens left has amount_usd=$1392 → old filter never fires.
            # Fix: also check amount × entry_price (estimated remaining value).
            doc_amount_usd = float(doc.get("amount_usd") or 0)
            doc_amount = float(doc.get("amount") or 0)
            doc_entry_price = float(doc.get("entry_price") or 0)
            estimated_remaining_usd = (
                doc_amount * doc_entry_price if doc_entry_price > 0 else doc_amount_usd
            )
            if (
                doc_amount_usd < 5.0
                or doc_amount < 1e-6
                or estimated_remaining_usd < 20.0
            ):
                logger.debug(
                    f"[Recovery] Skipping dust position {symbol}: amount_usd=${doc_amount_usd:.4f}"
                )
                try:
                    await _db.positions.update_one(
                        {"id": doc.get("id")},
                        {"$set": {"status": "closed_dust"}},
                    )
                except Exception:
                    pass
                continue
            pos = _position_manager.restore_position_from_dict(doc)
            if pos is None:
                continue

            # Reconcile: if exchange shows < 1% of expected amount, position is gone
            # NOTE: use _live_fetch_ok (not `if live_balances`) — empty dict {} is
            # falsy but means "exchange has 0 positions", so all DB entries are ghosts.
            if _live_fetch_ok:
                if _is_futures_recovery:
                    # Futures: live_balances keyed by full symbol (e.g. "BTC/USDT:USDT")
                    live_qty = live_balances.get(symbol, 0.0)
                else:
                    # Spot: live_balances keyed by currency (e.g. "BTC")
                    currency = symbol.split("/")[0] if "/" in symbol else symbol
                    live_qty = live_balances.get(currency, 0.0)
                if live_qty < pos.amount * 0.01:
                    logger.warning(
                        f"[Recovery] {symbol} shows {live_qty:.6f} on exchange "
                        f"vs. {pos.amount:.6f} expected — skipping (already closed?)"
                    )
                    _recovery_exchange = (
                        _futures_exchange if _is_futures_recovery else _exchange
                    )
                    _exit_result = None
                    if _recovery_exchange is not None:
                        _exit_result = await try_backfill_restart_pnl(
                            pos,
                            symbol,
                            _recovery_exchange,
                            enabled=bool(cfg.restart_pnl_backfill_enabled),
                        )
                    if _exit_result:
                        await _handle_position_exit(_exit_result)
                        logger.info(
                            f"[Recovery] {symbol} restart-PnL backfilled: "
                            f"${_exit_result['pnl_usd']:+.2f} "
                            f"({_exit_result['close_reason']})"
                        )
                    else:
                        try:
                            await _db.positions.update_one(
                                {"id": pos.id},
                                {"$set": {"status": "closed_on_restart"}},
                            )
                        except Exception:
                            pass
                    continue
                # Correct the amount to what the exchange actually holds
                pos.amount = live_qty
                pos.amount_usd = live_qty * pos.entry_price
                # Post-reconciliation dust check — DB stored original amount (e.g. TAO 3.976)
                # so the pre-filter passed ($1089), but exchange only has 0.000574 TAO ($0.16).
                # Gate.io min sell = 0.001 → close_all_positions fails forever.
                if pos.amount_usd < 20.0:
                    logger.warning(
                        f"[Recovery] {symbol} reconciled to {live_qty:.6f} (${pos.amount_usd:.2f}) "
                        f"— below $20 after reconciliation, ghost-closing as dust"
                    )
                    try:
                        await _db.positions.update_one(
                            {"id": pos.id}, {"$set": {"status": "closed_dust"}}
                        )
                    except Exception:
                        pass
                    continue

            _position_manager._positions[pos.id] = pos
            recovered += 1

        if recovered > 0:
            from src.metrics import active_positions

            active_positions.set(len(_position_manager._positions))
            logger.info(f"[Recovery] ✅ Restored {recovered} open position(s) from DB")

            # Place exchange-side SL orders for recovered futures positions.
            # First cancel ALL existing algo orders for these symbols to prevent
            # duplicates (old orders from previous session that weren't cleaned up).
            if _is_futures_recovery:
                try:
                    open_algo_orders = await _futures_exchange.exchange.request(
                        "openAlgoOrders", "fapiPrivate", "GET", params={}
                    )
                    orders_list = (
                        open_algo_orders
                        if isinstance(open_algo_orders, list)
                        else open_algo_orders.get("orders", [])
                    )
                    # Build set of recovered symbols in raw Binance format
                    recovered_raw = set()
                    for pos in _position_manager._positions.values():
                        raw = pos.symbol.replace("/", "").replace(":USDT", "")
                        recovered_raw.add(raw)
                    _cancelled_old = 0
                    for order in orders_list:
                        if order.get("symbol", "") in recovered_raw:
                            try:
                                await _futures_exchange.exchange.request(
                                    "algoOrder",
                                    "fapiPrivate",
                                    "DELETE",
                                    params={"algoId": str(order["algoId"])},
                                )
                                _cancelled_old += 1
                            except Exception:
                                pass
                    if _cancelled_old > 0:
                        logger.info(
                            f"[Recovery] Cancelled {_cancelled_old} stale algo orders before re-placing"
                        )
                except Exception as sweep_err:
                    logger.debug(
                        f"[Recovery] Pre-sweep of algo orders failed: {sweep_err}"
                    )

                for pos in _position_manager._positions.values():
                    pos.exchange_sl_order_id = (
                        None  # cleared — old orders just cancelled
                    )
                    try:
                        await _position_manager._place_exchange_sl(pos)
                    except Exception as sl_err:
                        logger.warning(
                            f"[Recovery] Could not place exchange SL for {pos.symbol}: {sl_err}"
                        )
                logger.info(
                    f"[Recovery] Exchange SL orders placed for {recovered} recovered position(s)"
                )

            if _alerts:
                await _alerts.send(
                    f"♻️ Crash recovery: {recovered} position(s) reloaded from DB.",
                    priority="medium",
                )
    except Exception as e:
        logger.error(f"[Recovery] Failed to restore positions: {e}")

    # ── Cancel orphaned sell orders for bot-tracked symbols ──────────────────
    # When the bot crashes mid-exit, GTC limit sells stay on the exchange and
    # can fill silently (selling coins without bot tracking the close).
    # Only cancels SELL orders for symbols the bot has open positions in —
    # preserves any user-placed manual orders for unrelated symbols.
    if _exchange and _uses_exchange_account_state() and _position_manager:
        try:
            tracked_symbols = {
                pos.symbol for pos in _position_manager._positions.values()
            }
            # Also include symbols that were in DB as "open" before recovery
            if _db is not None:
                try:
                    db_syms_cursor = _db.positions.find(
                        {
                            "status": {"$in": ["open", "closed_on_restart"]},
                            "exchange": cfg.exchange_name,
                        },
                        {"_id": 0, "symbol": 1},
                    )
                    db_sym_docs = await db_syms_cursor.to_list(length=200)
                    tracked_symbols |= {
                        d["symbol"] for d in db_sym_docs if d.get("symbol")
                    }
                except Exception:
                    pass

            open_orders = await _exchange.fetch_open_orders()
            orphans = [
                o
                for o in open_orders
                if o.get("side") == "sell" and o.get("symbol") in tracked_symbols
            ]
            if orphans:
                logger.warning(
                    f"[Recovery] Found {len(orphans)} orphaned SELL order(s) for bot symbols — cancelling."
                )
                for order in orphans:
                    oid = order.get("id")
                    sym = order.get("symbol")
                    try:
                        await _exchange.cancel_order(oid, sym)
                        logger.info(
                            f"[Recovery] Cancelled orphaned SELL {oid} for {sym} @ {order.get('price')}"
                        )
                    except Exception as ce:
                        logger.debug(f"[Recovery] Could not cancel order {oid}: {ce}")
        except Exception as e:
            logger.debug(f"[Recovery] Orphan order sweep error: {e}")

    # ── Cancel orphaned ALGO orders (futures conditional orders) ────────────
    # When bot restarts, stale STOP_MARKET algo orders from previous runs
    # linger on the exchange as GTC. Cancel any that don't match tracked positions.
    if _futures_exchange and _uses_exchange_account_state() and _position_manager:
        _is_futures_mode = STATE.get("trading_mode") == "futures"
        if _is_futures_mode:
            try:
                tracked_symbols_raw = {
                    _futures_exchange.exchange.market(pos.symbol)["id"]
                    for pos in _position_manager._positions.values()
                    if pos.status == "open"
                }
                open_algo = await _futures_exchange.exchange.request(
                    "openAlgoOrders", "fapiPrivate", "GET", params={}
                )
                if isinstance(open_algo, list) and open_algo:
                    orphan_algo = [
                        o
                        for o in open_algo
                        if o.get("symbol") not in tracked_symbols_raw
                    ]
                    if orphan_algo:
                        logger.warning(
                            f"[Recovery] Found {len(orphan_algo)} orphaned algo order(s) — cancelling"
                        )
                        for ao in orphan_algo:
                            algo_id = str(ao.get("algoId", ""))
                            sym = ao.get("symbol", "?")
                            try:
                                await _futures_exchange.exchange.request(
                                    "algoOrder",
                                    "fapiPrivate",
                                    "DELETE",
                                    params={"algoId": algo_id},
                                )
                                logger.info(
                                    f"[Recovery] Cancelled orphan algo order {algo_id} for {sym}"
                                )
                            except Exception as ce:
                                logger.debug(
                                    f"[Recovery] Could not cancel algo {algo_id}: {ce}"
                                )
            except Exception as e:
                logger.debug(f"[Recovery] Algo order sweep error: {e}")

    # ── Close orphan futures positions not tracked by bot ──────────────────
    # When bot restarts, there may be positions on the exchange that the bot
    # doesn't know about (not in DB or failed recovery). These bleed with NO
    # stop loss. Close them immediately.
    if _futures_exchange and _uses_exchange_account_state() and _position_manager:
        _is_futures_mode = STATE.get("trading_mode") == "futures"
        if _is_futures_mode:
            try:
                tracked_symbols = {
                    pos.symbol for pos in _position_manager._positions.values()
                }
                raw_positions = await _futures_exchange.exchange.fetch_positions()
                orphan_count = 0
                for fpos in raw_positions:
                    contracts = abs(float(fpos.get("contracts", 0)))
                    if contracts <= 0:
                        continue
                    fsymbol = fpos.get("symbol", "")
                    fside = fpos.get("side", "long")
                    if fsymbol in tracked_symbols:
                        continue  # bot is managing this one
                    # Orphan — close it
                    pnl = float(fpos.get("unrealizedPnl", 0) or 0)
                    logger.warning(
                        f"[Recovery] ORPHAN futures position: {fsymbol} {fside} "
                        f"{contracts} contracts, PnL=${pnl:.2f} — CLOSING"
                    )
                    try:
                        amount = float(
                            _futures_exchange.exchange.amount_to_precision(
                                fsymbol, contracts
                            )
                        )
                        if fside == "long":
                            await _futures_exchange.close_long(fsymbol, amount)
                        else:
                            await _futures_exchange.close_short(fsymbol, amount)
                        orphan_count += 1
                        logger.info(f"[Recovery] Closed orphan {fsymbol} ✅")
                    except Exception as close_err:
                        logger.error(
                            f"[Recovery] Failed to close orphan {fsymbol}: {close_err}"
                        )
                if orphan_count > 0:
                    logger.warning(
                        f"[Recovery] Closed {orphan_count} orphan futures position(s)"
                    )
                    if _alerts:
                        await _alerts.send(
                            f"⚠️ Closed {orphan_count} orphan futures position(s) on startup.",
                            priority="high",
                        )
            except Exception as e:
                logger.error(f"[Recovery] Orphan futures scan failed: {e}")

    # ── Seed risk manager trade history from DB so win rate is correct after restart ──
    if _db is not None and _risk_manager is not None:
        try:
            # In futures mode, only load futures-era trades — old spot trades have
            # terrible win rates that poison Kelly sizing and trigger safety mode.
            trade_filter = {"pnl_usd": {"$exists": True}, "exchange": cfg.exchange_name}
            _trading_mode = STATE.get("trading_mode", "spot")
            if _trading_mode == "futures":
                trade_filter["trading_mode"] = "futures"
            cursor = _db.trades.find(
                trade_filter,
                {"_id": 0, "pnl_usd": 1, "pnl_pct": 1, "setup_type": 1, "symbol": 1},
                sort=[("saved_at", 1)],
                limit=500,
            )
            trade_docs = await cursor.to_list(length=500)
            for t in trade_docs:
                pnl = float(t.get("pnl_usd") or 0)
                pct = float(t.get("pnl_pct") or 0)
                r = pct / abs(cfg.stop_loss_pct) if cfg.stop_loss_pct else 0.0
                _risk_manager.record_trade(
                    pnl, pct, r, setup_type=t.get("setup_type"), symbol=t.get("symbol")
                )
            if trade_docs:
                wr = (
                    sum(1 for t in trade_docs if (t.get("pnl_usd") or 0) > 0)
                    / len(trade_docs)
                    * 100
                )
                logger.info(
                    f"[Recovery] Seeded risk manager with {len(trade_docs)} historical trades (WR={wr:.0f}%)"
                )
            # Reset session-level safeguards — consecutive_loss_pause and day_trade_count
            # are within-session guards, not persistent state. Replaying historical trades
            # would re-trigger pauses and exhaust daily trade quota every restart.
            _risk_manager._consecutive_losses = 0
            _risk_manager._consecutive_wins = 0
            _risk_manager._pause_until = None
            _risk_manager._setup_pause_until = {}
            _risk_manager._runtime_setup_pause_until = {}
            _risk_manager._day_trade_count = 0
            # v7.7: Mark end of historical seed. Rolling-WR gate now sees 0
            # session trades → will NOT fire a cooldown until 10 fresh live
            # trades accumulate in this session. Prevents "bot resurrects
            # after bug fix, then immediately self-pauses on yesterday's
            # losses" deadlock.
            _risk_manager._session_start_idx = len(_risk_manager._trade_history)
        except Exception as e:
            logger.debug(f"[Recovery] Risk manager seed error: {e}")

    # ── Restore peak equity from snapshots so drawdown protection survives restarts ──
    # Without this, every restart resets peak_equity to current equity → safety/drawdown
    # mode never triggers across sessions even during persistent NAV declines.
    #
    # FUTURES MODE EXCEPTION: When trading futures, the old spot-era peak equity
    # (e.g. $14K from spot wallet) is irrelevant to the futures wallet ($5K).
    # Restoring it creates a phantom 65% drawdown → 0.15× size multiplier → safety
    # mode → bot can barely trade.  In futures mode, peak = current equity at startup.
    _is_futures_recovery = STATE.get("trading_mode") == "futures" and _futures_exchange
    if _db is not None and _risk_manager is not None and not _is_futures_recovery:
        try:
            peak_cursor = (
                _db.equity_snapshots.find({}, {"_id": 0, "v": 1}).sort("v", -1).limit(1)
            )
            peak_docs = await peak_cursor.to_list(length=1)
            if peak_docs:
                historical_peak = float(peak_docs[0]["v"])
                if historical_peak > _risk_manager.peak_equity:
                    _risk_manager.peak_equity = historical_peak
                    logger.info(
                        f"[Recovery] Restored peak equity ${historical_peak:.2f} from snapshots"
                    )
        except Exception as e:
            logger.debug(f"[Recovery] Peak equity restore error: {e}")
    elif _is_futures_recovery and _risk_manager is not None:
        eq = STATE.get("current_equity", 0)
        if eq > 0:
            _risk_manager.peak_equity = eq
            STATE["peak_equity"] = eq
            logger.info(
                f"[Recovery] Futures mode: peak equity reset to current ${eq:,.2f} (ignoring old spot peak)"
            )
            # Clear old spot-era equity snapshots so total_pnl doesn't show phantom -$7K
            if _db is not None:
                try:
                    del_result = await _db.equity_snapshots.delete_many({})
                    await _db.equity_snapshots.insert_one(
                        {"t": int(time.time()), "v": round(eq, 2)}
                    )
                    logger.info(
                        f"[Recovery] Cleared {del_result.deleted_count} old equity snapshots, "
                        f"fresh baseline: ${eq:,.2f}"
                    )
                except Exception as e:
                    logger.debug(f"[Recovery] Equity snapshot reset error: {e}")


def _uses_exchange_account_state() -> bool:
    return cfg.exchange_mode in ("demo", "live")


def _extract_balance_amount(amounts) -> float:
    if not isinstance(amounts, dict):
        return 0.0
    return float(amounts.get("total", 0.0) or amounts.get("free", 0.0) or 0.0)


async def _get_exchange_account_snapshot() -> dict:
    if not _exchange:
        return {
            "source": "internal",
            "equity": STATE["current_equity"],
            "cash_usd": 0.0,
            "open_positions": [],
            "open_count": 0,
            "exposure_usd": 0.0,
        }

    # ── Futures mode: use futures wallet, not spot ──────────────────────
    _is_futures_snap = STATE.get("trading_mode") == "futures" and _futures_exchange
    if _is_futures_snap:
        try:
            # v8.0: 12s hard timeout. Previously unbounded, which caused /api/portfolio
            # to hang for 15-30s+ when the trade loop saturated the exchange connection
            # (dashboard/health-check freezes observed on VM2). 12s survives normal
            # exchange latency (Binance testnet can spike to 8-10s) while still
            # capping runaway hangs.
            fut_balance = await asyncio.wait_for(
                _futures_exchange.exchange.fetch_balance(), timeout=12.0
            )
            fut_usdt = fut_balance.get("USDT", {})
            cash_usd = _extract_balance_amount(fut_usdt)
        except asyncio.TimeoutError:
            logger.warning(
                "[Snapshot] Futures balance fetch timed out (>12s) — returning stale snapshot"
            )
            return {
                "source": "futures_exchange_stale",
                "equity": STATE.get("current_equity", 0),
                "cash_usd": 0.0,
                "open_positions": [],
                "open_count": 0,
                "exposure_usd": 0.0,
            }
        except Exception as fe:
            # CRITICAL: Do NOT fall back to spot wallet in futures mode.
            # Spot wallet has different balance that inflates peak_equity permanently.
            _err = str(fe) or type(fe).__name__
            logger.warning(
                f"[Snapshot] Futures balance error (NOT falling back to spot): {_err}"
            )
            return {
                "source": "futures_exchange_stale",
                "equity": STATE.get("current_equity", 0),
                "cash_usd": 0.0,
                "open_positions": [],
                "open_count": 0,
                "exposure_usd": 0.0,
            }
    else:
        try:
            balance = await asyncio.wait_for(_exchange.fetch_balance(), timeout=12.0)
        except asyncio.TimeoutError:
            logger.warning(
                "[Snapshot] Spot balance fetch timed out (>12s) — returning stale snapshot"
            )
            return {
                "source": "internal_stale",
                "equity": STATE.get("current_equity", 0),
                "cash_usd": 0.0,
                "open_positions": [],
                "open_count": 0,
                "exposure_usd": 0.0,
            }
        except Exception as be:
            _err = str(be) or type(be).__name__
            logger.warning(f"[Snapshot] Spot balance error: {_err}")
            return {
                "source": "internal_stale",
                "equity": STATE.get("current_equity", 0),
                "cash_usd": 0.0,
                "open_positions": [],
                "open_count": 0,
                "exposure_usd": 0.0,
            }
        usdt = balance.get("USDT", {})
        cash_usd = _extract_balance_amount(usdt)

    tracked_by_symbol = {}
    if _position_manager:
        tracked_by_symbol = {
            pos.symbol: pos
            for pos in _position_manager._positions.values()
            if pos.status == "open"
        }

    # ── Futures mode: fetch positions from exchange ──────────────────────
    if _is_futures_snap:
        snap = await _get_futures_account_snapshot(cash_usd, tracked_by_symbol)
        # Prefer live futures wallet (cash + margin). Do NOT keep PAPER_BALANCE
        # fallback ($1000) when the futures wallet is empty — capital may live
        # on Spot under YOLO.
        live_eq = float(snap.get("equity") or 0.0)
        open_n = int(snap.get("open_count") or 0)
        if live_eq > 0.5 or open_n > 0 or float(cash_usd or 0) > 0.5:
            # Keep higher of live vs STATE only when STATE is also from a real
            # futures cycle (non-USDT collateral like BNB). Cap: never invent
            # equity when wallet is empty.
            state_eq = float(STATE.get("current_equity") or 0.0)
            if state_eq > live_eq and state_eq < live_eq * 1.25 and live_eq > 0:
                snap["equity"] = round(state_eq, 2)
            else:
                snap["equity"] = round(live_eq, 2)
            STATE["current_equity"] = snap["equity"]
        else:
            snap["equity"] = 0.0
            snap["desk_note"] = "futures_wallet_empty_see_yolo_spot"
            STATE["current_equity"] = 0.0
        return snap

    # ── Spot mode: scan coin holdings in balance ────────────────────────
    holdings: list[tuple[str, float]] = []
    markets = _exchange.exchange.markets or {}
    for currency, amounts in balance.items():
        if currency in (
            "USDT",
            "free",
            "used",
            "total",
            "info",
            "timestamp",
            "datetime",
        ):
            continue
        amount = _extract_balance_amount(amounts)
        if amount <= 1e-8:
            continue
        symbol = f"{currency}/USDT"
        if symbol in markets:
            holdings.append((symbol, amount))

    tickers = {}
    if holdings:
        try:
            tickers = await _exchange.fetch_tickers([symbol for symbol, _ in holdings])
        except Exception as e:
            logger.debug(f"Exchange snapshot tickers error: {e}")

    open_positions = []
    exposure_usd = 0.0
    equity = cash_usd
    now = time.time()

    for symbol, amount in holdings:
        tracked = tracked_by_symbol.get(symbol)
        ticker = tickers.get(symbol, {})
        current_price = float(
            ticker.get("last")
            or ticker.get("close")
            or (tracked.entry_price if tracked else 0.0)
            or 0.0
        )
        if current_price <= 0:
            continue
        amount_usd = amount * current_price
        if amount_usd < 3.0:
            continue
        exposure_usd += amount_usd
        equity += amount_usd
        opened_at = tracked.opened_at if tracked else int(now)
        posterior = 0.0
        if tracked:
            posterior = tracked.decision.get("posterior", 0.0)
        entry_price_used = tracked.entry_price if tracked else current_price
        cost_basis = amount * entry_price_used if entry_price_used > 0 else 0.0
        unrealized_pnl = (amount_usd - cost_basis) if cost_basis > 0 else 0.0
        unrealized_pnl_pct = (
            (unrealized_pnl / cost_basis * 100.0) if cost_basis > 0 else 0.0
        )

        open_positions.append(
            {
                "id": tracked.id
                if tracked
                else f"exchange-{symbol.replace('/', '-').lower()}",
                "symbol": symbol,
                "status": "open",
                "setup_type": tracked.setup_type if tracked else "exchange_holding",
                "entry_price": entry_price_used,
                "amount": amount,
                "amount_usd": round(amount_usd, 4),
                "current_price": current_price,
                "unrealized_pnl_usd": round(unrealized_pnl, 4),
                "unrealized_pnl_pct": round(unrealized_pnl_pct, 2),
                "stop_loss": tracked.stop_loss if tracked else 0.0,
                "take_profit_1": tracked.take_profit_1 if tracked else 0.0,
                "take_profit_2": tracked.take_profit_2 if tracked else 0.0,
                "highest_price": tracked.highest_price if tracked else current_price,
                "trailing_stop": tracked.trailing_stop if tracked else None,
                "tier1_done": tracked.tier1_done if tracked else False,
                "tier2_done": tracked.tier2_done if tracked else False,
                "pyramid_count": tracked.pyramid_count if tracked else 0,
                "realized_pnl_usd": tracked.realized_pnl_usd if tracked else 0.0,
                "total_fees_usd": tracked.total_fees_usd if tracked else 0.0,
                "opened_at": opened_at,
                "closed_at": None,
                "close_reason": None,
                "hold_time_hours": round((now - opened_at) / 3600.0, 2)
                if opened_at
                else 0.0,
                "posterior": posterior,
                "source": "exchange",
            }
        )

    open_positions.sort(key=lambda item: item["amount_usd"], reverse=True)
    return {
        "source": "exchange",
        "equity": round(equity, 2),
        "cash_usd": round(cash_usd, 2),
        "open_positions": open_positions,
        "open_count": len(open_positions),
        "exposure_usd": round(exposure_usd, 2),
    }


async def _get_futures_account_snapshot(
    cash_usd: float, tracked_by_symbol: dict
) -> dict:
    """Futures-specific snapshot: reads positions from exchange, not coin holdings."""
    open_positions = []
    exposure_usd = 0.0
    equity = cash_usd
    now = time.time()

    try:
        # v8.0: 12s hard timeout to prevent /api/portfolio hangs when trade loop
        # saturates the exchange connection. Testnet positions-fetch can spike
        # to 8-10s under load; 12s avoids spurious snapshot warnings.
        raw_positions = await asyncio.wait_for(
            _futures_exchange.exchange.fetch_positions(), timeout=12.0
        )
        for pos in raw_positions:
            contracts = abs(float(pos.get("contracts", 0)))
            if contracts <= 0:
                continue
            symbol = pos.get("symbol", "")
            side = pos.get("side", "long")
            entry_price = float(pos.get("entryPrice", 0) or 0)
            mark_price = float(
                pos.get("markPrice", 0) or pos.get("lastPrice", 0) or entry_price
            )
            notional = float(pos.get("notional", 0) or (contracts * mark_price))
            unrealized_pnl = float(pos.get("unrealizedPnl", 0) or 0)
            _raw_leverage = int(float(pos.get("leverage", 0) or 0))
            # ccxt often returns leverage=0 or 1 on testnet; prefer tracked position's leverage
            tracked = tracked_by_symbol.get(symbol)
            if tracked and tracked.leverage > 1:
                leverage = tracked.leverage
            elif _raw_leverage > 1:
                leverage = _raw_leverage
            else:
                leverage = (
                    cfg.futures_default_leverage or 6
                )  # fallback to configured default
            margin_usd = abs(notional) / leverage if leverage > 0 else abs(notional)

            exposure_usd += abs(notional)
            equity += unrealized_pnl

            opened_at = tracked.opened_at if tracked else int(now)
            posterior = tracked.decision.get("posterior", 0.0) if tracked else 0.0
            cost_basis = contracts * entry_price if entry_price > 0 else abs(notional)
            unrealized_pnl_pct = (
                (unrealized_pnl / cost_basis * 100.0) if cost_basis > 0 else 0.0
            )

            open_positions.append(
                {
                    "id": tracked.id
                    if tracked
                    else f"futures-{symbol.replace('/', '-').lower()}",
                    "symbol": symbol,
                    "status": "open",
                    "side": side,
                    "leverage": leverage,
                    "setup_type": tracked.setup_type if tracked else "futures_position",
                    "entry_price": entry_price,
                    "amount": contracts,
                    "amount_usd": round(abs(notional), 4),
                    "margin_usd": round(margin_usd, 4),
                    "current_price": mark_price,
                    "unrealized_pnl_usd": round(unrealized_pnl, 4),
                    "unrealized_pnl_pct": round(unrealized_pnl_pct, 2),
                    "stop_loss": tracked.stop_loss if tracked else 0.0,
                    "take_profit_1": tracked.take_profit_1 if tracked else 0.0,
                    "take_profit_2": tracked.take_profit_2 if tracked else 0.0,
                    "highest_price": tracked.highest_price if tracked else mark_price,
                    "trailing_stop": tracked.trailing_stop if tracked else None,
                    "tier1_done": tracked.tier1_done if tracked else False,
                    "tier2_done": tracked.tier2_done if tracked else False,
                    "pyramid_count": tracked.pyramid_count if tracked else 0,
                    "realized_pnl_usd": tracked.realized_pnl_usd if tracked else 0.0,
                    "total_fees_usd": tracked.total_fees_usd if tracked else 0.0,
                    "opened_at": opened_at,
                    "closed_at": None,
                    "close_reason": None,
                    "hold_time_hours": round((now - opened_at) / 3600.0, 2)
                    if opened_at
                    else 0.0,
                    "posterior": posterior,
                    "source": "futures_exchange",
                }
            )
    except asyncio.TimeoutError:
        logger.warning("[Snapshot] Futures positions fetch timed out (>12s)")
    except Exception as e:
        _err = str(e) or type(e).__name__
        logger.warning(f"[Snapshot] Futures positions fetch error: {_err}")

    open_positions.sort(key=lambda item: item["amount_usd"], reverse=True)
    return {
        "source": "futures_exchange",
        "equity": round(equity, 2),
        "cash_usd": round(cash_usd, 2),
        "open_positions": open_positions,
        "open_count": len(open_positions),
        "exposure_usd": round(exposure_usd, 2),
    }


def _compute_pnl_from_fills(raw_fills: list[dict]) -> tuple[list[dict], float]:
    """
    FIFO cost-basis matching of raw exchange fills (buys + sells) to compute
    realized PnL for each completed buy→sell round trip.

    Returns:
        completed_trades: list of trade dicts with real pnl_usd, pnl_pct, etc.
        total_pnl_usd:    cumulative realized PnL across all matched trades
    """
    from collections import defaultdict

    # Sort fills oldest→newest so FIFO is applied in time order
    sorted_fills = sorted(raw_fills, key=lambda f: f.get("_ts_sec", 0))

    # Per-symbol buy queue: [[qty_remaining, avg_price, fee_per_unit, open_ts], ...]
    buy_queues: dict[str, list] = defaultdict(list)

    completed_trades: list[dict] = []
    total_pnl = 0.0

    for fill in sorted_fills:
        symbol = fill.get("symbol", "")
        side = fill.get("side", "")
        price = float(fill.get("price") or 0)
        amount = float(fill.get("amount") or 0)  # base currency qty
        cost = float(fill.get("cost") or (price * amount) or 0)  # quote cost
        fee_raw = fill.get("fee") or {}
        fee = float(fee_raw.get("cost", 0) or 0)
        ts = fill.get("_ts_sec", 0)

        if price <= 0 or amount <= 0:
            continue

        if side == "buy":
            fee_per_unit = fee / amount if amount > 0 else 0.0
            buy_queues[symbol].append([amount, price, fee_per_unit, ts])

        elif side == "sell":
            queue = buy_queues[symbol]
            qty_to_match = amount
            total_buy_cost = 0.0
            matched_qty = 0.0
            earliest_open_ts = ts  # fallback

            while qty_to_match > 1e-10 and queue:
                lot = queue[0]  # [qty, price, fee_per_unit, open_ts]
                matched = min(qty_to_match, lot[0])

                if matched_qty == 0:
                    earliest_open_ts = lot[3]

                total_buy_cost += matched * lot[1] + matched * lot[2]  # price + fee
                matched_qty += matched
                lot[0] -= matched
                qty_to_match -= matched

                if lot[0] <= 1e-10:
                    queue.pop(0)

            if matched_qty <= 1e-10:
                # No matching buy found — still record as sell-only fill
                completed_trades.append(
                    {
                        "symbol": symbol,
                        "close_reason": "sell",
                        "pnl_usd": 0.0,
                        "pnl_pct": 0.0,
                        "entry_price": price,
                        "exit_price": price,
                        "hold_time_hours": 0.0,
                        "setup_type": "exchange_fill",
                        "closed_at": ts,
                        "amount_usd": round(cost, 4),
                        "fee_usd": round(fee, 4),
                        "source": "exchange",
                    }
                )
                continue

            # Sell revenue proportional to matched qty (minus sell fee)
            sell_revenue = (
                (matched_qty / amount) * cost - fee if amount > 0 else cost - fee
            )
            pnl = sell_revenue - total_buy_cost
            total_pnl += pnl

            pnl_pct = (pnl / total_buy_cost * 100.0) if total_buy_cost > 0 else 0.0
            entry_price_avg = (
                (total_buy_cost / matched_qty) if matched_qty > 0 else price
            )
            hold_h = (
                round((ts - earliest_open_ts) / 3600.0, 2) if earliest_open_ts else 0.0
            )

            completed_trades.append(
                {
                    "symbol": symbol,
                    "close_reason": "exchange_sell",
                    "pnl_usd": round(pnl, 4),
                    "pnl_pct": round(pnl_pct, 2),
                    "entry_price": round(entry_price_avg, 8),
                    "exit_price": round(price, 8),
                    "hold_time_hours": hold_h,
                    "setup_type": "exchange_fill",
                    "closed_at": ts,
                    "amount_usd": round(matched_qty * price, 4),
                    "fee_usd": round(fee, 4),
                    "source": "exchange",
                }
            )

    return completed_trades, round(total_pnl, 4)


_exchange_fills_cache: list[dict] = []
_exchange_fills_ts: float = 0.0
_EXCHANGE_FILLS_TTL = 60.0  # seconds between actual exchange calls


async def _get_exchange_trade_history(limit: int) -> list[dict]:
    """
    Fetch exchange fills, FIFO-match buys→sells, return completed trades
    with real realized pnl_usd. Falls back to raw fills if anything fails.
    Results are cached for _EXCHANGE_FILLS_TTL seconds to avoid hammering
    fetch_my_trades on every /api/trades poll.
    """
    global _exchange_fills_cache, _exchange_fills_ts
    if not _exchange:
        return []

    if time.time() - _exchange_fills_ts < _EXCHANGE_FILLS_TTL and _exchange_fills_cache:
        return _exchange_fills_cache[:limit]

    # Fetch 3× more fills than needed so FIFO matching can find buy lots
    fetch_limit = min(limit * 4, 500)
    try:
        raw = await _exchange.fetch_my_trades(limit=fetch_limit)
    except Exception as e:
        logger.debug(f"[TradeHistory] fetch_my_trades error: {e}")
        return _exchange_fills_cache[
            :limit
        ]  # return stale cache on error rather than []

    # Normalize timestamps and attach _ts_sec for FIFO sorting
    fills: list[dict] = []
    for t in raw:
        ts = int(t.get("timestamp") or 0)
        if ts > 1_000_000_000_000:
            ts //= 1000
        fills.append({**t, "_ts_sec": ts})

    completed, _ = _compute_pnl_from_fills(fills)

    # Sort newest→oldest for display
    completed.sort(key=lambda x: x.get("closed_at", 0), reverse=True)
    _exchange_fills_cache = completed
    _exchange_fills_ts = time.time()
    return completed[:limit]


# ── Cumulative realized PnL from exchange (cached) ───────────────────────────
_equity_pnl_cache: dict = {"pnl": 0.0, "day_pnl": 0.0, "fetched_at": 0.0}
_EQUITY_PNL_CACHE_TTL = 30  # seconds


async def _compute_pnl_from_equity_snapshots(current_equity: float) -> dict:
    """
    Compute PnL from equity_snapshots (exchange ground truth).
    total_pnl = current_equity - oldest-ever snapshot
    day_pnl   = current_equity - first snapshot of today (UTC midnight)
    Cached for 30 s.
    """
    global _equity_pnl_cache
    now = time.time()
    if now - _equity_pnl_cache["fetched_at"] < _EQUITY_PNL_CACHE_TTL:
        # Re-apply live equity so the delta stays fresh even if snapshots are cached
        cached_base = _equity_pnl_cache.get("_base_total", 0.0)
        cached_today = _equity_pnl_cache.get("_base_day", 0.0)
        return {
            "pnl": round(current_equity - cached_base, 4)
            if cached_base
            else _equity_pnl_cache["pnl"],
            "day_pnl": round(current_equity - cached_today, 4)
            if cached_today
            else _equity_pnl_cache["day_pnl"],
        }

    if _db is None:
        return _equity_pnl_cache

    try:
        import datetime as _dt

        today_start_ts = int(
            _dt.datetime(
                *_dt.datetime.now(_dt.timezone.utc).timetuple()[:3],
                tzinfo=_dt.timezone.utc,
            ).timestamp()
        )

        # Oldest snapshot ever → baseline for total PnL
        oldest_cursor = (
            _db.equity_snapshots.find({}, {"_id": 0, "t": 1, "v": 1})
            .sort("t", 1)
            .limit(1)
        )
        oldest = await oldest_cursor.to_list(length=1)

        # First snapshot of today → baseline for day PnL
        today_cursor = (
            _db.equity_snapshots.find(
                {"t": {"$gte": today_start_ts}}, {"_id": 0, "t": 1, "v": 1}
            )
            .sort("t", 1)
            .limit(1)
        )
        today_first = await today_cursor.to_list(length=1)

        base_total = float(oldest[0]["v"]) if oldest else current_equity
        base_day = float(today_first[0]["v"]) if today_first else current_equity

        total_pnl = current_equity - base_total
        day_pnl = current_equity - base_day

        _equity_pnl_cache = {
            "pnl": round(total_pnl, 4),
            "day_pnl": round(day_pnl, 4),
            "fetched_at": now,
            "_base_total": base_total,
            "_base_day": base_day,
        }
        logger.debug(
            f"[PnL Snapshots] base_total={base_total:.2f} base_day={base_day:.2f} total={total_pnl:+.2f} today={day_pnl:+.2f}"
        )
    except Exception as e:
        logger.debug(f"[PnL Snapshots] error: {e}")

    return _equity_pnl_cache


_exchange_pnl_cache: dict = {"pnl": 0.0, "day_pnl": 0.0, "fetched_at": 0.0}
_EXCHANGE_PNL_CACHE_TTL = 60  # seconds


async def _compute_cumulative_exchange_pnl() -> dict:
    """
    Fetch the last 1000 exchange fills, FIFO-match all buys→sells, and return
    total realized PnL + today's PnL. Result is cached for 60 s.
    """
    global _exchange_pnl_cache
    now = time.time()
    if now - _exchange_pnl_cache["fetched_at"] < _EXCHANGE_PNL_CACHE_TTL:
        return _exchange_pnl_cache

    if not _exchange:
        return _exchange_pnl_cache

    try:
        raw = await _exchange.fetch_my_trades(limit=1000)
    except Exception as e:
        logger.debug(f"[PnL cache] fetch_my_trades error: {e}")
        return _exchange_pnl_cache

    fills: list[dict] = []
    for t in raw:
        ts = int(t.get("timestamp") or 0)
        if ts > 1_000_000_000_000:
            ts //= 1000
        fills.append({**t, "_ts_sec": ts})

    completed, total_pnl = _compute_pnl_from_fills(fills)

    import datetime

    today_start_ts = int(
        datetime.datetime(
            *datetime.datetime.now(datetime.timezone.utc).timetuple()[:3],
            tzinfo=datetime.timezone.utc,
        ).timestamp()
    )
    day_pnl = sum(
        t["pnl_usd"] for t in completed if t.get("closed_at", 0) >= today_start_ts
    )

    _exchange_pnl_cache = {
        "pnl": round(total_pnl, 4),
        "day_pnl": round(day_pnl, 4),
        "fetched_at": now,
    }
    logger.debug(f"[PnL cache] total={total_pnl:+.2f} today={day_pnl:+.2f}")
    return _exchange_pnl_cache


# ── WebSocket broadcast ──────────────────────────────────────────────────────
async def _broadcast_ws():
    if not _ws_clients:
        return
    payload = json.dumps(await _build_ws_payload())
    dead = []
    for ws in _ws_clients:
        try:
            await ws.send_text(payload)
        except Exception:
            dead.append(ws)
    for ws in dead:
        _ws_clients.remove(ws)


async def _build_ws_payload() -> dict:
    pm = _position_manager
    open_positions = pm.get_open_positions() if pm else []
    open_count = pm.open_count if pm else 0
    if _uses_exchange_account_state():
        try:
            snapshot = await _get_exchange_account_snapshot()
            open_positions = snapshot["open_positions"]
            open_count = snapshot["open_count"]
        except Exception as e:
            logger.debug(f"WS snapshot error: {e}")
    return {
        "type": "cycle_update",
        "timestamp": int(time.time()),
        "cycle": STATE["cycle_count"],
        "regime": STATE["regime"],
        "mode": STATE.get("bigbrother_mode", "normal"),
        "exchange": cfg.exchange_name,
        "exchange_mode": cfg.exchange_mode,
        "equity": STATE["current_equity"],
        "total_pnl_usd": round(STATE["total_pnl_usd"], 2),
        "day_pnl_usd": round(STATE["day_pnl_usd"], 2),
        "open_positions": open_positions,
        "open_count": open_count,
        "last_setups": STATE.get("last_setups", [])[:3],
        "last_decisions": STATE.get("last_decisions", [])[:3],
        "recent_events": STATE.get("recent_events", [])[-10:],
        "risk_health": _risk_manager.check_portfolio_health(STATE["current_equity"])
        if _risk_manager
        else {},
        "recent_trades": _position_manager.get_closed_history(10)
        if _position_manager
        else [],
        "confirmed_issues": STATE.get("confirmed_issues", []),
    }


# ── FastAPI app ───────────────────────────────────────────────────────────────
app = FastAPI(title="Moonshot-CEX API", version="1.0.0", lifespan=lifespan)

# MoonShotCEX-YOLO portfolio engine routes
try:
    from yolo.api_routes import router as yolo_router
    app.include_router(yolo_router)
except Exception as _yolo_err:  # noqa: BLE001
    logger.warning(f"YOLO routes not mounted: {_yolo_err}")

try:
    from dex.api_routes import router as dex_router
    app.include_router(dex_router)
except Exception as _dex_err:  # noqa: BLE001
    logger.warning(f"DEX routes not mounted: {_dex_err}")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── Health / Status ──────────────────────────────────────────────────────────
@app.get("/health")
async def health():
    uptime = int(time.time() - STATE.get("start_time", time.time()))
    return {
        "status": "ok",
        "exchange": cfg.exchange_name,
        "exchange_mode": cfg.exchange_mode,
        "running": STATE["running"],
        "paused": STATE["paused"],
        "uptime": uptime,
        "cycle": STATE["cycle_count"],
    }


@app.get("/api/swarm/status")
async def swarm_status():
    if _bigbrother:
        summary = _bigbrother.get_status_summary()
    else:
        summary = {}
    open_count = _position_manager.open_count if _position_manager else 0
    bot_open_count = _position_manager.bot_open_count if _position_manager else 0
    if _uses_exchange_account_state():
        try:
            snapshot = await _get_exchange_account_snapshot()
            open_count = snapshot["open_count"]
        except Exception as e:
            logger.debug(f"Swarm status snapshot error: {e}")
    return {
        **summary,
        "running": STATE["running"],
        "paused": STATE["paused"],
        "emergency_stop": STATE["emergency_stop"],
        "cycle_count": STATE["cycle_count"],
        "equity": STATE["current_equity"],
        "total_pnl_usd": round(STATE["total_pnl_usd"], 2),
        "day_pnl_usd": round(STATE["day_pnl_usd"], 2),
        "open_count": open_count,
        "bot_open_count": bot_open_count,
        "last_cycle_at": STATE["last_cycle_at"],
        "last_setups": STATE.get("last_setups", []),
        "last_decisions": STATE.get("last_decisions", []),
        "recent_events": STATE.get("recent_events", []),
        "_cycle_trace": STATE.get("_cycle_trace", {}),
    }


@app.get("/api/account/snapshot")
async def account_snapshot():
    """Return raw exchange account snapshot — balances + open positions from Gate testnet."""
    if not _uses_exchange_account_state():
        return {"error": "Only available in demo/live mode", "mode": cfg.exchange_mode}
    snapshot = await _get_exchange_account_snapshot()
    return snapshot


@app.get("/api/strategies/status")
async def strategies_status():
    """Return status of all trading strategies."""
    result = {}
    if _strategy_manager:
        result["legacy_strategies"] = _strategy_manager.get_status()
    if _regime_engine:
        regime = _bigbrother.current_regime if _bigbrother else "sideways"
        result["regime_engine"] = _regime_engine.get_status(regime)
    if not result:
        return {"error": "No strategy engines initialized"}
    return result


@app.get("/api/meta/chiron/state")
async def chiron_state():
    if not _chiron:
        return {"ok": False, "status": "not_ready"}
    return {
        "ok": True,
        **_chiron.get_state(),
        "active_overrides": dict(STATE.get("chiron_active_overrides") or {}),
        "promoted_overrides": dict(STATE.get("chiron_promoted_overrides") or {}),
    }


@app.post("/api/meta/chiron/run_now")
async def chiron_run_now():
    if not _chiron:
        raise HTTPException(status_code=503, detail="Chiron not ready")
    return await _run_chiron_review(manual=True)


@app.get("/api/meta/chiron/history")
async def chiron_history(limit: int = 20):
    if _db is None:
        return {"ok": False, "error": "db_not_ready"}
    limit = max(1, min(int(limit), 100))
    cursor = _db.chiron_runs.find({}, {"_id": 0}, sort=[("last_run_at", -1)], limit=limit)
    return {"ok": True, "runs": await cursor.to_list(length=limit)}


@app.get("/api/meta/chiron/promotions")
async def chiron_promotions_state():
    if not _chiron:
        return {"ok": False, "status": "not_ready"}
    state = _chiron.get_state()
    return {
        "ok": True,
        "promotion": state.get("promotion", {}),
        "promoted_overrides": dict(STATE.get("chiron_promoted_overrides") or {}),
    }


@app.post("/api/meta/chiron/promotions/run")
async def chiron_promotions_run():
    if not _chiron:
        raise HTTPException(status_code=503, detail="Chiron not ready")
    result = await _chiron.promote()
    _set_chiron_promoted_overrides(result.get("artifact"))
    return {"ok": True, **result, "promoted_overrides": dict(STATE.get("chiron_promoted_overrides") or {})}


@app.post("/api/meta/chiron/promotions/commit")
async def chiron_promotions_commit(push: bool = False):
    if not _chiron:
        raise HTTPException(status_code=503, detail="Chiron not ready")
    result = _chiron.commit_promotions(push=push)
    return {"ok": result.get("status") in {"clean", "committed", "pushed"}, **result}


@app.get("/api/debug/pipeline")
async def debug_pipeline():
    """Run a single pipeline trace and return results at each stage."""
    trace = {"watcher": {}, "analyzer": {}, "bayesian": {}, "risk": {}}

    # Step 1: Watcher
    candidates = await _watcher.scan()
    trace["watcher"]["count"] = len(candidates)
    trace["watcher"]["top3"] = [
        {"symbol": c["symbol"], "score": c["score"], "vol_ratio": c.get("vol_ratio", 0)}
        for c in candidates[:3]
    ]

    if not candidates:
        return trace

    # Step 2: Analyzer
    _analyzer.min_score = _min_score_live
    setups = await _analyzer.analyze(candidates, regime=STATE.get("regime", "sideways"))
    trace["analyzer"]["count"] = len(setups)
    trace["analyzer"]["setups"] = [
        {
            "symbol": s["symbol"],
            "ta_score": s["ta_score"],
            "setup_type": s["setup_type"],
            "rr_ratio": s.get("entry_zone", {}).get("rr_ratio", 0),
            "vol_ratio": s.get("vol_ratio", "MISSING"),
        }
        for s in setups[:5]
    ]

    # If analyzer produced nothing, try analyzing one candidate manually
    if not setups and candidates:
        c = candidates[0]
        sym = c["symbol"]
        trace["analyzer"]["debug_symbol"] = sym
        try:
            for tf in ["5m", "15m", "1h", "4h"]:
                candles = await _exchange.fetch_ohlcv(sym, tf, limit=200)
                trace["analyzer"][f"ohlcv_{tf}"] = len(candles) if candles else 0
        except Exception as e:
            trace["analyzer"]["ohlcv_error"] = str(e)

    if not setups:
        return trace

    # Step 3: Context
    enriched = await _context.enrich(setups)

    # Step 4: Bayesian
    _bayesian.mode = STATE.get("bigbrother_mode", "normal")
    for s in enriched[:3]:
        decision = _bayesian.decide(s)
        trace["bayesian"][s["symbol"]] = {
            "posterior": decision["posterior"],
            "threshold": decision["threshold"],
            "action": decision["action"],
            "ta_lk": decision["ta_likelihood"],
            "ctx_lk": decision["ctx_likelihood"],
            "vol_lk": decision["vol_likelihood"],
            "rr": decision["rr_factor"],
        }

    # Step 5: Risk
    equity = STATE["current_equity"]
    total_exp = _position_manager.get_total_exposure_usd() if _position_manager else 0
    bot_exp = _position_manager.get_bot_exposure_usd() if _position_manager else 0
    trace["risk"] = {
        "equity": equity,
        "total_exposure": total_exp,
        "total_exposure_pct": round(total_exp / equity * 100, 1) if equity else 0,
        "bot_exposure": bot_exp,
        "bot_exposure_pct": round(bot_exp / equity * 100, 1) if equity else 0,
        "total_open": _position_manager.open_count if _position_manager else 0,
        "bot_open": _position_manager.bot_open_count if _position_manager else 0,
        "max_positions": _risk_manager.max_positions if _risk_manager else 0,
        "max_exposure_pct": _risk_manager.max_portfolio_exposure_pct
        if _risk_manager
        else 0,
    }

    return trace


@app.get("/api/swarm/autopilot")
async def autopilot():
    return {
        "mode": cfg.exchange_mode,
        "paper": cfg.exchange_mode == "paper",
        "demo": cfg.exchange_mode == "demo",
        "live": cfg.exchange_mode == "live",
        "exchange": cfg.exchange_name,
        "running": STATE["running"],
        "paused": STATE["paused"],
    }


@app.post("/api/swarm/start")
async def swarm_start():
    global _swarm_task
    if STATE["running"] or (_swarm_task and not _swarm_task.done()):
        return {"status": "already_running"}
    STATE["running"] = True
    STATE["paused"] = False
    STATE["emergency_stop"] = False
    _swarm_task = asyncio.create_task(_swarm_loop())
    return {"status": "started"}


@app.post("/api/swarm/stop")
async def swarm_stop():
    STATE["paused"] = True
    STATE["_manual_pause"] = True  # prevents auto-recovery; needs explicit /resume
    return {"status": "paused"}


@app.post("/api/swarm/resume")
async def swarm_resume():
    STATE["paused"] = False
    STATE["_manual_pause"] = False
    return {"status": "resumed"}


@app.post("/api/risk/reset-peak")
async def reset_peak_equity():
    """Force-reset peak equity to current equity. Breaks drawdown death spiral
    caused by stale/inflated peak (e.g. spot wallet bleed-through)."""
    eq = STATE.get("current_equity", 0)
    if eq <= 0:
        return {"error": "No current equity available"}
    old_peak = STATE.get("peak_equity", 0)
    STATE["peak_equity"] = eq
    if _risk_manager:
        _risk_manager.force_reset_peak(eq)
    logger.warning(f"[API] Peak equity force-reset: ${old_peak:,.2f} → ${eq:,.2f}")
    if _alerts:
        await _alerts.send(
            f"⚠️ Peak equity reset: ${old_peak:,.2f} → ${eq:,.2f}", priority="medium"
        )
    return {"status": "ok", "old_peak": round(old_peak, 2), "new_peak": round(eq, 2)}


@app.post("/api/swarm/emergency-stop")
async def emergency_stop():
    STATE["emergency_stop"] = True
    STATE["paused"] = True
    results = []
    if _position_manager:
        results = await _position_manager.emergency_close_all()
    if _alerts:
        await _alerts.send(
            "🚨 EMERGENCY STOP — all positions closed.", priority="critical"
        )
    return {"status": "emergency_stop", "positions_closed": len(results)}


@app.post("/api/positions/{position_id}/close")
async def force_close_position(position_id: str):
    """Force-close a single in-memory tracked position by ID.
    Use when the tick loop fails to close a stuck/breached position.
    """
    if not _position_manager:
        raise HTTPException(status_code=503, detail="Position manager not ready")
    pos = _position_manager._positions.get(position_id)
    if pos is None:
        # also check by 8-char prefix
        matches = [p for pid, p in _position_manager._positions.items() if pid.startswith(position_id)]
        if not matches:
            raise HTTPException(status_code=404, detail=f"Position {position_id} not found")
        pos = matches[0]
    if pos.status != "open":
        return {"ok": False, "detail": f"Position {pos.symbol} is already {pos.status}"}
    try:
        current_price = await _position_manager.execution.get_current_price(pos.symbol)
        result = await _position_manager._execute_exit(pos, current_price or pos.entry_price, "force_close_admin", pos.amount)
        return {"ok": True, "symbol": pos.symbol, "result": result}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/swarm/close-all-positions")
async def close_all_positions():
    """Market-sell ALL exchange holdings (demo/live mode).
    Works even after restart when in-memory position manager is empty.
    Also closes any in-memory tracked positions.
    """
    sells = []
    errors = []

    # 1) Close in-memory tracked positions first
    if _position_manager:
        tracked = await _position_manager.emergency_close_all()
        sells.extend(
            [
                {
                    "source": "tracked",
                    "symbol": r.get("symbol"),
                    "pnl": r.get("pnl_usd"),
                }
                for r in tracked
            ]
        )

    # 2) In demo/live mode, sweep the exchange for any remaining holdings
    if _uses_exchange_account_state() and _exchange:
        try:
            balance = await _exchange.fetch_balance()
            markets = _exchange.exchange.markets or {}
            for currency, amounts in balance.items():
                if currency in (
                    "USDT",
                    "free",
                    "used",
                    "total",
                    "info",
                    "timestamp",
                    "datetime",
                ):
                    continue
                amount = _extract_balance_amount(amounts)
                if amount <= 1e-8:
                    continue
                symbol = f"{currency}/USDT"
                if symbol not in markets:
                    continue
                logger.info(
                    f"[CloseAll] Market selling {amount:.6f} {currency} ({symbol})"
                )
                try:
                    order = await _exchange.create_market_sell(symbol, amount)
                    sells.append(
                        {
                            "source": "exchange",
                            "symbol": symbol,
                            "amount": amount,
                            "order_id": order.get("id"),
                        }
                    )
                except Exception as e:
                    logger.error(f"[CloseAll] Sell failed for {symbol}: {e}")
                    errors.append({"symbol": symbol, "error": str(e)})
        except Exception as e:
            logger.error(f"[CloseAll] Balance fetch failed: {e}")
            errors.append({"error": f"balance_fetch: {e}"})

    STATE["paused"] = False  # Resume so the bot can find new momentum trades
    STATE["emergency_stop"] = False

    if _alerts and sells:
        await _alerts.send(
            f"🔄 CLOSED ALL POSITIONS — {len(sells)} sold, {len(errors)} errors. Bot resumed.",
            priority="high",
        )

    return {
        "status": "closed",
        "sold": len(sells),
        "errors": len(errors),
        "details": sells,
    }


# ── Portfolio ────────────────────────────────────────────────────────────────
_portfolio_cache: dict | None = None
_portfolio_cache_time: float = 0.0

@app.get("/api/portfolio")
async def portfolio():
    global _portfolio_cache, _portfolio_cache_time
    now = time.time()

    if _uses_exchange_account_state():
        if _portfolio_cache is not None and now - _portfolio_cache_time < 15.0:
            return _portfolio_cache

        snapshot = await _get_exchange_account_snapshot()
        health = (
            _risk_manager.check_portfolio_health(snapshot["equity"])
            if _risk_manager
            else {}
        )

        # PnL from equity snapshots = exchange ground truth (accounts for ALL
        # equity changes: realized, unrealized, fees). Falls back to exchange
        # fill FIFO only when no DB snapshots exist yet.
        eq = snapshot["equity"]
        if _db is not None:
            pnl_data = await _compute_pnl_from_equity_snapshots(eq)
        else:
            pnl_data = await _compute_cumulative_exchange_pnl()
        total_pnl = pnl_data["pnl"]
        day_pnl = pnl_data["day_pnl"]

        # Empty futures wallet: don't show phantom PnL from old fill matching /
        # PAPER_BALANCE-era snapshots (e.g. +$777 with $0 wallet).
        if eq < 1 and int(snapshot.get("open_count") or 0) == 0:
            total_pnl = 0.0
            day_pnl = 0.0

        # Keep STATE in sync so swarm/status also shows real PnL
        STATE["total_pnl_usd"] = total_pnl
        STATE["day_pnl_usd"] = day_pnl
        if eq < 1 and int(snapshot.get("open_count") or 0) == 0:
            STATE["current_equity"] = 0.0
            STATE["peak_equity"] = 0.0
        elif eq > 0:
            STATE["current_equity"] = eq
            if eq > STATE.get("peak_equity", 0):
                STATE["peak_equity"] = eq
            if _risk_manager:
                _risk_manager.update_peak_equity(eq)

        res = {
            "equity": eq,
            "peak_equity": STATE.get("peak_equity", eq),
            "total_pnl_usd": round(total_pnl, 2),
            "day_pnl_usd": round(day_pnl, 2),
            "cash_usd": snapshot["cash_usd"],
            "open_positions": snapshot["open_positions"],
            "open_count": snapshot["open_count"],
            "exposure_usd": snapshot["exposure_usd"],
            "health": health,
            "source": snapshot["source"],
            "desk": "futures",
            "desk_note": snapshot.get("desk_note"),
            # Spot+Alpha book lives under /api/yolo/* — Overwatch is futures-only.
            "active_book": "yolo_spot" if eq < 1 and snapshot.get("open_count", 0) == 0 else "futures",
        }
        _portfolio_cache = res
        _portfolio_cache_time = time.time()
        return res
    open_pos = _position_manager.get_open_positions() if _position_manager else []
    health = (
        _risk_manager.check_portfolio_health(STATE["current_equity"])
        if _risk_manager
        else {}
    )
    return {
        "equity": STATE["current_equity"],
        "peak_equity": STATE.get("peak_equity", STATE["current_equity"]),
        "total_pnl_usd": round(STATE["total_pnl_usd"], 2),
        "day_pnl_usd": round(STATE["day_pnl_usd"], 2),
        "open_positions": open_pos,
        "open_count": len(open_pos),
        "exposure_usd": _position_manager.get_total_exposure_usd()
        if _position_manager
        else 0.0,
        "health": health,
        "source": "internal",
    }


@app.get("/api/positions")
async def get_positions():
    if _uses_exchange_account_state():
        snapshot = await _get_exchange_account_snapshot()
        return {"positions": snapshot["open_positions"], "source": snapshot["source"]}
    if not _position_manager:
        return {"positions": []}
    return {"positions": _position_manager.get_open_positions(), "source": "internal"}


@app.post("/api/positions/sync-holdings")
async def sync_holdings():
    """Import existing exchange coin holdings as tracked positions.
    Skips coins already tracked. Creates a synthetic position at current price
    so the bot can manage exits/trailing stops going forward.
    """
    if not _position_manager or not _exchange:
        return {"error": "Agents not ready", "synced": []}

    synced = []
    skipped = []
    errors = []

    try:
        balance = await _exchange.fetch_balance()
        markets = _exchange.exchange.markets or {}
        already_tracked = _position_manager.get_open_symbols()

        for currency, amounts in balance.items():
            if currency in (
                "USDT",
                "free",
                "used",
                "total",
                "info",
                "timestamp",
                "datetime",
            ):
                continue
            if not isinstance(amounts, dict):
                continue

            amount = float(amounts.get("total", 0) or amounts.get("free", 0) or 0)
            if amount < 1e-8:
                continue

            symbol = f"{currency}/USDT"
            if symbol not in markets:
                skipped.append({"symbol": symbol, "reason": "not_listed"})
                continue

            if symbol in already_tracked:
                skipped.append({"symbol": symbol, "reason": "already_tracked"})
                continue

            try:
                ticker = await _exchange.fetch_ticker(symbol)
                price = float(ticker.get("last") or ticker.get("close") or 0)
                if price <= 0:
                    skipped.append({"symbol": symbol, "reason": "no_price"})
                    continue

                amount_usd = amount * price
                if amount_usd < 1.0:
                    skipped.append(
                        {"symbol": symbol, "reason": f"too_small_${amount_usd:.2f}"}
                    )
                    continue

                regime_params = STATE.get("regime_params") or {}
                sl_pct = float(regime_params.get("stop_loss_pct", cfg.stop_loss_pct))
                stop_loss = price * (1 + sl_pct / 100.0)

                trail_activate = float(
                    regime_params.get(
                        "trailing_activate_pct", cfg.trailing_stop_activate_pct
                    )
                )
                trail_dist = float(
                    regime_params.get(
                        "trailing_distance_pct", cfg.trailing_stop_distance_pct
                    )
                )

                risk_per_unit = price - stop_loss
                take_profit_1 = price + 2.0 * risk_per_unit
                take_profit_2 = price + 5.0 * risk_per_unit

                from src.position_manager import Position

                pos = Position(
                    symbol=symbol,
                    entry_price=price,
                    amount=amount,
                    amount_usd=amount_usd,
                    stop_loss=stop_loss,
                    take_profit_1=take_profit_1,
                    take_profit_2=take_profit_2,
                    setup_type="synced_holding",
                    entry_fill={
                        "filled_price": price,
                        "filled_amount": amount,
                        "amount_usd": amount_usd,
                        "fee_usd": 0.0,
                    },
                )
                _position_manager._positions[pos.id] = pos
                from src.metrics import active_positions

                active_positions.set(len(_position_manager._positions))

                synced.append(
                    {
                        "symbol": symbol,
                        "amount": amount,
                        "amount_usd": round(amount_usd, 2),
                        "entry_price": price,
                        "stop_loss": round(stop_loss, 6),
                        "take_profit_1": round(take_profit_1, 6),
                    }
                )
                logger.info(
                    f"[SyncHoldings] Imported {symbol}: "
                    f"qty={amount:.6f} price={price:.6f} value=${amount_usd:.2f}"
                )
            except Exception as e:
                errors.append({"symbol": symbol, "error": str(e)})
                logger.warning(f"[SyncHoldings] Failed to import {symbol}: {e}")

    except Exception as e:
        logger.error(f"[SyncHoldings] Balance fetch failed: {e}")
        return {"error": str(e), "synced": [], "skipped": [], "errors": []}

    return {
        "synced": synced,
        "skipped": skipped,
        "errors": errors,
        "total_synced": len(synced),
        "total_open": _position_manager.open_count,
    }


@app.get("/api/trades")
async def get_trades(limit: int = 50):
    db_trades: list = []

    # Priority 1: DB trades — actual bot close events (stop_loss, tp1, tp2, trailing…)
    if _db is not None:
        try:
            cursor = _db.trades.find(
                {"exchange": cfg.exchange_name},
                {"_id": 0},
                sort=[("saved_at", -1)],
                limit=limit,
            )
            db_trades = await cursor.to_list(length=limit)
        except Exception as e:
            logger.debug(f"Trades DB fetch error: {e}")

    # If DB is fully populated return it directly
    if len(db_trades) >= limit:
        return {"trades": db_trades, "source": "db"}

    # Priority 2: supplement with exchange fills when DB is sparse (new session / few closes)
    if _uses_exchange_account_state():
        try:
            remaining = limit - len(db_trades)
            exchange_fills = await _get_exchange_trade_history(remaining)
            # Avoid showing exchange fills that duplicate a DB entry (same symbol+close_reason)
            db_ids = {(t.get("symbol"), t.get("close_reason")) for t in db_trades}
            extra = [
                f
                for f in exchange_fills
                if (f.get("symbol"), f.get("close_reason")) not in db_ids
            ]
            merged = db_trades + extra
            if merged:
                return {
                    "trades": merged,
                    "source": "db+exchange" if db_trades else "exchange",
                }
        except Exception as e:
            logger.debug(f"Exchange trades fetch error: {e}")

    if db_trades:
        return {"trades": db_trades, "source": "db"}

    # Priority 3: In-memory closed history (paper/backtest mode, no DB)
    if _position_manager:
        history = _position_manager.get_closed_history(limit)
        if history:
            return {"trades": history, "source": "internal"}

    return {"trades": [], "source": "none"}


@app.get("/api/equity/history")
async def equity_history(since: int = 0):
    """
    Return equity history. If `since` timestamp is provided, returns MongoDB
    historical data from that timestamp. Otherwise returns in-session history.

    Query params:
      since: unix timestamp. If 0 or missing, returns current session.
    """
    history = STATE.get("equity_history", [])
    peak = STATE.get("peak_equity", 0)

    if since > 0 and _db is not None:
        # Fetch from persistent store for historical intervals
        try:
            cursor = (
                _db.equity_snapshots.find(
                    {"t": {"$gte": since}}, {"_id": 0, "t": 1, "v": 1}
                )
                .sort("t", 1)
                .limit(2000)
            )
            db_hist = await cursor.to_list(length=2000)
            if db_hist:
                history = [{"t": p["t"], "v": p["v"]} for p in db_hist]
                peak = max((p["v"] for p in history), default=peak)
        except Exception as e:
            logger.debug(f"[equity/history] DB query error: {e}")

    return {"history": history, "current": STATE["current_equity"], "peak": peak}


@app.get("/api/performance")
async def get_performance():
    health = (
        _risk_manager.check_portfolio_health(STATE["current_equity"])
        if _risk_manager
        else {}
    )
    return {
        "health": health,
        "total_pnl_usd": round(STATE["total_pnl_usd"], 2),
        "day_pnl_usd": round(STATE["day_pnl_usd"], 2),
        "equity": STATE["current_equity"],
        "regime": STATE["regime"],
        "mode": STATE.get("bigbrother_mode", "normal"),
    }


@app.get("/api/metrics/performance")
async def get_metrics_performance():
    """Rolling 7d/30d metrics, equity curve, drawdown, win-rate alerts."""
    tracker = PerformanceTracker(db=_db)
    return await tracker.get_current_metrics()


@app.get("/api/stats/by_setup")
async def get_stats_by_setup(hours: int = 24, limit: int = 500):
    """v7.8.1: per-setup performance stats over the last N hours.

    Lightweight ops endpoint — groups closed trades by `setup_type` and returns
    count, win rate, total PnL, and average PnL/trade. Replaces the mongosh
    spelunking we had to do during the v7.8 retrospective.
    """
    if _db is None:
        return {"ok": False, "error": "db_not_ready"}
    try:
        now = int(time.time())
        hours = max(1, min(int(hours), 24 * 30))
        limit = max(1, min(int(limit), 2000))
        since = now - hours * 3600
        cursor = _db.trades.find(
            {"closed_at": {"$gte": since}, "pnl_usd": {"$exists": True}},
            {
                "_id": 0,
                "setup_type": 1,
                "strategy": 1,
                "pnl_usd": 1,
                "regime": 1,
                "close_reason": 1,
                "closed_at": 1,
            },
            sort=[("closed_at", 1)],
            limit=limit,
        )
        docs = await cursor.to_list(length=limit)
        buckets: dict[str, dict] = {}
        for t in docs:
            key = (t.get("setup_type") or t.get("strategy") or "unknown")
            b = buckets.setdefault(
                key,
                {"trades": 0, "wins": 0, "pnl_usd": 0.0, "pnl_win": 0.0, "pnl_loss": 0.0},
            )
            pnl = float(t.get("pnl_usd") or 0.0)
            b["trades"] += 1
            b["pnl_usd"] += pnl
            if pnl > 0:
                b["wins"] += 1
                b["pnl_win"] += pnl
            else:
                b["pnl_loss"] += pnl
        for key, b in buckets.items():
            n = b["trades"]
            b["win_rate"] = round(b["wins"] / n, 3) if n else None
            b["avg_pnl_usd"] = round(b["pnl_usd"] / n, 2) if n else None
            b["pnl_usd"] = round(b["pnl_usd"], 2)
            b["pnl_win"] = round(b["pnl_win"], 2)
            b["pnl_loss"] = round(b["pnl_loss"], 2)
            denom = abs(b["pnl_loss"]) or None
            b["profit_factor"] = (
                round(b["pnl_win"] / denom, 2) if denom else None
            )
        total_pnl = round(sum(b["pnl_usd"] for b in buckets.values()), 2)
        total_trades = sum(b["trades"] for b in buckets.values())
        wins = sum(b["wins"] for b in buckets.values())
        return {
            "ok": True,
            "since_ts": since,
            "hours": hours,
            "total_trades": total_trades,
            "win_rate": round(wins / total_trades, 3) if total_trades else None,
            "total_pnl_usd": total_pnl,
            "by_setup": buckets,
        }
    except Exception as exc:
        logger.error(f"[api/stats/by_setup] failed: {exc}")
        return {"ok": False, "error": str(exc)}


@app.get("/api/metrics/daily")
async def get_metrics_daily():
    """Today's summary: trades, open positions, daily PnL, alerts."""
    tracker = PerformanceTracker(db=_db)
    return await tracker.get_daily_summary()


# ── Agents ───────────────────────────────────────────────────────────────────
@app.get("/api/agents")
async def get_agents():
    cycle = STATE["cycle_count"]
    bb_mode = STATE.get("bigbrother_mode", "normal")
    _chiron_state = _chiron.get_state() if _chiron else {}
    _chiron_promotion = _chiron_state.get("promotion", {}) if _chiron else {}
    return {
        "watcher": {
            "status": "ok"
            if (_watcher and getattr(_watcher, "_scan_count", 0) > 0)
            else "idle",
            "runs": getattr(_watcher, "_scan_count", 0) if _watcher else 0,
            "errors": 0,
            "last_run": STATE.get("last_cycle_at"),
        },
        "analyzer": {
            "status": "ok" if cycle > 0 else "idle",
            "runs": cycle,
            "errors": 0,
            "min_score": _min_score_live,
        },
        "context": {
            **(_context.get_stats() if _context else {}),
            "status": "idle"
            if (_context and not _context.enabled)
            else ("ok" if _context else "idle"),
            "runs": getattr(_context, "_call_count", 0) if _context else 0,
            "errors": 0,
        },
        "bayesian": {
            **(_bayesian.get_status() if _bayesian else {}),
            "status": "warning" if bb_mode in ("safety", "paused") else "ok",
            "runs": cycle,
            "errors": 0,
        },
        "risk_manager": {
            "status": "ok",
            "runs": cycle,
            "errors": 0,
            "mode": bb_mode,
        },
        "position_manager": {
            "status": "ok",
            "runs": cycle,
            "errors": 0,
            "open": _position_manager.open_count if _position_manager else 0,
        },
        "bigbrother": {
            **(_bigbrother.get_status_summary() if _bigbrother else {}),
            "status": "ok" if bb_mode == "normal" else "warning",
            "runs": cycle,
            "errors": 0,
        },
        "quant_mutator": {
            "status": "ok",
            "runs": cycle,
            "errors": 0,
            "current_min_score": _min_score_live,
            "current_threshold": _bayesian_threshold_live,
        },
        "chiron": {
            "status": _chiron_state.get("status", "idle") if _chiron else "idle",
            "runs": len(_chiron_state.get("history", [])) if _chiron else 0,
            "errors": 1 if _chiron_state.get("status") == "error" else 0,
            "last_run_at": _chiron_state.get("last_run_at") if _chiron else None,
            "active_override_count": len((STATE.get("chiron_active_overrides") or {}).get("proposal_keys", [])),
            "promoted_override_count": len((STATE.get("chiron_promoted_overrides") or {}).get("proposal_keys", [])),
            "llm_enabled": _chiron_state.get("llm_enabled", False) if _chiron else False,
            "promotion_status": _chiron_promotion.get("status", "idle") if _chiron else "idle",
        },
    }


@app.get("/api/feed")
async def get_feed():
    return {
        "candidates": STATE.get("last_watcher_candidates", [])[:10],
        "setups": STATE.get("last_setups", [])[:5],
        "decisions": STATE.get("last_decisions", [])[:3],
        "events": STATE.get("recent_events", [])[-20:],
    }


@app.get("/api/regime")
async def get_regime():
    return {
        "regime": STATE["regime"],
        "mode": STATE.get("bigbrother_mode", "normal"),
        "params": STATE.get("regime_params", {}),
    }


# ── Self-Improvement Endpoints ──────────────────────────────────────────────
@app.get("/api/issues")
async def get_issues():
    """Return confirmed issues detected by the self-improvement pattern detector."""
    issues = []
    if _bigbrother:
        issues = _bigbrother.confirmed_issues
    return {"issues": issues, "count": len(issues)}


@app.post("/api/issues/{issue_id}/dismiss")
async def dismiss_issue(issue_id: str):
    """Dismiss a confirmed issue from the dashboard."""
    if not _bigbrother:
        return {"ok": False, "error": "BigBrother not initialized"}
    dismissed = _bigbrother.dismiss_issue(issue_id)
    return {"ok": dismissed, "issue_id": issue_id}


@app.get("/api/learning-log")
async def get_learning_log():
    """Return recent learning log entries from the self-improvement system."""
    log = []
    if _bigbrother:
        log = _bigbrother.learning_log
    return {"entries": log, "count": len(log)}


# ── Settings ─────────────────────────────────────────────────────────────────
@app.get("/api/settings")
async def get_settings_endpoint():
    return {
        "exchange": cfg.exchange_name,
        "exchange_mode": cfg.exchange_mode,
        "max_positions": cfg.max_positions,
        "max_portfolio_exposure_pct": cfg.max_portfolio_exposure_pct,
        "max_portfolio_pct": cfg.max_portfolio_exposure_pct,
        "daily_loss_limit_usd": round(
            STATE["current_equity"] * cfg.daily_loss_limit_pct, 2
        ),
        "max_drawdown_pct": cfg.max_drawdown_pct,
        "stop_loss_pct": cfg.stop_loss_pct,
        "trailing_activate_pct": cfg.trailing_stop_activate_pct,
        "trailing_distance_pct": cfg.trailing_stop_distance_pct,
        "take_profit_t1_pct": cfg.tier1_exit_pct,
        "take_profit_t2_pct": cfg.tier2_exit_pct,
        "time_exit_hours": cfg.time_exit_hours,
        "min_score": _min_score_live,
        "min_watcher_score": cfg.watcher_min_volume_24h_usd,
        "min_ta_score": _min_score_live,
        "min_posterior": _bayesian_threshold_live,
        "bayesian_threshold": _bayesian_threshold_live,
        "cycle_interval_seconds": cfg.cycle_interval_seconds,
        "context_agent_enabled": cfg.context_agent_enabled,
        "pyramid_enabled": cfg.pyramid_enabled,
    }


# ── TinyClaw (AI orchestrator passthrough) ────────────────────────────────────
@app.post("/api/tc/api/message")
async def tc_message(payload: dict):
    """Handle TinyClaw natural language commands."""
    user_msg = payload.get("message", "")
    agent_id = payload.get("agentId", "bigbrother")
    response_text = await _process_tc_command(user_msg)
    return {
        "responseText": response_text,
        "agentId": agent_id,
        "timestamp": int(time.time()),
    }


async def _process_tc_command(message: str) -> str:
    msg = message.lower().strip()

    if any(k in msg for k in ["pnl", "profit", "loss", "performance"]):
        return (
            f"Total PnL: ${STATE['total_pnl_usd']:+.2f} | "
            f"Today: ${STATE['day_pnl_usd']:+.2f} | "
            f"Equity: ${STATE['current_equity']:.2f}"
        )
    if any(k in msg for k in ["position", "open", "holding"]):
        poss = _position_manager.get_open_positions() if _position_manager else []
        if not poss:
            return "No open positions currently."
        lines = [
            f"• {p['symbol']}: entry={p['entry_price']:.6f} size=${p['amount_usd']:.2f}"
            for p in poss
        ]
        return f"{len(poss)} open positions:\n" + "\n".join(lines)
    if any(k in msg for k in ["regime", "market", "trend"]):
        return f"Current regime: *{STATE['regime']}* | Mode: *{STATE.get('bigbrother_mode', 'normal')}*"
    if any(k in msg for k in ["win rate", "winrate", "accuracy"]):
        health = (
            _risk_manager.check_portfolio_health(STATE["current_equity"])
            if _risk_manager
            else {}
        )
        wr = health.get("win_rate", 0.0)
        return f"Win rate: {wr:.1%} over {health.get('total_trades', 0)} trades."
    if any(k in msg for k in ["pause", "stop trading"]):
        STATE["paused"] = True
        return "Trading paused. Use /resume to restart."
    if any(k in msg for k in ["resume", "start trading"]):
        STATE["paused"] = False
        return "Trading resumed."
    if "emergency" in msg:
        STATE["emergency_stop"] = True
        return "Emergency stop initiated. All positions will be closed."

    # Fallback to LLM
    if _bigbrother and cfg.openrouter_api_key:
        context_str = (
            f"Moonshot-CEX status: regime={STATE['regime']} mode={STATE.get('bigbrother_mode')} "
            f"equity=${STATE['current_equity']:.2f} pnl=${STATE['total_pnl_usd']:+.2f} "
            f"open_positions={_position_manager.open_count if _position_manager else 0}"
        )
        trade_context = {
            "symbol": "general",
            "setup_type": "inquiry",
            "context": {},
            "decision": {},
        }
        explanation = await _bigbrother.explain_decision(
            {"symbol": "swarm", "question": message, **trade_context}
        )
        return (
            explanation
            or "I'm monitoring the markets. Ask about PnL, positions, regime, or win rate."
        )

    return (
        "Moonshot-CEX swarm is running. Ask about PnL, positions, regime, or win rate."
    )


@app.get("/api/tc/agents")
async def tc_agents():
    return {
        "agents": [
            {"id": "bigbrother", "name": "BigBrother", "role": "Supervisor"},
            {"id": "watcher", "name": "Watcher", "role": "Scanner"},
            {"id": "analyzer", "name": "Analyzer", "role": "TA Agent"},
            {"id": "bayesian", "name": "Bayesian Engine", "role": "Decision"},
            {"id": "risk", "name": "Risk Manager", "role": "Risk Control"},
        ]
    }


# ── Intelligence Layer API ───────────────────────────────────────────────────

@app.get("/api/intelligence/status")
async def intelligence_status():
    """Status of the swarm/agent/skills intelligence layer."""
    latency_stats = _swarm_latency_snapshot()
    rate_stats = _swarm_rate_limit_snapshot()
    return {
        "swarm_enabled": cfg.swarm_enabled,
        "swarm_weight": cfg.swarm_weight,
        "swarm_veto_honored": cfg.swarm_veto_honored,
        "swarm_engine_ready": _swarm_engine is not None,
        "swarm_min_posterior": float(cfg.swarm_min_posterior),
        "swarm_max_per_cycle": int(cfg.swarm_max_per_cycle),
        "swarm_per_symbol_cooldown_sec": int(cfg.swarm_per_symbol_cooldown_sec),
        "swarm_max_calls_per_hour": int(cfg.swarm_max_calls_per_hour),
        "swarm_daily_cost_cap_usd": float(cfg.swarm_daily_cost_cap_usd),
        "shadow_engines_enabled": cfg.shadow_engines_enabled,
        "regime_oracle_version": cfg.regime_oracle_version,
        "chiron_auto_apply_low_risk": cfg.chiron_auto_apply_low_risk,
        "chiron_require_consecutive_runs": int(cfg.chiron_require_consecutive_runs),
        "presets_loaded": _preset_loader.list() if _preset_loader else [],
        "skills_loaded": [s.name for s in _skill_loader.list()] if _skill_loader else [],
        "last_advice": _last_swarm_advice.to_dict() if _last_swarm_advice else None,
        **latency_stats,
        **rate_stats,
    }


@app.get("/api/shadow/intents")
async def shadow_intents(hours: int = 24):
    if not _shadow_logger:
        return {"enabled": False, "intents": []}
    return {"enabled": True, "intents": _shadow_logger.read_recent(hours)}


@app.get("/api/regime/v2")
async def regime_v2_status():
    return {
        "enabled": _regime_oracle_v2 is not None,
        "version": cfg.regime_oracle_version,
        "cache": dict(_regime_v2_cache),
    }


@app.get("/api/intelligence/skills")
async def list_skills():
    if not _skill_loader:
        return {"ok": False, "skills": []}
    return {
        "ok": True,
        "skills": [
            {"name": s.name, "category": s.category, "triggers": s.triggers}
            for s in _skill_loader.list()
        ],
    }


@app.get("/api/intelligence/memory")
async def get_memory(query: str = "", limit: int = 20):
    if not _persistent_memory:
        return {"ok": False, "entries": []}
    entries = _persistent_memory.recall(query=query, limit=limit)
    return {"ok": True, "entries": entries, "count": len(entries)}


@app.post("/api/intelligence/memory/save")
async def save_memory(payload: dict):
    if not _persistent_memory:
        return {"ok": False, "error": "memory not initialized"}
    text = payload.get("text", "")
    tags = payload.get("tags", [])
    entry_id = _persistent_memory.save(text, tags=tags)
    return {"ok": True, "id": entry_id}


@app.post("/api/intelligence/run")
async def run_swarm_preset(payload: dict):
    """Run a swarm preset with given inputs. Shadow mode — does not affect trading."""
    global _last_swarm_advice
    if not _swarm_engine or not _preset_loader:
        raise HTTPException(status_code=503, detail="SwarmEngine not initialized (SWARM_ENABLED=false?)")
    preset_name = payload.get("preset", "pretrade_committee")
    inputs = payload.get("inputs", {})
    preset = _preset_loader.get(preset_name)
    if preset is None:
        raise HTTPException(status_code=404, detail=f"Preset '{preset_name}' not found")
    advice = await _swarm_engine.run(
        preset=preset,
        inputs=inputs,
        budget_usd=cfg.swarm_max_run_usd,
        timeout_seconds=cfg.swarm_timeout_seconds,
    )
    _last_swarm_advice = advice
    timed_out = (
        advice.verdict == "wait"
        and (
            "timeout" in (advice.thesis_long or "").lower()
            or "timeout" in (advice.thesis_short or "").lower()
        )
    )
    _record_swarm_advice(advice, timed_out=timed_out)
    return {"ok": True, "advice": advice.to_dict()}


@app.get("/api/intelligence/presets")
async def list_presets():
    if not _preset_loader:
        return {"ok": False, "presets": []}
    names = _preset_loader.list()
    return {"ok": True, "presets": names}


@app.get("/api/intelligence/traces")
async def list_traces(limit: int = 10):
    """List recent agent run traces."""
    trace_dir = Path("data/agent_runs")
    if not trace_dir.exists():
        return {"ok": True, "runs": []}
    runs = []
    import json as _json
    for run_dir in sorted(trace_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]:
        summary_file = run_dir / "summary.json"
        if summary_file.exists():
            try:
                runs.append(_json.loads(summary_file.read_text()))
            except Exception:
                runs.append({"run_id": run_dir.name})
    return {"ok": True, "runs": runs, "count": len(runs)}


# ── Prometheus metrics ────────────────────────────────────────────────────────
@app.get("/metrics", response_class=PlainTextResponse)
async def metrics():
    return generate_latest().decode("utf-8")


# ── WebSocket ────────────────────────────────────────────────────────────────
@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await ws.accept()
    _ws_clients.append(ws)
    try:
        await ws.send_text(json.dumps(await _build_ws_payload()))
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        if ws in _ws_clients:
            _ws_clients.remove(ws)


# ── Entrypoint ────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    uvicorn.run(
        "server:app",
        host=cfg.api_host,
        port=cfg.api_port,
        reload=False,
        log_level=cfg.log_level.lower(),
    )
