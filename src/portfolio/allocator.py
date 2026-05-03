from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable, List

from loguru import logger

from .intent import StrategyIntent
from .position import PortfolioPosition
from .risk import PortfolioRiskManager, RiskDecision


REGIME_ENGINE_BUDGETS: Dict[str, Dict[str, float]] = {
    "risk_on_bull": {"funding_carry": 0.25, "relative_strength": 0.55, "stat_arb": 0.15},
    "controlled_uptrend": {"funding_carry": 0.30, "relative_strength": 0.45, "stat_arb": 0.20},
    "sideways_carry": {"funding_carry": 0.45, "relative_strength": 0.20, "stat_arb": 0.30},
    "high_dispersion_rotation": {"funding_carry": 0.30, "relative_strength": 0.45, "stat_arb": 0.20},
    "bear_deleveraging": {"funding_carry": 0.45, "relative_strength": 0.20, "stat_arb": 0.25},
    "dead_chop": {"funding_carry": 0.35, "relative_strength": 0.10, "stat_arb": 0.20},
    "liquidation_stress": {"funding_carry": 0.0, "relative_strength": 0.0, "stat_arb": 0.0},
}


@dataclass
class AllocatedIntent:
    intent: StrategyIntent
    decision: RiskDecision
    budget_pct: float
    ramp_pct: float


@dataclass
class PortfolioAllocator:
    risk_manager: PortfolioRiskManager = field(default_factory=PortfolioRiskManager)
    engine_ramp: Dict[str, float] = field(default_factory=lambda: {
        "funding_carry": 0.25,
        "relative_strength": 0.25,
        "stat_arb": 0.25,
    })

    def allocate(
        self,
        intents: Iterable[StrategyIntent],
        equity_usd: float,
        open_positions: Iterable[PortfolioPosition],
        regime: str,
    ) -> List[AllocatedIntent]:
        positions = list(open_positions)
        allocations: List[AllocatedIntent] = []
        budgets = REGIME_ENGINE_BUDGETS.get(regime, REGIME_ENGINE_BUDGETS["sideways_carry"])

        for intent in sorted(intents, key=lambda i: (i.confidence, i.expected_edge_bps), reverse=True):
            budget_pct = budgets.get(intent.engine_name, 0.0)
            ramp_pct = self.engine_ramp.get(intent.engine_name, 0.25)
            if budget_pct <= 0 or ramp_pct <= 0:
                decision = RiskDecision(False, f"engine disabled in regime {regime}")
            elif intent.total_margin() > equity_usd * budget_pct * ramp_pct:
                decision = RiskDecision(False, "intent exceeds ramped engine budget", {
                    "intent_margin_pct": intent.total_margin() / equity_usd,
                    "budget_pct": budget_pct,
                    "ramp_pct": ramp_pct,
                })
            else:
                decision = self.risk_manager.assess_intent(intent, equity_usd, positions, regime=regime)

            logger.info(
                f"[PortfolioAllocator] {intent.engine_name}/{intent.strategy_id} "
                f"approved={decision.approved} reason={decision.reason}"
            )
            allocations.append(AllocatedIntent(intent, decision, budget_pct, ramp_pct))
        return allocations
