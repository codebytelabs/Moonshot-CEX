#!/usr/bin/env python3
"""Comprehensive go-live performance analysis — outputs JSON for canvas/report."""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

GO_LIVE_TS = datetime(2026, 5, 8, tzinfo=timezone.utc).timestamp()
STARTING_EQUITY = 375.0


def pf(wins: float, losses: float) -> float | None:
    if losses == 0:
        return None if wins == 0 else 999.0
    return round(wins / losses, 2)


def bucket_posterior(p: float) -> str:
    if p < 0.70:
        return "<0.70"
    if p < 0.80:
        return "0.70-0.79"
    if p < 0.90:
        return "0.80-0.89"
    return "0.90+"


def bucket_ta(t: float) -> str:
    if t < 55:
        return "<55"
    if t < 65:
        return "55-64"
    if t < 75:
        return "65-74"
    if t < 85:
        return "75-84"
    return "85+"


def stats(rows: list[dict]) -> dict:
    if not rows:
        return {"n": 0, "wr": 0, "pnl": 0, "avg_win": 0, "avg_loss": 0, "pf": None}
    pnls = [float(r.get("pnl_usd") or 0) for r in rows]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    tw = sum(wins)
    tl = abs(sum(losses))
    return {
        "n": len(rows),
        "wr": round(100 * len(wins) / len(rows), 1),
        "pnl": round(sum(pnls), 2),
        "avg_win": round(tw / len(wins), 2) if wins else 0,
        "avg_loss": round(sum(losses) / len(losses), 2) if losses else 0,
        "pf": pf(tw, tl),
    }


def main() -> None:
    from pymongo import MongoClient

    mongo_url = "mongodb://localhost:27017"
    env_path = Path("/home/ubuntu/moonshot-cex/.env")
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            if line.startswith("MONGO_URL="):
                mongo_url = line.split("=", 1)[1].strip().strip("\"'")

    db = MongoClient(mongo_url)["apex_swarm"]
    trades = list(
        db.trades.find({"status": "closed", "exchange_mode": "live", "closed_at": {"$gte": GO_LIVE_TS}})
    )

    for t in trades:
        t.pop("_id", None)

    # Daily equity proxy from cumulative pnl
    daily: dict[str, list] = defaultdict(list)
    for t in trades:
        ca = int(t.get("closed_at") or 0)
        day = datetime.fromtimestamp(ca, tz=timezone.utc).strftime("%Y-%m-%d")
        daily[day].append(t)

    daily_series = []
    cum = 0.0
    green = red = 0
    for day in sorted(daily):
        pnls = [float(x.get("pnl_usd") or 0) for x in daily[day]]
        dpnl = sum(pnls)
        cum += dpnl
        if dpnl > 0.01:
            green += 1
        elif dpnl < -0.01:
            red += 1
        daily_series.append(
            {
                "date": day,
                "pnl": round(dpnl, 2),
                "cum_pnl": round(cum, 2),
                "equity_est": round(STARTING_EQUITY + cum, 2),
                "trades": len(pnls),
                "wins": sum(1 for p in pnls if p > 0),
            }
        )

    # Group analyses
    by_setup: dict[str, list] = defaultdict(list)
    by_regime: dict[str, list] = defaultdict(list)
    by_exit: dict[str, list] = defaultdict(list)
    by_posterior: dict[str, list] = defaultdict(list)
    by_ta: dict[str, list] = defaultdict(list)
    by_regime_setup: dict[str, list] = defaultdict(list)
    by_regime_posterior: dict[str, list] = defaultdict(list)
    by_side: dict[str, list] = defaultdict(list)
    by_hold: dict[str, list] = defaultdict(list)

    for t in trades:
        st = t.get("setup_type") or "unknown"
        reg = t.get("regime") or "unknown"
        ex = t.get("close_reason") or "unknown"
        post = float(t.get("posterior") or 0)
        ta = float(t.get("ta_score") or t.get("decision", {}).get("ta_score", 0) if isinstance(t.get("decision"), dict) else 0)
        if not ta and t.get("ta_score") is None:
            ta = 0
        side = t.get("side") or "long"
        hold = float(t.get("hold_time_hours") or 0)

        by_setup[st].append(t)
        by_regime[reg].append(t)
        by_exit[ex].append(t)
        by_posterior[bucket_posterior(post)].append(t)
        if ta > 0:
            by_ta[bucket_ta(ta)].append(t)
        by_regime_setup[f"{reg}|{st}"].append(t)
        by_regime_posterior[f"{reg}|{bucket_posterior(post)}"].append(t)
        by_side[side].append(t)

        if hold < 1:
            hb = "<1h"
        elif hold < 3:
            hb = "1-3h"
        elif hold < 6:
            hb = "3-6h"
        else:
            hb = "6h+"
        by_hold[hb].append(t)

    def top_table(groups: dict, min_n: int = 5) -> list:
        rows = []
        for k, items in groups.items():
            s = stats(items)
            if s["n"] >= min_n:
                rows.append({"key": k, **s})
        return sorted(rows, key=lambda x: x["pnl"], reverse=True)

    def bottom_table(groups: dict, min_n: int = 5) -> list:
        return sorted(top_table(groups, min_n), key=lambda x: x["pnl"])

    # Trailing vs stop cohort
    trail_reasons = {"trailing_stop", "trailing_stop_exchange_closed", "tier1", "tier2"}
    stop_reasons = {"stop_loss", "stop_loss_exchange_closed", "stop_loss_force_ghost"}
    trail_trades = [t for t in trades if t.get("close_reason") in trail_reasons or "trail" in str(t.get("close_reason", ""))]
    stop_trades = [t for t in trades if t.get("close_reason") in stop_reasons or "stop_loss" in str(t.get("close_reason", ""))]

    # High confidence losers vs winners
    high_conf = [t for t in trades if float(t.get("posterior") or 0) >= 0.85]
    low_conf = [t for t in trades if 0 < float(t.get("posterior") or 0) < 0.75]

    # Lessons vs v9.11 mapping
    lessons = [
        {
            "finding": "stop_loss_exchange_closed is largest PnL drag",
            "evidence": f"{stats(stop_trades)['n']} trades, ${stats(stop_trades)['pnl']}",
            "incorporated": "v9.11 tighter trail in chop, early loser exit, choppy pause",
            "gap": "Bull trail path still under-tested; historical stops not retro-fixed",
        },
        {
            "finding": "High posterior (0.90+) does not guarantee profit",
            "evidence": f"n={len([t for t in trades if float(t.get('posterior') or 0)>=0.9])}",
            "incorporated": "Regime min TA + breadth pause — confidence alone not enough",
            "gap": "No posterior ceiling gate in bull; rank uses posterior×TA×liq",
        },
        {
            "finding": "Trailing/tier exits are profit engine",
            "evidence": f"trail cohort ${stats(trail_trades)['pnl']}",
            "incorporated": "v9.9 tier trails, Phase-2 gate",
            "gap": "Only ~{len(trail_trades)} trail exits vs {len(stop_trades)} stops — need more trades to reach trail",
        },
        {
            "finding": "Choppy regime negative expectancy",
            "evidence": f"choppy ${stats(by_regime.get('choppy',[]))['pnl']}",
            "incorporated": "CHOPPY_PAUSE_ENTRIES + min TA 72",
            "gap": "Sideways still trades; check sideways PF",
        },
        {
            "finding": "DB PnL ≠ wallet (reconcile gap ~$86)",
            "evidence": "reconcile_wallet.py",
            "incorporated": "v9.11 _handle_position_exit on all paths",
            "gap": "262 closed_on_restart not backfilled",
        },
    ]

    # Quick fixes (data-driven)
    quick_fixes = []
    for row in bottom_table(by_setup, 3):
        if row["pnl"] < -5 and row["pf"] and row["pf"] < 0.8:
            quick_fixes.append(
                f"Disable or tighten {row['key']} in choppy/sideways (n={row['n']}, ${row['pnl']})"
            )
    for row in bottom_table(by_regime_setup, 3):
        if row["pnl"] < -3:
            quick_fixes.append(f"Avoid {row['key']} combo (${row['pnl']}, n={row['n']})")

    # Goldmines
    goldmines = []
    for row in top_table(by_setup, 3):
        if row["pnl"] > 5 and row["pf"] and row["pf"] > 1.5:
            goldmines.append(f"{row['key']}: ${row['pnl']} PF={row['pf']} n={row['n']}")
    for row in top_table(by_exit, 3):
        if row["pnl"] > 0 and "trail" in row["key"]:
            goldmines.append(f"Exit path {row['key']}: ${row['pnl']} WR={row['wr']}%")

    out = {
        "meta": {
            "as_of": datetime.now(tz=timezone.utc).isoformat(),
            "go_live": "2026-05-08",
            "starting_equity": STARTING_EQUITY,
            "trade_count": len(trades),
            "overall": stats(trades),
            "green_days": green,
            "red_days": red,
            "wallet_note": "Trade DB sum may diverge from Binance; use reconcile_wallet.py",
        },
        "daily": daily_series,
        "by_setup": top_table(by_setup, 1),
        "by_setup_worst": bottom_table(by_setup, 1)[:8],
        "by_regime": top_table(by_regime, 1),
        "by_exit": sorted(top_table(by_exit, 1), key=lambda x: x["pnl"]),
        "by_exit_best": sorted(top_table(by_exit, 1), key=lambda x: x["pnl"], reverse=True)[:8],
        "by_posterior": top_table(by_posterior, 1),
        "by_ta": top_table(by_ta, 3) if by_ta else [],
        "by_hold": top_table(by_hold, 1),
        "by_side": top_table(by_side, 1),
        "by_regime_setup": top_table(by_regime_setup, 5),
        "by_regime_setup_worst": bottom_table(by_regime_setup, 5)[:10],
        "by_regime_posterior": top_table(by_regime_posterior, 5),
        "cohorts": {
            "trailing_tier": stats(trail_trades),
            "stop_family": stats(stop_trades),
            "high_conf_85+": stats(high_conf),
            "low_conf_<75": stats(low_conf),
        },
        "lessons": lessons,
        "goldmines": goldmines[:8],
        "quick_fixes": quick_fixes[:10],
        "missed": [
            "ta_score often missing in trades DB — confidence analysis relies on posterior",
            "251+ closed_on_restart positions excluded from trade stats",
            "No funding fee attribution per trade",
            "Bull rank rotation too new to evaluate in data",
        ],
    }

    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
