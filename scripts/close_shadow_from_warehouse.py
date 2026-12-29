#!/usr/bin/env python3
"""Close open shadow JSONL rows from warehouse OHLCV (path-forward P0).

Usage:
  python scripts/close_shadow_from_warehouse.py
  python scripts/close_shadow_from_warehouse.py --path data/shadow_shorts.jsonl
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.shadow_logger import forward_mark_open_shadows


def main() -> int:
    p = argparse.ArgumentParser(description="Forward-mark open shadow records from warehouse OHLCV")
    p.add_argument("--path", default=None, help="Shadow JSONL path (default data/shadow_shorts.jsonl)")
    p.add_argument("--warehouse", default="data/warehouse/ohlcv", help="OHLCV parquet dir")
    p.add_argument("--notional", type=float, default=100.0, help="USD notional for pnl_usd")
    p.add_argument("--tf", default="1h", help="Warehouse timeframe suffix")
    args = p.parse_args()
    stats = forward_mark_open_shadows(
        path=Path(args.path) if args.path else None,
        warehouse_dir=Path(args.warehouse),
        notional_usd=args.notional,
        timeframe=args.tf,
    )
    print(stats)
    return 0 if stats.get("closed", 0) >= 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
