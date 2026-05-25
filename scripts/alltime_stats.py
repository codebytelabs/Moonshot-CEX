#!/usr/bin/env python3
"""All-time bot performance summary."""
import json
import urllib.request
import time
from datetime import datetime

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

total_pnl = sum(t.get("pnl_usd", 0) for t in unique)
wins = [t for t in unique if t.get("pnl_usd", 0) > 0]
losses = [t for t in unique if t.get("pnl_usd", 0) <= 0]

print("=== ALL TIME (from API, up to 500 trades) ===")
print(f"Total trades: {len(unique)}")
print(f"Wins: {len(wins)}, Losses: {len(losses)}")
if unique:
    print(f"Win rate: {len(wins)/len(unique)*100:.1f}%")
    print(f"Total PnL: ${total_pnl:.2f}")
    print(f"Avg PnL/trade: ${total_pnl/len(unique):.3f}")
if wins:
    avg_win = sum(t.get("pnl_usd", 0) for t in wins) / len(wins)
    print(f"Avg win: ${avg_win:.3f}")
if losses:
    avg_loss = sum(t.get("pnl_usd", 0) for t in losses) / len(losses)
    print(f"Avg loss: ${avg_loss:.3f}")

total_win = sum(t.get("pnl_usd", 0) for t in wins)
total_loss = abs(sum(t.get("pnl_usd", 0) for t in losses))
if total_loss > 0:
    print(f"Profit factor: {total_win / total_loss:.2f}")

if unique:
    print(f"Biggest win: ${max(t.get('pnl_usd', 0) for t in unique):.2f}")
    print(f"Biggest loss: ${min(t.get('pnl_usd', 0) for t in unique):.2f}")

try:
    sr = urllib.request.urlopen("http://localhost:8080/api/portfolio", timeout=10)
    sd = json.loads(sr.read())
    print(f"\nCurrent equity: ${sd.get('equity', 0):.2f}")
    print(f"Open positions: {len(sd.get('open_positions', []))}")
except Exception as e:
    print(f"Portfolio error: {e}")
