#!/usr/bin/env python3
"""Day-by-day PnL audit from MongoDB trades + equity snapshots."""
from __future__ import annotations

import os
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def load_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for path in (ROOT / ".env", Path("/home/ubuntu/moonshot-cex/.env")):
        if not path.exists():
            continue
        for line in path.read_text().splitlines():
            line = line.strip()
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                env[k] = v.strip().strip("\"'")
    return env


def main() -> None:
    env = load_env()
    uri = env.get("MONGODB_URI") or env.get("MONGO_URL") or os.environ.get("MONGODB_URI", "") or os.environ.get("MONGO_URL", "")
    if not uri:
        print("ERROR: MONGODB_URI not set")
        sys.exit(1)

    from pymongo import MongoClient

    db = MongoClient(uri)["moonshot"]
    trades = list(db.trades.find({"status": "closed"}).sort("closed_at", 1))
    snaps = list(db.equity_snapshots.find().sort("timestamp", 1))

    print(f"Total closed trades: {len(trades)}")
    print(f"Equity snapshots: {len(snaps)}")

    daily: dict[str, dict] = defaultdict(
        lambda: {"pnl": 0.0, "wins": 0, "losses": 0, "trades": 0, "reasons": defaultdict(int)}
    )
    for t in trades:
        pnl = float(t.get("realized_pnl") or t.get("pnl_usd") or 0)
        ca = t.get("closed_at") or t.get("exit_time") or t.get("updated_at")
        if not ca:
            continue
        day = ca[:10] if isinstance(ca, str) else ca.strftime("%Y-%m-%d")
        daily[day]["pnl"] += pnl
        daily[day]["trades"] += 1
        if pnl >= 0:
            daily[day]["wins"] += 1
        else:
            daily[day]["losses"] += 1
        reason = t.get("exit_reason") or t.get("reason") or "unknown"
        daily[day]["reasons"][reason] += 1

    daily_eq: dict[str, list[float]] = defaultdict(list)
    for s in snaps:
        ts = s.get("timestamp")
        eq = s.get("equity") or s.get("total_equity")
        if ts is None or eq is None:
            continue
        day = ts[:10] if isinstance(ts, str) else ts.strftime("%Y-%m-%d")
        daily_eq[day].append(float(eq))

    print("\n=== DAY BY DAY (closed trades) ===")
    green = red = flat = 0
    total_pnl = 0.0
    for day in sorted(daily.keys()):
        d = daily[day]
        pnl = d["pnl"]
        total_pnl += pnl
        if pnl > 0.01:
            green += 1
            tag = "GREEN"
        elif pnl < -0.01:
            red += 1
            tag = "RED"
        else:
            flat += 1
            tag = "FLAT"
        top_reasons = ", ".join(
            f"{k}:{v}" for k, v in sorted(d["reasons"].items(), key=lambda x: -x[1])[:3]
        )
        eq_str = ""
        if daily_eq.get(day):
            eq_str = f" | equity {daily_eq[day][0]:.2f}->{daily_eq[day][-1]:.2f}"
        print(
            f"{day} {tag:5} pnl=${pnl:+.2f} trades={d['trades']} "
            f"W/L={d['wins']}/{d['losses']} | {top_reasons}{eq_str}"
        )

    print(f"\nSUMMARY: {len(daily)} days with closes")
    print(f"  GREEN days: {green}")
    print(f"  RED days:   {red}")
    print(f"  FLAT days:  {flat}")
    print(f"  Total realized PnL: ${total_pnl:+.2f}")
    if green + red > 0:
        print(f"  Green day rate: {100 * green / (green + red):.1f}%")

    all_reasons: dict[str, dict] = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    for t in trades:
        pnl = float(t.get("realized_pnl") or t.get("pnl_usd") or 0)
        r = t.get("exit_reason") or t.get("reason") or "unknown"
        all_reasons[r]["n"] += 1
        all_reasons[r]["pnl"] += pnl

    print("\n=== EXIT REASONS (all time) ===")
    for r, v in sorted(all_reasons.items(), key=lambda x: x[1]["pnl"]):
        print(f"  {r:32} n={v['n']:4} pnl=${v['pnl']:+.2f}")

    if snaps:
        fe = float(snaps[0].get("equity") or snaps[0].get("total_equity") or 0)
        le = float(snaps[-1].get("equity") or snaps[-1].get("total_equity") or 0)
        print(
            f"\nEquity snapshots: {snaps[0].get('timestamp')} ${fe:.2f} -> "
            f"{snaps[-1].get('timestamp')} ${le:.2f} (delta ${le - fe:+.2f})"
        )


if __name__ == "__main__":
    main()
