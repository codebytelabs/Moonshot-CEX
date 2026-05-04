from __future__ import annotations

from dataclasses import dataclass
from typing import Dict

import pandas as pd

from src.portfolio.regime_features import RegimeFeatures, compute_features
from src.research.warehouse import Warehouse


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

    def classify_v1(self, state: MarketState) -> str:
        return self.classify(state)

    def classify_v2(self, features: RegimeFeatures) -> str:
        # Liquidation stress: extreme annualised vol OR severe funding imbalance.
        # Raised funding threshold to 0.0020 (was 0.0008) to avoid false-positives
        # on normal positive-carry funding environments (~0.01% per 8h = 0.00010).
        if features.btc_realized_vol_24h > 1.2 or abs(features.funding_skew_mean) > 0.0020:
            return "liquidation_stress"
        # Strong bull: meaningful positive 24h return, low vol, high BTC-ETH correlation
        if (
            features.btc_ret_24h > 0.03
            and features.btc_realized_vol_24h < 0.70
            and features.btc_eth_corr_30d > 0.70
        ):
            return "risk_on_bull"
        # Bear: negative drift with elevated realised vol
        if features.btc_ret_24h < -0.03 and features.btc_realized_vol_24h > 0.50:
            return "risk_off_bear"
        # Sideways carry: drift < 2% (was 1%), low vol, funding near-zero.
        # Widening from 1%→2% absorbs the constant sideways label transitions.
        if (
            abs(features.btc_ret_24h) < 0.020
            and features.btc_realized_vol_24h < 0.50
            and abs(features.funding_skew_btc) < 0.00020
        ):
            return "sideways_carry"
        # High dispersion rotation: broad cross-section spread with muted BTC move
        if features.cross_sectional_dispersion > 0.06 and abs(features.btc_ret_24h) < 0.025:
            return "high_dispersion_rotation"
        # Dead chop: very low vol AND very low dispersion
        if features.btc_realized_vol_7d < 0.25 and features.cross_sectional_dispersion < 0.025:
            return "dead_chop"
        return "transition"

    def backtest_labels(
        self,
        wh: Warehouse,
        start_ts: int,
        end_ts: int,
        step_hours: int = 1,
        confirmation_steps: int = 3,
    ) -> pd.DataFrame:
        """Generate regime labels with confirmation-based hysteresis.

        A new label only replaces the current one after `confirmation_steps`
        consecutive observations. This dampens single-bar noise without losing
        directional changes.
        """
        rows = []
        step = max(1, int(step_hours)) * 3600
        raw_labels: list[str] = []
        for ts in range(int(start_ts), int(end_ts) + 1, step):
            features = compute_features(wh, as_of_ts=ts)
            raw = self.classify_v2(features)
            raw_labels.append(raw)
            rows.append(
                {
                    "ts": ts,
                    "raw_label": raw,
                    "btc_ret_24h": features.btc_ret_24h,
                    "btc_realized_vol_24h": features.btc_realized_vol_24h,
                    "cross_sectional_dispersion": features.cross_sectional_dispersion,
                    "funding_skew_mean": features.funding_skew_mean,
                }
            )

        # Apply confirmation hysteresis: the regime changes only after the new
        # candidate label persists for `confirmation_steps` consecutive bars.
        smoothed: list[str] = []
        current = raw_labels[0] if raw_labels else "transition"
        candidate = current
        run = 0
        for raw in raw_labels:
            if raw == current:
                candidate = current
                run = 0
            else:
                if raw == candidate:
                    run += 1
                else:
                    candidate = raw
                    run = 1
                if run >= max(1, int(confirmation_steps)):
                    current = candidate
                    run = 0
            smoothed.append(current)
        for row, label in zip(rows, smoothed):
            row["label"] = label
        return pd.DataFrame(rows)

    def to_dashboard_label(self, regime_v2: str) -> str:
        mapping: Dict[str, str] = {
            "risk_on_bull": "bull",
            "controlled_uptrend": "bull",
            "risk_off_bear": "bear",
            "sideways_carry": "sideways",
            "high_dispersion_rotation": "sideways",
            "transition": "sideways",
            "bear_deleveraging": "bear",
            "liquidation_stress": "choppy",
            "dead_chop": "choppy",
        }
        return mapping.get(regime_v2, "sideways")
