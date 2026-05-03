"""
Portfolio Intent Model
----------------------
Defines strategy intents emitted by engines.  An intent is a *plan* to enter,
rebalance, or unwind a multi-leg position.  The allocator decides whether the
intent is approved, and the MultiLegExecutionCoordinator turns an approved
intent into exchange orders.
"""

from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import List, Dict, Any, Optional
from uuid import uuid4


class IntentType(Enum):
    SINGLE_LEG = "single_leg"
    MULTI_LEG = "multi_leg"
    BASKET = "basket"
    REBALANCE = "rebalance"
    UNWIND = "unwind"
    CARRY = "carry"
    PAIR_SPREAD = "pair_spread"


class HedgeRole(Enum):
    ALPHA = "alpha"
    HEDGE = "hedge"
    CARRY_LEG = "carry_leg"
    SPREAD_LEG = "spread_leg"
    DIVERSIFIER = "diversifier"


@dataclass
class LegIntent:
    """One leg of a portfolio strategy intent."""

    symbol: str
    side: str  # "long" or "short"
    target_notional_usd: float = 0.0
    target_margin_usd: float = 0.0
    leverage: int = 1
    hedge_role: HedgeRole = HedgeRole.ALPHA
    max_slippage_bps: float = 50.0
    stop_loss_pct: Optional[float] = None
    take_profit_pct: Optional[float] = None
    limit_price: Optional[float] = None
    order_type: str = "market"  # market | limit
    metadata: Dict[str, Any] = field(default_factory=dict)

    def validate(self) -> tuple[bool, str]:
        if self.side not in ("long", "short"):
            return False, f"Invalid side: {self.side}"
        if self.target_notional_usd <= 0:
            return False, f"Non-positive notional: {self.target_notional_usd}"
        if self.leverage < 1:
            return False, f"Leverage < 1: {self.leverage}"
        if self.max_slippage_bps < 0:
            return False, f"Negative slippage: {self.max_slippage_bps}"
        return True, "ok"


@dataclass
class StrategyIntent:
    """High-level intent emitted by a strategy engine."""

    strategy_id: str = field(default_factory=lambda: str(uuid4())[:8])
    engine_name: str = ""
    intent_type: IntentType = IntentType.MULTI_LEG
    legs: List[LegIntent] = field(default_factory=list)
    expected_edge_bps: float = 0.0
    expected_holding_minutes: float = 0.0
    confidence: float = 0.0
    risk_budget_pct: float = 0.0
    regime_tags: List[str] = field(default_factory=list)
    reason: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

    def validate(self) -> tuple[bool, str]:
        if not self.engine_name:
            return False, "engine_name required"
        if self.confidence < 0 or self.confidence > 1:
            return False, f"confidence out of range: {self.confidence}"
        if self.risk_budget_pct < 0 or self.risk_budget_pct > 1:
            return False, f"risk_budget_pct out of range: {self.risk_budget_pct}"
        if not self.legs:
            return False, "at least one leg required"
        for i, leg in enumerate(self.legs):
            ok, msg = leg.validate()
            if not ok:
                return False, f"leg[{i}] invalid: {msg}"
        return True, "ok"

    def total_notional(self) -> float:
        return sum(abs(leg.target_notional_usd) for leg in self.legs)

    def total_margin(self) -> float:
        return sum(
            leg.target_notional_usd / max(leg.leverage, 1) for leg in self.legs
        )

    def net_notional(self) -> float:
        """Net dollar exposure (long - short)."""
        return sum(
            leg.target_notional_usd if leg.side == "long" else -leg.target_notional_usd
            for leg in self.legs
        )

    def gross_notional(self) -> float:
        """Gross dollar exposure (long + short)."""
        return sum(abs(leg.target_notional_usd) for leg in self.legs)
