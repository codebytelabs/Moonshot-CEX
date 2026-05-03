"""
Monte Carlo equity curve simulator.
Given a list of trade PnLs, simulates N paths and returns percentile statistics.
Used by the backtest-diagnose skill and Chiron skill-writer.
"""
from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Sequence


@dataclass
class MonteCarloResult:
    n_trades: int
    n_paths: int
    p10_final: float
    p25_final: float
    p50_final: float
    p75_final: float
    p90_final: float
    max_drawdown_p50: float
    max_drawdown_p90: float
    ruin_probability: float  # fraction of paths ending below ruin_threshold
    sharpe_p50: float

    def to_dict(self) -> dict:
        return {
            "n_trades": self.n_trades,
            "n_paths": self.n_paths,
            "p10_final": round(self.p10_final, 4),
            "p25_final": round(self.p25_final, 4),
            "p50_final": round(self.p50_final, 4),
            "p75_final": round(self.p75_final, 4),
            "p90_final": round(self.p90_final, 4),
            "max_drawdown_p50": round(self.max_drawdown_p50, 4),
            "max_drawdown_p90": round(self.max_drawdown_p90, 4),
            "ruin_probability": round(self.ruin_probability, 4),
            "sharpe_p50": round(self.sharpe_p50, 4),
        }


def _max_drawdown(equity: list[float]) -> float:
    peak = equity[0]
    dd = 0.0
    for e in equity:
        if e > peak:
            peak = e
        dd = min(dd, (e - peak) / peak if peak > 0 else 0.0)
    return dd


def _sharpe(returns: list[float], rf: float = 0.0) -> float:
    if len(returns) < 2:
        return 0.0
    mean = sum(returns) / len(returns)
    var = sum((r - mean) ** 2 for r in returns) / (len(returns) - 1)
    std = var ** 0.5
    return (mean - rf) / std if std > 0 else 0.0


def run_monte_carlo(
    pnls: Sequence[float],
    initial_equity: float = 10_000.0,
    n_paths: int = 1000,
    ruin_threshold: float = 0.5,
    seed: int | None = 42,
) -> MonteCarloResult:
    """
    Bootstrap-resample `pnls` to simulate N equity paths.
    Returns percentile statistics across all paths.
    """
    if not pnls:
        return MonteCarloResult(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)

    rng = random.Random(seed)
    pnl_list = list(pnls)
    n = len(pnl_list)

    final_equities: list[float] = []
    max_drawdowns: list[float] = []
    sharpes: list[float] = []
    ruin_count = 0

    for _ in range(n_paths):
        equity = initial_equity
        curve = [equity]
        returns = []
        for _trade in range(n):
            pnl = rng.choice(pnl_list)
            prev = equity
            equity += pnl
            equity = max(0.0, equity)
            if prev > 0:
                returns.append((equity - prev) / prev)
            curve.append(equity)

        final_equities.append(equity)
        max_drawdowns.append(_max_drawdown(curve))
        sharpes.append(_sharpe(returns))
        if equity < initial_equity * ruin_threshold:
            ruin_count += 1

    final_equities.sort()
    max_drawdowns.sort()
    sharpes.sort()

    def _pct(lst: list[float], p: float) -> float:
        idx = int(len(lst) * p)
        return lst[min(idx, len(lst) - 1)]

    # Normalize to percentage return from initial
    def _norm(v: float) -> float:
        return (v - initial_equity) / initial_equity

    return MonteCarloResult(
        n_trades=n,
        n_paths=n_paths,
        p10_final=_norm(_pct(final_equities, 0.10)),
        p25_final=_norm(_pct(final_equities, 0.25)),
        p50_final=_norm(_pct(final_equities, 0.50)),
        p75_final=_norm(_pct(final_equities, 0.75)),
        p90_final=_norm(_pct(final_equities, 0.90)),
        max_drawdown_p50=_pct(max_drawdowns, 0.50),
        max_drawdown_p90=_pct(max_drawdowns, 0.90),
        ruin_probability=ruin_count / n_paths,
        sharpe_p50=_pct(sharpes, 0.50),
    )
