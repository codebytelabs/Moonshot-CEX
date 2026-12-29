"""Sleeve 1 allocator: analytical Ledoit-Wolf covariance, exact HRP, 3-horizon vol,
and V-Recovery Drawdown Governor for Moonshot-CEX v10 (Apex Crypto).

Ported from MoonshotX-HedgeFund v2.5 allocator primitives and tuned for 365-day crypto.
Zero directional shorts, zero Sortino conviction tilt, zero I/O.
"""

from __future__ import annotations

import math
from typing import Mapping, Sequence

import numpy as np
import pandas as pd
from scipy.cluster.hierarchy import leaves_list, linkage
from scipy.spatial.distance import squareform

from src.apex.config import ApexConfig
from src.apex.models import DDGovernorState, TrendAllocation
from src.apex.trend_signals import build_close_frame, compute_trend_signals

CRYPTO_ANN_FACTOR = 365.0
EXCLUDED_STABLES = frozenset({"USDT", "CASH"})


def _ensure_positive_definite(cov: np.ndarray, floor: float = 1e-8) -> np.ndarray:
    """Symmetrize matrix and clamp eigenvalues to guarantee strict positive-definiteness."""
    sym = 0.5 * (cov + cov.T)
    eigvals, eigvecs = np.linalg.eigh(sym)
    if float(np.min(eigvals)) < floor:
        clamped = np.maximum(eigvals, floor)
        sym = (eigvecs * clamped) @ eigvecs.T
        sym = 0.5 * (sym + sym.T)
    return sym


def ledoit_wolf_cov(
    returns_df: pd.DataFrame,
    ann_factor: float = CRYPTO_ANN_FACTOR,
) -> pd.DataFrame:
    """Pure NumPy analytical Ledoit-Wolf (2004) shrinkage covariance (strictly PSD).

    Shrinks sample covariance toward the scaled identity target `mu * I` and enforces
    a minimum eigenvalue floor of `1e-8`.
    """
    if returns_df is None or returns_df.empty:
        return pd.DataFrame(dtype=float)

    cols = list(returns_df.columns)
    n_assets = len(cols)
    if n_assets == 0:
        return pd.DataFrame(dtype=float)

    clean = (
        returns_df.astype(float)
        .replace([np.inf, -np.inf], np.nan)
        .dropna(how="all")
        .fillna(0.0)
    )
    if len(clean) < 2:
        diag = np.eye(n_assets, dtype=float) * (0.04 * float(ann_factor))
        return pd.DataFrame(_ensure_positive_definite(diag), index=cols, columns=cols)

    x = clean.to_numpy(dtype=float)
    n_obs, p = x.shape
    y = x - np.mean(x, axis=0, keepdims=True)
    sample = (y.T @ y) / float(n_obs)
    mu = float(np.trace(sample)) / float(p)
    target = mu * np.eye(p, dtype=float)

    row_sq_norm = np.sum(y ** 2, axis=1)
    b2_bar = (
        float(np.sum(row_sq_norm ** 2)) - float(n_obs) * float(np.sum(sample ** 2))
    ) / float(n_obs ** 2)
    b2_bar = max(0.0, b2_bar)
    d2 = float(np.sum((sample - target) ** 2))

    delta = 1.0 if d2 <= 1e-18 else float(np.clip(b2_bar / d2, 0.0, 1.0))
    shrunk = delta * target + (1.0 - delta) * sample
    cov_ann = _ensure_positive_definite(shrunk * float(ann_factor), floor=1e-8)
    return pd.DataFrame(cov_ann, index=cols, columns=cols)


def _ivp_weights(cov_sub: np.ndarray) -> np.ndarray:
    diag = np.diag(cov_sub)
    inv_diag = 1.0 / np.maximum(diag, 1e-12)
    total = float(np.sum(inv_diag))
    if total <= 0.0 or not math.isfinite(total):
        return np.full(len(diag), 1.0 / max(1, len(diag)), dtype=float)
    return inv_diag / total


def _cluster_var(cov: pd.DataFrame, items: list[str]) -> float:
    sub = cov.loc[items, items].to_numpy(dtype=float)
    w = _ivp_weights(sub)
    return float(w @ sub @ w)


def hrp_weights(cov_df: pd.DataFrame) -> dict[str, float]:
    """Exact Lopez de Prado HRP: single-linkage clustering, quasi-diag, recursive bisection.

    Excludes 'USDT' and 'CASH' (case-insensitive) from covariance clustering so
    cash-like instruments never distort risk-parity allocation.
    """
    if cov_df is None or cov_df.empty:
        return {}

    risk_cols = [c for c in cov_df.index if str(c).upper() not in EXCLUDED_STABLES]
    if not risk_cols:
        return {}
    if len(risk_cols) == 1:
        return {str(risk_cols[0]): 1.0}

    sub_cov = cov_df.loc[risk_cols, risk_cols].astype(float)
    cov_mat = _ensure_positive_definite(sub_cov.to_numpy(dtype=float), floor=1e-12)
    sub_cov = pd.DataFrame(cov_mat, index=risk_cols, columns=risk_cols)

    std = np.sqrt(np.maximum(np.diag(cov_mat), 1e-12))
    corr = cov_mat / np.outer(std, std)
    corr = np.clip(corr, -1.0, 1.0)
    np.fill_diagonal(corr, 1.0)

    dist = np.sqrt(np.clip(0.5 * (1.0 - corr), 0.0, 1.0))
    dist = 0.5 * (dist + dist.T)
    np.fill_diagonal(dist, 0.0)

    condensed = squareform(dist, checks=False)
    link = linkage(condensed, method="single")
    order_idx = leaves_list(link)
    sorted_assets = [risk_cols[int(i)] for i in order_idx]

    weights = pd.Series(1.0, index=sorted_assets, dtype=float)
    clusters: list[list[str]] = [sorted_assets]

    while clusters:
        next_clusters: list[list[str]] = []
        for cl in clusters:
            if len(cl) <= 1:
                continue
            mid = len(cl) // 2
            left = cl[:mid]
            right = cl[mid:]
            var_l = _cluster_var(sub_cov, left)
            var_r = _cluster_var(sub_cov, right)
            denom = var_l + var_r
            alpha = 1.0 - (var_l / denom) if denom > 1e-18 else 0.5
            weights[left] *= alpha
            weights[right] *= 1.0 - alpha
            if len(left) > 1:
                next_clusters.append(left)
            if len(right) > 1:
                next_clusters.append(right)
        clusters = next_clusters

    total = float(weights.sum())
    if total > 0.0:
        weights = weights / total
    return {str(k): float(v) for k, v in weights.items()}


def _as_weight_vec(
    columns: Sequence[str],
    weights_vec: np.ndarray | Sequence[float] | Mapping[str, float],
) -> np.ndarray:
    if isinstance(weights_vec, Mapping):
        return np.array([max(0.0, float(weights_vec.get(c, 0.0))) for c in columns], dtype=float)
    arr = np.asarray(weights_vec, dtype=float).reshape(-1)
    if len(arr) != len(columns):
        raise ValueError(
            f"weights_vec length ({len(arr)}) must match returns_df columns ({len(columns)})."
        )
    return arr


def _portfolio_vol(cov_df: pd.DataFrame, w_vec: np.ndarray) -> float:
    mat = cov_df.to_numpy(dtype=float)
    return float(np.sqrt(max(0.0, float(w_vec @ mat @ w_vec))))


def compute_3horizon_vol(
    returns_df: pd.DataFrame,
    weights_vec: np.ndarray | Sequence[float] | Mapping[str, float],
    ann_factor: float = CRYPTO_ANN_FACTOR,
) -> tuple[float, float, float, float]:
    """Compute 3-horizon annualized ex-ante volatility via Ledoit-Wolf covariance.

    Returns `(ex_ante_vol, vol_7d, vol_30d, vol_90d)` where:
    `ex_ante_vol = max(vol_90d, vol_30d, 0.85 * vol_7d)`.
    """
    if returns_df is None or returns_df.empty:
        return 0.0, 0.0, 0.0, 0.0

    w_vec = _as_weight_vec(list(returns_df.columns), weights_vec)
    if float(np.sum(np.abs(w_vec))) <= 1e-12:
        return 0.0, 0.0, 0.0, 0.0

    cov_90 = ledoit_wolf_cov(returns_df.tail(90), ann_factor=ann_factor)
    cov_30 = ledoit_wolf_cov(returns_df.tail(30), ann_factor=ann_factor)
    cov_7 = ledoit_wolf_cov(returns_df.tail(7), ann_factor=ann_factor)

    vol_90d = _portfolio_vol(cov_90, w_vec)
    vol_30d = _portfolio_vol(cov_30, w_vec)
    vol_7d = _portfolio_vol(cov_7, w_vec)
    ex_ante_vol = max(vol_90d, vol_30d, 0.85 * vol_7d)
    return ex_ante_vol, vol_7d, vol_30d, vol_90d


def evaluate_v_recovery_dd_governor(
    current_dd: float,
    btc_closes: pd.Series | Sequence[float] | np.ndarray,
    dd_step1: float,
    dd_step2: float,
    *,
    dd_mult_l1: float = 0.70,
    dd_mult_l2: float = 0.40,
) -> tuple[float, DDGovernorState]:
    """Evaluate 2-step crypto drawdown governor with fast V-Recovery release.

    States:
    - `V_REBOUND_RELEASED` (`1.0x`): `current_dd <= dd_step1` AND
      `btc_close > sma20 AND btc_ret20 > 0.05 AND btc_vol14 < 0.75`.
    - `THROTTLED_L2` (`dd_mult_l2`, default `0.40x`): `current_dd <= dd_step2`.
    - `THROTTLED_L1` (`dd_mult_l1`, default `0.70x`): `current_dd <= dd_step1`.
    - `NOMINAL` (`1.0x`): otherwise.
    """
    dd = float(current_dd)
    if dd > dd_step1:
        return 1.0, DDGovernorState.NOMINAL

    is_rebounding = False
    if btc_closes is not None:
        s = pd.to_numeric(pd.Series(btc_closes), errors="coerce").dropna().astype(float)
        if len(s) >= 21:
            btc_close = float(s.iloc[-1])
            sma20 = float(s.tail(20).mean())
            base20 = float(s.iloc[-21])
            ret20 = (btc_close / base20 - 1.0) if base20 > 0.0 else 0.0
            log_rets = np.log(s / s.shift(1)).replace([np.inf, -np.inf], np.nan).dropna()
            if len(log_rets) >= 14:
                vol14 = float(log_rets.tail(14).std(ddof=1) * math.sqrt(CRYPTO_ANN_FACTOR))
                is_rebounding = (
                    math.isfinite(vol14)
                    and btc_close > sma20
                    and ret20 > 0.05
                    and vol14 < 0.75
                )

    if is_rebounding:
        return 1.0, DDGovernorState.V_REBOUND_RELEASED
    if dd <= dd_step2:
        return float(dd_mult_l2), DDGovernorState.THROTTLED_L2
    return float(dd_mult_l1), DDGovernorState.THROTTLED_L1


def _format_ts(val: object) -> str:
    if isinstance(val, pd.Timestamp):
        ts = val.tz_localize("UTC") if val.tzinfo is None else val.tz_convert("UTC")
        return ts.isoformat().replace("+00:00", "Z")
    return str(val)


def _extract_month(ts_str: str) -> str:
    if len(ts_str) >= 7 and ts_str[:4].isdigit() and ts_str[4] == "-":
        return ts_str[:7]
    return ts_str


def compute_trend_allocation(
    ohlcv_by_symbol: Mapping[str, pd.DataFrame],
    cfg: ApexConfig,
    current_dd: float = 0.0,
    cached_hrp: dict[str, float] | None = None,
    cached_hrp_month: str | None = None,
) -> TrendAllocation:
    """Compute Sleeve 1 target weights with monthly-cached LW-HRP, 3H vol & DD governor.

    Enforces:
    - Long-only spot exposure (zero directional shorts, zero Sortino conviction tilt).
    - Single-coin cap `<= cfg.max_single_weight` (default `0.40`).
    - Gross exposure `<= 1.00`, with `idle_cash_pct = max(0.0, 1.0 - sum(target_weights))`.
    """
    symbols = [s for s in cfg.core_majors if s in ohlcv_by_symbol]
    close_df = build_close_frame(ohlcv_by_symbol, symbols)

    if close_df.empty:
        dd_mult, dd_state = evaluate_v_recovery_dd_governor(
            current_dd,
            pd.Series(dtype=float),
            cfg.dd_step1,
            cfg.dd_step2,
            dd_mult_l1=cfg.dd_mult_l1,
            dd_mult_l2=cfg.dd_mult_l2,
        )
        return TrendAllocation(
            ts="",
            target_weights={},
            hrp_weights={},
            ex_ante_vol=0.0,
            vol_7d=0.0,
            vol_30d=0.0,
            vol_90d=0.0,
            dd_governor_state=dd_state,
            dd_multiplier=dd_mult,
            gross_exposure=0.0,
            idle_cash_pct=1.0,
            signal_breakdown={"_hrp_month": ""},
        )

    cols = list(close_df.columns)
    ts_str = _format_ts(close_df.index[-1])
    cur_month = _extract_month(ts_str)

    signals, breakdown = compute_trend_signals(ohlcv_by_symbol, cfg)

    log_returns = (
        np.log(close_df / close_df.shift(1))
        .replace([np.inf, -np.inf], np.nan)
        .dropna(how="all")
    )

    # Monthly-cached HRP weights (never includes USDT/CASH).
    used_cache = False
    if cached_hrp and cached_hrp_month == cur_month:
        filtered = {
            k: max(0.0, float(v))
            for k, v in cached_hrp.items()
            if k in cols and str(k).upper() not in EXCLUDED_STABLES
        }
        total = sum(filtered.values())
        if total > 0.0:
            hrp_w = {k: v / total for k, v in filtered.items()}
            used_cache = True
        else:
            hrp_w = {}
    else:
        hrp_w = {}

    if not used_cache:
        cov_hrp = ledoit_wolf_cov(log_returns.tail(180), ann_factor=CRYPTO_ANN_FACTOR)
        hrp_w = hrp_weights(cov_hrp)

    # V-Recovery Drawdown Governor driven by BTC spot closes.
    btc_closes = close_df["BTCUSDT"] if "BTCUSDT" in close_df.columns else pd.Series(dtype=float)
    dd_mult, dd_state = evaluate_v_recovery_dd_governor(
        current_dd,
        btc_closes,
        cfg.dd_step1,
        cfg.dd_step2,
        dd_mult_l1=cfg.dd_mult_l1,
        dd_mult_l2=cfg.dd_mult_l2,
    )

    # Signal-weighted HRP allocation (pure, no Sortino tilt, no shorts).
    raw_active = {s: max(0.0, hrp_w.get(s, 0.0)) * max(0.0, signals.get(s, 0.0)) for s in cols}
    s_sum = sum(raw_active.values())

    if s_sum <= 1e-12:
        breakdown_out = dict(breakdown)
        breakdown_out["_hrp_month"] = cur_month
        breakdown_out["_hrp_cache_hit"] = used_cache
        return TrendAllocation(
            ts=ts_str,
            target_weights={},
            hrp_weights=hrp_w,
            ex_ante_vol=0.0,
            vol_7d=0.0,
            vol_30d=0.0,
            vol_90d=0.0,
            dd_governor_state=dd_state,
            dd_multiplier=dd_mult,
            gross_exposure=0.0,
            idle_cash_pct=1.0,
            signal_breakdown=breakdown_out,
        )

    w_norm_vec = np.array([raw_active[s] / s_sum for s in cols], dtype=float)
    ex_ante_vol, vol_7d, vol_30d, vol_90d = compute_3horizon_vol(
        log_returns,
        w_norm_vec,
        ann_factor=CRYPTO_ANN_FACTOR,
    )

    if ex_ante_vol > 1e-8:
        target_gross = min(1.0, (cfg.vol_target / ex_ante_vol) * s_sum) * dd_mult
    else:
        target_gross = 0.0

    # Apply single-coin cap (default 40%) and gross exposure cap (1.0).
    target_weights: dict[str, float] = {}
    for s in cols:
        w = (raw_active[s] / s_sum) * target_gross
        w = min(max(0.0, w), cfg.max_single_weight)
        if w > 1e-12:
            target_weights[s] = w

    gross = sum(target_weights.values())
    if gross > 1.0:
        scale = 1.0 / gross
        target_weights = {s: w * scale for s, w in target_weights.items()}
        gross = sum(target_weights.values())

    idle_cash_pct = max(0.0, 1.0 - gross)

    breakdown_out = dict(breakdown)
    breakdown_out["_hrp_month"] = cur_month
    breakdown_out["_hrp_cache_hit"] = used_cache

    return TrendAllocation(
        ts=ts_str,
        target_weights=target_weights,
        hrp_weights=hrp_w,
        ex_ante_vol=ex_ante_vol,
        vol_7d=vol_7d,
        vol_30d=vol_30d,
        vol_90d=vol_90d,
        dd_governor_state=dd_state,
        dd_multiplier=dd_mult,
        gross_exposure=gross,
        idle_cash_pct=idle_cash_pct,
        signal_breakdown=breakdown_out,
    )
