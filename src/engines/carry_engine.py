from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional

from src.portfolio.intent import HedgeRole, IntentType, LegIntent, StrategyIntent

from .base_engine import BaseStrategyEngine


@dataclass(frozen=True)
class FundingOpportunity:
    symbol: str
    funding_rate_8h: float
    quote_volume_usd: float
    mark_price: float
    expected_windows: int = 2
    spread_cost_bps: float = 10.0
    squeeze_risk: float = 0.0

    @property
    def annualized_apr(self) -> float:
        return self.funding_rate_8h * 3 * 365


class FundingCarryEngine(BaseStrategyEngine):
    name = "funding_carry"

    def __init__(
        self,
        min_apr: float = 0.35,
        min_quote_volume_usd: float = 100_000_000,
        max_squeeze_risk: float = 0.70,
        default_leverage: int = 2,
    ) -> None:
        super().__init__()
        self.min_apr = min_apr
        self.min_quote_volume_usd = min_quote_volume_usd
        self.max_squeeze_risk = max_squeeze_risk
        self.default_leverage = default_leverage

    def generate_intents(
        self,
        opportunities: Iterable[FundingOpportunity],
        equity_usd: float,
        regime: str = "sideways_carry",
        hedge_symbol: Optional[str] = None,
    ) -> List[StrategyIntent]:
        if not self.can_run() or regime == "liquidation_stress":
            return []
        intents: List[StrategyIntent] = []
        for opp in sorted(opportunities, key=lambda item: item.annualized_apr, reverse=True):
            if opp.quote_volume_usd < self.min_quote_volume_usd:
                continue
            if opp.squeeze_risk > self.max_squeeze_risk:
                continue
            expected_net_apr = opp.annualized_apr - (opp.spread_cost_bps / 10_000)
            if expected_net_apr < self.min_apr:
                continue
            if opp.funding_rate_8h <= 0:
                continue

            margin = equity_usd * 0.0075
            notional = margin * self.default_leverage
            legs = [
                LegIntent(
                    symbol=opp.symbol,
                    side="short",
                    target_notional_usd=notional,
                    target_margin_usd=margin,
                    leverage=self.default_leverage,
                    hedge_role=HedgeRole.CARRY_LEG,
                    max_slippage_bps=30,
                    metadata={"funding_rate_8h": opp.funding_rate_8h, "variant": "perp_perp_carry"},
                )
            ]
            if hedge_symbol and hedge_symbol != opp.symbol:
                legs.append(
                    LegIntent(
                        symbol=hedge_symbol,
                        side="long",
                        target_notional_usd=notional,
                        target_margin_usd=margin,
                        leverage=self.default_leverage,
                        hedge_role=HedgeRole.HEDGE,
                        max_slippage_bps=30,
                        metadata={"variant": "beta_hedge"},
                    )
                )

            intents.append(
                StrategyIntent(
                    engine_name=self.name,
                    intent_type=IntentType.CARRY,
                    legs=legs,
                    expected_edge_bps=expected_net_apr * 10_000 / 365,
                    expected_holding_minutes=opp.expected_windows * 8 * 60,
                    confidence=min(0.95, max(0.50, expected_net_apr / 0.80)),
                    risk_budget_pct=0.0075,
                    regime_tags=[regime],
                    reason=f"positive funding carry APR {expected_net_apr:.2%}",
                    metadata={"annualized_apr": opp.annualized_apr, "expected_net_apr": expected_net_apr},
                )
            )
        return self._filter_valid(intents)

    def funding_pnl_usd(self, notional_usd: float, funding_rate_8h: float, side: str) -> float:
        return abs(notional_usd) * funding_rate_8h if side == "short" else -abs(notional_usd) * funding_rate_8h

    def should_exit(self, funding_history: List[float], min_apr: Optional[float] = None) -> bool:
        threshold = min_apr if min_apr is not None else self.min_apr
        if len(funding_history) < 2:
            return False
        recent = funding_history[-2:]
        if any(rate <= 0 for rate in recent):
            return True
        return all(rate * 3 * 365 < threshold for rate in recent)
