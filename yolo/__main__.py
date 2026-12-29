"""CLI: python -m yolo run | maintain | basket | show."""

from __future__ import annotations

import argparse
import json
import sys

from loguru import logger

from yolo.config import YoloConfig
from yolo.pipeline import maintain_forever, print_basket, run_once
from yolo.store import YoloStore


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="yolo", description="MoonShotCEX-YOLO portfolio engine")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("run", help="Single autonomous cycle: ingest→gate→score→basket→PM")
    sub.add_parser("maintain", help="Loop forever on YOLO_LOOP_HOURS cadence")
    sub.add_parser("basket", help="Print latest saved basket")
    sub.add_parser("portfolio", help="Print latest PM snapshot (holdings + actions)")
    show = sub.add_parser("show", help="Show latest run summary from DB")
    show.add_argument("--coin", default="", help="Optional coin_id score history")

    args = p.parse_args(argv)
    cfg = YoloConfig()

    if args.cmd == "run":
        out = run_once(cfg)
        print(json.dumps(out.get("pm") or out["basket"], indent=2))
        print(json.dumps(out["summary"], indent=2), file=sys.stderr)
        return 0
    if args.cmd == "maintain":
        maintain_forever(cfg)
        return 0
    if args.cmd == "basket":
        b = YoloStore(cfg.db_path).latest_basket()
        if not b:
            logger.error("No basket yet — run: python -m yolo run")
            return 1
        print_basket(b)
        return 0
    if args.cmd == "portfolio":
        from yolo.ledger import Ledger

        snap = Ledger(cfg.db_path).latest_snapshot()
        if not snap:
            logger.error("No PM snapshot — run: python -m yolo run")
            return 1
        print(json.dumps(snap, indent=2))
        return 0
    if args.cmd == "show":
        store = YoloStore(cfg.db_path)
        if args.coin:
            print(json.dumps(store.score_history(args.coin), indent=2))
        else:
            b = store.latest_basket()
            print(json.dumps(b or {"error": "empty"}, indent=2))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
