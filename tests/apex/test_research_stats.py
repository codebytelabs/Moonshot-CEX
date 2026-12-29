"""Offline unit tests for Apex v10 research validation & statistical engine."""

from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from scipy.stats import norm as scipy_norm

from src.apex.backtest_engine import evaluate_shadow_adaptive_6h, run_apex_walkforward
from src.apex.config import CORE_MAJORS
from src.apex.stats import (
    ANN_FACTOR_CRYPTO,
    _norm_ppf,
    circular_block_bootstrap_horizons,
    circular_block_bootstrap_mc,
    deflated_sharpe_bldp,
    summarize_performance,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
AUDIT_PATH = REPO_ROOT / "data" / "apex_v10_quant_audit.json"
AUDIT_SCRIPT = REPO_ROOT / "scripts" / "run_apex_audit.py"


def _make_synthetic_market(
    n_days: int = 420,
    seed: int = 123,
    funding_rate_8h: float = 0.00018,
    spike_last_bar: bool = False,
) -> tuple[dict[str, pd.DataFrame], dict[str, pd.Series]]:
    """Generate deterministic multi-asset 1D OHLCV + 8H funding fixtures."""
    rng = np.random.default_rng(seed)
    idx_1d = pd.date_range("2024-01-01", periods=n_days, freq="1D", tz="UTC")
    idx_8h = pd.date_range("2024-01-01", periods=n_days * 3, freq="8h", tz="UTC")

    drifts = {
        "BTCUSDT": 0.0014,
        "ETHUSDT": 0.0011,
        "SOLUSDT": 0.0022,
        "BNBUSDT": 0.0009,
        "XRPUSDT": 0.0004,
    }
    vols = {
        "BTCUSDT": 0.022,
        "ETHUSDT": 0.028,
        "SOLUSDT": 0.038,
        "BNBUSDT": 0.021,
        "XRPUSDT": 0.031,
    }

    d1_ohlcv: dict[str, pd.DataFrame] = {}
    funding_8h: dict[str, pd.Series] = {}

    for sym in CORE_MAJORS:
        rets = rng.normal(drifts[sym], vols[sym], size=n_days)
        if spike_last_bar:
            rets[-1] = 4.0  # +400% extreme bar on final day
        close = 100.0 * np.cumprod(1.0 + rets)
        df = pd.DataFrame(
            {
                "open": close * (1.0 - 0.002),
                "high": close * 1.015,
                "low": close * 0.985,
                "close": close,
                "volume": rng.uniform(1e6, 5e6, size=n_days),
            },
            index=idx_1d,
        )
        d1_ohlcv[sym] = df

        # Mildly varying positive funding with a brief negative dip
        f_vals = np.full(len(idx_8h), funding_rate_8h, dtype=np.float64)
        f_vals += rng.normal(0.0, 0.00003, size=len(idx_8h))
        if len(f_vals) > 150:
            f_vals[140:142] = -0.00035  # triggers emergency exit once
        funding_8h[sym] = pd.Series(f_vals, index=idx_8h, name="funding_rate")

    return d1_ohlcv, funding_8h


def _make_synthetic_6h(n_bars: int = 800, seed: int = 7) -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(seed)
    idx_6h = pd.date_range("2025-01-01", periods=n_bars, freq="6h", tz="UTC")
    out: dict[str, pd.DataFrame] = {}
    for sym in CORE_MAJORS:
        rets = rng.normal(0.00025, 0.014, size=n_bars)
        close = 100.0 * np.cumprod(1.0 + rets)
        out[sym] = pd.DataFrame(
            {
                "open": close * 0.998,
                "high": close * 1.01,
                "low": close * 0.99,
                "close": close,
                "volume": 1e5,
            },
            index=idx_6h,
        )
    return out


def test_acklam_norm_ppf_matches_scipy():
    for p in (1e-6, 1e-4, 0.01, 0.02425, 0.1, 0.5, 0.9, 0.97575, 0.99, 0.9999, 1 - 1e-6):
        assert abs(_norm_ppf(p) - float(scipy_norm.ppf(p))) < 1e-7


def test_deflated_sharpe_bounds_and_monotonic_n_trials():
    rng = np.random.default_rng(42)
    rets = rng.normal(0.0009, 0.012, size=1000)

    required_keys = {
        "sr_daily",
        "sr_annual",
        "sr_star_daily",
        "psr",
        "dsr",
        "skew",
        "excess_kurtosis",
        "n_obs",
        "n_trials",
    }
    res_1 = deflated_sharpe_bldp(rets, n_trials=1, ann_factor=ANN_FACTOR_CRYPTO)
    assert set(res_1.keys()) == required_keys
    assert res_1["sr_star_daily"] == 0.0
    assert math.isclose(res_1["psr"], res_1["dsr"], abs_tol=1e-9)

    prev_dsr = res_1["dsr"]
    prev_star = res_1["sr_star_daily"]
    for nt in (2, 5, 12, 30, 100):
        res = deflated_sharpe_bldp(rets, n_trials=nt, ann_factor=ANN_FACTOR_CRYPTO)
        assert 0.0 <= res["psr"] <= 1.0
        assert 0.0 <= res["dsr"] <= 1.0
        assert res["sr_star_daily"] > prev_star
        assert res["dsr"] <= prev_dsr
        prev_dsr = res["dsr"]
        prev_star = res["sr_star_daily"]


def test_deflated_sharpe_handles_degenerate_series_cleanly():
    cases = [
        [],
        [0.01],
        [0.01, 0.02],
        [0.0] * 100,
        [0.001] * 100,
        [float("nan"), float("inf"), float("-inf")],
    ]
    for series in cases:
        res = deflated_sharpe_bldp(series, n_trials=12)
        assert 0.0 <= res["psr"] <= 1.0
        assert 0.0 <= res["dsr"] <= 1.0
        for k, v in res.items():
            if isinstance(v, float):
                assert math.isfinite(v), f"{k} not finite for {series!r}"


def test_circular_block_bootstrap_mc_deterministic_and_ordered():
    rng = np.random.default_rng(99)
    rets = rng.normal(0.0006, 0.011, size=500)

    a = circular_block_bootstrap_mc(rets, horizon_days=365, block_len=7, n_paths=1000, seed=42)
    b = circular_block_bootstrap_mc(rets, horizon_days=365, block_len=7, n_paths=1000, seed=42)
    assert a == b
    assert a["p5_ret"] <= a["p50_ret"] <= a["p95_ret"]
    assert a["dd95"] <= a["dd50"] <= 0.0
    assert 0.0 <= a["prob_pos"] <= 100.0

    horizons = circular_block_bootstrap_horizons(rets, horizons=(30, 90, 365), block_len=7, n_paths=500, seed=11)
    assert set(horizons.keys()) == {"1m", "3m", "1y"}
    for h_res in horizons.values():
        assert h_res["p5_ret"] <= h_res["p50_ret"] <= h_res["p95_ret"]
        assert h_res["dd95"] <= h_res["dd50"] <= 0.0


def test_circular_block_bootstrap_preserves_autocorrelation_and_wraps():
    # Alternating strong positive and negative regimes: block bootstrap keeps regime streaks.
    regime = np.array([0.02] * 7 + [-0.02] * 7, dtype=np.float64)
    rets = np.tile(regime, 10)  # 140 days

    mc_block = circular_block_bootstrap_mc(rets, horizon_days=14, block_len=7, n_paths=1000, seed=42)
    mc_iid = circular_block_bootstrap_mc(rets, horizon_days=14, block_len=1, n_paths=1000, seed=42)
    # Preserving 7-day blocks produces much wider dispersion than 1-day IID draws.
    block_spread = mc_block["p95_ret"] - mc_block["p5_ret"]
    iid_spread = mc_iid["p95_ret"] - mc_iid["p5_ret"]
    assert block_spread > iid_spread * 1.5

    # Circular wrap-around must handle block_len > 1 with short arrays without crashing.
    short_mc = circular_block_bootstrap_mc([0.01, -0.005, 0.008], horizon_days=10, block_len=7, n_paths=200, seed=7)
    assert short_mc["p5_ret"] <= short_mc["p50_ret"] <= short_mc["p95_ret"]
    assert short_mc["dd95"] <= short_mc["dd50"] <= 0.0


def test_summarize_performance_crypto_365_annualization():
    rets = np.array([0.01, -0.005, 0.008, 0.002, -0.003] * 80, dtype=np.float64)
    to = np.full(len(rets), 0.05, dtype=np.float64)
    m = summarize_performance(rets, turnover_daily=to, n_trials=12, ann_factor=365.0)
    expected_keys = {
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
    }
    assert set(m.keys()) == expected_keys
    expected_vol = np.std(rets, ddof=1) * math.sqrt(365.0) * 100.0
    assert abs(m["vol"] - expected_vol) < 0.05
    assert abs(m["ann_turnover_pct"] - (0.05 * 365.0 * 100.0)) < 0.2
    assert 0.0 <= m["psr"] <= 1.0
    assert 0.0 <= m["dsr"] <= 1.0
    assert m["max_dd"] <= 0.0
    assert m["worst_day"] <= 0.0


def test_walkforward_zero_lookahead_and_stress_degradation():
    d1_base, funding = _make_synthetic_market(n_days=400, seed=123, spike_last_bar=False)
    d1_spike, _ = _make_synthetic_market(n_days=400, seed=123, spike_last_bar=True)

    res_base = run_apex_walkforward(
        d1_ohlcv=d1_base,
        funding_8h=funding,
        profile="balanced",
        fee_mult=1.0,
        include_perturbation_suite=True,
        n_mc_paths=200,
        seed=42,
    )
    res_spike = run_apex_walkforward(
        d1_ohlcv=d1_spike,
        funding_8h=funding,
        profile="balanced",
        fee_mult=1.0,
        include_perturbation_suite=False,
        n_mc_paths=200,
        seed=42,
    )

    # Zero-lookahead proof: spiking final bar t must leave all bars < t bit-identical.
    pd.testing.assert_series_equal(
        res_base["daily_returns"].iloc[:-1],
        res_spike["daily_returns"].iloc[:-1],
    )
    pd.testing.assert_series_equal(
        res_base["gross_exposure"].iloc[:-1],
        res_spike["gross_exposure"].iloc[:-1],
    )

    # 2x cost stress should not outperform 1x fees on Sharpe or CAGR.
    assert res_base["stress_2x"]["sharpe"] <= res_base["full"]["sharpe"] + 1e-6
    assert res_base["stress_2x"]["cagr"] <= res_base["full"]["cagr"] + 1e-6

    # Stability suite present with finite outputs.
    assert set(res_base["stability"].keys()) == {"minus_20pct", "plus_20pct"}
    for label in ("minus_20pct", "plus_20pct"):
        assert math.isfinite(res_base["stability"][label]["sharpe"])

    # MC ordering holds for 1M/3M/1Y.
    for key in ("mc_1m", "mc_3m", "mc_1y"):
        mc = res_base[key]
        assert mc["p5_ret"] <= mc["p50_ret"] <= mc["p95_ret"]
        assert mc["dd95"] <= mc["dd50"] <= 0.0

    with pytest.raises(ValueError, match="Unknown profile"):
        run_apex_walkforward(d1_base, funding, profile="ultra_yolo")


def test_shadow_adaptive_6h_is_strictly_shadow_only():
    h6 = _make_synthetic_6h(n_bars=600, seed=7)
    res = evaluate_shadow_adaptive_6h(h6, funding_8h=None, fee_bps_side=12.0)

    assert res["shadow_only"] is True
    assert res["capital_allocation_pct"] == 0.0
    assert res["executable_orders"] == []
    assert res["order_intents"] == []
    assert res["n_bars_6h"] == 600
    assert math.isfinite(res["net_metrics"]["cagr"])
    assert math.isfinite(res["gross_metrics"]["cagr"])
    assert res["net_metrics"]["cagr"] <= res["gross_metrics"]["cagr"] + 1e-6


def test_audit_cli_verify_passes_and_detects_corruption(tmp_path: Path):
    proc = subprocess.run(
        [sys.executable, str(AUDIT_SCRIPT), "--verify", "--audit-path", str(AUDIT_PATH)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}\nstdout={proc.stdout}"
    assert "OK:" in proc.stdout

    # Corrupted audit must exit non-zero.
    bad = json.loads(AUDIT_PATH.read_text(encoding="utf-8"))
    bad["schema_version"] = 99
    bad_path = tmp_path / "bad_audit.json"
    bad_path.write_text(json.dumps(bad), encoding="utf-8")

    proc_bad = subprocess.run(
        [sys.executable, str(AUDIT_SCRIPT), "--verify", "--audit-path", str(bad_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_bad.returncode != 0
