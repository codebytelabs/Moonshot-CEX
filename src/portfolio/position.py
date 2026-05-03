from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional
from uuid import uuid4

from .intent import HedgeRole


class PositionStatus(Enum):
    PENDING = "pending"
    OPENING = "opening"
    OPEN = "open"
    PARTIAL = "partial"
    REBALANCING = "rebalancing"
    CLOSING = "closing"
    CLOSED = "closed"
    FAILED = "failed"


@dataclass
class PositionLeg:
    symbol: str
    side: str
    entry_price: float
    amount: float
    notional_usd: float
    margin_usd: float
    leverage: int = 1
    hedge_role: HedgeRole = HedgeRole.ALPHA
    leg_id: str = field(default_factory=lambda: str(uuid4())[:8])
    exchange_order_ids: List[str] = field(default_factory=list)
    exchange_sl_order_id: Optional[str] = None
    status: PositionStatus = PositionStatus.PENDING
    realized_pnl_usd: float = 0.0
    unrealized_pnl_usd: float = 0.0
    funding_pnl_usd: float = 0.0
    fees_usd: float = 0.0
    opened_at: float = field(default_factory=time.time)
    closed_at: Optional[float] = None
    close_reason: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def signed_notional(self) -> float:
        return self.notional_usd if self.side == "long" else -self.notional_usd

    def update_unrealized(self, mark_price: float) -> float:
        if self.entry_price <= 0 or mark_price <= 0:
            self.unrealized_pnl_usd = 0.0
            return 0.0
        move = (mark_price - self.entry_price) / self.entry_price
        if self.side == "short":
            move *= -1
        self.unrealized_pnl_usd = self.notional_usd * move
        return self.unrealized_pnl_usd

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["hedge_role"] = self.hedge_role.value
        data["status"] = self.status.value
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PositionLeg":
        values = dict(data)
        values["hedge_role"] = HedgeRole(values.get("hedge_role", HedgeRole.ALPHA.value))
        values["status"] = PositionStatus(values.get("status", PositionStatus.PENDING.value))
        return cls(**values)


@dataclass
class PortfolioPosition:
    strategy_id: str
    engine_name: str
    intent_type: str
    legs: List[PositionLeg] = field(default_factory=list)
    id: str = field(default_factory=lambda: str(uuid4())[:8])
    status: PositionStatus = PositionStatus.PENDING
    opened_at: Optional[float] = None
    closed_at: Optional[float] = None
    target_hedge_ratios: Dict[str, float] = field(default_factory=dict)
    current_beta: float = 0.0
    realized_pnl_usd: float = 0.0
    unrealized_pnl_usd: float = 0.0
    funding_pnl_usd: float = 0.0
    fees_usd: float = 0.0
    close_reason: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def gross_notional(self) -> float:
        return sum(abs(leg.notional_usd) for leg in self.open_legs())

    def net_notional(self) -> float:
        return sum(leg.signed_notional() for leg in self.open_legs())

    def margin_used(self) -> float:
        return sum(max(leg.margin_usd, leg.notional_usd / max(leg.leverage, 1)) for leg in self.open_legs())

    def open_legs(self) -> List[PositionLeg]:
        return [leg for leg in self.legs if leg.status not in (PositionStatus.CLOSED, PositionStatus.FAILED)]

    def is_fully_open(self) -> bool:
        return bool(self.legs) and all(leg.status == PositionStatus.OPEN for leg in self.legs)

    def is_market_neutral(self, tolerance_pct: float = 5.0) -> bool:
        gross = self.gross_notional()
        if gross <= 0:
            return False
        return abs(self.net_notional()) <= gross * tolerance_pct / 100

    def total_pnl_usd(self) -> float:
        return self.realized_pnl_usd + self.unrealized_pnl_usd + self.funding_pnl_usd - self.fees_usd

    def update_unrealized(self, mark_prices: Dict[str, float]) -> float:
        total = 0.0
        for leg in self.open_legs():
            if leg.symbol in mark_prices:
                total += leg.update_unrealized(mark_prices[leg.symbol])
        self.unrealized_pnl_usd = total
        return total

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "strategy_id": self.strategy_id,
            "engine_name": self.engine_name,
            "intent_type": self.intent_type,
            "status": self.status.value,
            "opened_at": self.opened_at,
            "closed_at": self.closed_at,
            "target_hedge_ratios": self.target_hedge_ratios,
            "current_beta": self.current_beta,
            "realized_pnl_usd": self.realized_pnl_usd,
            "unrealized_pnl_usd": self.unrealized_pnl_usd,
            "funding_pnl_usd": self.funding_pnl_usd,
            "fees_usd": self.fees_usd,
            "close_reason": self.close_reason,
            "metadata": self.metadata,
            "legs": [leg.to_dict() for leg in self.legs],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PortfolioPosition":
        values = dict(data)
        values["status"] = PositionStatus(values.get("status", PositionStatus.PENDING.value))
        values["legs"] = [PositionLeg.from_dict(leg) for leg in values.get("legs", [])]
        return cls(**values)
