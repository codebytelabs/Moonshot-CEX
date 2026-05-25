#!/usr/bin/env python3
"""Check v9.4 post-deployment performance."""
import json
import urllib.request
import time
from datetime import datetime
from collections import defaultdict

# Current state
try:
    pr = urllib.request.urlopen("http://localhost:8080/api/portfolio", timeout=10)
    pd = json.loads(pr.read())
    equity = pd.get("equity", 0)
    positions = pd.get("open_positions", [])
    print("=== CURRENT STATE ===")
    print(f"  Equity: ${equity:,.2f}")
    print(f"  Open positions: {len(positions)}")
    for pos in positions:
        sym = pos.get("symbol", "?")
        side = pos.get("side", "?")
        pnl = pos.get("pnl_usd", 0)
        entry = pos.get("entry_price", 0)
        print(f"    {sym} | {side} | PnL: ${pnl:.2f} | entry: {entry:.4f}")
except Exception as e:
    print(f"Portfolio API error: {e}")

# All trades
r = urllib.request.urlopen("http://localhost:8080/api/trades?limit=200", timeout=30)
raw = json.loads(r.read())
trades = raw.get("trades", raw) if isinstance(raw, dict) else raw

# v9.4 cutoff: May 22 ~19:48 UTC+8 = 11:48 UTC
v94_cutoff = 1747914504
v94_trades = [t for t in trades if t.get("status") == "closed" and t.get("closed_at", 0) > v94_cutoff]

# Deduplicate
seen = set()
unique_v94 = []
for t in v94_trades:
    if t["id"] not in seen:
        seen.add(t["id"])
        unique_v94.append(t)

print(f"\n=== v9.4 TRADES (since deployment ~May 22 19:48 SGT) ===")
print(f"  Total: {len(unique_v94)}")
if unique_v94:
    pnl = sum(t.get("pnl_usd", 0) for t in unique_v94)
    wins = [t for t in unique_v94 if t.get("pnl_usd", 0) > 0]
    losses = [t for t in unique_v94 if t.get("pnl_usd", 0) <= 0]
    print(f"  Wins: {len(wins)}, Losses: {len(losses)}")
    print(f"  Win rate: {len(wins)/len(unique_v94)*100:.1f}%")
    print(f"  PnL: ${pnl:.2f}")
    print()
    for t in sorted(unique_v94, key=lambda x: x.get("closed_at", 0)):
        dt_str = datetime.utcfromtimestamp(t.get("closed_at", 0)).strftime("%m-%d %H:%M UTC")
        sym = t.get("symbol", "?")
        cr = t.get("close_reason", "?")
        p = t.get("pnl_usd", 0)
        rg = t.get("regime", "?")
        bb = t.get("bigbrother_mode", "?")
        print(f"    {dt_str} | {sym:20s} | {cr:35s} | PnL ${p:+.2f} | {rg}/{bb}")
else:
    print("  No trades closed since v9.4 deployment.")

# v9.4 block check
print(f"\n=== v9.4 VOLATILE+CHOPPY BLOCK CHECK ===")
choppy_volatile = [t for t in unique_v94 if t.get("regime") == "choppy" and t.get("bigbrother_mode") == "volatile"]
print(f"  Choppy+Volatile trades post-v9.4: {len(choppy_volatile)} (should be 0)")
if choppy_volatile:
    for t in choppy_volatile:
        print(f"    LEAKED: {t.get('symbol')} at {t.get('closed_at')}")

# Check recent log for blocks
print(f"\n=== RECENT LOG ENTRIES (v9.4 blocks + regime) ===")
import subprocess
try:
    result = subprocess.run(
        ["grep", "-E", "(volatile.*choppy|choppy.*volatile|BLOCK|regime=|bigbrother_mode=)", 
         "/home/ubuntu/moonshot-cex/logs/bot.log"],
        capture_output=True, text=True, timeout=10
    )
    lines = result.stdout.strip().split("\n")[-20:]
    for line in lines:
        if line.strip():
            print(f"  {line.strip()[:150]}")
except Exception as e:
    print(f"  Log grep error: {e}")

# Last 24h breakdown
cutoff_24h = time.time() - 86400
last24 = [t for t in trades if t.get("status") == "closed" and t.get("closed_at", 0) > cutoff_24h]
seen24 = set()
unique_24h = []
for t in last24:
    if t["id"] not in seen24:
        seen24.add(t["id"])
        unique_24h.append(t)

print(f"\n=== LAST 24 HOURS ===")
print(f"  Total trades: {len(unique_24h)}")
if unique_24h:
    pnl24 = sum(t.get("pnl_usd", 0) for t in unique_24h)
    wins24 = [t for t in unique_24h if t.get("pnl_usd", 0) > 0]
    print(f"  Wins: {len(wins24)}, Losses: {len(unique_24h) - len(wins24)}")
    print(f"  Win rate: {len(wins24)/len(unique_24h)*100:.1f}%")
    print(f"  PnL: ${pnl24:.2f}")
