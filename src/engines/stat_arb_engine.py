from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd
from scipy import stats

from src.portfolio.intent import HedgeRole, IntentType, LegIntent, StrategyIntent

from .base_engine import BaseStrategyEngine


@dataclass(frozen=True)
class PairCandidate:
    y_symbol: str
    x_symbol: str
    y_prices: pd.Series
    x_prices: pd.Series
    economic_tag: str = "related"
    min_correlation: float = 0.65


@dataclass(frozen=True)
class SpreadStats:
    hedge_ratio: float
    intercept: float
    zscore: float
    correlation: float
    half_life: float
    pvalue_proxy: float


class StatArbEngine(BaseStrategyEngine):
    name = "stat_arb"

    def __init__(self, entry_z: float = 2.0, exit_z: float = 0.5, stop_z: float = 3.0, max_half_life: float = 72.0) -> None:
        super().__init__()
        self.entry_z = entry_z
        self.exit_z = exit_z
        self.stop_z = stop_z
        self.max_half_life = max_half_life

    def generate_intents(
        self,
        pairs: Iterable[PairCandidate],
        equity_usd: float,
        regime: str = "sideways_carry",
    ) -> List[StrategyIntent]:
        if not self.can_run() or regime == "liquidation_stress":
            return []
        intents: List[StrategyIntent] = []
        for pair in pairs:
            spread = self.compute_spread_stats(pair)
            if spread is None:
                continue
            if spread.correlation < pair.min_correlation or spread.half_life > self.max_half_life or spread.pvalue_proxy > 0.20:
                continue
            if abs(spread.zscore) < self.entry_z or abs(spread.zscore) >= self.stop_z:
                continue

            margin_budget = equity_usd * 0.05
            leverage = 2
            y_notional = margin_budget * leverage / 2
            x_notional = y_notional * abs(spread.hedge_ratio)
            if spread.zscore > 0:
                y_side, x_side = "short", "long"
            else:
                y_side, x_side = "long", "short"

            intent = StrategyIntent(
                engine_name=self.name,
                intent_type=IntentType.PAIR_SPREAD,
                legs=[
                    LegIntent(
                        symbol=pair.y_symbol,
                        side=y_side,
                        target_notional_usd=y_notional,
                        target_margin_usd=y_notional / leverage,
                        leverage=leverage,
                        hedge_role=HedgeRole.SPREAD_LEG,
                        max_slippage_bps=25,
                        metadata={"pair_role": "y", "zscore": spread.zscore},
                    ),
                    LegIntent(
                        symbol=pair.x_symbol,
                        side=x_side,
                        target_notional_usd=x_notional,
                        target_margin_usd=x_notional / leverage,
                        leverage=leverage,
                        hedge_role=HedgeRole.SPREAD_LEG,
                        max_slippage_bps=25,
                        metadata={"pair_role": "x", "hedge_ratio": spread.hedge_ratio},
                    ),
                ],
                expected_edge_bps=(abs(spread.zscore) - self.exit_z) * 50,
                expected_holding_minutes=max(60, spread.half_life * 60),
                confidence=min(0.90, 0.45 + abs(spread.zscore) / 6 + spread.correlation / 5),
                risk_budget_pct=margin_budget / equity_usd,
                regime_tags=[regime],
                reason=f"spread z-score {spread.zscore:.2f} on {pair.y_symbol}/{pair.x_symbol}",
                metadata={"spread_stats": spread.__dict__, "economic_tag": pair.economic_tag},
            )
            intents.append(intent)
        return self._filter_valid(intents)

    def compute_spread_stats(self, pair: PairCandidate) -> Optional[SpreadStats]:
        frame = pd.concat([pair.y_prices, pair.x_prices], axis=1).dropna()
        if len(frame) < 50:
            return None
        y = np.log(frame.iloc[:, 0].astype(float).values)
        x = np.log(frame.iloc[:, 1].astype(float).values)
        if np.std(x) <= 0 or np.std(y) <= 0:
            return None
        slope, intercept, r_value, _, _ = stats.linregress(x, y)
        residual = y - (intercept + slope * x)
        residual_std = float(np.std(residual))
        if residual_std <= 0:
            return None
        zscore = float((residual[-1] - np.mean(residual)) / residual_std)
        half_life = self._half_life(residual)
        pvalue_proxy = self._stationarity_proxy(residual)
        return SpreadStats(
            hedge_ratio=float(slope),
            intercept=float(intercept),
            zscore=zscore,
            correlation=float(abs(r_value)),
            half_life=half_life,
            pvalue_proxy=pvalue_proxy,
        )

    def should_exit(self, zscore: float, half_life_elapsed: float = 0.0, half_life: float = 24.0) -> bool:
        return abs(zscore) <= self.exit_z or abs(zscore) >= self.stop_z or half_life_elapsed >= half_life * 2

    def _half_life(self, residual: np.ndarray) -> float:
        lagged = residual[:-1]
        delta = np.diff(residual)
        if len(lagged) < 2 or np.std(lagged) <= 0:
            return float("inf")
        slope, _, _, _, _ = stats.linregress(lagged, delta)
        if slope >= 0:
            return float("inf")
        return float(max(1.0, -np.log(2) / slope))

    def _stationarity_proxy(self, residual: np.ndarray) -> float:
        first_half = residual[: len(residual) // 2]
        second_half = residual[len(residual) // 2 :]
        if len(first_half) < 10 or len(second_half) < 10:
            return 1.0
        mean_shift = abs(float(np.mean(second_half) - np.mean(first_half)))
        scale = float(np.std(residual)) or 1.0
        return min(1.0, mean_shift / scale)
