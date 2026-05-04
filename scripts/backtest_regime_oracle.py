from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.portfolio.regime_oracle import RegimeOracleV2
from src.research.warehouse import Warehouse


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Backtest RegimeOracleV2 labels from warehouse")
    parser.add_argument("--days", type=int, default=730)
    parser.add_argument("--step-hours", type=int, default=1)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    wh = Warehouse(Path("data/historical"))
    oracle = RegimeOracleV2()

    end_ts = int(pd.Timestamp.now(tz="UTC").timestamp())
    start_ts = end_ts - int(args.days) * 24 * 3600

    labels = oracle.backtest_labels(wh, start_ts=start_ts, end_ts=end_ts, step_hours=args.step_hours)
    reports_dir = Path("reports")
    reports_dir.mkdir(parents=True, exist_ok=True)

    labels_path = reports_dir / "regime_oracle_v2_labels.parquet"
    labels.to_parquet(labels_path, index=False)

    if labels.empty:
        summary = {"error": "no labels generated"}
        md = "# Regime Oracle V2 Report\n\nNo labels generated."
    else:
        dist = (labels["label"].value_counts(normalize=True) * 100).round(2).to_dict()
        changes = int((labels["label"] != labels["label"].shift(1)).sum())
        days = max((labels["ts"].max() - labels["ts"].min()) / 86400.0, 1.0)
        flap_rate = round(changes / days, 3)

        transition = pd.crosstab(labels["label"].shift(1).fillna("start"), labels["label"]).to_dict()

        summary = {
            "rows": int(len(labels)),
            "distribution_pct": dist,
            "regime_changes": changes,
            "flap_rate_per_day": flap_rate,
            "transition_matrix": transition,
        }
        md_lines = [
            "# Regime Oracle V2 Report",
            "",
            f"- Rows: {summary['rows']}",
            f"- Regime changes: {summary['regime_changes']}",
            f"- Flap rate/day: {summary['flap_rate_per_day']}",
            f"- Distribution: `{json.dumps(summary['distribution_pct'])}`",
            "",
            "## Transition Matrix",
            f"`{json.dumps(summary['transition_matrix'])}`",
        ]
        md = "\n".join(md_lines)

    md_path = reports_dir / "regime_oracle_v2.md"
    md_path.write_text(md, encoding="utf-8")

    print(json.dumps(summary, indent=2))
    print(f"Wrote: {labels_path}")
    print(f"Wrote: {md_path}")


if __name__ == "__main__":
    main()
