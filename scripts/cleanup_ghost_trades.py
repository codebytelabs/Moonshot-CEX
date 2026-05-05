#!/usr/bin/env python3
"""Cleanup phantom ghost trades from MongoDB analytics.

Background:
The OrphanSweep used to adopt exchange positions the bot didn't open as
`synced_holding`. When the bot couldn't reconcile them with the exchange,
it force-ghost-closed them, recording PnL = (current_price - entry_price)
against a STALE entry price. This produced phantom $-2249 losses on DEGEN
(10 trades = $-22,490 of accounting noise).

Symptom: lifetime PnL appears -$18,160 but real bot is +9%/day.

This script identifies and (with --apply) removes those phantom trades from
the `trades` collection so analytics dashboards show truth.

Detection criteria (all must match):
  1. close_reason ends with "_force_ghost"  (force-ghost path — bot couldn't
     reconcile with exchange, so this trade is by definition not a real bot trade)
  2. setup_type in ("synced_holding", "exchange_holding")  (was an adopted orphan)
  3. abs(pnl_usd) > 100  (only target the high-magnitude phantom losses;
     skip small ones that may be real exit-failure cases)

Default mode: DRY RUN. Pass --apply to actually delete.

Usage (local mongo):
  python scripts/cleanup_ghost_trades.py
  python scripts/cleanup_ghost_trades.py --apply

Usage (VM3):
  ssh -i ~/codebyte7awsRSApem.pem ubuntu@<vm3> \
    'docker exec -i moonshot-mongo mongosh apex_swarm --quiet' \
    < scripts/cleanup_ghost_trades.py.mongoshim.js
  (or scp this file + run it remotely with python3)
"""
from __future__ import annotations

import argparse
import os
import sys
from typing import Any

try:
    from pymongo import MongoClient
except ImportError:
    print("ERROR: pymongo is required. pip install pymongo")
    sys.exit(1)


GHOST_FILTER: dict[str, Any] = {
    "$and": [
        {"close_reason": {"$regex": "_force_ghost$"}},
        {"setup_type": {"$in": ["synced_holding", "exchange_holding"]}},
        {"$or": [{"pnl_usd": {"$gt": 100}}, {"pnl_usd": {"$lt": -100}}]},
    ]
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mongo-url",
        default=os.environ.get("MONGO_URL", "mongodb://localhost:27017"),
        help="MongoDB connection URL (default: $MONGO_URL or localhost)",
    )
    parser.add_argument(
        "--db",
        default=os.environ.get("DB_NAME", "apex_swarm"),
        help="Database name (default: $DB_NAME or apex_swarm)",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually delete the phantom trades. Default is dry-run.",
    )
    args = parser.parse_args()

    client = MongoClient(args.mongo_url)
    db = client[args.db]
    trades = db["trades"]

    matches = list(trades.find(GHOST_FILTER, {"_id": 1, "symbol": 1, "pnl_usd": 1, "pnl_pct": 1, "close_reason": 1}))

    if not matches:
        print("No phantom ghost trades found. Nothing to clean.")
        return 0

    total_phantom_pnl = sum(float(t.get("pnl_usd", 0)) for t in matches)
    print(f"Found {len(matches)} phantom ghost trades:")
    for t in matches:
        sym = t.get("symbol", "?")
        pnl = float(t.get("pnl_usd", 0))
        pct = float(t.get("pnl_pct", 0))
        rsn = t.get("close_reason", "?")
        print(f"  {sym:<25} pnl=${pnl:>+10.2f}  pct={pct:>+9.1f}%  reason={rsn}")
    print(f"\nTotal phantom PnL: ${total_phantom_pnl:+.2f}")
    print(f"  (Removing these will REDUCE recorded losses by ${-total_phantom_pnl:+.2f})")

    if not args.apply:
        print("\n[DRY RUN] No changes made. Re-run with --apply to delete.")
        return 0

    print("\nApplying deletes...")
    result = trades.delete_many(GHOST_FILTER)
    print(f"Deleted {result.deleted_count} documents from {args.db}.trades.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
