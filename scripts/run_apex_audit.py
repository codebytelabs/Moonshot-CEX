"""CLI to verify or rebuild `data/apex_v10_quant_audit.json`.

Usage:
    .venv/bin/python scripts/run_apex_audit.py --verify
    .venv/bin/python scripts/run_apex_audit.py --rebuild --warehouse-dir data/apex_warehouse
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.apex.backtest_engine import run_apex_walkforward  # noqa: E402
from src.apex.config import CORE_MAJORS, PROFILE_PRESETS  # noqa: E402
from src.apex.stats import (  # noqa: E402
    ANN_FACTOR_CRYPTO,
    circular_block_bootstrap_mc,
    summarize_performance,
)

DEFAULT_AUDIT_PATH = REPO_ROOT / "data" / "apex_v10_quant_audit.json"
DEFAULT_WAREHOUSE_DIR = REPO_ROOT / "data" / "apex_warehouse"

REQUIRED_TOP_KEYS = (
    "schema_version",
    "generated_at_utc",
    "dataset",
    "selected_champion",
    "selected_profile",
    "benchmarks",
    "champion_profiles_and_stability",
    "tournament_8_candidates",
    "tournament_ranked",
    "adversarial_black_swan_stress",
)

REQUIRED_METRIC_KEYS = (
    "cagr",
    "vol",
    "sharpe",
    "sortino",
    "calmar",
    "max_dd",
    "worst_day",
    "ann_turnover_pct",
    "psr",
    "dsr",
)

REQUIRED_MC_KEYS = (
    "p5_ret",
    "p50_ret",
    "p95_ret",
    "dd50",
    "dd95",
    "prob_pos",
)

REQUIRED_MARKOV_KEYS = (
    "p5",
    "p25",
    "p50",
    "p75",
    "p95",
    "dd50",
    "dd95",
    "dd99",
    "prob_pos",
    "prob_ruin_25",
)


def _is_finite_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _check_metrics(block: Any, path: str, errors: list[str]) -> None:
    if not isinstance(block, dict):
        errors.append(f"{path}: expected dict, got {type(block).__name__}")
        return
    for key in REQUIRED_METRIC_KEYS:
        if key not in block:
            errors.append(f"{path}: missing key '{key}'")
            continue
        if not _is_finite_num(block[key]):
            errors.append(f"{path}.{key}: non-finite value {block[key]!r}")
    if _is_finite_num(block.get("psr")) and not (0.0 <= float(block["psr"]) <= 1.0):
        errors.append(f"{path}.psr out of [0, 1]: {block['psr']}")
    if _is_finite_num(block.get("dsr")) and not (0.0 <= float(block["dsr"]) <= 1.0):
        errors.append(f"{path}.dsr out of [0, 1]: {block['dsr']}")
    if _is_finite_num(block.get("vol")) and float(block["vol"]) < 0.0:
        errors.append(f"{path}.vol negative: {block['vol']}")
    if _is_finite_num(block.get("max_dd")) and float(block["max_dd"]) > 0.0:
        errors.append(f"{path}.max_dd positive: {block['max_dd']}")
    if _is_finite_num(block.get("worst_day")) and float(block["worst_day"]) > 0.0:
        errors.append(f"{path}.worst_day positive: {block['worst_day']}")
    if _is_finite_num(block.get("ann_turnover_pct")) and float(block["ann_turnover_pct"]) < 0.0:
        errors.append(f"{path}.ann_turnover_pct negative: {block['ann_turnover_pct']}")


def _check_mc(block: Any, path: str, errors: list[str]) -> None:
    if not isinstance(block, dict):
        errors.append(f"{path}: expected dict, got {type(block).__name__}")
        return
    for key in REQUIRED_MC_KEYS:
        if key not in block:
            errors.append(f"{path}: missing key '{key}'")
            continue
        if not _is_finite_num(block[key]):
            errors.append(f"{path}.{key}: non-finite value {block[key]!r}")
    if all(_is_finite_num(block.get(k)) for k in ("p5_ret", "p50_ret", "p95_ret")):
        if not (float(block["p5_ret"]) <= float(block["p50_ret"]) <= float(block["p95_ret"])):
            errors.append(f"{path}: invalid return percentile order {block}")
    if all(_is_finite_num(block.get(k)) for k in ("dd95", "dd50")):
        if not (float(block["dd95"]) <= float(block["dd50"]) <= 0.0):
            errors.append(f"{path}: invalid drawdown order {block}")
    if _is_finite_num(block.get("prob_pos")) and not (0.0 <= float(block["prob_pos"]) <= 100.0):
        errors.append(f"{path}.prob_pos out of [0, 100]: {block['prob_pos']}")


def _check_markov(block: Any, path: str, errors: list[str]) -> None:
    if not isinstance(block, dict):
        errors.append(f"{path}: expected dict, got {type(block).__name__}")
        return
    for sub_name, sub in block.items():
        sub_path = f"{path}.{sub_name}"
        if not isinstance(sub, dict):
            errors.append(f"{sub_path}: expected dict")
            continue
        for key in REQUIRED_MARKOV_KEYS:
            if key not in sub:
                errors.append(f"{sub_path}: missing key '{key}'")
            elif not _is_finite_num(sub[key]):
                errors.append(f"{sub_path}.{key}: non-finite value {sub[key]!r}")
        if all(_is_finite_num(sub.get(k)) for k in ("p5", "p25", "p50", "p75", "p95")):
            vals = [float(sub[k]) for k in ("p5", "p25", "p50", "p75", "p95")]
            if vals != sorted(vals):
                errors.append(f"{sub_path}: invalid percentile order {vals}")
        if all(_is_finite_num(sub.get(k)) for k in ("dd99", "dd95", "dd50")):
            if not (float(sub["dd99"]) <= float(sub["dd95"]) <= float(sub["dd50"]) <= 0.0):
                errors.append(f"{sub_path}: invalid drawdown order")
        for pct_key in ("prob_pos", "prob_ruin_25"):
            if _is_finite_num(sub.get(pct_key)) and not (0.0 <= float(sub[pct_key]) <= 100.0):
                errors.append(f"{sub_path}.{pct_key} out of [0, 100]: {sub[pct_key]}")


def _check_finite_recursive(obj: Any, path: str, errors: list[str]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            _check_finite_recursive(v, f"{path}.{k}", errors)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _check_finite_recursive(v, f"{path}[{i}]", errors)
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        if not math.isfinite(float(obj)):
            errors.append(f"{path}: non-finite value {obj!r}")


def verify_audit_file(audit_path: Path = DEFAULT_AUDIT_PATH) -> tuple[bool, list[str], dict[str, Any]]:
    """Validate schema and mathematical invariants of an Apex quant audit JSON."""
    errors: list[str] = []
    if not audit_path.exists():
        return False, [f"Audit file not found: {audit_path}"], {}

    try:
        data = json.loads(audit_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return False, [f"Failed to parse JSON {audit_path}: {exc}"], {}

    if not isinstance(data, dict):
        return False, ["Top-level JSON value must be an object"], {}

    for key in REQUIRED_TOP_KEYS:
        if key not in data:
            errors.append(f"Missing top-level key: '{key}'")

    if data.get("schema_version") != 2:
        errors.append(f"Expected schema_version == 2, got {data.get('schema_version')!r}")

    tournament = data.get("tournament_8_candidates")
    ranked = data.get("tournament_ranked")
    champion = data.get("selected_champion")
    profiles = data.get("champion_profiles_and_stability")
    selected_profile = data.get("selected_profile")

    if isinstance(tournament, dict) and isinstance(ranked, list):
        if not ranked:
            errors.append("tournament_ranked is empty")
        elif ranked[0] != champion:
            errors.append(f"selected_champion '{champion}' != tournament_ranked[0] '{ranked[0]}'")
        if set(ranked) != set(tournament.keys()):
            errors.append("tournament_ranked keys do not match tournament_8_candidates")
        if champion not in tournament:
            errors.append(f"selected_champion '{champion}' missing from tournament_8_candidates")

    if isinstance(profiles, dict) and selected_profile not in profiles:
        errors.append(f"selected_profile '{selected_profile}' missing from champion_profiles_and_stability")

    benchmarks = data.get("benchmarks")
    if isinstance(benchmarks, dict):
        for name, entry in benchmarks.items():
            for split_key in ("full_5y", "is_22_24", "oos_25_26"):
                _check_metrics(entry.get(split_key), f"benchmarks.{name}.{split_key}", errors)
            _check_mc(entry.get("mc_1y"), f"benchmarks.{name}.mc_1y", errors)
            if isinstance(entry.get("by_year"), dict):
                for yr, ym in entry["by_year"].items():
                    _check_metrics(ym, f"benchmarks.{name}.by_year.{yr}", errors)

    if isinstance(profiles, dict):
        for name, entry in profiles.items():
            for split_key in ("full_5y", "is_22_24", "oos_25_26", "stress_2x"):
                _check_metrics(entry.get(split_key), f"champion_profiles_and_stability.{name}.{split_key}", errors)
            _check_mc(entry.get("mc_1y"), f"champion_profiles_and_stability.{name}.mc_1y", errors)
            _check_markov(entry.get("markov_5k"), f"champion_profiles_and_stability.{name}.markov_5k", errors)
            if isinstance(entry.get("by_year"), dict):
                for yr, ym in entry["by_year"].items():
                    _check_metrics(ym, f"champion_profiles_and_stability.{name}.by_year.{yr}", errors)
            f5 = entry.get("full_5y")
            s2 = entry.get("stress_2x")
            if isinstance(f5, dict) and isinstance(s2, dict):
                if _is_finite_num(f5.get("sharpe")) and _is_finite_num(s2.get("sharpe")):
                    if float(s2["sharpe"]) > float(f5["sharpe"]) + 1e-6:
                        errors.append(
                            f"champion_profiles_and_stability.{name}: stress_2x sharpe "
                            f"{s2['sharpe']} > full_5y sharpe {f5['sharpe']}"
                        )

    if isinstance(tournament, dict):
        for name, entry in tournament.items():
            for split_key in ("full_5y", "is_22_24", "oos_25_26", "stress_2x"):
                _check_metrics(entry.get(split_key), f"tournament_8_candidates.{name}.{split_key}", errors)
            mc_block = entry.get("mc_7d_2k") if "mc_7d_2k" in entry else entry.get("mc_1y")
            _check_mc(mc_block, f"tournament_8_candidates.{name}.mc_7d_2k", errors)
            _check_markov(entry.get("markov_5k"), f"tournament_8_candidates.{name}.markov_5k", errors)
            if isinstance(entry.get("by_year"), dict):
                for yr, ym in entry["by_year"].items():
                    _check_metrics(ym, f"tournament_8_candidates.{name}.by_year.{yr}", errors)

    stress = data.get("adversarial_black_swan_stress")
    if isinstance(stress, dict):
        if not stress:
            errors.append("adversarial_black_swan_stress is empty")
        _check_finite_recursive(stress, "adversarial_black_swan_stress", errors)

    return len(errors) == 0, errors, data


def _load_warehouse(warehouse_dir: Path) -> tuple[dict[str, pd.DataFrame], dict[str, pd.Series]]:
    """Load 1D OHLCV and 8H funding parquet files from `data/apex_warehouse`."""
    d1_ohlcv: dict[str, pd.DataFrame] = {}
    funding_8h: dict[str, pd.Series] = {}

    d1_candidates = [warehouse_dir / "ohlcv" / "1d", warehouse_dir / "1d", warehouse_dir / "d1"]
    for folder in d1_candidates:
        if folder.is_dir():
            for p in sorted(folder.glob("*.parquet")):
                df = pd.read_parquet(p)
                if not df.empty:
                    d1_ohlcv[p.stem.upper()] = df
            if d1_ohlcv:
                break

    f_candidates = [warehouse_dir / "funding", warehouse_dir / "funding_8h"]
    for folder in f_candidates:
        if folder.is_dir():
            for p in sorted(folder.glob("*.parquet")):
                df = pd.read_parquet(p)
                if not df.empty:
                    col = "funding_rate" if "funding_rate" in df.columns else df.columns[0]
                    funding_8h[p.stem.upper()] = df[col].astype(float)
            if funding_8h:
                break

    return d1_ohlcv, funding_8h


def _format_profile_entry(res: dict[str, Any]) -> dict[str, Any]:
    return {
        "full_5y": res["full"],
        "is_22_24": res["is_split"],
        "oos_25_26": res["oos_split"],
        "stress_2x": res.get("stress_2x", res["full"]),
        "mc_1y": res["mc_1y"],
        "mc_1m": res["mc_1m"],
        "mc_3m": res["mc_3m"],
        "by_year": res["by_year"],
    }


def rebuild_audit_file(
    warehouse_dir: Path = DEFAULT_WAREHOUSE_DIR,
    audit_path: Path = DEFAULT_AUDIT_PATH,
    n_mc_paths: int = 2000,
    seed: int = 42,
) -> Path:
    """Re-run walk-forward audit from `warehouse_dir` and write atomically."""
    if not warehouse_dir.exists():
        raise FileNotFoundError(
            f"Warehouse directory not found: {warehouse_dir}. "
            "Run scripts/refresh_apex_warehouse.py first."
        )
    d1_ohlcv, funding_8h = _load_warehouse(warehouse_dir)
    if not d1_ohlcv:
        raise FileNotFoundError(f"No 1D parquet files found under {warehouse_dir}.")

    btc_df = d1_ohlcv.get("BTCUSDT")
    if btc_df is None:
        first_sym = sorted(d1_ohlcv.keys())[0]
        btc_df = d1_ohlcv[first_sym]
    btc_rets = btc_df["close"].astype(float).pct_change().dropna()
    btc_entry = {
        "full_5y": summarize_performance(btc_rets, n_trials=12, ann_factor=ANN_FACTOR_CRYPTO),
        "is_22_24": summarize_performance(
            btc_rets[btc_rets.index <= pd.Timestamp("2024-12-31 23:59:59", tz="UTC")],
            n_trials=12,
            ann_factor=ANN_FACTOR_CRYPTO,
        ),
        "oos_25_26": summarize_performance(
            btc_rets[btc_rets.index >= pd.Timestamp("2025-01-01", tz="UTC")],
            n_trials=12,
            ann_factor=ANN_FACTOR_CRYPTO,
        ),
        "mc_1y": circular_block_bootstrap_mc(btc_rets, horizon_days=365, n_paths=n_mc_paths, seed=seed),
        "by_year": {
            str(yr): summarize_performance(grp, n_trials=12, ann_factor=ANN_FACTOR_CRYPTO)
            for yr, grp in btc_rets.groupby(btc_rets.index.year)
        },
    }

    profiles_out: dict[str, Any] = {}
    for prof_name in ("shield", "balanced", "growth"):
        vol_pct = int(round(PROFILE_PRESETS[prof_name].vol_target * 100))
        key = f"T5_{prof_name.capitalize()}_Vol{vol_pct}"
        res = run_apex_walkforward(
            d1_ohlcv=d1_ohlcv,
            funding_8h=funding_8h,
            profile=prof_name,
            fee_mult=1.0,
            include_perturbation_suite=True,
            n_mc_paths=n_mc_paths,
            seed=seed,
        )
        profiles_out[key] = _format_profile_entry(res)
        if prof_name == "balanced":
            for label, scale in (("T5_Stab_Minus20pct", 0.80), ("T5_Stab_Plus20pct", 1.20)):
                stab = run_apex_walkforward(
                    d1_ohlcv=d1_ohlcv,
                    funding_8h=funding_8h,
                    profile="balanced",
                    fee_mult=1.0,
                    lookback_scale=scale,
                    include_perturbation_suite=True,
                    n_mc_paths=n_mc_paths,
                    seed=seed,
                )
                profiles_out[label] = _format_profile_entry(stab)

    existing: dict[str, Any] = {}
    if audit_path.exists():
        try:
            existing = json.loads(audit_path.read_text(encoding="utf-8"))
        except Exception:
            existing = {}

    payload = {
        "schema_version": 2,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dataset": f"Binance warehouse ({len(btc_rets)} days, {len(d1_ohlcv)} pairs, majors={list(CORE_MAJORS)})",
        "selected_champion": existing.get("selected_champion", "T5_DualMomentum_Top2_HRP"),
        "selected_profile": "T5_Balanced_Vol35",
        "benchmarks": {
            **existing.get("benchmarks", {}),
            "BM_BTC_HODL": btc_entry,
        },
        "champion_profiles_and_stability": {
            **existing.get("champion_profiles_and_stability", {}),
            **profiles_out,
        },
        "tournament_8_candidates": existing.get("tournament_8_candidates", {}),
        "tournament_ranked": existing.get("tournament_ranked", []),
        "adversarial_black_swan_stress": existing.get("adversarial_black_swan_stress", {}),
    }

    audit_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=audit_path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
            fh.write("\n")
        os.replace(tmp_name, audit_path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise

    return audit_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify or rebuild Apex v10 quant audit JSON.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--verify", action="store_true", help="Validate schema and invariants of audit JSON.")
    mode.add_argument("--rebuild", action="store_true", help="Re-run walk-forward audit from warehouse.")
    parser.add_argument("--audit-path", type=Path, default=DEFAULT_AUDIT_PATH)
    parser.add_argument("--warehouse-dir", type=Path, default=DEFAULT_WAREHOUSE_DIR)
    parser.add_argument("--n-mc-paths", type=int, default=2000)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args(argv)

    if args.verify:
        ok, errors, data = verify_audit_file(args.audit_path)
        if not ok:
            print(f"FAIL: {args.audit_path} ({len(errors)} error(s))", file=sys.stderr)
            for err in errors[:20]:
                print(f"  - {err}", file=sys.stderr)
            return 1
        champ = data.get("selected_champion")
        prof = data.get("selected_profile")
        prof_metrics = data["champion_profiles_and_stability"][prof]["full_5y"]
        print(
            f"OK: {args.audit_path} valid (schema v{data['schema_version']}, "
            f"champion={champ}, profile={prof}, "
            f"CAGR={prof_metrics['cagr']}%, Sharpe={prof_metrics['sharpe']}, "
            f"MaxDD={prof_metrics['max_dd']}%, DSR={prof_metrics['dsr']})"
        )
        return 0

    try:
        out_path = rebuild_audit_file(
            warehouse_dir=args.warehouse_dir,
            audit_path=args.audit_path,
            n_mc_paths=args.n_mc_paths,
            seed=args.seed,
        )
    except Exception as exc:
        print(f"FAIL: rebuild error: {exc}", file=sys.stderr)
        return 1
    print(f"OK: rebuilt {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
