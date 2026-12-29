"""
Research promotion gates — path-forward (2026-07-28).

THIS is the promotion path for shadow / research cohorts before any live arm.
Gate on **entry-time attributes only**. Outcome fields (pnl, mfe/mae, exit_*)
must never define the cohort — deny if the filter dict touches them.

See also: `src/portfolio/promotion_gates.py` (paper-runtime ops gates; different
surface). Do not mix the two.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from src.shadow_logger import OUTCOME_FIELDS

# Entry-time attributes allowed in cohort filters.
ALLOWED_ENTRY_FIELDS = frozenset({
    "symbol", "direction", "setup_type", "strategy", "score", "ta_score",
    "confluence_score", "posterior", "regime", "btc_score", "btc_bullish",
    "gate_ok", "gate_reason", "shorts_live", "max_hold_minutes",
    "entry", "stop_loss", "take_profit_1", "take_profit_2", "ts", "signal_id",
})


@dataclass
class ResearchPromotionResult:
    passed: bool
    reasons: list[str] = field(default_factory=list)
    metrics: dict[str, float] = field(default_factory=dict)
    n: int = 0


def _deny_outcome_keys(filters: dict[str, Any] | None) -> list[str]:
    if not filters:
        return []
    bad = sorted(k for k in filters if k in OUTCOME_FIELDS or k.startswith("pnl") or k.startswith("exit_"))
    return [f"outcome-conditioned filter denied: {k}" for k in bad]


def filter_entry_cohort(
    records: Iterable[dict[str, Any]],
    filters: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Apply entry-time filters; return (matched, deny_reasons)."""
    denies = _deny_outcome_keys(filters)
    if denies:
        return [], denies
    out: list[dict[str, Any]] = []
    for rec in records:
        ok = True
        for k, want in (filters or {}).items():
            if k not in ALLOWED_ENTRY_FIELDS and k not in OUTCOME_FIELDS:
                # Unknown keys: allow equality match but do not promote on them alone
                pass
            if rec.get(k) != want:
                ok = False
                break
        if ok:
            out.append(rec)
    return out, []


def evaluate_shadow_promotion(
    records: Iterable[dict[str, Any]],
    *,
    filters: dict[str, Any] | None = None,
    min_n: int = 100,
    require_closed: bool = True,
) -> ResearchPromotionResult:
    """
    Promote only when cohort is large enough and filters are entry-time only.
    Does not use pnl/mfe to *select* the cohort; metrics may report outcomes
    after selection for human review.
    """
    reasons: list[str] = []
    cohort, denies = filter_entry_cohort(records, filters)
    reasons.extend(denies)
    if denies:
        return ResearchPromotionResult(False, reasons, {}, n=0)

    if require_closed:
        cohort = [r for r in cohort if r.get("closed")]
    n = len(cohort)
    metrics: dict[str, float] = {"n": float(n)}
    if n < min_n:
        reasons.append(f"n<{min_n} (got {n})")

    closed = [r for r in cohort if r.get("pnl_pct") is not None]
    if closed:
        pnls = [float(r["pnl_pct"]) for r in closed]
        wins = sum(1 for p in pnls if p > 0)
        metrics["wr"] = wins / len(pnls)
        metrics["avg_pnl_pct"] = sum(pnls) / len(pnls)

    return ResearchPromotionResult(not reasons, reasons, metrics, n=n)
