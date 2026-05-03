from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List

from src.portfolio.intent import HedgeRole, IntentType, LegIntent, StrategyIntent

from .base_engine import BaseStrategyEngine


@dataclass(frozen=True)
class RelativeStrengthAsset:
    symbol: str
    momentum_4h: float
    momentum_24h: float
    volatility_24h: float
    quote_volume_usd: float
    funding_rate_8h: float = 0.0
    spread_bps: float = 8.0
    sector: str = "unknown"


class RelativeStrengthEngine(BaseStrategyEngine):
    name = "relative_strength"

    def __init__(self, min_volume_usd: float = 50_000_000, max_spread_bps: float = 30, basket_size: int = 3) -> None:
        super().__init__()
        self.min_volume_usd = min_volume_usd
        self.max_spread_bps = max_spread_bps
        self.basket_size = basket_size

    def rank_assets(self, assets: Iterable[RelativeStrengthAsset]) -> List[RelativeStrengthAsset]:
        filtered = [
            asset for asset in assets
            if asset.quote_volume_usd >= self.min_volume_usd and asset.spread_bps <= self.max_spread_bps and asset.volatility_24h > 0
        ]
        return sorted(filtered, key=self._score, reverse=True)

    def generate_intents(
        self,
        assets: Iterable[RelativeStrengthAsset],
        equity_usd: float,
        regime: str = "high_dispersion_rotation",
    ) -> List[StrategyIntent]:
        if not self.can_run() or regime in ("liquidation_stress", "dead_chop"):
            return []
        ranked = self.rank_assets(assets)
        if len(ranked) < self.basket_size * 2:
            return []

        longs = ranked[:self.basket_size]
        shorts = list(reversed(ranked[-self.basket_size:]))
        rank_spread = self._score(longs[0]) - self._score(shorts[0])
        if rank_spread < 0.10:
            return []

        gross_budget = equity_usd * (0.18 if regime != "risk_on_bull" else 0.25)
        per_leg_notional = gross_budget / (len(longs) + len(shorts))
        leverage = 2
        legs: List[LegIntent] = []
        for asset in longs:
            legs.append(LegIntent(
                symbol=asset.symbol,
                side="long",
                target_notional_usd=per_leg_notional,
                target_margin_usd=per_leg_notional / leverage,
                leverage=leverage,
                hedge_role=HedgeRole.ALPHA,
                max_slippage_bps=asset.spread_bps * 2,
                metadata={"rank_score": self._score(asset), "sector": asset.sector},
            ))
        for asset in shorts:
            legs.append(LegIntent(
                symbol=asset.symbol,
                side="short",
                target_notional_usd=per_leg_notional,
                target_margin_usd=per_leg_notional / leverage,
                leverage=leverage,
                hedge_role=HedgeRole.HEDGE,
                max_slippage_bps=asset.spread_bps * 2,
                metadata={"rank_score": self._score(asset), "sector": asset.sector},
            ))

        intent = StrategyIntent(
            engine_name=self.name,
            intent_type=IntentType.BASKET,
            legs=legs,
            expected_edge_bps=rank_spread * 100,
            expected_holding_minutes=4 * 60,
            confidence=min(0.95, 0.50 + rank_spread),
            risk_budget_pct=gross_budget / equity_usd,
            regime_tags=[regime],
            reason=f"cross-sectional rank spread {rank_spread:.3f}",
            metadata={"rank_spread": rank_spread, "basket_size": self.basket_size},
        )
        return self._filter_valid([intent])

    def _score(self, asset: RelativeStrengthAsset) -> float:
        raw = 0.65 * asset.momentum_24h + 0.35 * asset.momentum_4h
        vol_adj = raw / max(asset.volatility_24h, 1e-6)
        funding_penalty = abs(min(asset.funding_rate_8h, 0)) * 20
        return vol_adj - funding_penalty
