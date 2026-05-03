from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Tuple


@dataclass(frozen=True)
class PaperTradingStats:
    calendar_days: int
    carry_funding_windows: int
    relative_strength_signals: int
    stat_arb_signals: int
    unreconciled_positions: int
    failed_unwinds: int
    dashboard_db_pnl_diff_usd: float
    critical_execution_bugs: int
    risk_budget_violations: int
    max_symbol_pnl_contribution_pct: float
    backtest_consistency_score: float


@dataclass
class PromotionGateResult:
    passed: bool
    reasons: List[str] = field(default_factory=list)
    metrics: Dict[str, float] = field(default_factory=dict)


class PaperTradingGate:
    def evaluate(self, stats: PaperTradingStats) -> PromotionGateResult:
        reasons: List[str] = []
        if stats.calendar_days < 30 and not self._sufficient_events(stats):
            reasons.append("paper runtime/events insufficient")
        if stats.unreconciled_positions != 0:
            reasons.append("unreconciled portfolio positions exist")
        if stats.failed_unwinds != 0:
            reasons.append("failed unwind occurred")
        if abs(stats.dashboard_db_pnl_diff_usd) > 1.0:
            reasons.append("dashboard and DB PnL mismatch")
        if stats.critical_execution_bugs != 0:
            reasons.append("critical execution bug recorded")
        if stats.risk_budget_violations != 0:
            reasons.append("risk budget violation recorded")
        if stats.max_symbol_pnl_contribution_pct > 35.0:
            reasons.append("single symbol dominates PnL")
        if stats.backtest_consistency_score < 0.60:
            reasons.append("paper results not directionally consistent with backtest")
        return PromotionGateResult(not reasons, reasons, stats.__dict__.copy())

    def _sufficient_events(self, stats: PaperTradingStats) -> bool:
        return (
            stats.carry_funding_windows >= 30
            and stats.relative_strength_signals >= 50
            and stats.stat_arb_signals >= 50
        )


class LiveRolloutGate:
    allowed_steps: Tuple[str, ...] = ("micro", "small", "half", "full", "growth_leverage")

    def evaluate_step(
        self,
        step: str,
        runtime_days: int,
        events: int,
        reconciliation_errors: int,
        drawdown_pct: float,
        expected_drawdown_pct: float,
        human_approved: bool,
    ) -> PromotionGateResult:
        reasons: List[str] = []
        if step not in self.allowed_steps:
            reasons.append("unknown rollout step")
        if runtime_days < 7:
            reasons.append("minimum runtime not met")
        if events < 20:
            reasons.append("minimum trades/events not met")
        if reconciliation_errors != 0:
            reasons.append("reconciliation errors present")
        if drawdown_pct > expected_drawdown_pct:
            reasons.append("drawdown outside expected envelope")
        if not human_approved:
            reasons.append("human approval required")
        return PromotionGateResult(not reasons, reasons, {
            "runtime_days": float(runtime_days),
            "events": float(events),
            "drawdown_pct": float(drawdown_pct),
            "expected_drawdown_pct": float(expected_drawdown_pct),
        })
