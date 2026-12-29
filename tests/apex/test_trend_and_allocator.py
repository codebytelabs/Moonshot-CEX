"""Tests for Sleeve 1 trend signals, analytical LW-HRP, 3H vol & V-Recovery DD governor."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from src.apex.allocator import (
    compute_3horizon_vol,
    compute_trend_allocation,
    evaluate_v_recovery_dd_governor,
    hrp_weights,
    ledoit_wolf_cov,
)
from src.apex.config import CORE_MAJORS, ApexConfig
from src.apex.models import DDGovernorState
from src.apex.trend_signals import (
    compute_donchian_breakout_ema200,
    compute_donchian_ensemble,
    compute_dual_momentum_top2,
    compute_trend_signals,
)


def _make_ohlcv(closes: np.ndarray, start: str = "2025-01-01") -> pd.DataFrame:
    idx = pd.date_range(start=start, periods=len(closes), freq="D", tz="UTC")
    return pd.DataFrame(
        {
            "open": closes * 0.998,
            "high": closes * 1.01,
            "low": closes * 0.99,
            "close": closes,
            "volume": np.full(len(closes), 1_000_000.0),
        },
        index=idx,
    )


def _make_core_universe(n: int = 260, seed: int = 42) -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(seed)
    drifts = {
        "BTCUSDT": 0.0020,
        "ETHUSDT": 0.0012,
        "SOLUSDT": 0.0040,
        "BNBUSDT": 0.0030,
        "XRPUSDT": -0.0025,
    }
    vols = {
        "BTCUSDT": 0.020,
        "ETHUSDT": 0.028,
        "SOLUSDT": 0.045,
        "BNBUSDT": 0.022,
        "XRPUSDT": 0.032,
    }
    out: dict[str, pd.DataFrame] = {}
    for sym in CORE_MAJORS:
        rets = drifts[sym] + vols[sym] * rng.standard_normal(n)
        closes = 100.0 * np.exp(np.cumsum(rets))
        out[sym] = _make_ohlcv(closes)
    return out


class TestTrendSignals:
    def test_dual_momentum_selects_at_most_top2_and_requires_positive_and_ema200(self) -> None:
        n = 260
        idx = pd.date_range("2025-01-01", periods=n, freq="D", tz="UTC")
        t = np.arange(n, dtype=float)
        close_df = pd.DataFrame(
            {
                "BTCUSDT": 100.0 * np.exp(0.002 * t),
                "ETHUSDT": 100.0 * np.exp(0.003 * t),
                "SOLUSDT": 100.0 * np.exp(0.005 * t),
                "BNBUSDT": 100.0 * np.exp(0.004 * t),
                "XRPUSDT": 100.0 * np.exp(-0.003 * t),
            },
            index=idx,
        )
        sig = compute_dual_momentum_top2(close_df, fast_lb=60, slow_lb=120, ema_len=200, top_k=2)
        last = sig.iloc[-1]
        assert last["SOLUSDT"] == 1.0
        assert last["BNBUSDT"] == 1.0
        assert last["BTCUSDT"] == 0.0
        assert last["ETHUSDT"] == 0.0
        assert last["XRPUSDT"] == 0.0
        assert last.sum() == 2.0

        # Early warmup rows before slow_lb=120 must be all zero.
        assert sig.iloc[:120].to_numpy().sum() == 0.0

    def test_dual_momentum_all_bear_goes_flat(self) -> None:
        n = 240
        idx = pd.date_range("2025-01-01", periods=n, freq="D", tz="UTC")
        t = np.arange(n, dtype=float)
        close_df = pd.DataFrame(
            {sym: 100.0 * np.exp(-0.003 * t) for sym in CORE_MAJORS},
            index=idx,
        )
        sig = compute_dual_momentum_top2(close_df)
        assert sig.iloc[-1].sum() == 0.0

    def test_zero_lookahead_trend_signals_and_allocator(self) -> None:
        base_universe = _make_core_universe(n=250, seed=7)
        cfg = ApexConfig(trend_mode="dual_momentum_top2")

        sig_base, _ = compute_trend_signals(base_universe, cfg)
        alloc_base = compute_trend_allocation(base_universe, cfg)

        for multiplier in (6.0, 0.10):  # +500% spike and -90% crash at t+1
            extended: dict[str, pd.DataFrame] = {}
            for sym, df in base_universe.items():
                next_ts = df.index[-1] + pd.Timedelta(days=1)
                shock_c = float(df["close"].iloc[-1]) * multiplier
                extra = pd.DataFrame(
                    {
                        "open": [shock_c],
                        "high": [shock_c * 1.02],
                        "low": [shock_c * 0.98],
                        "close": [shock_c],
                        "volume": [1_000_000.0],
                    },
                    index=pd.DatetimeIndex([next_ts]),
                )
                extended[sym] = pd.concat([df, extra])

            # Truncating back to t must yield bit-identical outputs.
            truncated = {sym: df.iloc[:-1] for sym, df in extended.items()}
            sig_trunc, _ = compute_trend_signals(truncated, cfg)
            alloc_trunc = compute_trend_allocation(truncated, cfg)
            assert sig_trunc == sig_base
            assert alloc_trunc.target_weights == alloc_base.target_weights
            assert alloc_trunc.hrp_weights == alloc_base.hrp_weights
            assert alloc_trunc.ex_ante_vol == alloc_base.ex_ante_vol

            # Also verify time-series methods are bit-identical at t even WITH t+1 present.
            close_ext = pd.DataFrame({s: d["close"] for s, d in extended.items()})
            dm_base = compute_dual_momentum_top2(close_ext.iloc[:-1])
            dm_ext = compute_dual_momentum_top2(close_ext)
            pd.testing.assert_frame_equal(dm_base, dm_ext.iloc[:-1])

            bo_base = compute_donchian_breakout_ema200(extended["BTCUSDT"].iloc[:-1])
            bo_ext = compute_donchian_breakout_ema200(extended["BTCUSDT"])
            pd.testing.assert_series_equal(bo_base, bo_ext.iloc[:-1])

            ens_base = compute_donchian_ensemble(close_ext["BTCUSDT"].iloc[:-1])
            ens_ext = compute_donchian_ensemble(close_ext["BTCUSDT"])
            pd.testing.assert_series_equal(ens_base, ens_ext.iloc[:-1])

    def test_mode_dispatch_and_breakdown(self) -> None:
        universe = _make_core_universe(n=260, seed=11)
        for mode in ("dual_momentum_top2", "donchian_dual_mom_hybrid", "blended_donchian"):
            cfg = ApexConfig(trend_mode=mode)
            signals, breakdown = compute_trend_signals(universe, cfg)
            assert set(signals.keys()) == set(CORE_MAJORS)
            for sym, val in signals.items():
                assert 0.0 <= val <= 1.0
                diag = breakdown[sym]
                assert {"score_60_120", "above_ema200", "rank", "selected"}.issubset(diag.keys())


class TestAllocator:
    def test_ledoit_wolf_cov_symmetric_and_strictly_psd(self) -> None:
        rng = np.random.default_rng(123)
        # Perfectly collinear series
        base = rng.standard_normal(50) * 0.03
        collinear = pd.DataFrame(
            {"BTCUSDT": base, "ETHUSDT": base * 1.5, "SOLUSDT": base * 2.0}
        )
        cov = ledoit_wolf_cov(collinear)
        mat = cov.to_numpy(dtype=float)
        assert np.allclose(mat, mat.T, atol=1e-12)
        eigvals = np.linalg.eigvalsh(mat)
        assert np.all(eigvals > 0.0)

        # Very short (< 10 row) frame
        short = collinear.iloc[:5]
        cov_short = ledoit_wolf_cov(short)
        assert np.all(np.linalg.eigvalsh(cov_short.to_numpy(dtype=float)) > 0.0)

        # 1-row fallback
        one = collinear.iloc[:1]
        cov_one = ledoit_wolf_cov(one)
        assert np.all(np.linalg.eigvalsh(cov_one.to_numpy(dtype=float)) > 0.0)

    def test_hrp_excludes_stables_sums_to_one_and_downweights_high_vol(self) -> None:
        rng = np.random.default_rng(99)
        n = 200
        low_vol = rng.normal(0.0, 0.01, n)
        corr_a = low_vol + rng.normal(0.0, 0.005, n)
        high_vol = rng.normal(0.0, 0.06, n)
        df = pd.DataFrame(
            {
                "BTCUSDT": low_vol,
                "ETHUSDT": corr_a,
                "SOLUSDT": high_vol,
                "USDT": np.zeros(n),
                "CASH": np.zeros(n),
            }
        )
        cov = ledoit_wolf_cov(df)
        w = hrp_weights(cov)
        assert "USDT" not in w
        assert "CASH" not in w
        assert sum(w.values()) == pytest.approx(1.0, abs=1e-9)
        assert all(v >= 0.0 for v in w.values())
        assert w["SOLUSDT"] < w["BTCUSDT"]

    def test_3horizon_vol_formula(self) -> None:
        rng = np.random.default_rng(5)
        # Calm for 83 days, volatile for final 7 days.
        rets = np.vstack(
            [
                rng.normal(0.0, 0.01, (83, 2)),
                rng.normal(0.0, 0.08, (7, 2)),
            ]
        )
        df = pd.DataFrame(rets, columns=["BTCUSDT", "ETHUSDT"])
        ex_vol, v7, v30, v90 = compute_3horizon_vol(df, np.array([0.5, 0.5]))
        assert v7 > v30 > v90 > 0.0
        assert ex_vol == pytest.approx(max(v90, v30, 0.85 * v7), abs=1e-12)

    def test_v_recovery_dd_governor_all_four_states(self) -> None:
        flat_btc = pd.Series(np.full(40, 50_000.0))

        # NOMINAL
        m, st = evaluate_v_recovery_dd_governor(-0.04, flat_btc, -0.09, -0.15)
        assert (m, st) == (1.0, DDGovernorState.NOMINAL)

        # THROTTLED_L1 (flat BTC -> no rebound)
        m, st = evaluate_v_recovery_dd_governor(-0.10, flat_btc, -0.09, -0.15)
        assert (m, st) == (0.70, DDGovernorState.THROTTLED_L1)

        # THROTTLED_L2
        m, st = evaluate_v_recovery_dd_governor(-0.18, flat_btc, -0.09, -0.15)
        assert (m, st) == (0.40, DDGovernorState.THROTTLED_L2)

        # V_REBOUND_RELEASED (above sma20, ret20 > 5%, vol14 < 75%)
        rebound_btc = pd.Series(100.0 * np.exp(np.linspace(0.0, 0.12, 40)))
        m, st = evaluate_v_recovery_dd_governor(-0.16, rebound_btc, -0.09, -0.15)
        assert (m, st) == (1.0, DDGovernorState.V_REBOUND_RELEASED)

    def test_allocation_caps_idle_cash_and_monthly_hrp_cache(self) -> None:
        universe = _make_core_universe(n=260, seed=42)
        cfg = ApexConfig(vol_target=2.0)  # Stress caps intentionally

        alloc = compute_trend_allocation(universe, cfg, current_dd=0.0)
        assert alloc.gross_exposure <= 1.0 + 1e-12
        assert alloc.idle_cash_pct == pytest.approx(max(0.0, 1.0 - alloc.gross_exposure), abs=1e-12)
        assert all(0.0 <= w <= cfg.max_single_weight + 1e-12 for w in alloc.target_weights.values())
        assert "USDT" not in alloc.hrp_weights
        assert "CASH" not in alloc.hrp_weights

        # Monthly cache hit preserves provided HRP weights verbatim.
        month = alloc.signal_breakdown["_hrp_month"]
        custom_hrp = {s: 0.2 for s in CORE_MAJORS}
        cached_alloc = compute_trend_allocation(
            universe,
            cfg,
            cached_hrp=custom_hrp,
            cached_hrp_month=month,
        )
        assert cached_alloc.hrp_weights == pytest.approx(custom_hrp, abs=1e-12)
        assert cached_alloc.signal_breakdown["_hrp_cache_hit"] is True

        # Different month recomputes HRP.
        stale_alloc = compute_trend_allocation(
            universe,
            cfg,
            cached_hrp=custom_hrp,
            cached_hrp_month="1999-01",
        )
        assert stale_alloc.signal_breakdown["_hrp_cache_hit"] is False

    def test_single_coin_and_zero_coin_edge_cases(self) -> None:
        n = 260
        t = np.arange(n, dtype=float)
        # Only 1 coin trending up
        one_up = {
            "BTCUSDT": _make_ohlcv(100.0 * np.exp(0.004 * t)),
            "ETHUSDT": _make_ohlcv(100.0 * np.exp(-0.002 * t)),
            "SOLUSDT": _make_ohlcv(100.0 * np.exp(-0.003 * t)),
            "BNBUSDT": _make_ohlcv(100.0 * np.exp(-0.002 * t)),
            "XRPUSDT": _make_ohlcv(100.0 * np.exp(-0.004 * t)),
        }
        cfg = ApexConfig(vol_target=2.0)
        alloc_one = compute_trend_allocation(one_up, cfg)
        assert list(alloc_one.target_weights.keys()) == ["BTCUSDT"]
        assert alloc_one.target_weights["BTCUSDT"] <= 0.40 + 1e-12
        assert alloc_one.idle_cash_pct >= 0.60 - 1e-12

        # All 5 coins trending down -> 100% idle cash
        all_down = {
            sym: _make_ohlcv(100.0 * np.exp(-0.003 * t)) for sym in CORE_MAJORS
        }
        alloc_zero = compute_trend_allocation(all_down, cfg)
        assert alloc_zero.target_weights == {}
        assert alloc_zero.gross_exposure == 0.0
        assert alloc_zero.idle_cash_pct == 1.0
