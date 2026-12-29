"""Objective 30-day paper-to-live promotion gate for Moonshot-CEX v10."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from .models import PromotionGateReport

_MIN_RUNTIME_DAYS = 30.0
_MIN_CARRY_EPOCHS = 30
_MIN_BACKTEST_CORR = 0.70


def _clamp_pct(value: float) -> float:
    if not math.isfinite(value):
        return 0.0
    return round(max(0.0, min(100.0, value)), 2)


@dataclass(frozen=True)
class DetailedPromotionGateReport(PromotionGateReport):
    """PromotionGateReport extended with per-gate progress percentages and checklist rows."""

    progress_pct: dict[str, float] = field(default_factory=dict)
    overall_progress_pct: float = 0.0
    critical_errors: int = 0
    backtest_corr: float = 0.0
    human_approved: bool = False
    gate_details: list[dict[str, Any]] = field(default_factory=list)


def evaluate_paper_to_live_gate(
    runtime_days: float,
    carry_epochs: int,
    tieout_breaks: int,
    failed_unwinds: int,
    critical_errors: int,
    realized_max_dd_pct: float,
    mc_dd95_pct: float,
    backtest_corr: float,
    human_approved: bool = False,
    *,
    realized_sharpe: float | None = None,
    min_paper_days: float = _MIN_RUNTIME_DAYS,
    min_funding_epochs: int = _MIN_CARRY_EPOCHS,
    min_backtest_corr: float = _MIN_BACKTEST_CORR,
    ts: str | None = None,
) -> DetailedPromotionGateReport:
    """Evaluate all 8 mandatory criteria for promoting paper trading to live capital."""
    now_ts = ts or datetime.now(timezone.utc).isoformat()
    days = float(runtime_days)
    epochs = int(carry_epochs)
    tie_breaks = int(tieout_breaks)
    unwinds = int(failed_unwinds)
    crit_errs = int(critical_errors)
    real_dd = float(realized_max_dd_pct)
    mc_dd = float(mc_dd95_pct)
    corr = float(backtest_corr)
    approved = human_approved is True

    abs_real_dd = abs(real_dd)
    abs_mc_dd = abs(mc_dd)

    checks: dict[str, bool] = {
        "runtime_days": math.isfinite(days) and days >= min_paper_days,
        "carry_epochs": epochs >= min_funding_epochs,
        "tieout_breaks": tie_breaks == 0,
        "failed_unwinds": unwinds == 0,
        "critical_errors": crit_errs == 0,
        "drawdown_within_mc95": (
            math.isfinite(abs_real_dd)
            and math.isfinite(abs_mc_dd)
            and abs_real_dd <= abs_mc_dd
        ),
        "backtest_corr": math.isfinite(corr) and corr >= min_backtest_corr,
        "human_approved": approved,
    }

    dd_progress = (
        100.0
        if checks["drawdown_within_mc95"]
        else (
            round(min(99.99, (abs_mc_dd / abs_real_dd) * 100.0), 2)
            if math.isfinite(abs_real_dd) and abs_real_dd > 0 and math.isfinite(abs_mc_dd)
            else 0.0
        )
    )

    progress_pct: dict[str, float] = {
        "runtime_days": _clamp_pct((days / min_paper_days) * 100.0 if min_paper_days > 0 else 100.0),
        "carry_epochs": _clamp_pct(
            (epochs / min_funding_epochs) * 100.0 if min_funding_epochs > 0 else 100.0
        ),
        "tieout_breaks": 100.0 if checks["tieout_breaks"] else 0.0,
        "failed_unwinds": 100.0 if checks["failed_unwinds"] else 0.0,
        "critical_errors": 100.0 if checks["critical_errors"] else 0.0,
        "drawdown_within_mc95": dd_progress,
        "backtest_corr": _clamp_pct(
            (corr / min_backtest_corr) * 100.0 if min_backtest_corr > 0 else 100.0
        ),
        "human_approved": 100.0 if approved else 0.0,
    }

    blocking_reasons: list[str] = []
    if not checks["runtime_days"]:
        blocking_reasons.append(f"runtime_days {days:.1f} < required {min_paper_days:.1f}")
    if not checks["carry_epochs"]:
        blocking_reasons.append(f"carry_epochs {epochs} < required {min_funding_epochs}")
    if not checks["tieout_breaks"]:
        blocking_reasons.append(f"tieout_breaks {tie_breaks} != 0")
    if not checks["failed_unwinds"]:
        blocking_reasons.append(f"failed_unwinds {unwinds} != 0")
    if not checks["critical_errors"]:
        blocking_reasons.append(f"critical_errors {crit_errs} != 0")
    if not checks["drawdown_within_mc95"]:
        blocking_reasons.append(
            f"|realized_max_dd_pct| {abs_real_dd:.4f} > |mc_dd95_pct| {abs_mc_dd:.4f}"
        )
    if not checks["backtest_corr"]:
        blocking_reasons.append(f"backtest_corr {corr:.4f} < required {min_backtest_corr:.2f}")
    if not checks["human_approved"]:
        blocking_reasons.append("human_approved is not True")

    gate_details: list[dict[str, Any]] = [
        {
            "gate": "runtime_days",
            "actual": round(days, 2),
            "target": f">= {min_paper_days:.0f}",
            "passed": checks["runtime_days"],
            "progress_pct": progress_pct["runtime_days"],
        },
        {
            "gate": "carry_epochs",
            "actual": epochs,
            "target": f">= {min_funding_epochs}",
            "passed": checks["carry_epochs"],
            "progress_pct": progress_pct["carry_epochs"],
        },
        {
            "gate": "tieout_breaks",
            "actual": tie_breaks,
            "target": "== 0",
            "passed": checks["tieout_breaks"],
            "progress_pct": progress_pct["tieout_breaks"],
        },
        {
            "gate": "failed_unwinds",
            "actual": unwinds,
            "target": "== 0",
            "passed": checks["failed_unwinds"],
            "progress_pct": progress_pct["failed_unwinds"],
        },
        {
            "gate": "critical_errors",
            "actual": crit_errs,
            "target": "== 0",
            "passed": checks["critical_errors"],
            "progress_pct": progress_pct["critical_errors"],
        },
        {
            "gate": "drawdown_within_mc95",
            "actual": round(abs_real_dd, 4),
            "target": f"<= {abs_mc_dd:.4f}",
            "passed": checks["drawdown_within_mc95"],
            "progress_pct": progress_pct["drawdown_within_mc95"],
        },
        {
            "gate": "backtest_corr",
            "actual": round(corr, 4) if math.isfinite(corr) else None,
            "target": f">= {min_backtest_corr:.2f}",
            "passed": checks["backtest_corr"],
            "progress_pct": progress_pct["backtest_corr"],
        },
        {
            "gate": "human_approved",
            "actual": approved,
            "target": "True",
            "passed": checks["human_approved"],
            "progress_pct": progress_pct["human_approved"],
        },
    ]

    overall_progress = round(sum(progress_pct.values()) / len(progress_pct), 2)
    ready_for_live = all(checks.values())

    return DetailedPromotionGateReport(
        ts=now_ts,
        ready_for_live=ready_for_live,
        paper_days=days,
        min_paper_days=float(min_paper_days),
        funding_epochs=epochs,
        min_funding_epochs=int(min_funding_epochs),
        tieout_breaks=tie_breaks,
        failed_unwinds=unwinds,
        realized_max_dd_pct=real_dd,
        mc_dd95_pct=mc_dd,
        realized_sharpe=realized_sharpe,
        checks=checks,
        blocking_reasons=blocking_reasons,
        progress_pct=progress_pct,
        overall_progress_pct=overall_progress,
        critical_errors=crit_errs,
        backtest_corr=corr,
        human_approved=approved,
        gate_details=gate_details,
    )
