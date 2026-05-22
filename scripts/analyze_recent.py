#!/usr/bin/env python3
"""Analyze recent bot trades for the last 3 days."""
import json
import urllib.request
import time
from datetime import datetime
from collections import defaultdict

r = urllib.request.urlopen("http://localhost:8080/api/trades?limit=200", timeout=30)
raw = json.loads(r.read())
trades = raw.get("trades", raw) if isinstance(raw, dict) else raw

cutoff = time.time() - (3 * 86400)
closed = [t for t in trades if t.get("status") == "closed" and t.get("closed_at", 0) > cutoff]

# Deduplicate
seen = set()
unique = []
for t in closed:
    if t["id"] not in seen:
        seen.add(t["id"])
        unique.append(t)

# Summary
total_pnl = sum(t.get("pnl_usd", 0) for t in unique)
total_fees = sum(t.get("total_fees_usd", 0) for t in unique)
wins = [t for t in unique if t.get("pnl_usd", 0) > 0]
losses = [t for t in unique if t.get("pnl_usd", 0) <= 0]

print("=== LAST 3 DAYS ===")
print(f"Total trades: {len(unique)}")
print(f"Wins: {len(wins)}, Losses: {len(losses)}")
if unique:
    print(f"Win rate: {len(wins)/len(unique)*100:.1f}%")
print(f"Total PnL: ${total_pnl:.2f}")
print(f"Total Fees: ${total_fees:.2f}")
print(f"Net PnL (after fees): ${total_pnl - total_fees:.2f}")
if unique:
    print(f"Avg PnL/trade: ${total_pnl/len(unique):.3f}")
if wins:
    print(f"Avg win: ${sum(t['pnl_usd'] for t in wins)/len(wins):.3f}")
if losses:
    print(f"Avg loss: ${sum(t['pnl_usd'] for t in losses)/len(losses):.3f}")

# Per-regime
regimes = defaultdict(lambda: {"count": 0, "pnl": 0.0, "wins": 0})
for t in unique:
    rg = t.get("regime", "unknown")
    regimes[rg]["count"] += 1
    regimes[rg]["pnl"] += t.get("pnl_usd", 0)
    if t.get("pnl_usd", 0) > 0:
        regimes[rg]["wins"] += 1

print("\n=== PER-REGIME ===")
for rg in sorted(regimes.keys()):
    d = regimes[rg]
    wr = d["wins"] / max(1, d["count"]) * 100
    print(f"  {rg:12s}: {d['count']:3d} trades | PnL ${d['pnl']:+.2f} | WR {wr:.0f}%")

# Per exit reason
reasons = defaultdict(lambda: {"count": 0, "pnl": 0.0})
for t in unique:
    cr = t.get("close_reason", "unknown")
    reasons[cr]["count"] += 1
    reasons[cr]["pnl"] += t.get("pnl_usd", 0)

print("\n=== PER EXIT REASON ===")
for cr in sorted(reasons.keys(), key=lambda x: reasons[x]["count"], reverse=True):
    d = reasons[cr]
    print(f"  {cr:40s}: {d['count']:3d} trades | PnL ${d['pnl']:+.2f}")

# Per-day
days = defaultdict(lambda: {"count": 0, "pnl": 0.0, "fees": 0.0, "wins": 0})
for t in unique:
    dt = datetime.utcfromtimestamp(t.get("closed_at", 0)).strftime("%Y-%m-%d")
    days[dt]["count"] += 1
    days[dt]["pnl"] += t.get("pnl_usd", 0)
    days[dt]["fees"] += t.get("total_fees_usd", 0)
    if t.get("pnl_usd", 0) > 0:
        days[dt]["wins"] += 1

print("\n=== PER-DAY ===")
for dt in sorted(days.keys()):
    d = days[dt]
    wr = d["wins"] / max(1, d["count"]) * 100
    print(f"  {dt}: {d['count']:3d} trades | PnL ${d['pnl']:+.2f} | Fees ${d['fees']:.2f} | WR {wr:.0f}%")

# Hold time
hold_times = [t.get("hold_time_hours", 0) for t in unique]
if hold_times:
    print(f"\n=== HOLD TIME ===")
    print(f"  Avg: {sum(hold_times)/len(hold_times):.2f}h")
    print(f"  Min: {min(hold_times):.2f}h")
    print(f"  Max: {max(hold_times):.2f}h")

# Faded winners
faded = [
    t for t in unique
    if t.get("pnl_usd", 0) < 0
    and t.get("highest_price", 0) > t.get("entry_price", 0) * 1.002
]
print(f"\n=== FADED WINNERS (peaked >0.2% then lost) ===")
print(f"  Count: {len(faded)} out of {len(losses)} losses")
for t in faded:
    peak_pct = (t["highest_price"] - t["entry_price"]) / t["entry_price"] * 100
    print(f"  {t['symbol']:20s} peaked +{peak_pct:.2f}% -> closed {t['pnl_pct']:+.2f}% ({t['close_reason']}) hold={t.get('hold_time_hours',0):.1f}h")

# Leverage and position sizing
print(f"\n=== POSITION SIZING ===")
sizes = [t.get("amount_usd", 0) for t in unique]
leverages = [t.get("leverage", 1) for t in unique]
if sizes:
    print(f"  Avg position size: ${sum(sizes)/len(sizes):.2f}")
    print(f"  Avg leverage: {sum(leverages)/len(leverages):.1f}x")

# Setup types
setups = defaultdict(lambda: {"count": 0, "pnl": 0.0, "wins": 0})
for t in unique:
    st = t.get("setup_type", "unknown")
    setups[st]["count"] += 1
    setups[st]["pnl"] += t.get("pnl_usd", 0)
    if t.get("pnl_usd", 0) > 0:
        setups[st]["wins"] += 1

print(f"\n=== PER SETUP TYPE ===")
for st in sorted(setups.keys(), key=lambda x: setups[x]["count"], reverse=True):
    d = setups[st]
    wr = d["wins"] / max(1, d["count"]) * 100
    print(f"  {st:35s}: {d['count']:3d} trades | PnL ${d['pnl']:+.2f} | WR {wr:.0f}%")

# BigBrother mode analysis
modes = defaultdict(lambda: {"count": 0, "pnl": 0.0, "wins": 0})
for t in unique:
    m = t.get("bigbrother_mode", "unknown")
    modes[m]["count"] += 1
    modes[m]["pnl"] += t.get("pnl_usd", 0)
    if t.get("pnl_usd", 0) > 0:
        modes[m]["wins"] += 1

print(f"\n=== PER BIGBROTHER MODE ===")
for m in sorted(modes.keys(), key=lambda x: modes[x]["count"], reverse=True):
    d = modes[m]
    wr = d["wins"] / max(1, d["count"]) * 100
    print(f"  {m:15s}: {d['count']:3d} trades | PnL ${d['pnl']:+.2f} | WR {wr:.0f}%")
