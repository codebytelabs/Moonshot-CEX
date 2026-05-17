#!/usr/bin/env python3
"""
Nightly Postmortem Script (Rec #8 — v9.1)

Standalone runner for the walk-forward circuit breaker + LLM postmortem review.
Can be run manually or via cron. Reads last N closed trades from MongoDB,
computes performance stats, and optionally invokes the postmortem_review swarm.

Usage:
    python3 scripts/nightly_postmortem.py
    python3 scripts/nightly_postmortem.py --lookback 30 --no-llm

Cron example (daily at 00:05 UTC):
    5 0 * * * /path/to/venv/bin/python3 /path/to/scripts/nightly_postmortem.py

Exit codes:
    0 = OK (all gates passed)
    1 = Walk-forward circuit breaker triggered (WR below threshold)
    2 = Error / unable to query DB
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

# ── Path setup so src/ is importable ─────────────────────────────────────────
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from motor.motor_asyncio import AsyncIOMotorClient
from loguru import logger

from src.config import get_settings


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Nightly walk-forward postmortem runner")
    p.add_argument("--lookback", type=int, default=20, help="Number of recent trades to evaluate")
    p.add_argument("--min-wr", type=float, default=0.55, help="Min win rate gate (default: 0.55)")
    p.add_argument("--no-llm", action="store_true", help="Skip LLM postmortem swarm")
    p.add_argument("--output-json", type=str, help="Write results as JSON to this file")
    return p.parse_args()


async def run_postmortem(lookback: int = 20, min_wr: float = 0.55, use_llm: bool = True) -> dict:
    """Run the postmortem analysis and return a result dict."""
    cfg = get_settings()

    # ── MongoDB connection ────────────────────────────────────────────────────
    mongo_client = AsyncIOMotorClient(cfg.mongo_url)
    db = mongo_client[cfg.db_name]

    try:
        cursor = db.trades.find({"status": "closed"}).sort("closed_at", -1).limit(lookback)
        recent_trades = await cursor.to_list(length=lookback)
    except Exception as e:
        logger.error(f"[Postmortem] DB query failed: {e}")
        mongo_client.close()
        return {"status": "error", "reason": str(e)}

    if len(recent_trades) < 5:
        logger.warning(f"[Postmortem] Only {len(recent_trades)} trades in DB — skipping")
        mongo_client.close()
        return {"status": "skipped", "reason": "insufficient_trades", "count": len(recent_trades)}

    # ── Compute performance stats ─────────────────────────────────────────────
    wins = sum(1 for t in recent_trades if float(t.get("pnl_usd", 0)) > 0)
    losses = len(recent_trades) - wins
    wr = wins / len(recent_trades)
    total_pnl = sum(float(t.get("pnl_usd", 0)) for t in recent_trades)
    avg_win = (
        sum(float(t["pnl_usd"]) for t in recent_trades if float(t.get("pnl_usd", 0)) > 0)
        / max(wins, 1)
    )
    avg_loss = (
        sum(float(t["pnl_usd"]) for t in recent_trades if float(t.get("pnl_usd", 0)) <= 0)
        / max(losses, 1)
    )
    pf = abs(avg_win * wins / (avg_loss * losses)) if losses > 0 and avg_loss != 0 else float("inf")

    # Per-setup-type breakdown
    by_setup: dict[str, dict] = {}
    for t in recent_trades:
        st = t.get("setup_type", "unknown") or "unknown"
        if st not in by_setup:
            by_setup[st] = {"wins": 0, "losses": 0, "pnl_usd": 0.0}
        pnl = float(t.get("pnl_usd", 0))
        by_setup[st]["pnl_usd"] += pnl
        if pnl > 0:
            by_setup[st]["wins"] += 1
        else:
            by_setup[st]["losses"] += 1

    circuit_breaker = wr < min_wr and len(recent_trades) >= lookback

    # ── Print summary ─────────────────────────────────────────────────────────
    print(f"\n{'='*60}")
    print(f"  NIGHTLY POSTMORTEM — {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")
    print(f"{'='*60}")
    print(f"  Trades reviewed : {len(recent_trades)}")
    print(f"  Win Rate        : {wr:.1%} ({'✅ OK' if not circuit_breaker else '🔴 ALERT'})")
    print(f"  Profit Factor   : {pf:.2f}")
    print(f"  Total PnL       : ${total_pnl:.2f}")
    print(f"  Avg Win         : ${avg_win:.2f}")
    print(f"  Avg Loss        : ${avg_loss:.2f}")
    print(f"")
    print(f"  By Setup Type:")
    for st, data in sorted(by_setup.items()):
        _wins = data["wins"]
        _losses = data["losses"]
        _total = _wins + _losses
        _wr = _wins / _total if _total > 0 else 0
        print(f"    {st:35s} WR={_wr:.0%} ({_wins}W/{_losses}L) PnL=${data['pnl_usd']:.2f}")
    print(f"{'='*60}")

    if circuit_breaker:
        logger.warning(
            f"[Postmortem] ⚠️  CIRCUIT BREAKER: WR={wr:.1%} < {min_wr:.0%} "
            f"in last {len(recent_trades)} trades. Review strategy before deploying capital."
        )
    else:
        logger.info(f"[Postmortem] ✅ Walk-forward gate passed: WR={wr:.1%} >= {min_wr:.0%}")

    # ── Optional LLM postmortem ────────────────────────────────────────────────
    llm_verdict = None
    if use_llm and cfg.swarm_enabled and cfg.openrouter_api_key:
        try:
            from src.swarm.engine import SwarmEngine
            from src.swarm.preset_loader import PresetLoader
            from src.agent.providers import build_provider
            from src.agent.skills import SkillLoader
            from src.agent.tools import ToolRegistry

            chat_provider = build_provider(cfg)
            skill_loader = SkillLoader(skills_dir="src/skills")
            tool_registry = ToolRegistry()
            engine = SwarmEngine(
                chat=chat_provider,
                registry=tool_registry,
                skill_loader=skill_loader,
                base_trace_dir="data/agent_runs",
            )
            preset_loader = PresetLoader(preset_dir=cfg.swarm_preset_path)
            pm_preset = preset_loader.load("postmortem_review")
            advice = await engine.run(
                preset=pm_preset,
                inputs={
                    "lookback_hours": 24,
                    "focus_area": "exit_timing,entry_quality,regime_alignment",
                    "win_rate": wr,
                    "profit_factor": pf,
                    "total_pnl_usd": total_pnl,
                },
                budget_usd=0.30,
                timeout_seconds=120,
            )
            llm_verdict = advice.verdict
            print(f"\n  [LLM Postmortem] verdict={advice.verdict} cost=${advice.cost_usd:.4f}")
            logger.info(f"[Postmortem] LLM review: verdict={advice.verdict}")
        except Exception as e:
            logger.warning(f"[Postmortem] LLM review failed (non-blocking): {e}")

    mongo_client.close()

    result = {
        "status": "ok",
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "trades_reviewed": len(recent_trades),
        "win_rate": wr,
        "profit_factor": pf if pf != float("inf") else None,
        "total_pnl_usd": total_pnl,
        "avg_win_usd": avg_win,
        "avg_loss_usd": avg_loss,
        "wins": wins,
        "losses": losses,
        "by_setup_type": by_setup,
        "circuit_breaker_triggered": circuit_breaker,
        "llm_verdict": llm_verdict,
    }
    return result


async def main() -> int:
    args = _parse_args()
    result = await run_postmortem(
        lookback=args.lookback,
        min_wr=args.min_wr,
        use_llm=not args.no_llm,
    )

    if args.output_json:
        Path(args.output_json).write_text(json.dumps(result, indent=2, default=str))
        logger.info(f"[Postmortem] Results written to {args.output_json}")

    if result.get("status") == "error":
        return 2
    if result.get("circuit_breaker_triggered"):
        return 1
    return 0


if __name__ == "__main__":
    exit_code = asyncio.run(main())
    sys.exit(exit_code)
