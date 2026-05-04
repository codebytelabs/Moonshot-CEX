from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.research.ingest_binance import ingest_top_n
from src.research.warehouse import Warehouse


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Refresh historical OHLCV + funding warehouse from Binance futures"
    )
    parser.add_argument("--days", type=int, default=730)
    parser.add_argument("--top", type=int, default=30)
    parser.add_argument("--concurrency", type=int, default=4)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    wh = Warehouse(Path("data/historical"))

    results = asyncio.run(
        ingest_top_n(
            wh,
            top_n=int(args.top),
            days=int(args.days),
            concurrency=int(args.concurrency),
        )
    )

    report = {
        "days": int(args.days),
        "top": int(args.top),
        "concurrency": int(args.concurrency),
        "symbols": len(results),
        "ok": sum(1 for r in results if r.get("ok")),
        "failed": sum(1 for r in results if not r.get("ok")),
        "results": results,
    }
    print(json.dumps(report, indent=2))

    issues = []
    for kind in ("ohlcv", "funding"):
        for symbol in wh.list_symbols(kind):
            check = wh.integrity_check(symbol, kind)
            if not check.get("ok"):
                issues.append(check)

    if issues:
        print("\nIntegrity issues detected:")
        print(json.dumps(issues, indent=2))
    else:
        print("\nIntegrity checks passed for all discovered symbols.")


if __name__ == "__main__":
    main()
