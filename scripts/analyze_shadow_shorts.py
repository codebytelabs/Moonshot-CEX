"""
analyze_shadow_shorts.py — Post-hoc analysis of shadow short signals.

For each entry in data/shadow_shorts.jsonl, fetch 5m OHLCV from the exchange
covering the signal timestamp + max_hold_minutes, then simulate the trade:
  - Did the stop_loss get hit first?
  - Did take_profit_1 get hit first?
  - Did the position time out?

Outputs aggregate statistics (WR, total hypothetical PnL, profit factor) and
per-trade breakdown.

Usage:
  python scripts/analyze_shadow_shorts.py            # use defaults
  python scripts/analyze_shadow_shorts.py --since 7  # last 7 days only
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

# Allow running as a script from project root
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    import ccxt.async_support as ccxt
except ImportError:
    print("ERROR: ccxt not installed in current environment")
    sys.exit(1)


SHADOW_FILE = Path("data/shadow_shorts.jsonl")


def _load_records(since_ts: int) -> list[dict]:
    if not SHADOW_FILE.exists():
        print(f"No shadow log found at {SHADOW_FILE}")
        return []
    records = []
    with SHADOW_FILE.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                if rec.get("ts", 0) >= since_ts:
                    records.append(rec)
            except json.JSONDecodeError:
                continue
    return records


async def _simulate_trade(exchange, rec: dict) -> dict:
    """Fetch 5m OHLCV from rec.ts to rec.ts + max_hold and simulate the short."""
    symbol = rec["symbol"]
    entry = float(rec["entry"])
    sl = float(rec["stop_loss"])
    tp1 = float(rec["take_profit_1"])
    tp2 = float(rec.get("take_profit_2") or tp1 * 0.985)
    max_hold = int(rec.get("max_hold_minutes", 90))
    ts_ms = int(rec["ts"]) * 1000

    try:
        candles = await exchange.fetch_ohlcv(
            symbol, timeframe="5m", since=ts_ms, limit=max(20, max_hold // 5 + 4)
        )
    except Exception as e:
        return {**rec, "outcome": "fetch_error", "error": str(e), "pnl_pct": 0.0}

    if not candles:
        return {**rec, "outcome": "no_data", "pnl_pct": 0.0}

    # Walk forward through 5m candles up to max_hold minutes
    end_ts_ms = ts_ms + max_hold * 60_000
    last_close = entry
    for ts_c, o, h, l, c, v in candles:
        if ts_c > end_ts_ms:
            break
        last_close = c
        # For a short: SL hit if HIGH >= sl, TP hit if LOW <= tp1
        if h >= sl:
            pnl_pct = (entry - sl) / entry * 100  # negative for shorts that get stopped
            return {**rec, "outcome": "stop_loss", "pnl_pct": pnl_pct, "exit_ts": ts_c // 1000}
        if l <= tp1:
            pnl_pct = (entry - tp1) / entry * 100  # positive for shorts that hit tp1
            return {**rec, "outcome": "tp1_hit", "pnl_pct": pnl_pct, "exit_ts": ts_c // 1000}

    # Time exit
    pnl_pct = (entry - last_close) / entry * 100
    return {**rec, "outcome": "time_exit", "pnl_pct": pnl_pct, "exit_ts": end_ts_ms // 1000}


async def main(since_days: int):
    cutoff_ts = int(datetime.now(tz=timezone.utc).timestamp()) - since_days * 86400
    records = _load_records(cutoff_ts)
    if not records:
        print(f"No shadow records since {since_days}d ago.")
        return

    print(f"Analyzing {len(records)} shadow short signals (last {since_days}d)...")

    exchange = ccxt.binance({
        "options": {"defaultType": "future"},
        "enableRateLimit": True,
    })
    try:
        results = await asyncio.gather(*[_simulate_trade(exchange, r) for r in records])
    finally:
        await exchange.close()

    # Aggregate
    pnls = [r["pnl_pct"] for r in results if r.get("outcome") not in ("fetch_error", "no_data")]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]

    print("\n=== SHADOW SHORT ANALYSIS ===")
    print(f"Total signals: {len(records)}")
    print(f"Simulated   : {len(pnls)}")
    if pnls:
        wr = len(wins) / len(pnls) * 100
        avg_w = sum(wins) / max(1, len(wins))
        avg_l = sum(losses) / max(1, len(losses))
        pf = sum(wins) / abs(sum(losses)) if losses else float("inf")
        print(f"WR          : {wr:.1f}%")
        print(f"Avg win     : +{avg_w:.2f}%")
        print(f"Avg loss    : {avg_l:.2f}%")
        print(f"Total PnL%  : {sum(pnls):+.2f}%")
        print(f"Profit factor: {pf:.2f}")

    # By outcome
    by_outcome = defaultdict(list)
    for r in results:
        by_outcome[r.get("outcome", "unknown")].append(r.get("pnl_pct", 0))
    print("\nBy outcome:")
    for k, v in sorted(by_outcome.items(), key=lambda x: -sum(x[1])):
        print(f"  {k:15s} n={len(v):3d} total={sum(v):+7.2f}% avg={sum(v)/max(1,len(v)):+5.2f}%")

    # By regime
    by_regime = defaultdict(list)
    for r in results:
        by_regime[r.get("regime", "unknown")].append(r.get("pnl_pct", 0))
    print("\nBy regime:")
    for k, v in sorted(by_regime.items(), key=lambda x: -sum(x[1])):
        print(f"  {k:12s} n={len(v):3d} total={sum(v):+7.2f}% avg={sum(v)/max(1,len(v)):+5.2f}%")

    # Top winners & losers
    sorted_r = sorted(results, key=lambda x: x.get("pnl_pct", 0))
    print("\nWorst 5:")
    for r in sorted_r[:5]:
        ts_str = datetime.fromtimestamp(r["ts"], tz=timezone.utc).strftime("%m-%d %H:%M")
        print(f"  {ts_str} {r['symbol']:22s} pnl={r['pnl_pct']:+.2f}% {r.get('outcome','?'):12s} regime={r.get('regime','?')}")
    print("\nBest 5:")
    for r in sorted_r[-5:]:
        ts_str = datetime.fromtimestamp(r["ts"], tz=timezone.utc).strftime("%m-%d %H:%M")
        print(f"  {ts_str} {r['symbol']:22s} pnl={r['pnl_pct']:+.2f}% {r.get('outcome','?'):12s} regime={r.get('regime','?')}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", type=int, default=14, help="days back to analyze (default 14)")
    args = ap.parse_args()
    asyncio.run(main(args.since))
