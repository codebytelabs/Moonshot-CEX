#!/usr/bin/env python3
"""Futures VM4 day-by-day audit from moonshotx.positions + nav_snapshots."""
from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path("/home/ubuntu/moonshot-cex")


def load_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for line in (ROOT / ".env").read_text().splitlines():
        line = line.strip()
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            env[k] = v.strip().strip("\"'")
    return env


def pnl_of(p: dict) -> float:
    return float(p.get("pnl_usd") or p.get("realized_pnl") or p.get("pnl") or 0)


def day_of(p: dict) -> str | None:
    ca = p.get("closed_at") or p.get("exit_time") or p.get("updated_at")
    if not ca:
        return None
    return ca[:10] if isinstance(ca, str) else ca.strftime("%Y-%m-%d")


def main() -> None:
    from pymongo import MongoClient

    env = load_env()
    db = MongoClient(env["MONGO_URL"])["moonshotx"]
    positions = list(db.positions.find())
    closed = [p for p in positions if p.get("status") == "closed"]
    futures = [p for p in closed if ":USDT" in str(p.get("symbol", ""))]

    print(f"Total position docs: {len(positions)}")
    print(f"Closed futures: {len(futures)}")

    daily: dict[str, dict] = defaultdict(
        lambda: {"pnl": 0.0, "n": 0, "w": 0, "l": 0, "reasons": defaultdict(int)}
    )
    for p in futures:
        pnl = pnl_of(p)
        day = day_of(p)
        if not day:
            continue
        daily[day]["pnl"] += pnl
        daily[day]["n"] += 1
        if pnl >= 0:
            daily[day]["w"] += 1
        else:
            daily[day]["l"] += 1
        daily[day]["reasons"][p.get("exit_reason") or "?"] += 1

    green = red = 0
    total = 0.0
    print("\n=== FUTURES DAY BY DAY ===")
    for day in sorted(daily):
        d = daily[day]
        p = d["pnl"]
        total += p
        tag = "GREEN" if p > 0.01 else ("RED" if p < -0.01 else "FLAT")
        if p > 0.01:
            green += 1
        elif p < -0.01:
            red += 1
        rs = ", ".join(f"{k}:{v}" for k, v in sorted(d["reasons"].items(), key=lambda x: -x[1])[:4])
        print(f"{day} {tag:5} ${p:+.2f}  n={d['n']} W/L={d['w']}/{d['l']} | {rs}")

    print(f"\nSUMMARY: {len(daily)} days | GREEN {green} RED {red} FLAT {len(daily)-green-red}")
    if green + red:
        print(f"  Green day rate: {100 * green / (green + red):.1f}%")
    print(f"  Total realized (futures closes): ${total:+.2f}")

    wins = [p for p in futures if pnl_of(p) >= 0]
    losses = [p for p in futures if pnl_of(p) < 0]
    if futures:
        print(f"\nFutures all-time: {len(futures)} trades, WR {100*len(wins)/len(futures):.1f}%")
        if wins:
            print(f"  avg win  ${sum(pnl_of(p) for p in wins)/len(wins):.2f}")
        if losses:
            print(f"  avg loss ${sum(pnl_of(p) for p in losses)/len(losses):.2f}")

    reasons: dict[str, dict] = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    for p in futures:
        r = p.get("exit_reason") or "?"
        reasons[r]["n"] += 1
        reasons[r]["pnl"] += pnl_of(p)
    print("\n=== FUTURES EXIT REASONS ===")
    for r, v in sorted(reasons.items(), key=lambda x: x[1]["pnl"]):
        print(f"  {r:32} n={v['n']:3} ${v['pnl']:+.2f}")

    nav = list(db.nav_snapshots.find().sort("timestamp", 1))
    print(f"\nNAV snapshots: {len(nav)}")
    if nav:
        fe = float(nav[0].get("equity") or nav[0].get("nav") or 0)
        le = float(nav[-1].get("equity") or nav[-1].get("nav") or 0)
        print(f"  first: {nav[0].get('timestamp')} ${fe:.2f}")
        print(f"  last:  {nav[-1].get('timestamp')} ${le:.2f} (delta ${le-fe:+.2f})")

    # Weekly rollup
    weekly: dict[str, float] = defaultdict(float)
    for day, d in daily.items():
        wk = day[:7]  # YYYY-MM
        weekly[wk] += d["pnl"]
    print("\n=== MONTHLY ROLLUP ===")
    for m in sorted(weekly):
        p = weekly[m]
        tag = "GREEN" if p > 0 else "RED"
        print(f"  {m} {tag} ${p:+.2f}")


if __name__ == "__main__":
    main()
