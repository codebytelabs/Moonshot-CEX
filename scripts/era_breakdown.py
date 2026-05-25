#!/usr/bin/env python3
"""Correct era breakdown with proper timestamps."""
import json
import urllib.request
import time
from datetime import datetime, timezone
from collections import defaultdict

r = urllib.request.urlopen("http://localhost:8080/api/trades?limit=500", timeout=30)
raw = json.loads(r.read())
trades = raw.get("trades", raw) if isinstance(raw, dict) else raw

closed = [t for t in trades if t.get("status") == "closed"]
seen = set()
unique = []
for t in closed:
    if t["id"] not in seen:
        seen.add(t["id"])
        unique.append(t)

unique.sort(key=lambda x: x.get("closed_at", 0))

# Correct cutoffs
v94_ts = 1779450480  # May 22 11:48 UTC
v93_ts = 1779341400  # May 21 05:30 UTC
v92_ts = 1779148800  # May 19 00:00 UTC

def era_stats(era_trades, label):
    if not era_trades:
        print(f"\n{label}: 0 trades")
        return
    pnl = sum(t.get("pnl_usd", 0) for t in era_trades)
    wins = [t for t in era_trades if t.get("pnl_usd", 0) > 0]
    losses = [t for t in era_trades if t.get("pnl_usd", 0) <= 0]
    wr = len(wins) / len(era_trades) * 100
    avg_win = sum(t.get("pnl_usd", 0) for t in wins) / max(1, len(wins))
    avg_loss = sum(t.get("pnl_usd", 0) for t in losses) / max(1, len(losses))
    tw = sum(t.get("pnl_usd", 0) for t in wins)
    tl = abs(sum(t.get("pnl_usd", 0) for t in losses))
    pf = tw / max(0.01, tl)
    print(f"\n{label}")
    print(f"  Trades: {len(era_trades)} | Wins: {len(wins)} | Losses: {len(losses)}")
    print(f"  Win rate: {wr:.1f}% | Profit factor: {pf:.2f}")
    print(f"  PnL: ${pnl:.2f}")
    print(f"  Avg win: ${avg_win:.3f} | Avg loss: ${avg_loss:.3f}")
    first_dt = datetime.fromtimestamp(era_trades[0].get("closed_at", 0), tz=timezone.utc).strftime("%m-%d %H:%M")
    last_dt = datetime.fromtimestamp(era_trades[-1].get("closed_at", 0), tz=timezone.utc).strftime("%m-%d %H:%M")
    print(f"  Period: {first_dt} to {last_dt} UTC")

pre_v92 = [t for t in unique if t.get("closed_at", 0) < v92_ts]
v92_era = [t for t in unique if v92_ts <= t.get("closed_at", 0) < v93_ts]
v93_era = [t for t in unique if v93_ts <= t.get("closed_at", 0) < v94_ts]
v94_era = [t for t in unique if t.get("closed_at", 0) >= v94_ts]

era_stats(pre_v92, "=== PRE-v9.2 (before May 19) ===")
era_stats(v92_era, "=== v9.2 ERA (May 19 - May 21 05:30 UTC) ===")
era_stats(v93_era, "=== v9.3 ERA (May 21 05:30 - May 22 11:48 UTC) ===")
era_stats(v94_era, "=== v9.4 ERA (May 22 11:48 UTC - now) ===")

# v9.4: did any trades OPEN after deploy?
print("\n=== v9.4 POST-DEPLOY ENTRIES ===")
all_trades = [t for t in trades if t.get("opened_at", 0) >= v94_ts]
seen2 = set()
v94_opened = []
for t in all_trades:
    if t["id"] not in seen2:
        seen2.add(t["id"])
        v94_opened.append(t)

print(f"  Trades opened after v9.4 deploy: {len(v94_opened)}")
for t in v94_opened:
    sym = t.get("symbol", "?")
    status = t.get("status", "?")
    regime = t.get("regime", "?")
    bb = t.get("bigbrother_mode", "?")
    pnl = t.get("pnl_usd", 0)
    opened = datetime.fromtimestamp(t.get("opened_at", 0), tz=timezone.utc).strftime("%m-%d %H:%M")
    print(f"    {opened} | {sym:20s} | {status:8s} | {regime}/{bb} | PnL ${pnl:+.2f}")

# Daily P&L
print("\n=== DAILY P&L ===")
days = defaultdict(lambda: {"count": 0, "pnl": 0.0, "wins": 0, "fees": 0.0})
for t in unique:
    dt = datetime.fromtimestamp(t.get("closed_at", 0), tz=timezone.utc).strftime("%Y-%m-%d")
    days[dt]["count"] += 1
    days[dt]["pnl"] += t.get("pnl_usd", 0)
    days[dt]["fees"] += t.get("total_fees_usd", 0)
    if t.get("pnl_usd", 0) > 0:
        days[dt]["wins"] += 1

sorted_days = sorted(days.keys())[-10:]
cumulative = 0
for dt in sorted_days:
    d = days[dt]
    wr = d["wins"] / max(1, d["count"]) * 100
    cumulative += d["pnl"]
    print(f"  {dt}: {d['count']:3d} trades | PnL ${d['pnl']:+8.2f} | Fees ${d['fees']:5.2f} | WR {wr:.0f}% | Cum ${cumulative:+.2f}")
