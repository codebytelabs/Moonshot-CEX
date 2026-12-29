"""Leakage-free walk-forward backtest engine and Shadow 6H evaluator for Apex v10.

Design notes:
- Uses `365.0` annualization everywhere for 24/7 crypto markets.
- Applies strict next-bar execution (`shift(1)`) so signal bar `t` only earns
  returns from bar `t+1`.
- Lazily imports Sleeve 1 (`trend_signals.py`, `allocator.py`) and Sleeve 2
  (`carry_engine.py`) with faithful pure-NumPy/Pandas fallbacks so validation
  and tests run standalone regardless of parallel module merge order.
- `evaluate_shadow_adaptive_6h` is strictly shadow-only (`0%` capital) and
  never emits executable order intents.
"""

from __future__ import annotations

import math
from typing import Any, Mapping

import numpy as np
import pandas as pd

from .config import CARRY_UNIVERSE_20, CORE_MAJORS, PROFILE_PRESETS, ApexConfig
from .stats import (
    ANN_FACTOR_CRYPTO,
    circular_block_bootstrap_horizons,
    summarize_performance,
)

__all__ = [
    "evaluate_shadow_adaptive_6h",
    "run_apex_walkforward",
]


def _extract_close_series(df: pd.DataFrame) -> pd.Series:
    """Extract a UTC-sorted float close series from an OHLCV DataFrame."""
    if df is None or df.empty:
        return pd.Series(dtype=np.float64)
    col = "close" if "close" in df.columns else ("Close" if "Close" in df.columns else None)
    if col is None:
        raise ValueError(f"OHLCV DataFrame missing 'close' column: {list(df.columns)}")
    s = df[col].astype(np.float64).copy()
    if not isinstance(s.index, pd.DatetimeIndex):
        s.index = pd.to_datetime(s.index, utc=True)
    elif s.index.tz is None:
        s.index = s.index.tz_localize("UTC")
    else:
        s.index = s.index.tz_convert("UTC")
    s = s[~s.index.duplicated(keep="last")].sort_index()
    return s


def _build_close_matrix(ohlcv_by_symbol: Mapping[str, pd.DataFrame]) -> pd.DataFrame:
    """Align per-symbol OHLCV frames into a single close-price matrix."""
    series_map: dict[str, pd.Series] = {}
    for sym, df in ohlcv_by_symbol.items():
        if df is not None and not df.empty:
            series_map[sym.upper()] = _extract_close_series(df)
    if not series_map:
        return pd.DataFrame()
    close_df = pd.DataFrame(series_map).sort_index()
    close_df = close_df.ffill()
    return close_df


def _build_funding_8h_matrix(
    funding_8h: Mapping[str, pd.Series | pd.DataFrame] | pd.DataFrame | None,
    symbols: list[str],
) -> pd.DataFrame:
    """Normalize 8H funding inputs into a UTC-indexed matrix (symbols as columns)."""
    if funding_8h is None:
        return pd.DataFrame(columns=symbols)

    if isinstance(funding_8h, pd.DataFrame):
        if funding_8h.empty:
            return pd.DataFrame(columns=symbols)
        mat = funding_8h.copy()
        mat.columns = [str(c).upper() for c in mat.columns]
    else:
        series_map: dict[str, pd.Series] = {}
        for sym, obj in funding_8h.items():
            if obj is None or len(obj) == 0:
                continue
            if isinstance(obj, pd.DataFrame):
                if "funding_rate" in obj.columns:
                    s = obj["funding_rate"].astype(np.float64)
                elif "fundingRate" in obj.columns:
                    s = obj["fundingRate"].astype(np.float64)
                else:
                    s = obj.iloc[:, 0].astype(np.float64)
            else:
                s = obj.astype(np.float64)
            s = s.copy()
            if not isinstance(s.index, pd.DatetimeIndex):
                s.index = pd.to_datetime(s.index, utc=True)
            elif s.index.tz is None:
                s.index = s.index.tz_localize("UTC")
            else:
                s.index = s.index.tz_convert("UTC")
            series_map[str(sym).upper()] = s[~s.index.duplicated(keep="last")].sort_index()
        if not series_map:
            return pd.DataFrame(columns=symbols)
        mat = pd.DataFrame(series_map).sort_index()

    if not isinstance(mat.index, pd.DatetimeIndex):
        mat.index = pd.to_datetime(mat.index, utc=True)
    elif mat.index.tz is None:
        mat.index = mat.index.tz_localize("UTC")
    else:
        mat.index = mat.index.tz_convert("UTC")

    keep = [s for s in symbols if s in mat.columns]
    if not keep:
        keep = list(mat.columns)
    return mat[keep].astype(np.float64).fillna(0.0)


def _try_import_allocator() -> tuple[Any | None, Any | None, Any | None, Any | None]:
    """Lazily import Ticket 03 allocator helpers when available."""
    try:
        from .allocator import (  # type: ignore[import-not-found]
            compute_3horizon_vol,
            evaluate_v_recovery_dd_governor,
            hrp_weights,
            ledoit_wolf_cov,
        )

        return ledoit_wolf_cov, hrp_weights, compute_3horizon_vol, evaluate_v_recovery_dd_governor
    except Exception:
        return None, None, None, None


def _try_import_trend_signals() -> Any | None:
    """Lazily import Ticket 03 dual-momentum helper when available."""
    try:
        from .trend_signals import compute_donchian_ensemble  # type: ignore[import-not-found]

        return compute_donchian_ensemble
    except Exception:
        return None


def _fallback_blended_donchian(
    close_df: pd.DataFrame,
    lookbacks: tuple[int, ...] = (10, 20, 40, 80, 120, 200),
) -> pd.DataFrame:
    """Pure zero-lookahead 6-lookback Donchian breakout ensemble in [0, 1]."""
    if close_df.empty:
        return pd.DataFrame()
    total = pd.DataFrame(0.0, index=close_df.index, columns=close_df.columns)
    for lb in lookbacks:
        lb_clean = max(2, int(lb))
        hi = close_df.rolling(lb_clean, min_periods=lb_clean).max()
        lo = close_df.rolling(lb_clean, min_periods=lb_clean).min()
        mid = 0.5 * (hi + lo)
        total += (close_df > mid).astype(np.float64)
    return total / float(len(lookbacks))


def _compute_daily_trend_signals(
    close_df: pd.DataFrame,
    trend_mode: str,
    lookback_scale: float,
) -> pd.DataFrame:
    """Compute strictly causal `[0.0, 1.0]` signal matrix for Sleeve 1 majors."""
    fast_lb = max(5, int(round(60 * lookback_scale)))
    slow_lb = max(10, int(round(120 * lookback_scale)))
    ema_len = max(20, int(round(200 * lookback_scale)))

    ret_fast = close_df.pct_change(fast_lb, fill_method=None)
    ret_slow = close_df.pct_change(slow_lb, fill_method=None)
    score = 0.5 * ret_fast + 0.5 * ret_slow
    ema = close_df.ewm(span=ema_len, adjust=False, min_periods=min(ema_len, 20)).mean()
    eligible = (score > 0.0) & (close_df > ema) & score.notna()

    # T5 Dual Momentum Top-2 (vectorized row-wise rank, zero lookahead)
    masked_score = score.where(eligible, np.nan)
    ranks = masked_score.rank(axis=1, ascending=False, method="first")
    dm_top2 = ((ranks <= 2.0) & eligible).astype(np.float64)

    if trend_mode == "dual_momentum_top2":
        return dm_top2

    scaled_lbs = tuple(max(3, int(round(lb * lookback_scale))) for lb in (10, 20, 40, 80, 120, 200))
    donchian_fn = _try_import_trend_signals()
    if donchian_fn is not None:
        try:
            don_cols = {
                col: donchian_fn(close_df[col], lookbacks=scaled_lbs)
                for col in close_df.columns
            }
            donchian = pd.DataFrame(don_cols, index=close_df.index).fillna(0.0).clip(0.0, 1.0)
        except Exception:
            donchian = _fallback_blended_donchian(close_df, scaled_lbs)
    else:
        donchian = _fallback_blended_donchian(close_df, scaled_lbs)

    if trend_mode == "blended_donchian":
        return donchian
    if trend_mode == "donchian_dual_mom_hybrid":
        return 0.5 * dm_top2 + 0.5 * donchian
    raise ValueError(f"Unsupported trend_mode '{trend_mode}'")


def _fallback_inv_vol_weights(returns_window: pd.DataFrame) -> np.ndarray:
    """Positive-definite fallback inverse-vol risk-parity weights summing to 1."""
    n = returns_window.shape[1]
    if n == 0:
        return np.empty(0, dtype=np.float64)
    if n == 1:
        return np.array([1.0], dtype=np.float64)
    vols = returns_window.std(ddof=1).to_numpy(dtype=np.float64) * math.sqrt(ANN_FACTOR_CRYPTO)
    vols = np.where(np.isfinite(vols) & (vols > 1e-6), vols, np.nan)
    if np.all(np.isnan(vols)):
        return np.full(n, 1.0 / n, dtype=np.float64)
    med = float(np.nanmedian(vols))
    vols = np.where(np.isfinite(vols), vols, max(med, 0.25))
    inv = 1.0 / np.maximum(vols, 1e-4)
    return inv / np.sum(inv)


def _fallback_3h_vol(returns_df: pd.DataFrame, weights: np.ndarray) -> float:
    """Compute ex-ante 3-horizon annualized portfolio vol: max(90d, 30d, 0.85*7d)."""
    if returns_df.empty or weights.size == 0:
        return 0.35
    port = returns_df.to_numpy(dtype=np.float64) @ weights
    port = port[np.isfinite(port)]
    if port.size < 5:
        return 0.35

    def _window_vol(win: int) -> float:
        sub = port[-win:] if port.size >= win else port
        if sub.size < 2:
            return 0.0
        s = float(np.std(sub, ddof=1))
        return s * math.sqrt(ANN_FACTOR_CRYPTO) if math.isfinite(s) else 0.0

    v90 = _window_vol(90)
    v30 = _window_vol(30)
    v7 = _window_vol(7)
    ex_ante = max(v90, v30, 0.85 * v7)
    return ex_ante if ex_ante > 1e-4 else 0.35


def _fallback_dd_multiplier(
    current_dd: float,
    btc_closes: np.ndarray,
    dd_step1: float,
    dd_step2: float,
    dd_mult_l1: float,
    dd_mult_l2: float,
) -> float:
    """Pure V-Recovery drawdown governor matching Ticket 03 contract."""
    if current_dd > dd_step1:
        return 1.0
    if btc_closes.size >= 21:
        btc_now = float(btc_closes[-1])
        sma20 = float(np.mean(btc_closes[-20:]))
        prev20 = float(btc_closes[-21])
        ret20 = (btc_now / prev20 - 1.0) if prev20 > 0 else 0.0
        rets14 = np.diff(btc_closes[-15:]) / np.maximum(btc_closes[-15:-1], 1e-12)
        vol14 = float(np.std(rets14, ddof=1) * math.sqrt(ANN_FACTOR_CRYPTO)) if rets14.size >= 2 else 1.0
        if btc_now > sma20 and ret20 > 0.05 and vol14 < 0.75:
            return 1.0
    if current_dd <= dd_step2:
        return dd_mult_l2
    return dd_mult_l1


def _simulate_carry_daily(
    index: pd.DatetimeIndex,
    funding_mat: pd.DataFrame,
    idle_budget_arr: np.ndarray,
    cfg: ApexConfig,
    fee_mult: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Run causal daily hysteresis carry overlay funded strictly by idle cash.

    Returns `(carry_ret_arr, carry_turnover_arr, carry_gross_exposure_arr)`.
    Decision at end of day `t` earns funding on day `t+1` (zero lookahead).
    """
    n_days = len(index)
    carry_ret = np.zeros(n_days, dtype=np.float64)
    carry_to = np.zeros(n_days, dtype=np.float64)
    carry_exp = np.zeros(n_days, dtype=np.float64)

    if funding_mat.empty or n_days == 0:
        return carry_ret, carry_to, carry_exp

    syms = list(funding_mat.columns)
    # Aggregate 8H funding to UTC calendar days: daily rate, 24h mean APR, 72h mean APR, min single 8h rate.
    daily_sum = funding_mat.resample("1D").sum(min_count=1).reindex(index).fillna(0.0)
    daily_24h_apr = (funding_mat.resample("1D").mean().rolling(1, min_periods=1).mean() * 3.0 * ANN_FACTOR_CRYPTO).reindex(index).fillna(0.0)
    daily_72h_apr = (funding_mat.resample("1D").mean().rolling(3, min_periods=1).mean() * 3.0 * ANN_FACTOR_CRYPTO).reindex(index).fillna(0.0)
    daily_min_8h = funding_mat.resample("1D").min().reindex(index).fillna(0.0)

    # Round-trip entry/exit cost per leg pair scaled by perp+spot costs.
    side_cost_rate = ((cfg.spot_cost_bps_side + cfg.perp_cost_bps_side) / 10_000.0) * fee_mult

    # Held positions: sym -> (notional_fraction, hold_days)
    held: dict[str, tuple[float, int]] = {}
    min_hold_days = max(1, int(math.ceil(cfg.carry_min_hold_epochs / 3.0)))

    for t in range(n_days):
        # 1) Earn funding & mark exposure from positions decided at t-1.
        if held:
            row_sum = daily_sum.iloc[t]
            day_funding = 0.0
            total_notional = 0.0
            for sym, (notional_frac, hold_days) in list(held.items()):
                perp_notional = notional_frac * cfg.carry_capital_eff
                day_funding += perp_notional * float(row_sum.get(sym, 0.0))
                total_notional += notional_frac
                held[sym] = (notional_frac, hold_days + 1)
            carry_ret[t] += day_funding
            carry_exp[t] = total_notional

        # 2) Decide carry rebalancing using information observed through close of day t.
        apr24 = daily_24h_apr.iloc[t]
        apr72 = daily_72h_apr.iloc[t]
        min8h = daily_min_8h.iloc[t]
        budget = min(max(0.0, float(idle_budget_arr[t])), 0.90)

        exits: list[str] = []
        for sym, (_, hold_days) in held.items():
            if float(min8h.get(sym, 0.0)) < cfg.carry_emergency_rate_8h:
                exits.append(sym)
            elif hold_days >= min_hold_days and float(apr72.get(sym, 0.0)) < cfg.carry_exit_apr_72h:
                exits.append(sym)

        turnover_today = 0.0
        for sym in exits:
            notional_frac, _ = held.pop(sym)
            turnover_today += notional_frac

        # Eligible candidates not currently held.
        candidates = [
            (float(apr72[sym]), sym)
            for sym in syms
            if sym not in held
            and float(apr24[sym]) >= cfg.carry_entry_apr_24h
            and float(apr72[sym]) >= cfg.carry_entry_apr_72h
        ]
        candidates.sort(reverse=True)

        # Anti-churn rotation when all slots are full.
        if len(held) >= cfg.carry_max_slots and candidates:
            eligible_held = [
                (float(apr72.get(sym, 0.0)), sym)
                for sym, (_, hold_days) in held.items()
                if hold_days >= min_hold_days
            ]
            if eligible_held:
                eligible_held.sort()
                worst_apr, worst_sym = eligible_held[0]
                best_apr, best_sym = candidates[0]
                if (best_apr - worst_apr) >= cfg.carry_swap_buffer_apr:
                    old_frac, _ = held.pop(worst_sym)
                    held[best_sym] = (old_frac, 0)
                    turnover_today += 2.0 * old_frac
                    candidates = candidates[1:]

        # Fill open slots up to max_slots.
        open_slots = cfg.carry_max_slots - len(held)
        if open_slots > 0 and candidates and budget > 0.01:
            slot_target = budget / float(cfg.carry_max_slots)
            used = sum(v[0] for v in held.values())
            for _, sym in candidates[:open_slots]:
                alloc = min(slot_target, max(0.0, budget - used))
                if alloc <= 0.01:
                    break
                held[sym] = (alloc, 0)
                used += alloc
                turnover_today += alloc

        # Scale down proportionally if Trend Sleeve reclaimed idle cash.
        total_held = sum(v[0] for v in held.values())
        if total_held > budget + 1e-9:
            scale = budget / total_held if total_held > 0 else 0.0
            for sym in list(held.keys()):
                old_frac, hold_days = held[sym]
                new_frac = old_frac * scale
                turnover_today += abs(old_frac - new_frac)
                if new_frac <= 1e-4:
                    del held[sym]
                else:
                    held[sym] = (new_frac, hold_days)

        if turnover_today > 0.0:
            cost = turnover_today * cfg.carry_capital_eff * side_cost_rate
            carry_to[t] = turnover_today
            # Charge rebalance cost on the NEXT bar (when order executes) to avoid peeking.
            if t + 1 < n_days:
                carry_ret[t + 1] -= cost

    return carry_ret, carry_to, carry_exp


def _split_is_oos(
    daily_returns: pd.Series,
    turnover_daily: pd.Series,
    n_trials: int,
) -> tuple[dict[str, float], dict[str, float]]:
    """Split into IS (2022-2024) / OOS (2025+) when applicable, else 60/40."""
    if daily_returns.empty:
        empty = summarize_performance([], n_trials=n_trials)
        return empty, empty

    idx = daily_returns.index
    has_2025 = bool((idx >= pd.Timestamp("2025-01-01", tz="UTC")).any())
    has_2024 = bool((idx <= pd.Timestamp("2024-12-31", tz="UTC")).any())
    if has_2024 and has_2025:
        is_mask = idx <= pd.Timestamp("2024-12-31 23:59:59", tz="UTC")
        oos_mask = idx >= pd.Timestamp("2025-01-01", tz="UTC")
    else:
        cut = max(1, int(len(daily_returns) * 0.6))
        is_mask = np.arange(len(daily_returns)) < cut
        oos_mask = ~is_mask

    is_m = summarize_performance(daily_returns[is_mask], turnover_daily[is_mask], n_trials=n_trials)
    oos_m = summarize_performance(daily_returns[oos_mask], turnover_daily[oos_mask], n_trials=n_trials)
    return is_m, oos_m


def run_apex_walkforward(
    d1_ohlcv: Mapping[str, pd.DataFrame],
    funding_8h: Mapping[str, pd.Series | pd.DataFrame] | pd.DataFrame | None = None,
    profile: str = "balanced",
    fee_mult: float = 1.0,
    trend_mode: str | None = None,
    lookback_scale: float = 1.0,
    vol_target_override: float | None = None,
    include_perturbation_suite: bool = True,
    n_mc_paths: int = 2000,
    seed: int = 42,
    n_trials: int = 12,
) -> dict[str, Any]:
    """Run leakage-free next-bar walk-forward backtest for Apex Crypto v10.

    Combines Sleeve 1 (Dual Momentum Top-2 / Donchian hybrid + monthly LW-HRP/IV
    + 3-horizon vol targeting + V-Recovery DD Governor + 6% hysteresis band) and
    Sleeve 2 (hysteresis delta-neutral funding carry on idle cash).
    """
    profile_key = profile.strip().lower()
    if profile_key not in PROFILE_PRESETS:
        raise ValueError(
            f"Unknown profile '{profile}'. Expected one of {tuple(PROFILE_PRESETS)}."
        )
    preset = PROFILE_PRESETS[profile_key]
    effective_mode = trend_mode if trend_mode is not None else preset.trend_mode
    effective_vol_target = float(vol_target_override) if vol_target_override is not None else preset.vol_target
    cfg = ApexConfig(
        profile=preset.name,
        vol_target=effective_vol_target,
        trend_mode=effective_mode,
        carry_capital_eff=preset.carry_capital_eff,
        dd_step1=preset.dd_step1,
        dd_step2=preset.dd_step2,
    )

    close_all = _build_close_matrix(d1_ohlcv)
    if close_all.empty or len(close_all) < 2:
        empty_s = pd.Series(dtype=np.float64)
        empty_m = summarize_performance([], n_trials=n_trials)
        empty_mc = circular_block_bootstrap_horizons([], n_paths=n_mc_paths, seed=seed)
        return {
            "profile": cfg.profile,
            "trend_mode": cfg.trend_mode,
            "fee_mult": float(fee_mult),
            "lookback_scale": float(lookback_scale),
            "n_days": 0,
            "daily_returns": empty_s,
            "turnover_daily": empty_s,
            "equity_curve": empty_s,
            "gross_exposure": empty_s,
            "carry_exposure": empty_s,
            "full": empty_m,
            "is_split": empty_m,
            "oos_split": empty_m,
            "by_year": {},
            "mc_1m": empty_mc["1m"],
            "mc_3m": empty_mc["3m"],
            "mc_1y": empty_mc["1y"],
        }

    # Select Core-5 majors present in input (fall back to all provided if synthetic names differ).
    majors = [s for s in CORE_MAJORS if s in close_all.columns]
    if not majors:
        majors = list(close_all.columns[:5])
    close_m = close_all[majors].copy()
    asset_rets = close_m.pct_change(fill_method=None).fillna(0.0)
    index = close_m.index
    n_days = len(index)
    n_assets = len(majors)

    signals_df = _compute_daily_trend_signals(close_m, cfg.trend_mode, float(lookback_scale))
    lw_fn, hrp_fn, vol3_fn, dd_fn = _try_import_allocator()

    btc_col = "BTCUSDT" if "BTCUSDT" in close_m.columns else majors[0]
    btc_closes_all = close_m[btc_col].to_numpy(dtype=np.float64)

    spot_cost_rate = (cfg.spot_cost_bps_side / 10_000.0) * float(fee_mult)
    held_w = np.zeros(n_assets, dtype=np.float64)
    pending_target_w = np.zeros(n_assets, dtype=np.float64)

    cached_month: tuple[int, int] | None = None
    cached_base_w = np.full(n_assets, 1.0 / n_assets, dtype=np.float64)

    trend_ret = np.zeros(n_days, dtype=np.float64)
    trend_to = np.zeros(n_days, dtype=np.float64)
    gross_exp = np.zeros(n_days, dtype=np.float64)
    idle_cash = np.ones(n_days, dtype=np.float64)

    eq = 1.0
    hwm = 1.0

    sig_arr = signals_df.to_numpy(dtype=np.float64)
    ret_arr = asset_rets.to_numpy(dtype=np.float64)

    for t in range(n_days):
        # 1) Execute rebalance decided at close of t-1 and earn bar t return.
        trade_delta = pending_target_w - held_w
        day_turnover = float(np.sum(np.abs(trade_delta)))
        day_cost = day_turnover * spot_cost_rate
        held_w = pending_target_w.copy()

        day_r = float(np.dot(held_w, ret_arr[t])) - day_cost
        trend_ret[t] = day_r
        trend_to[t] = day_turnover
        gross_exp[t] = float(np.sum(held_w))
        idle_cash[t] = max(0.0, 1.0 - gross_exp[t])

        eq *= max(1e-6, 1.0 + day_r)
        if eq > hwm:
            hwm = eq
        current_dd = (eq / hwm) - 1.0

        # 2) Compute NEXT-bar target weights using strictly data <= t (zero lookahead).
        ts = index[t]
        month_key = (int(ts.year), int(ts.month))
        if cached_month != month_key and t >= 10:
            win_start = max(0, t - 179)
            win = asset_rets.iloc[win_start : t + 1]
            if lw_fn is not None and hrp_fn is not None:
                try:
                    cov = lw_fn(win, ann_factor=ANN_FACTOR_CRYPTO)
                    w_ser = hrp_fn(cov)
                    w_vec = np.array([float(w_ser.get(s, 0.0)) for s in majors], dtype=np.float64)
                    if np.sum(w_vec) > 0:
                        cached_base_w = w_vec / np.sum(w_vec)
                    else:
                        cached_base_w = _fallback_inv_vol_weights(win)
                except Exception:
                    cached_base_w = _fallback_inv_vol_weights(win)
            else:
                cached_base_w = _fallback_inv_vol_weights(win)
            cached_month = month_key

        sig_t = np.clip(sig_arr[t], 0.0, 1.0)
        raw_w = cached_base_w * sig_t
        raw_sum = float(np.sum(raw_w))

        if raw_sum <= 1e-9:
            desired_w = np.zeros(n_assets, dtype=np.float64)
        else:
            unit_w = raw_w / raw_sum
            # Apply single-coin cap before scaling exposure.
            unit_w = np.minimum(unit_w, cfg.max_single_weight)
            u_sum = float(np.sum(unit_w))
            if u_sum > 1e-9:
                # Re-normalize softly while respecting max_single_weight ceiling.
                if u_sum < 1.0 and np.any(unit_w < cfg.max_single_weight):
                    pass
                w_vol_win = asset_rets.iloc[max(0, t - 119) : t + 1]
                if vol3_fn is not None:
                    try:
                        ex_vol = float(vol3_fn(w_vol_win, unit_w / u_sum))
                    except Exception:
                        ex_vol = _fallback_3h_vol(w_vol_win, unit_w / u_sum)
                else:
                    ex_vol = _fallback_3h_vol(w_vol_win, unit_w / u_sum)

                if dd_fn is not None:
                    try:
                        dd_mult, _ = dd_fn(
                            current_dd,
                            btc_closes_all[: t + 1],
                            cfg.dd_step1,
                            cfg.dd_step2,
                        )
                        dd_mult = float(dd_mult)
                    except Exception:
                        dd_mult = _fallback_dd_multiplier(
                            current_dd,
                            btc_closes_all[: t + 1],
                            cfg.dd_step1,
                            cfg.dd_step2,
                            cfg.dd_mult_l1,
                            cfg.dd_mult_l2,
                        )
                else:
                    dd_mult = _fallback_dd_multiplier(
                        current_dd,
                        btc_closes_all[: t + 1],
                        cfg.dd_step1,
                        cfg.dd_step2,
                        cfg.dd_mult_l1,
                        cfg.dd_mult_l2,
                    )

                s_sum = float(np.sum(sig_t))
                target_gross = min(1.0, (cfg.vol_target / max(ex_vol, 1e-4)) * s_sum) * dd_mult
                desired_w = np.minimum((unit_w / u_sum) * target_gross, cfg.max_single_weight)
            else:
                desired_w = np.zeros(n_assets, dtype=np.float64)

        # 3) Apply 6% hysteresis drift band (always allow full exit to 0).
        next_w = held_w.copy()
        for i in range(n_assets):
            if desired_w[i] <= 1e-9 and held_w[i] > 0.0:
                next_w[i] = 0.0
            elif abs(desired_w[i] - held_w[i]) >= cfg.hysteresis_band:
                next_w[i] = desired_w[i]
        pending_target_w = next_w

    # Sleeve 2: hysteresis delta-neutral funding carry funded strictly by idle cash.
    carry_syms = [s for s in CARRY_UNIVERSE_20 if s in close_all.columns]
    if not carry_syms:
        carry_syms = list(close_all.columns)
    funding_mat = _build_funding_8h_matrix(funding_8h, carry_syms)
    carry_ret, carry_to, carry_exp = _simulate_carry_daily(
        index=index,
        funding_mat=funding_mat,
        idle_budget_arr=idle_cash,
        cfg=cfg,
        fee_mult=float(fee_mult),
    )

    total_ret = pd.Series(trend_ret + carry_ret, index=index, name="daily_return")
    total_to = pd.Series(trend_to + carry_to, index=index, name="turnover_daily")
    eq_curve = (1.0 + total_ret.clip(lower=-0.999999)).cumprod()
    gross_s = pd.Series(gross_exp, index=index, name="trend_gross_exposure")
    carry_s = pd.Series(carry_exp, index=index, name="carry_exposure")

    full_m = summarize_performance(total_ret, total_to, n_trials=n_trials, ann_factor=ANN_FACTOR_CRYPTO)
    is_m, oos_m = _split_is_oos(total_ret, total_to, n_trials=n_trials)
    by_year = {
        str(yr): summarize_performance(
            grp,
            total_to.loc[grp.index],
            n_trials=n_trials,
            ann_factor=ANN_FACTOR_CRYPTO,
        )
        for yr, grp in total_ret.groupby(total_ret.index.year)
        if len(grp) > 0
    }
    mc_horizons = circular_block_bootstrap_horizons(
        total_ret,
        horizons=(30, 90, 365),
        block_len=7,
        n_paths=n_mc_paths,
        seed=seed,
    )

    result: dict[str, Any] = {
        "profile": cfg.profile,
        "trend_mode": cfg.trend_mode,
        "fee_mult": float(fee_mult),
        "lookback_scale": float(lookback_scale),
        "n_days": n_days,
        "daily_returns": total_ret,
        "turnover_daily": total_to,
        "equity_curve": eq_curve,
        "gross_exposure": gross_s,
        "carry_exposure": carry_s,
        "full": full_m,
        "is_split": is_m,
        "oos_split": oos_m,
        "by_year": by_year,
        "mc_1m": mc_horizons["1m"],
        "mc_3m": mc_horizons["3m"],
        "mc_1y": mc_horizons["1y"],
    }

    if include_perturbation_suite:
        stress = run_apex_walkforward(
            d1_ohlcv=d1_ohlcv,
            funding_8h=funding_8h,
            profile=cfg.profile,
            fee_mult=2.0,
            trend_mode=cfg.trend_mode,
            lookback_scale=lookback_scale,
            vol_target_override=effective_vol_target,
            include_perturbation_suite=False,
            n_mc_paths=min(n_mc_paths, 500),
            seed=seed,
            n_trials=n_trials,
        )
        stab_m20 = run_apex_walkforward(
            d1_ohlcv=d1_ohlcv,
            funding_8h=funding_8h,
            profile=cfg.profile,
            fee_mult=fee_mult,
            trend_mode=cfg.trend_mode,
            lookback_scale=lookback_scale * 0.80,
            vol_target_override=effective_vol_target,
            include_perturbation_suite=False,
            n_mc_paths=min(n_mc_paths, 500),
            seed=seed,
            n_trials=n_trials,
        )
        stab_p20 = run_apex_walkforward(
            d1_ohlcv=d1_ohlcv,
            funding_8h=funding_8h,
            profile=cfg.profile,
            fee_mult=fee_mult,
            trend_mode=cfg.trend_mode,
            lookback_scale=lookback_scale * 1.20,
            vol_target_override=effective_vol_target,
            include_perturbation_suite=False,
            n_mc_paths=min(n_mc_paths, 500),
            seed=seed,
            n_trials=n_trials,
        )
        result["stress_2x"] = stress["full"]
        result["stability"] = {
            "minus_20pct": stab_m20["full"],
            "plus_20pct": stab_p20["full"],
        }

    return result


def evaluate_shadow_adaptive_6h(
    h6_ohlcv: Mapping[str, pd.DataFrame],
    funding_8h: Mapping[str, pd.Series | pd.DataFrame] | pd.DataFrame | None = None,
    fee_bps_side: float = 12.0,
    vol_target: float = 0.35,
    lookback_bars: int = 80,
) -> dict[str, Any]:
    """Shadow-only (`0%` capital) evaluator for `arXiv:2602.11708` 6H adaptive trend.

    Tracks whether lower-turnover 6H momentum overcomes execution cost drag
    without allocating capital or emitting executable order intents.
    """
    _ = funding_8h  # Reserved for future funding-adjusted 6H research comparisons.
    base_payload: dict[str, Any] = {
        "strategy": "Shadow_Adaptive_6H_arXiv2602.11708",
        "shadow_only": True,
        "capital_allocation_pct": 0.0,
        "executable_orders": [],
        "order_intents": [],
    }

    close_df = _build_close_matrix(h6_ohlcv)
    if close_df.empty or len(close_df) < max(8, lookback_bars // 4):
        empty_m = summarize_performance([], n_trials=12, ann_factor=ANN_FACTOR_CRYPTO)
        base_payload.update(
            {
                "n_bars_6h": int(len(close_df)),
                "n_days": 0,
                "gross_metrics": empty_m,
                "net_metrics": empty_m,
                "cost_drag_cagr_pct": 0.0,
                "beats_cost_drag": False,
                "verdict": "INSUFFICIENT_DATA_SHADOW_ONLY",
            }
        )
        return base_payload

    bars_per_year = ANN_FACTOR_CRYPTO * 4.0  # 4 x 6H bars per UTC day
    lb = max(8, int(lookback_bars))
    fast_lb = max(4, lb // 2)

    rets = close_df.pct_change(fill_method=None).fillna(0.0)
    mom = 0.5 * close_df.pct_change(fast_lb, fill_method=None) + 0.5 * close_df.pct_change(lb, fill_method=None)
    ema = close_df.ewm(span=lb * 2, adjust=False, min_periods=min(lb, 20)).mean()
    vol = rets.rolling(lb, min_periods=min(lb, 16)).std(ddof=1) * math.sqrt(bars_per_year)
    vol = vol.replace(0.0, np.nan)

    # Volatility-scaled long-only adaptive signal capped to 40% per coin / 100% gross.
    active = ((mom > 0.0) & (close_df > ema)).astype(np.float64)
    n_syms = float(max(1, close_df.shape[1]))
    raw_w = active * (float(vol_target) / vol.clip(lower=0.10)).fillna(0.0) / n_syms
    raw_w = raw_w.clip(0.0, 0.40)
    gross = raw_w.sum(axis=1)
    scale = np.where(gross > 1.0, 1.0 / np.maximum(gross, 1e-12), 1.0)
    target_w = raw_w.mul(scale, axis=0)

    # Strict next-bar execution: shift target weights by 1 6H bar.
    held_w = target_w.shift(1).fillna(0.0)
    turnover_6h = held_w.diff().abs().fillna(0.0).sum(axis=1)
    cost_rate = float(fee_bps_side) / 10_000.0

    gross_ret_6h = (held_w * rets).sum(axis=1)
    net_ret_6h = gross_ret_6h - turnover_6h * cost_rate

    gross_daily = (1.0 + gross_ret_6h.clip(lower=-0.999999)).resample("1D").prod() - 1.0
    net_daily = (1.0 + net_ret_6h.clip(lower=-0.999999)).resample("1D").prod() - 1.0
    turnover_daily = turnover_6h.resample("1D").sum()

    gross_m = summarize_performance(gross_daily, turnover_daily, n_trials=12, ann_factor=ANN_FACTOR_CRYPTO)
    net_m = summarize_performance(net_daily, turnover_daily, n_trials=12, ann_factor=ANN_FACTOR_CRYPTO)
    cost_drag = round(float(gross_m["cagr"] - net_m["cagr"]), 2)
    beats_drag = bool(net_m["cagr"] > 0.0 and net_m["sharpe"] > 0.5)

    base_payload.update(
        {
            "n_bars_6h": int(len(close_df)),
            "n_days": int(len(net_daily)),
            "gross_metrics": gross_m,
            "net_metrics": net_m,
            "cost_drag_cagr_pct": cost_drag,
            "beats_cost_drag": beats_drag,
            "verdict": "PROMISING_KEEP_SHADOW" if beats_drag else "STAY_SHADOW_COST_DRAG",
        }
    )
    return base_payload
