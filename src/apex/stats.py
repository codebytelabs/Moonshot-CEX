"""Institutional statistical validation primitives for Moonshot-CEX v10.

Implements pure-NumPy/stdlib:
- Acklam rational approximation for standard normal inverse CDF (`_norm_ppf`).
- Exact Bailey & Lopez de Prado (2014) Eq. 8 Deflated Sharpe Ratio & PSR.
- Autocorrelation-preserving circular block bootstrap Monte Carlo.
- Standardized 24/7 crypto performance summary (365-day annualization).
"""

from __future__ import annotations

import math
from typing import Any, Sequence

import numpy as np
import pandas as pd

ANN_FACTOR_CRYPTO: float = 365.0
_EULER_GAMMA: float = 0.5772156649015329
_EPS: float = 1e-12

__all__ = [
    "ANN_FACTOR_CRYPTO",
    "_norm_cdf",
    "_norm_ppf",
    "circular_block_bootstrap_horizons",
    "circular_block_bootstrap_mc",
    "deflated_sharpe_bldp",
    "summarize_performance",
]


def _to_clean_array(values: Sequence[float] | np.ndarray | pd.Series | None) -> np.ndarray:
    """Convert return sequence to a 1D float64 array stripped of NaN/Inf."""
    if values is None:
        return np.empty(0, dtype=np.float64)
    arr = np.asarray(values, dtype=np.float64).ravel()
    if arr.size == 0:
        return np.empty(0, dtype=np.float64)
    return arr[np.isfinite(arr)]


def _norm_cdf(z: float) -> float:
    """Standard normal cumulative distribution function."""
    if not math.isfinite(z):
        return 1.0 if z > 0 else 0.0
    return 0.5 * math.erfc(-z / math.sqrt(2.0))


def _norm_ppf(p: float) -> float:
    """Inverse standard normal CDF via Peter J. Acklam's rational approximation.

    Max absolute error is < 1.15e-9 across (0, 1).
    """
    if not math.isfinite(p):
        raise ValueError(f"Probability must be finite, got {p}")
    # Clamp strictly inside (0, 1) to avoid log(0) on extreme tail requests.
    p = min(max(float(p), 1e-15), 1.0 - 1e-15)

    # Coefficients in rational approximations
    a = (
        -3.969683028665376e01,
        2.209460984245205e02,
        -2.759285104469687e02,
        1.383577518672690e02,
        -3.066479806614716e01,
        2.506628277459239e00,
    )
    b = (
        -5.447609879822406e01,
        1.615858368580409e02,
        -1.556989798598866e02,
        6.680131188771972e01,
        -1.328068155288572e01,
    )
    c = (
        -7.784894002430293e-03,
        -3.223964580411365e-01,
        -2.400758277161838e00,
        -2.549732539343734e00,
        4.374664141464968e00,
        2.938163982698783e00,
    )
    d = (
        7.784695709041462e-03,
        3.224671290700398e-01,
        2.445134137142996e00,
        3.754408661907416e00,
    )

    p_low = 0.02425
    p_high = 1.0 - p_low

    if p < p_low:
        q = math.sqrt(-2.0 * math.log(p))
        num = (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q) + c[5]
        den = ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q) + 1.0
        return num / den
    if p <= p_high:
        q = p - 0.5
        r = q * q
        num = ((((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r) + a[5]) * q
        den = (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r) + 1.0
        return num / den

    q = math.sqrt(-2.0 * math.log(1.0 - p))
    num = (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q) + c[5]
    den = ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q) + 1.0
    return -num / den


def _expected_max_sr_daily(n_obs: int, n_trials: int) -> float:
    """Expected maximum daily Sharpe under the null across `n_trials` trials."""
    if n_trials <= 1 or n_obs <= 1:
        return 0.0
    nt = float(n_trials)
    z1 = _norm_ppf(1.0 - 1.0 / nt)
    z2 = _norm_ppf(1.0 - 1.0 / (nt * math.e))
    z_star = (1.0 - _EULER_GAMMA) * z1 + _EULER_GAMMA * z2
    return max(0.0, z_star / math.sqrt(float(n_obs - 1)))


def deflated_sharpe_bldp(
    daily_returns: Sequence[float] | np.ndarray | pd.Series,
    n_trials: int = 12,
    ann_factor: float = ANN_FACTOR_CRYPTO,
) -> dict[str, Any]:
    """Exact Bailey & Lopez de Prado (2014) Eq. 8 Deflated Sharpe Ratio.

    Uses skewness and kurtosis adjustment for the Sharpe estimator variance
    and Acklam's `_norm_ppf` for the multiple-testing hurdle `sr_star_daily`.
    All probabilities (`psr`, `dsr`) are guaranteed finite and in `[0.0, 1.0]`.
    """
    n_trials_clean = max(1, int(n_trials))
    ann = float(ann_factor) if ann_factor > 0 else ANN_FACTOR_CRYPTO
    r = _to_clean_array(daily_returns)
    n_obs = int(r.size)

    if n_obs < 3:
        return {
            "sr_daily": 0.0,
            "sr_annual": 0.0,
            "sr_star_daily": 0.0,
            "psr": 0.0,
            "dsr": 0.0,
            "skew": 0.0,
            "excess_kurtosis": 0.0,
            "n_obs": n_obs,
            "n_trials": n_trials_clean,
        }

    mean = float(np.mean(r))
    std = float(np.std(r, ddof=1))
    if not math.isfinite(std) or std <= _EPS:
        return {
            "sr_daily": 0.0,
            "sr_annual": 0.0,
            "sr_star_daily": 0.0,
            "psr": 0.0,
            "dsr": 0.0,
            "skew": 0.0,
            "excess_kurtosis": 0.0,
            "n_obs": n_obs,
            "n_trials": n_trials_clean,
        }

    sr_daily = mean / std
    sr_annual = sr_daily * math.sqrt(ann)

    centered = r - mean
    pop_std = float(np.std(r, ddof=0))
    if pop_std > _EPS:
        z = centered / pop_std
        skew = float(np.mean(z**3))
        kurt_raw = float(np.mean(z**4))
    else:
        skew = 0.0
        kurt_raw = 3.0
    excess_kurt = kurt_raw - 3.0

    # Variance scaling factor from BLdP (2014) Eq. 2 / Eq. 8.
    var_factor = 1.0 - skew * sr_daily + ((kurt_raw - 1.0) / 4.0) * (sr_daily**2)
    denom = math.sqrt(max(_EPS, var_factor))
    sqrt_nm1 = math.sqrt(float(n_obs - 1))

    psr_z = sr_daily * sqrt_nm1 / denom
    psr = min(max(_norm_cdf(psr_z), 0.0), 1.0)

    sr_star_daily = _expected_max_sr_daily(n_obs, n_trials_clean)
    dsr_z = (sr_daily - sr_star_daily) * sqrt_nm1 / denom
    dsr = min(max(_norm_cdf(dsr_z), 0.0), 1.0)

    return {
        "sr_daily": round(sr_daily, 6),
        "sr_annual": round(sr_annual, 6),
        "sr_star_daily": round(sr_star_daily, 6),
        "psr": round(psr, 6),
        "dsr": round(dsr, 6),
        "skew": round(skew, 6),
        "excess_kurtosis": round(excess_kurt, 6),
        "n_obs": n_obs,
        "n_trials": n_trials_clean,
    }


def circular_block_bootstrap_mc(
    daily_returns: Sequence[float] | np.ndarray | pd.Series,
    horizon_days: int = 365,
    block_len: int = 7,
    n_paths: int = 2000,
    seed: int = 42,
) -> dict[str, float]:
    """Circular block bootstrap Monte Carlo preserving serial dependence.

    Wraps around the end of the historical return series so edge observations
    receive uniform sampling weight and volatility clustering is preserved.
    Outputs percentage metrics matching `data/apex_v10_quant_audit.json`:
    `p5_ret <= p50_ret <= p95_ret`, `dd95 <= dd50 <= 0.0`, `0 <= prob_pos <= 100`.
    """
    r = _to_clean_array(daily_returns)
    n_obs = int(r.size)
    horizon = max(1, int(horizon_days))
    paths_n = max(1, int(n_paths))

    if n_obs == 0:
        return {
            "p5_ret": 0.0,
            "p50_ret": 0.0,
            "p95_ret": 0.0,
            "dd50": 0.0,
            "dd95": 0.0,
            "prob_pos": 0.0,
        }

    blk = max(1, min(int(block_len), n_obs))
    n_blocks = int(math.ceil(horizon / blk))
    rng = np.random.default_rng(seed)

    starts = rng.integers(0, n_obs, size=(paths_n, n_blocks))
    offsets = np.arange(blk, dtype=np.int64)
    idx = (starts[:, :, None] + offsets[None, None, :]) % n_obs
    sampled = r[idx.reshape(paths_n, n_blocks * blk)[:, :horizon]]

    # Guard against unphysical < -100% single-day returns when compounding.
    growth = 1.0 + np.clip(sampled, -0.999999, None)
    equity = np.cumprod(growth, axis=1)
    running_peak = np.maximum.accumulate(np.maximum(equity, 1.0), axis=1)
    drawdowns = equity / running_peak - 1.0

    total_rets = (equity[:, -1] - 1.0) * 100.0
    max_dds = np.minimum(drawdowns.min(axis=1), 0.0) * 100.0

    p5, p50, p95 = np.percentile(total_rets, [5.0, 50.0, 95.0])
    # Drawdowns are negative: 5th percentile is the 95% tail-worst drawdown.
    dd95, dd50 = np.percentile(max_dds, [5.0, 50.0])
    dd50 = min(float(dd50), 0.0)
    dd95 = min(float(dd95), dd50)
    prob_pos = float(np.mean(total_rets > 0.0) * 100.0)

    return {
        "p5_ret": round(float(p5), 2),
        "p50_ret": round(float(p50), 2),
        "p95_ret": round(float(p95), 2),
        "dd50": round(dd50, 2),
        "dd95": round(dd95, 2),
        "prob_pos": round(prob_pos, 2),
    }


def circular_block_bootstrap_horizons(
    daily_returns: Sequence[float] | np.ndarray | pd.Series,
    horizons: Sequence[int] = (30, 90, 365),
    block_len: int = 7,
    n_paths: int = 2000,
    seed: int = 42,
) -> dict[str, dict[str, float]]:
    """Run circular block bootstrap MC across standard 1M/3M/1Y horizons."""
    label_map = {30: "1m", 90: "3m", 365: "1y"}
    out: dict[str, dict[str, float]] = {}
    for offset, h in enumerate(horizons):
        key = label_map.get(int(h), f"{int(h)}d")
        out[key] = circular_block_bootstrap_mc(
            daily_returns,
            horizon_days=int(h),
            block_len=block_len,
            n_paths=n_paths,
            seed=seed + offset,
        )
    return out


def summarize_performance(
    daily_returns: Sequence[float] | np.ndarray | pd.Series,
    turnover_daily: Sequence[float] | np.ndarray | pd.Series | None = None,
    n_trials: int = 12,
    ann_factor: float = ANN_FACTOR_CRYPTO,
) -> dict[str, float]:
    """Compute standardized 24/7 crypto performance metrics.

    Return units match `data/apex_v10_quant_audit.json`:
    - `cagr`, `vol`, `max_dd`, `worst_day`, `ann_turnover_pct` in percent.
    - `sharpe`, `sortino`, `calmar` as ratios.
    - `psr`, `dsr` as probabilities in `[0.0, 1.0]`.
    """
    ann = float(ann_factor) if ann_factor > 0 else ANN_FACTOR_CRYPTO
    r = _to_clean_array(daily_returns)
    n_obs = int(r.size)

    if turnover_daily is not None:
        t_arr = _to_clean_array(turnover_daily)
        ann_turnover_pct = float(np.mean(t_arr) * ann * 100.0) if t_arr.size > 0 else 0.0
    else:
        ann_turnover_pct = 0.0

    if n_obs == 0:
        return {
            "cagr": 0.0,
            "vol": 0.0,
            "sharpe": 0.0,
            "sortino": 0.0,
            "calmar": 0.0,
            "max_dd": 0.0,
            "worst_day": 0.0,
            "ann_turnover_pct": round(ann_turnover_pct, 1),
            "psr": 0.0,
            "dsr": 0.0,
        }

    growth = 1.0 + np.clip(r, -0.999999, None)
    equity = np.cumprod(growth)
    end_eq = float(equity[-1])
    if end_eq > 0.0:
        cagr_pct = (end_eq ** (ann / float(n_obs)) - 1.0) * 100.0
    else:
        cagr_pct = -100.0

    peak = np.maximum.accumulate(np.maximum(equity, 1.0))
    dd_series = equity / peak - 1.0
    max_dd_pct = min(float(np.min(dd_series)) * 100.0, 0.0)
    worst_day_pct = float(np.min(r)) * 100.0

    mean = float(np.mean(r))
    std = float(np.std(r, ddof=1)) if n_obs >= 2 else 0.0
    vol_pct = std * math.sqrt(ann) * 100.0
    sharpe = (mean / std) * math.sqrt(ann) if std > _EPS else 0.0

    neg = r[r < 0.0]
    if neg.size >= 2:
        downside_std = float(np.std(neg, ddof=1))
    elif neg.size == 1:
        downside_std = abs(float(neg[0]))
    else:
        downside_std = 0.0
    sortino = (mean / downside_std) * math.sqrt(ann) if downside_std > _EPS else 0.0

    calmar = (cagr_pct / abs(max_dd_pct)) if abs(max_dd_pct) > _EPS else 0.0

    bldp = deflated_sharpe_bldp(r, n_trials=n_trials, ann_factor=ann)

    return {
        "cagr": round(cagr_pct, 2),
        "vol": round(vol_pct, 2),
        "sharpe": round(sharpe, 3),
        "sortino": round(sortino, 3),
        "calmar": round(calmar, 3),
        "max_dd": round(max_dd_pct, 2),
        "worst_day": round(worst_day_pct, 2),
        "ann_turnover_pct": round(ann_turnover_pct, 1),
        "psr": round(float(bldp["psr"]), 4),
        "dsr": round(float(bldp["dsr"]), 4),
    }
