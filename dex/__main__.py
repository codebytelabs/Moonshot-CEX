"""CLI: python -m dex once|maintain|desk"""

from __future__ import annotations

import json
import sys

from loguru import logger

from dex.config import DexConfig
from dex.pipeline import maintain_forever, run_once
from dex.store import DexStore


def main(argv: list[str] | None = None) -> int:
    argv = list(argv or sys.argv[1:])
    cmd = (argv[0] if argv else "once").lower()
    cfg = DexConfig()
    if cmd == "maintain":
        maintain_forever(cfg)
        return 0
    if cmd == "desk":
        store = DexStore(cfg.db_path)
        rows = store.latest_desk(cfg.desk_top_n)
        print(json.dumps(rows, indent=2))
        return 0
    if cmd in ("once", "run"):
        out = run_once(cfg)
        print(json.dumps({k: out[k] for k in out if k != "gems"}, indent=2))
        print("--- gems ---")
        print(json.dumps(out.get("gems") or [], indent=2)[:4000])
        return 0
    logger.error(f"unknown cmd {cmd}; use once|maintain|desk")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
