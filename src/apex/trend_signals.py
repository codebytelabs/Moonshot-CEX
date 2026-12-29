"""Pure, zero-lookahead 1D trend signals for Moonshot-CEX v10 (Apex Crypto).

Default champion (T5): Dual Momentum Top-2 Majors on Core-5 liquid spot pairs.
Optional modes:
- donchian_dual_mom_hybrid (T8): 50/50 blend of Dual Momentum Top-2 and Blended Donchian.
- blended_donchian (T1): 50/50 blend of Donchian 20/10+EMA200 breakout and 6-lookback ensemble.

All functions are pure and strictly causal (no network, DB, or file I/O).
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from src.apex.config import ApexConfig

DEFAULT_DONCHIAN_LOOKBACKS: tuple[int, ...] = (10, 20, 40, 80, 120, 200)


def _get_col(df: pd.DataFrame, name: str) -> pd.Series | None:
    """Return a float Series for `name` (case-insensitive) or None if absent."""
    if name in df.columns:
        return pd.to_numeric(df[name], errors="coerce").astype(float)
    lower_map = {str(c).lower(): c for c in df.columns}
    key = lower_map.get(name.lower())
    if key is None:
        return None
    return pd.to_numeric(df[key], errors="coerce").astype(float)


def _normalized_index(df: pd.DataFrame) -> pd.Index:
    """Prefer explicit DatetimeIndex; promote 'timestamp'/'date' column if RangeIndex."""
    if isinstance(df.index, pd.DatetimeIndex):
        return df.index
    if isinstance(df.index, pd.RangeIndex):
        lower_map = {str(c).lower(): c for c in df.columns}
        for candidate in ("timestamp", "ts", "date", "open_time"):
            if candidate in lower_map:
                vals = df[lower_map[candidate]]
                try:
                    return pd.DatetimeIndex(pd.to_datetime(vals, utc=True))
                except Exception:
                    return pd.Index(vals)
    return df.index


def _extract_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    """Normalize a single symbol OHLCV frame with sorted unique index."""
    if df is None or df.empty:
        return pd.DataFrame(columns=["high", "low", "close"], dtype=float)
    close = _get_col(df, "close")
    if close is None:
        raise ValueError("OHLCV DataFrame must contain a 'close' column.")
    high = _get_col(df, "high")
    low = _get_col(df, "low")
    idx = _normalized_index(df)
    out = pd.DataFrame(
        {
            "close": close.to_numpy(dtype=float),
            "high": (high if high is not None else close).to_numpy(dtype=float),
            "low": (low if low is not None else close).to_numpy(dtype=float),
        },
        index=idx,
    )
    out = out.sort_index(kind="mergesort")
    out = out[~out.index.duplicated(keep="last")]
    return out


def build_close_frame(
    ohlcv_by_symbol: Mapping[str, pd.DataFrame],
    symbols: Sequence[str],
) -> pd.DataFrame:
    """Align daily close series for ordered `symbols` with causal forward-fill."""
    series_map: dict[str, pd.Series] = {}
    for sym in symbols:
        df = ohlcv_by_symbol.get(sym)
        if df is None or df.empty:
            continue
        norm = _extract_ohlcv(df)
        if norm.empty:
            continue
        series_map[sym] = norm["close"]
    if not series_map:
        return pd.DataFrame(dtype=float)
    close_df = pd.DataFrame(series_map).sort_index(kind="mergesort")
    # Causal forward-fill only; never backfill future prices.
    return close_df.ffill()


def compute_dual_momentum_top2(
    close_df: pd.DataFrame,
    fast_lb: int = 60,
    slow_lb: int = 120,
    ema_len: int = 200,
    top_k: int = 2,
) -> pd.DataFrame:
    """Compute causal T5 Dual Momentum Top-K signals ({0.0, 1.0}) on daily closes.

    At each closed bar `t`:
    - `score = 0.5 * ret_fast + 0.5 * ret_slow`
    - Eligible iff `score > 0` AND `close > ema_len EMA` (all finite)
    - Selects up to `top_k` highest-scoring eligible symbols (`1.0`, others `0.0`).
    """
    if close_df is None or close_df.empty or top_k <= 0:
        return pd.DataFrame(
            0.0,
            index=close_df.index if close_df is not None else pd.Index([]),
            columns=close_df.columns if close_df is not None else pd.Index([]),
            dtype=float,
        )

    closes = close_df.astype(float)
    ret_fast = closes.pct_change(fast_lb, fill_method=None)
    ret_slow = closes.pct_change(slow_lb, fill_method=None)
    score = 0.5 * ret_fast + 0.5 * ret_slow
    ema = closes.ewm(span=ema_len, adjust=False).mean()

    close_arr = closes.to_numpy(dtype=float)
    score_arr = score.to_numpy(dtype=float)
    ema_arr = ema.to_numpy(dtype=float)

    n_rows, n_cols = close_arr.shape
    sig_arr = np.zeros((n_rows, n_cols), dtype=float)

    for i in range(n_rows):
        candidates: list[tuple[float, int]] = []
        for j in range(n_cols):
            c = close_arr[i, j]
            s = score_arr[i, j]
            e = ema_arr[i, j]
            if math.isfinite(c) and math.isfinite(s) and math.isfinite(e):
                if s > 0.0 and c > e:
                    candidates.append((s, j))
        if not candidates:
            continue
        # Deterministic sort: highest score first, tie-break by column order.
        candidates.sort(key=lambda item: (-item[0], item[1]))
        for _, col_idx in candidates[:top_k]:
            sig_arr[i, col_idx] = 1.0

    return pd.DataFrame(sig_arr, index=closes.index, columns=closes.columns, dtype=float)


def compute_donchian_breakout_ema200(
    df: pd.DataFrame,
    entry_len: int = 20,
    exit_len: int = 10,
    ema_len: int = 200,
    trail_pct: float = 0.08,
) -> pd.Series:
    """Causal Donchian entry/exit breakout with EMA200 gate and trailing stop."""
    ohlcv = _extract_ohlcv(df)
    if ohlcv.empty:
        return pd.Series(dtype=float, name="donchian_breakout")

    close = ohlcv["close"]
    high = ohlcv["high"]
    low = ohlcv["low"]

    entry_hi = high.rolling(entry_len, min_periods=entry_len).max().shift(1)
    exit_lo = low.rolling(exit_len, min_periods=exit_len).min().shift(1)
    ema = close.ewm(span=ema_len, adjust=False).mean()

    c_arr = close.to_numpy(dtype=float)
    hi_arr = entry_hi.to_numpy(dtype=float)
    lo_arr = exit_lo.to_numpy(dtype=float)
    ema_arr = ema.to_numpy(dtype=float)

    n = len(c_arr)
    sig = np.zeros(n, dtype=float)
    in_pos = False
    peak = 0.0

    for i in range(n):
        c = c_arr[i]
        if not math.isfinite(c):
            sig[i] = 1.0 if in_pos else 0.0
            continue
        if not in_pos:
            hi = hi_arr[i]
            e = ema_arr[i]
            if math.isfinite(hi) and math.isfinite(e) and c > hi and c > e:
                in_pos = True
                peak = c
        else:
            if c > peak:
                peak = c
            lo = lo_arr[i]
            hit_exit_channel = math.isfinite(lo) and c < lo
            hit_trail = trail_pct > 0.0 and c <= peak * (1.0 - trail_pct)
            if hit_exit_channel or hit_trail:
                in_pos = False
                peak = 0.0
        sig[i] = 1.0 if in_pos else 0.0

    return pd.Series(sig, index=ohlcv.index, dtype=float, name="donchian_breakout")


def compute_donchian_ensemble(
    close: pd.Series,
    lookbacks: Sequence[int] = DEFAULT_DONCHIAN_LOOKBACKS,
) -> pd.Series:
    """Average latched Donchian channel breakout state across multiple lookbacks.

    For each lookback `lb`, enters `1.0` when `close > prior lb-bar high`, exits `0.0`
    when `close < prior lb-bar low`, and holds prior state inside the channel.
    Output is strictly causal and bounded in `[0.0, 1.0]`.
    """
    if close is None or close.empty or not lookbacks:
        return pd.Series(
            dtype=float,
            index=close.index if close is not None else pd.Index([]),
            name="donchian_ensemble",
        )

    s = pd.to_numeric(close, errors="coerce").astype(float)
    c_arr = s.to_numpy(dtype=float)
    n = len(c_arr)
    acc = np.zeros(n, dtype=float)

    for lb in lookbacks:
        if lb <= 0:
            continue
        hi_arr = s.rolling(lb, min_periods=lb).max().shift(1).to_numpy(dtype=float)
        lo_arr = s.rolling(lb, min_periods=lb).min().shift(1).to_numpy(dtype=float)
        state = 0.0
        for i in range(n):
            c = c_arr[i]
            hi = hi_arr[i]
            lo = lo_arr[i]
            if math.isfinite(c) and math.isfinite(hi) and math.isfinite(lo):
                if c > hi:
                    state = 1.0
                elif c < lo:
                    state = 0.0
            acc[i] += state

    valid_lbs = sum(1 for lb in lookbacks if lb > 0)
    out = acc / float(valid_lbs) if valid_lbs > 0 else acc
    return pd.Series(np.clip(out, 0.0, 1.0), index=s.index, dtype=float, name="donchian_ensemble")


def _safe_float(val: Any) -> float | None:
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def compute_trend_signals(
    ohlcv_by_symbol: Mapping[str, pd.DataFrame],
    cfg: ApexConfig,
) -> tuple[dict[str, float], dict[str, dict[str, Any]]]:
    """Dispatch trend signal calculation by `cfg.trend_mode`.

    Returns `(signals, breakdown)` where:
    - `signals`: `{symbol: float in [0.0, 1.0]}` for active core majors present in input.
    - `breakdown`: per-symbol diagnostics including `score_60_120`, `above_ema200`,
      `rank`, `selected`, `close`, `ema200`, `ret_60d`, `ret_120d`, and `signal`.
    """
    symbols = [s for s in cfg.core_majors if s in ohlcv_by_symbol]
    close_df = build_close_frame(ohlcv_by_symbol, symbols)
    if close_df.empty:
        return {}, {}

    cols = list(close_df.columns)
    ret_60 = close_df.pct_change(60, fill_method=None)
    ret_120 = close_df.pct_change(120, fill_method=None)
    score_df = 0.5 * ret_60 + 0.5 * ret_120
    ema_df = close_df.ewm(span=200, adjust=False).mean()

    dual_mom_df = compute_dual_momentum_top2(
        close_df,
        fast_lb=60,
        slow_lb=120,
        ema_len=200,
        top_k=2,
    )
    dual_mom_last = {s: float(dual_mom_df[s].iloc[-1]) for s in cols}

    mode = cfg.trend_mode
    if mode == "dual_momentum_top2":
        signals = {s: float(np.clip(dual_mom_last[s], 0.0, 1.0)) for s in cols}
    elif mode in ("blended_donchian", "donchian_dual_mom_hybrid"):
        blended_last: dict[str, float] = {}
        for s in cols:
            bo_ser = compute_donchian_breakout_ema200(ohlcv_by_symbol[s])
            ens_ser = compute_donchian_ensemble(close_df[s])
            bo_val = float(bo_ser.iloc[-1]) if not bo_ser.empty else 0.0
            ens_val = float(ens_ser.iloc[-1]) if not ens_ser.empty else 0.0
            blended_last[s] = float(np.clip(0.5 * bo_val + 0.5 * ens_val, 0.0, 1.0))
        if mode == "blended_donchian":
            signals = blended_last
        else:
            signals = {
                s: float(np.clip(0.5 * dual_mom_last[s] + 0.5 * blended_last[s], 0.0, 1.0))
                for s in cols
            }
    else:
        raise ValueError(f"Unsupported trend_mode '{mode}'.")

    # Deterministic 1-based ranking by composite 60/120d score.
    score_items: list[tuple[float, int, str]] = []
    for idx, s in enumerate(cols):
        sc = _safe_float(score_df[s].iloc[-1])
        if sc is not None:
            score_items.append((sc, idx, s))
    score_items.sort(key=lambda item: (-item[0], item[1]))
    ranks = {s: rank for rank, (_, _, s) in enumerate(score_items, start=1)}

    breakdown: dict[str, dict[str, Any]] = {}
    for s in cols:
        c_val = _safe_float(close_df[s].iloc[-1])
        e_val = _safe_float(ema_df[s].iloc[-1])
        r60_val = _safe_float(ret_60[s].iloc[-1])
        r120_val = _safe_float(ret_120[s].iloc[-1])
        sc_val = _safe_float(score_df[s].iloc[-1])
        above_ema = bool(c_val is not None and e_val is not None and c_val > e_val)
        sig_val = signals[s]
        breakdown[s] = {
            "signal": sig_val,
            "score_60_120": sc_val,
            "ret_60d": r60_val,
            "ret_120d": r120_val,
            "close": c_val,
            "ema200": e_val,
            "above_ema200": above_ema,
            "rank": ranks.get(s),
            "selected": bool(sig_val > 0.0),
        }

    return signals, breakdown
