#!/usr/bin/env python3
"""CLI to refresh the Moonshot-CEX v10 (Apex Crypto) parquet market-data warehouse."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import Sequence

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.apex.config import CARRY_UNIVERSE_20
from src.apex.market_data import ApexWarehouse, BinancePublicDataClient, normalize_symbol


def parse_symbols(raw: Sequence[str] | None) -> list[str]:
    """Parse space- and/or comma-separated symbols; default to CARRY_UNIVERSE_20."""
    if not raw:
        return list(CARRY_UNIVERSE_20)
    out: list[str] = []
    seen: set[str] = set()
    for token in raw:
        for part in token.split(","):
            stripped = part.strip()
            if not stripped:
                continue
            sym = normalize_symbol(stripped)
            if sym not in seen:
                seen.add(sym)
                out.append(sym)
    return out or list(CARRY_UNIVERSE_20)


def parse_csv_list(raw: str) -> list[str]:
    return [part.strip() for part in raw.split(",") if part.strip()]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Refresh Apex v10 Binance public REST parquet warehouse (no API keys required)."
    )
    parser.add_argument("--days", type=int, default=1825, help="History lookback in days (default: 1825).")
    parser.add_argument(
        "--symbols",
        nargs="*",
        default=None,
        help="Symbols (space or comma separated). Defaults to CARRY_UNIVERSE_20.",
    )
    parser.add_argument(
        "--intervals",
        type=str,
        default="1d,6h",
        help="Comma-separated futures kline intervals (default: 1d,6h).",
    )
    parser.add_argument(
        "--root",
        type=str,
        default="data/apex_warehouse",
        help="Warehouse root directory (default: data/apex_warehouse).",
    )
    parser.add_argument(
        "--incremental",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Fetch only bars newer than the last stored timestamp minus overlap (default: true).",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=4,
        help="Max concurrent Binance REST requests (default: 4).",
    )
    parser.add_argument(
        "--max-age-hours",
        type=float,
        default=26.0,
        help="Freshness threshold in hours for --check-fresh (default: 26.0).",
    )
    parser.add_argument(
        "--check-fresh",
        action="store_true",
        help="Only check warehouse freshness without fetching data.",
    )
    parser.add_argument(
        "--no-spot-1d",
        action="store_true",
        help="Skip spot 1d klines.",
    )
    parser.add_argument(
        "--no-funding",
        action="store_true",
        help="Skip 8h futures funding rate history.",
    )
    return parser


async def _run_refresh(args: argparse.Namespace, symbols: list[str]) -> dict:
    wh = ApexWarehouse(Path(args.root))
    intervals = parse_csv_list(args.intervals)
    async with BinancePublicDataClient(concurrency=int(args.concurrency)) as client:
        return await wh.refresh(
            client,
            symbols=symbols,
            days=int(args.days),
            incremental=bool(args.incremental),
            intervals=intervals,
            include_spot_1d=not args.no_spot_1d,
            include_funding=not args.no_funding,
        )


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    args = build_parser().parse_args(argv)
    symbols = parse_symbols(args.symbols)
    wh = ApexWarehouse(Path(args.root))

    if args.check_fresh:
        fresh = wh.is_fresh(max_age_hours=args.max_age_hours, symbols=symbols)
        print(json.dumps({"root": str(wh.root), "fresh": fresh, "symbols": len(symbols)}))
        return 0 if fresh else 1

    report = asyncio.run(_run_refresh(args, symbols))
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] > 0 or report["symbols"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
