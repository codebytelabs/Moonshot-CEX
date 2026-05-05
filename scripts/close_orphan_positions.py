#!/usr/bin/env python3
"""Close any existing orphan positions in MongoDB to prevent future ghost trades.

Orphan positions (setup_type = synced_holding or exchange_holding) were created
by the old OrphanSweep which adopted exchange positions the bot didn't open.
Their entry_price is synthetic (market price at adoption, not user's actual entry).
When these positions eventually close (stop-loss, force-ghost, etc.) they produce
phantom PnL against the stale entry, inflating losses.

This script:
  1. Finds all OPEN positions with setup_type in (synced_holding, exchange_holding)
  2. DRY-RUN: lists them with their stale entry prices
  3. --apply: marks them closed with pnl_usd=0 (truth: we don't know the real PnL)

Usage:
  python scripts/close_orphan_positions.py             # dry run
  python scripts/close_orphan_positions.py --apply     # execute
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from typing import Any

try:
    from pymongo import MongoClient
except ImportError:
    print("ERROR: pymongo is required. pip install pymongo")
    sys.exit(1)


ORPHAN_FILTER: dict[str, Any] = {
    "status": "open",
    "setup_type": {"$in": ["synced_holding", "exchange_holding"]},
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mongo-url",
        default=os.environ.get("MONGO_URL", "mongodb://localhost:27017"),
        help="MongoDB connection URL",
    )
    parser.add_argument(
        "--db",
        default=os.environ.get("DB_NAME", "apex_swarm"),
        help="Database name",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually close the orphan positions. Default is dry-run.",
    )
    args = parser.parse_args()

    client = MongoClient(args.mongo_url)
    db = client[args.db]
    positions = db["positions"]

    orphans = list(positions.find(ORPHAN_FILTER))

    if not orphans:
        print("No open orphan positions found. DB is clean.")
        return 0

    print(f"Found {len(orphans)} open orphan positions:")
    for p in orphans:
        sym = p.get("symbol", "?")
        entry = float(p.get("entry_price", 0) or 0)
        amt = float(p.get("amount", 0) or 0)
        setup = p.get("setup_type", "?")
        opened = p.get("opened_at", 0)
        age_h = (time.time() - opened) / 3600 if opened else 0
        print(
            f"  {sym:<30} entry=${entry:>10.4f}  amt={amt:>12.4f}  "
            f"setup={setup:<18}  age={age_h:.1f}h"
        )

    if not args.apply:
        print("\n[DRY RUN] No changes made. Re-run with --apply to close these.")
        print("  Note: this only updates the bot's DB — the actual exchange position")
        print("  is NOT touched. Close positions manually via Binance UI if needed.")
        return 0

    print("\nApplying closes (setting status=closed, pnl_usd=0, close_reason=orphan_cleanup)...")
    now_ts = int(time.time())
    result = positions.update_many(
        ORPHAN_FILTER,
        {
            "$set": {
                "status": "closed",
                "closed_at": now_ts,
                "close_reason": "orphan_cleanup",
                "pnl_usd": 0.0,
                "pnl_pct": 0.0,
                "exit_price": 0.0,
            }
        },
    )
    print(f"Closed {result.modified_count} orphan positions.")
    print("\n⚠️  IMPORTANT: This only updated the bot's database.")
    print("   The actual positions on the exchange are UNTOUCHED.")
    print("   If you want to close them on the exchange, do so manually via Binance UI.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
