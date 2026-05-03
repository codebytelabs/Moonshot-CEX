"""
Walk-forward validation for strategy parameter sets.
Splits trade history into in-sample / out-of-sample windows and checks
that a parameter set optimized in-sample holds out-of-sample.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Sequence


@dataclass
class WalkForwardWindow:
    window_idx: int
    in_sample_pnls: list[float]
    out_sample_pnls: list[float]
    in_sample_wr: float
    out_sample_wr: float
    in_sample_expectancy: float
    out_sample_expectancy: float
    degradation: float  # out_expectancy / in_expectancy - 1


@dataclass
class WalkForwardResult:
    n_windows: int
    windows: list[WalkForwardWindow]
    avg_degradation: float
    degradation_p50: float
    stable: bool  # True if avg degradation > -0.30 (less than 30% decay)
    recommendation: str

    def to_dict(self) -> dict:
        return {
            "n_windows": self.n_windows,
            "avg_degradation": round(self.avg_degradation, 4),
            "degradation_p50": round(self.degradation_p50, 4),
            "stable": self.stable,
            "recommendation": self.recommendation,
            "windows": [
                {
                    "window": w.window_idx,
                    "in_wr": round(w.in_sample_wr, 3),
                    "out_wr": round(w.out_sample_wr, 3),
                    "in_exp": round(w.in_sample_expectancy, 2),
                    "out_exp": round(w.out_sample_expectancy, 2),
                    "degradation": round(w.degradation, 3),
                }
                for w in self.windows
            ],
        }


def _stats(pnls: list[float]) -> tuple[float, float]:
    if not pnls:
        return 0.0, 0.0
    wr = sum(1 for p in pnls if p > 0) / len(pnls)
    exp = sum(pnls) / len(pnls)
    return wr, exp


def run_walk_forward(
    pnls: Sequence[float],
    in_sample_pct: float = 0.60,
    n_windows: int = 5,
    min_trades_per_window: int = 5,
) -> WalkForwardResult:
    """
    Sliding walk-forward: split trades into windows, compute in/out stats.
    """
    pnl_list = list(pnls)
    n = len(pnl_list)

    if n < min_trades_per_window * 2:
        return WalkForwardResult(
            n_windows=0, windows=[], avg_degradation=0.0,
            degradation_p50=0.0, stable=True,
            recommendation="Insufficient data for walk-forward (<10 trades).",
        )

    window_size = n // n_windows
    windows: list[WalkForwardWindow] = []

    for i in range(n_windows):
        start = i * window_size
        end = start + window_size if i < n_windows - 1 else n
        window_trades = pnl_list[start:end]
        if len(window_trades) < min_trades_per_window * 2:
            continue
        split = int(len(window_trades) * in_sample_pct)
        in_s = window_trades[:split]
        out_s = window_trades[split:]
        if not in_s or not out_s:
            continue
        in_wr, in_exp = _stats(in_s)
        out_wr, out_exp = _stats(out_s)
        degradation = (out_exp / in_exp - 1.0) if abs(in_exp) > 1e-9 else 0.0
        windows.append(WalkForwardWindow(
            window_idx=i,
            in_sample_pnls=in_s,
            out_sample_pnls=out_s,
            in_sample_wr=in_wr,
            out_sample_wr=out_wr,
            in_sample_expectancy=in_exp,
            out_sample_expectancy=out_exp,
            degradation=degradation,
        ))

    if not windows:
        return WalkForwardResult(
            n_windows=0, windows=[], avg_degradation=0.0,
            degradation_p50=0.0, stable=True,
            recommendation="No valid windows.",
        )

    degradations = sorted(w.degradation for w in windows)
    avg_deg = sum(degradations) / len(degradations)
    p50_deg = degradations[len(degradations) // 2]
    stable = avg_deg > -0.30

    if stable and avg_deg > -0.10:
        rec = "Strategy is robust: out-of-sample performance tracks in-sample closely."
    elif stable:
        rec = "Strategy shows mild degradation (10-30%). Consider looser parameters."
    else:
        rec = "Strategy is over-fitted: out-of-sample degrades >30%. Parameters need review."

    return WalkForwardResult(
        n_windows=len(windows),
        windows=windows,
        avg_degradation=avg_deg,
        degradation_p50=p50_deg,
        stable=stable,
        recommendation=rec,
    )
