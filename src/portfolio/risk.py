from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

from loguru import logger

from .intent import StrategyIntent
from .position import PortfolioPosition


@dataclass
class PortfolioRiskLimits:
    max_margin_utilization_pct: float = 0.70
    max_gross_notional_pct: float = 3.00
    max_net_notional_pct: float = 0.50
    max_single_symbol_margin_pct: float = 0.15
    max_engine_margin_pct: Dict[str, float] = field(default_factory=lambda: {
        "funding_carry": 0.40,
        "relative_strength": 0.35,
        "stat_arb": 0.30,
    })
    max_simultaneous_portfolio_positions: int = 8
    max_funding_liability_8h_pct: float = 0.01
    regime_net_caps: Dict[str, float] = field(default_factory=lambda: {
        "bull": 0.50,
        "risk_on_bull": 0.50,
        "controlled_uptrend": 0.35,
        "sideways": 0.20,
        "sideways_carry": 0.20,
        "high_dispersion_rotation": 0.20,
        "bear": 0.40,
        "bear_deleveraging": 0.10,
        "choppy": 0.10,
        "dead_chop": 0.05,
        "liquidation_stress": 0.0,
    })


@dataclass
class RiskDecision:
    approved: bool
    reason: str
    metrics: Dict[str, float] = field(default_factory=dict)


class PortfolioRiskManager:
    def __init__(self, limits: Optional[PortfolioRiskLimits] = None):
        self.limits = limits or PortfolioRiskLimits()

    def assess_intent(
        self,
        intent: StrategyIntent,
        equity_usd: float,
        open_positions: Iterable[PortfolioPosition] = (),
        regime: str = "sideways",
        funding_liability_8h_usd: float = 0.0,
    ) -> RiskDecision:
        ok, msg = intent.validate()
        if not ok:
            return RiskDecision(False, msg)
        if equity_usd <= 0:
            return RiskDecision(False, "equity_usd must be positive")

        positions = list(open_positions)
        if len([p for p in positions if p.status.value not in ("closed", "failed")]) >= self.limits.max_simultaneous_portfolio_positions:
            return RiskDecision(False, "max simultaneous portfolio positions reached")

        current_margin = sum(p.margin_used() for p in positions)
        current_gross = sum(p.gross_notional() for p in positions)
        current_net = sum(p.net_notional() for p in positions)
        intent_margin = intent.total_margin()
        intent_gross = intent.gross_notional()
        intent_net = intent.net_notional()

        metrics = {
            "current_margin_pct": current_margin / equity_usd,
            "new_margin_pct": (current_margin + intent_margin) / equity_usd,
            "new_gross_pct": (current_gross + intent_gross) / equity_usd,
            "new_net_pct": abs(current_net + intent_net) / equity_usd,
            "intent_margin_pct": intent_margin / equity_usd,
            "intent_gross_pct": intent_gross / equity_usd,
        }

        if metrics["new_margin_pct"] > self.limits.max_margin_utilization_pct:
            return RiskDecision(False, "max margin utilization breached", metrics)
        if metrics["new_gross_pct"] > self.limits.max_gross_notional_pct:
            return RiskDecision(False, "max gross notional breached", metrics)

        regime_net_cap = self.limits.regime_net_caps.get(regime, self.limits.max_net_notional_pct)
        if metrics["new_net_pct"] > regime_net_cap:
            return RiskDecision(False, f"max net exposure breached for regime {regime}", metrics)

        engine_cap = self.limits.max_engine_margin_pct.get(intent.engine_name)
        if engine_cap is not None:
            engine_margin = self._engine_margin(intent.engine_name, positions) + intent_margin
            metrics["engine_margin_pct"] = engine_margin / equity_usd
            if metrics["engine_margin_pct"] > engine_cap:
                return RiskDecision(False, f"engine budget breached: {intent.engine_name}", metrics)

        symbol_margin = self._symbol_margin(positions)
        for leg in intent.legs:
            added = leg.target_margin_usd or leg.target_notional_usd / max(leg.leverage, 1)
            symbol_margin[leg.symbol] = symbol_margin.get(leg.symbol, 0.0) + added
            if symbol_margin[leg.symbol] / equity_usd > self.limits.max_single_symbol_margin_pct:
                metrics[f"{leg.symbol}_margin_pct"] = symbol_margin[leg.symbol] / equity_usd
                return RiskDecision(False, f"single symbol margin breached: {leg.symbol}", metrics)

        funding_pct = funding_liability_8h_usd / equity_usd
        metrics["funding_liability_8h_pct"] = funding_pct
        if funding_pct > self.limits.max_funding_liability_8h_pct:
            return RiskDecision(False, "funding liability budget breached", metrics)

        logger.info(f"[PortfolioRisk] approved {intent.engine_name}/{intent.strategy_id}: {metrics}")
        return RiskDecision(True, "approved", metrics)

    def exposure_snapshot(self, equity_usd: float, positions: Iterable[PortfolioPosition]) -> Dict[str, float]:
        positions_list = list(positions)
        gross = sum(p.gross_notional() for p in positions_list)
        net = sum(p.net_notional() for p in positions_list)
        margin = sum(p.margin_used() for p in positions_list)
        return {
            "gross_notional_usd": gross,
            "net_notional_usd": net,
            "margin_used_usd": margin,
            "gross_notional_pct": gross / equity_usd if equity_usd > 0 else 0.0,
            "net_notional_pct": abs(net) / equity_usd if equity_usd > 0 else 0.0,
            "margin_used_pct": margin / equity_usd if equity_usd > 0 else 0.0,
        }

    def _engine_margin(self, engine_name: str, positions: List[PortfolioPosition]) -> float:
        return sum(p.margin_used() for p in positions if p.engine_name == engine_name)

    def _symbol_margin(self, positions: List[PortfolioPosition]) -> Dict[str, float]:
        result: Dict[str, float] = {}
        for position in positions:
            for leg in position.open_legs():
                result[leg.symbol] = result.get(leg.symbol, 0.0) + leg.margin_usd
        return result
