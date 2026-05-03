from __future__ import annotations

from dataclasses import dataclass
from typing import Dict


@dataclass(frozen=True)
class MarketState:
    btc_trend_pct: float
    eth_trend_pct: float
    realized_vol_pct: float
    cross_sectional_dispersion_pct: float
    breadth_pct: float
    funding_skew: float
    correlation_concentration: float
    liquidity_stress: float


class RegimeOracleV2:
    def classify(self, state: MarketState) -> str:
        if state.liquidity_stress >= 0.80 or state.realized_vol_pct >= 8.0:
            return "liquidation_stress"
        if state.realized_vol_pct >= 5.0 and state.cross_sectional_dispersion_pct < 2.0:
            return "dead_chop"
        if state.btc_trend_pct <= -4.0 and state.eth_trend_pct <= -4.0:
            return "bear_deleveraging"
        if state.btc_trend_pct >= 4.0 and state.eth_trend_pct >= 3.0 and state.breadth_pct >= 0.60:
            return "risk_on_bull"
        if state.btc_trend_pct >= 1.0 and state.eth_trend_pct >= 1.0:
            return "controlled_uptrend"
        if state.cross_sectional_dispersion_pct >= 4.0 and state.liquidity_stress < 0.50:
            return "high_dispersion_rotation"
        return "sideways_carry"

    def to_dashboard_label(self, regime_v2: str) -> str:
        mapping: Dict[str, str] = {
            "risk_on_bull": "bull",
            "controlled_uptrend": "bull",
            "sideways_carry": "sideways",
            "high_dispersion_rotation": "sideways",
            "bear_deleveraging": "bear",
            "liquidation_stress": "choppy",
            "dead_chop": "choppy",
        }
        return mapping.get(regime_v2, "sideways")
