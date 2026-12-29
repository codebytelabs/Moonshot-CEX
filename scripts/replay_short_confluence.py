#!/usr/bin/env python3
"""
v9.14 Phase B — Replay filtered bear shorts from shadow log.

Reads data/shadow_shorts.jsonl (or embedded sample if missing), applies
promotion filters, simulates PnL from shadow fields, and reports pass/fail
vs promotion gates (n≥50, WR≥55%, PF≥1.2).

Usage:
  python scripts/replay_short_confluence.py
  python scripts/replay_short_confluence.py --json-out data/short_replay_result.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.config import Settings, get_settings

SHADOW_FILE = Path("data/shadow_shorts.jsonl")

# Minimal sample for local dry-run when VM4 archive is absent.
SAMPLE_RECORDS: list[dict] = [
    {
        "ts": 1718000000,
        "symbol": "SOL/USDT:USDT",
        "direction": "short",
        "regime": "bear",
        "posterior": 0.85,
        "ta_score": 72,
        "btc_score": 0.35,
        "entry": 140.0,
        "stop_loss": 143.5,
        "take_profit_1": 136.0,
        "pnl_pct": 2.86,
        "outcome": "tp1_hit",
        "confluence_score": 88,
    },
    {
        "ts": 1718003600,
        "symbol": "ETH/USDT:USDT",
        "direction": "short",
        "regime": "bear",
        "posterior": 0.82,
        "ta_score": 68,
        "btc_score": 0.40,
        "entry": 3400.0,
        "stop_loss": 3468.0,
        "take_profit_1": 3332.0,
        "pnl_pct": 2.0,
        "outcome": "tp1_hit",
        "confluence_score": 86,
    },
]


def load_records(path: Path) -> tuple[list[dict], bool]:
    """Return (records, used_sample)."""
    if path.exists():
        records: list[dict] = []
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        if records:
            return records, False
    return list(SAMPLE_RECORDS), True


def passes_replay_filter(rec: dict, cfg: Settings) -> bool:
    regime = str(rec.get("regime") or "").lower()
    posterior = float(rec.get("posterior") or 0.0)
    ta = float(rec.get("ta_score") or 0.0)
    btc = float(rec.get("btc_score") or 1.0)
    conf = float(rec.get("confluence_score") or rec.get("entry_confidence") or 0.0)

    if regime != "bear":
        return False
    if posterior < float(cfg.short_posterior_min):
        return False
    if btc > float(cfg.short_btc_max_score):
        return False
    if ta < 65:
        return False
    if conf > 0 and conf < float(cfg.short_confluence_full_min):
        return False
    return True


def simulate_pnl_pct(rec: dict) -> float:
    """Use recorded outcome when present; else estimate from SL/TP geometry."""
    if rec.get("pnl_pct") is not None:
        return float(rec["pnl_pct"])
    outcome = str(rec.get("outcome") or "")
    entry = float(rec.get("entry") or 0.0)
    sl = float(rec.get("stop_loss") or 0.0)
    tp1 = float(rec.get("take_profit_1") or 0.0)
    if entry <= 0:
        return 0.0
    if outcome == "stop_loss" and sl > 0:
        return (entry - sl) / entry * 100.0
    if outcome in ("tp1_hit", "tp2_hit") and tp1 > 0:
        return (entry - tp1) / entry * 100.0
    if outcome == "time_exit" and rec.get("exit_price"):
        exit_p = float(rec["exit_price"])
        return (entry - exit_p) / entry * 100.0
    if sl > entry and tp1 < entry:
        risk = abs(sl - entry)
        reward = abs(entry - tp1)
        return (reward - risk) / entry * 100.0 * 0.15
    return 0.0


def evaluate(records: list[dict], cfg: Settings) -> dict:
    filtered = [r for r in records if passes_replay_filter(r, cfg)]
    pnls = [simulate_pnl_pct(r) for r in filtered]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    n = len(pnls)
    wr = (len(wins) / n) if n else 0.0
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    pf = (gross_win / gross_loss) if gross_loss > 0 else (float("inf") if gross_win > 0 else 0.0)

    gates = {
        "min_n": int(cfg.short_promotion_min_n),
        "min_wr": float(cfg.short_promotion_min_wr),
        "min_pf": float(cfg.short_promotion_min_pf),
    }
    pass_n = n >= gates["min_n"]
    pass_wr = wr >= gates["min_wr"]
    pass_pf = pf >= gates["min_pf"]
    promoted = pass_n and pass_wr and pass_pf

    return {
        "phase_b_promoted": promoted,
        "gates": gates,
        "gate_results": {
            "n": {"value": n, "pass": pass_n},
            "win_rate": {"value": round(wr, 4), "pass": pass_wr},
            "profit_factor": {"value": round(pf, 4) if pf != float("inf") else None, "pass": pass_pf},
        },
        "total_records": len(records),
        "filtered_n": n,
        "wins": len(wins),
        "losses": len(losses),
        "total_pnl_pct": round(sum(pnls), 4),
        "avg_pnl_pct": round(sum(pnls) / n, 4) if n else 0.0,
        "recommendation": (
            "Enable SHORTS_LIVE_ENABLED=true on VM4"
            if promoted
            else "Keep SHORTS_LIVE_ENABLED=false — shadow replay gate not met"
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="v9.14 short confluence replay gate")
    parser.add_argument(
        "--shadow-file",
        type=Path,
        default=SHADOW_FILE,
        help="Path to shadow_shorts.jsonl",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="Write JSON result to this path",
    )
    args = parser.parse_args()
    cfg = get_settings()

    records, used_sample = load_records(args.shadow_file)
    result = evaluate(records, cfg)
    result["source"] = "sample" if used_sample else str(args.shadow_file)
    result["used_sample_data"] = used_sample

    print("=== v9.14 Short Confluence Replay ===")
    print(f"Source: {result['source']}")
    print(f"Total records: {result['total_records']}")
    print(f"Filtered (bear+post≥{cfg.short_posterior_min}+btc≤{cfg.short_btc_max_score}+ta≥65): {result['filtered_n']}")
    print(f"WR: {result['gate_results']['win_rate']['value']:.1%} (need ≥{cfg.short_promotion_min_wr:.0%})")
    pf_val = result["gate_results"]["profit_factor"]["value"]
    pf_str = f"{pf_val:.2f}" if pf_val is not None else "inf"
    print(f"PF: {pf_str} (need ≥{cfg.short_promotion_min_pf:.1f})")
    print(f"PASS: {result['phase_b_promoted']}")
    print(f"→ {result['recommendation']}")

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        with args.json_out.open("w", encoding="utf-8") as f:
            json.dump(result, f, indent=2)
        print(f"Wrote {args.json_out}")

    return 0 if result["phase_b_promoted"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
