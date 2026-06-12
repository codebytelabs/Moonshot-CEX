#!/usr/bin/env python3
"""Exit economics analysis — run on VM4 against apex_swarm MongoDB."""
from __future__ import annotations

import time
from collections import defaultdict
from datetime import datetime, timezone

from pymongo import MongoClient

DAYS = 30
GO_LIVE_TS = datetime(2026, 5, 8, tzinfo=timezone.utc).timestamp()
cutoff = time.time() - (DAYS * 86400)


def pf(pnls: list[float]) -> float | str:
    wins = sum(p for p in pnls if p > 0)
    losses = abs(sum(p for p in pnls if p <= 0))
    if losses == 0:
        return "inf" if wins > 0 else 0.0
    return round(wins / losses, 2)


def main() -> None:
    db = MongoClient("mongodb://localhost:27017")["apex_swarm"]
    q = {
        "status": "closed",
        "exchange_mode": "live",
        "closed_at": {"$gte": max(cutoff, GO_LIVE_TS)},
    }
    trades = list(db.trades.find(q))
    print(f"=== EXIT ECONOMICS — last {DAYS}d live closes ===")
    print(f"As of: {datetime.now(tz=timezone.utc).isoformat()}")
    print(f"Trades: {len(trades)}")
    if not trades:
        return

    pnls = [float(t.get("pnl_usd") or 0) for t in trades]
    fees = [float(t.get("total_fees_usd") or 0) for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    print(f"WR: {len(wins)/len(trades)*100:.1f}%")
    print(f"Total PnL: ${sum(pnls):.2f} | Fees: ${sum(fees):.2f} | Net: ${sum(pnls)-sum(fees):.2f}")
    print(f"Avg win: ${sum(wins)/len(wins):.3f}" if wins else "Avg win: n/a")
    print(f"Avg loss: ${sum(losses)/len(losses):.3f}" if losses else "Avg loss: n/a")
    print(f"PF: {pf(pnls)}")
    if wins and losses:
        print(f"W/L ratio: {abs(sum(wins)/len(wins) / (sum(losses)/len(losses))):.2f}:1")

    # By exit reason
    by_reason: dict[str, list[float]] = defaultdict(list)
    by_reason_hold: dict[str, list[float]] = defaultdict(list)
    for t in trades:
        cr = str(t.get("close_reason") or "unknown")
        p = float(t.get("pnl_usd") or 0)
        by_reason[cr].append(p)
        hold = float(t.get("hold_time_hours") or 0)
        by_reason_hold[cr].append(hold)

    print("\n=== BY EXIT REASON (sorted by total PnL) ===")
    rows = sorted(by_reason.items(), key=lambda x: sum(x[1]))
    for cr, ps in rows:
        w = sum(1 for p in ps if p > 0)
        aw = sum(p for p in ps if p > 0) / max(1, w)
        al = sum(p for p in ps if p <= 0) / max(1, len(ps) - w)
        avg_hold = sum(by_reason_hold[cr]) / len(by_reason_hold[cr])
        print(
            f"  {cr:42s} n={len(ps):3d} sum=${sum(ps):+7.2f} "
            f"WR={w/len(ps)*100:4.0f}% avgW=${aw:.2f} avgL=${al:.2f} "
            f"hold={avg_hold:.1f}h PF={pf(ps)}"
        )

    # Tier1 micro-win analysis
    tier1 = [t for t in trades if str(t.get("close_reason") or "").startswith("tier1")]
    if tier1:
        t1_pnls = [float(t.get("pnl_usd") or 0) for t in tier1]
        print(f"\n=== TIER1 DETAIL ===")
        print(f"  Count: {len(tier1)} | Sum: ${sum(t1_pnls):.2f} | Avg: ${sum(t1_pnls)/len(t1_pnls):.3f}")
        print(f"  Median: ${sorted(t1_pnls)[len(t1_pnls)//2]:.3f}")
        under_50c = sum(1 for p in t1_pnls if 0 < p < 0.50)
        print(f"  Wins under $0.50: {under_50c}/{len(tier1)} ({under_50c/len(tier1)*100:.0f}%)")

    # Exchange trailing vs internal
    exch_trail = [t for t in trades if "trailing_stop_exchange" in str(t.get("close_reason") or "")]
    int_trail = [t for t in trades if str(t.get("close_reason") or "") in ("trailing_stop", "trail")]
    print("\n=== TRAILING COMPARISON ===")
    for label, subset in [("exchange_trailing", exch_trail), ("internal_trailing", int_trail)]:
        if not subset:
            print(f"  {label}: 0 trades")
            continue
        ps = [float(t.get("pnl_usd") or 0) for t in subset]
        print(f"  {label}: n={len(subset)} sum=${sum(ps):+.2f} avg=${sum(ps)/len(ps):.2f} PF={pf(ps)}")

    # Faded winners
    faded = []
    for t in trades:
        pnl = float(t.get("pnl_usd") or 0)
        entry = float(t.get("entry_price") or 0)
        high = float(t.get("highest_price") or entry)
        if pnl < 0 and entry > 0 and high > entry * 1.002:
            peak_pct = (high - entry) / entry * 100
            faded.append((t, peak_pct))
    print(f"\n=== FADED WINNERS (peaked >0.2%, closed red) ===")
    print(f"  {len(faded)} of {len(losses)} losses ({len(faded)/max(1,len(losses))*100:.0f}%)")
    for t, peak in sorted(faded, key=lambda x: float(x[0].get("pnl_usd") or 0))[:8]:
        sym = str(t.get("symbol", "?"))[:20]
        print(
            f"  {sym:20s} peak+{peak:.2f}% -> ${float(t.get('pnl_usd') or 0):+.2f} "
            f"({t.get('close_reason')})"
        )

    # Time exits
    time_exits = [t for t in trades if "time_exit" in str(t.get("close_reason") or "")]
    if time_exits:
        ps = [float(t.get("pnl_usd") or 0) for t in time_exits]
        print(f"\n=== TIME EXITS ===")
        print(f"  n={len(time_exits)} sum=${sum(ps):+.2f} avg=${sum(ps)/len(ps):.3f}")

    # Weekly trend (last 4 weeks)
    weekly: dict[str, list[float]] = defaultdict(list)
    for t in trades:
        ts = float(t.get("closed_at") or 0)
        wk = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-W%W")
        weekly[wk].append(float(t.get("pnl_usd") or 0))
    print("\n=== WEEKLY PnL (last 30d window) ===")
    for wk in sorted(weekly.keys()):
        ps = weekly[wk]
        w = sum(1 for p in ps if p > 0)
        print(f"  {wk}: n={len(ps):3d} PnL=${sum(ps):+.2f} WR={w/len(ps)*100:.0f}% PF={pf(ps)}")


if __name__ == "__main__":
    main()
