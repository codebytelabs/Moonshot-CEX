"""
Bootstrap confidence intervals for strategy metrics.
Uses percentile bootstrap over trade PnLs to produce stable CI estimates.
"""
from __future__ import annotations

import random
from dataclasses import dataclass


@dataclass
class BootstrapCI:
    metric: str
    point_estimate: float
    ci_low: float
    ci_high: float
    ci_level: float  # e.g. 0.95 for 95%
    n_samples: int
    n_bootstrap: int
    significant: bool  # True if CI_low > 0 (for positive metrics)

    def to_dict(self) -> dict:
        return {
            "metric": self.metric,
            "point": round(self.point_estimate, 4),
            "ci_low": round(self.ci_low, 4),
            "ci_high": round(self.ci_high, 4),
            "ci_level": self.ci_level,
            "significant": self.significant,
        }


def bootstrap_metric(
    pnls: list[float],
    metric_fn: callable,
    n_bootstrap: int = 500,
    ci_level: float = 0.95,
    seed: int | None = 42,
    metric_name: str = "metric",
) -> BootstrapCI:
    """
    Bootstrap CI for any callable metric(pnls) -> float.
    """
    if not pnls:
        return BootstrapCI(metric_name, 0.0, 0.0, 0.0, ci_level, 0, 0, False)

    rng = random.Random(seed)
    n = len(pnls)
    point = metric_fn(pnls)
    samples: list[float] = []
    for _ in range(n_bootstrap):
        resample = [rng.choice(pnls) for _ in range(n)]
        try:
            samples.append(metric_fn(resample))
        except Exception:
            pass

    samples.sort()
    alpha = 1.0 - ci_level
    lo_idx = int(len(samples) * (alpha / 2))
    hi_idx = int(len(samples) * (1.0 - alpha / 2))
    ci_low = samples[lo_idx] if samples else 0.0
    ci_high = samples[min(hi_idx, len(samples) - 1)] if samples else 0.0

    return BootstrapCI(
        metric=metric_name,
        point_estimate=point,
        ci_low=ci_low,
        ci_high=ci_high,
        ci_level=ci_level,
        n_samples=n,
        n_bootstrap=len(samples),
        significant=ci_low > 0,
    )


def win_rate(pnls: list[float]) -> float:
    return sum(1 for p in pnls if p > 0) / len(pnls) if pnls else 0.0


def expectancy(pnls: list[float]) -> float:
    return sum(pnls) / len(pnls) if pnls else 0.0


def profit_factor(pnls: list[float]) -> float:
    wins = sum(p for p in pnls if p > 0)
    losses = abs(sum(p for p in pnls if p < 0))
    return wins / losses if losses > 0 else float("inf")


def compute_all_ci(
    pnls: list[float],
    n_bootstrap: int = 500,
    ci_level: float = 0.95,
) -> list[BootstrapCI]:
    """Compute bootstrap CI for win_rate, expectancy, and profit_factor."""
    return [
        bootstrap_metric(pnls, win_rate, n_bootstrap, ci_level, metric_name="win_rate"),
        bootstrap_metric(pnls, expectancy, n_bootstrap, ci_level, metric_name="expectancy"),
        bootstrap_metric(pnls, profit_factor, n_bootstrap, ci_level, metric_name="profit_factor"),
    ]
