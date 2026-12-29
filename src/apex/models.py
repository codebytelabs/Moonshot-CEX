"""Canonical immutable data contracts for Moonshot-CEX v10 (Apex Crypto)."""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from enum import Enum
from typing import Any


def _to_json_value(value: Any) -> Any:
    """Recursively convert enums, dataclasses, and tuples into JSON-safe primitives."""
    if isinstance(value, Enum):
        return value.value
    if hasattr(value, "to_dict") and callable(value.to_dict):
        return value.to_dict()
    if isinstance(value, dict):
        return {str(k): _to_json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_json_value(item) for item in value]
    return value


class _JsonMixin:
    """Provides uniform JSON-compatible `.to_dict()` serialization."""

    def to_dict(self) -> dict[str, Any]:
        return {f.name: _to_json_value(getattr(self, f.name)) for f in fields(self)}  # type: ignore[arg-type]


class DDGovernorState(str, Enum):
    """Drawdown governor state machine states."""

    NOMINAL = "NOMINAL"
    THROTTLED_L1 = "THROTTLED_L1"
    THROTTLED_L2 = "THROTTLED_L2"
    V_REBOUND_RELEASED = "V_REBOUND_RELEASED"


@dataclass(frozen=True)
class MarketQuote(_JsonMixin):
    """Spot + perpetual top-of-book and funding snapshot for a single symbol."""

    symbol: str
    spot_bid: float
    spot_ask: float
    perp_bid: float
    perp_ask: float
    mark_price: float
    funding_rate_8h: float
    next_funding_ts: str
    open_interest_usd: float
    basis_bps: float
    ts: str


@dataclass(frozen=True)
class TrendAllocation(_JsonMixin):
    """Output of Sleeve 1 (Dual Momentum / Donchian + LW-HRP + 3H Vol + DD Gov)."""

    ts: str
    target_weights: dict[str, float]
    hrp_weights: dict[str, float]
    ex_ante_vol: float
    vol_7d: float
    vol_30d: float
    vol_90d: float
    dd_governor_state: DDGovernorState
    dd_multiplier: float
    gross_exposure: float
    idle_cash_pct: float
    signal_breakdown: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CarrySlot(_JsonMixin):
    """State of a single 1x isolated delta-neutral Spot-Long/Perp-Short carry slot."""

    symbol: str
    notional_usd: float
    spot_qty: float
    perp_qty: float
    entry_ts: str
    entry_epoch_idx: int
    entry_basis_bps: float
    avg_24h_apr: float
    avg_72h_apr: float
    accrued_funding_usd: float = 0.0
    perp_margin_usd: float = 0.0


@dataclass(frozen=True)
class CarryDecision(_JsonMixin):
    """Output of Sleeve 2 carry state machine for an 8h funding epoch."""

    ts: str
    active_slots: dict[str, CarrySlot]
    entries: list[str]
    exits: list[tuple[str, str]]
    swaps: list[tuple[str, str]]
    idle_budget_usd: float


@dataclass(frozen=True)
class OrderIntent(_JsonMixin):
    """Desired execution order emitted by the rebalancer or carry engine."""

    symbol: str
    side: str
    leg: str
    qty: float
    notional_usd: float
    limit_price: float | None = None
    order_type: str = "limit_maker"
    reason: str = ""
    reduce_only: bool = False
    client_order_id: str = ""
    ts: str = ""


@dataclass(frozen=True)
class FillRecord(_JsonMixin):
    """Executed fill record produced by a paper or live broker."""

    order_id: str
    symbol: str
    side: str
    leg: str
    qty: float
    fill_price: float
    notional_usd: float
    fee_usd: float
    slippage_bps: float
    is_maker: bool
    ts: str
    mode: str = "paper"
    client_order_id: str = ""
    reason: str = ""


@dataclass(frozen=True)
class PortfolioSnapshot(_JsonMixin):
    """Point-in-time portfolio valuation and leg inventory snapshot."""

    ts: str
    nav_usd: float
    cash_usd: float
    spot_mv_usd: float
    perp_margin_usd: float
    perp_upnl_usd: float
    accrued_funding_usd: float
    cumulative_fees_usd: float
    high_water_mark_usd: float
    drawdown_pct: float
    dd_governor_state: DDGovernorState
    dd_multiplier: float
    spot_positions: dict[str, float] = field(default_factory=dict)
    perp_positions: dict[str, float] = field(default_factory=dict)
    carry_slots: dict[str, CarrySlot] = field(default_factory=dict)
    mode: str = "paper"


@dataclass(frozen=True)
class NavTieOutReport(_JsonMixin):
    """Ground-truth NAV reconciliation report comparing ledger vs computed NAV."""

    ts: str
    reported_nav_usd: float
    computed_nav_usd: float
    cash_usd: float
    spot_mv_usd: float
    perp_margin_usd: float
    perp_upnl_usd: float
    accrued_funding_usd: float
    cumulative_fees_usd: float
    diff_usd: float
    tolerance_usd: float
    passed: bool
    break_count: int
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class PromotionGateReport(_JsonMixin):
    """Automated 30-day paper-to-live promotion gate evaluation report."""

    ts: str
    ready_for_live: bool
    paper_days: float
    min_paper_days: float
    funding_epochs: int
    min_funding_epochs: int
    tieout_breaks: int
    failed_unwinds: int
    realized_max_dd_pct: float
    mc_dd95_pct: float
    realized_sharpe: float | None = None
    checks: dict[str, bool] = field(default_factory=dict)
    blocking_reasons: list[str] = field(default_factory=list)
