"""Sleeve 2 Hysteresis Delta-Neutral Funding Carry Engine (Moonshot-CEX v10).

Pure, side-effect-free decision engine operating on passed quotes, funding
history, and active slot state. No network, CCXT, or database calls.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_DOWN
from typing import Any, Mapping, Sequence

from src.apex.config import ApexConfig
from src.apex.models import CarryDecision, CarrySlot, MarketQuote, _JsonMixin

EPOCHS_PER_DAY = 3
EPOCHS_PER_YEAR = EPOCHS_PER_DAY * 365  # 1,095 8h funding epochs/year
EPOCHS_24H = 3
EPOCHS_72H = 9

DEFAULT_MAX_SPREAD_BPS = 15.0
DEFAULT_MAX_CARRY_FRACTION = 0.90
DEFAULT_MARGIN_DRAWDOWN_THRESHOLD = 0.35
_RATE_EPS = 1e-12
_BPS_EPS = 1e-9


@dataclass(frozen=True)
class MarginHealthReport(_JsonMixin):
    """Per-slot isolated perp margin health check result."""

    symbol: str
    status: str  # "OK" | "REBALANCE_MARGIN"
    rebalance_required: bool
    spot_price: float
    perp_price: float
    entry_perp_price: float
    perp_upnl_usd: float
    perp_margin_usd: float
    margin_drawdown_pct: float
    live_basis_bps: float
    reason: str


@dataclass(frozen=True)
class FundingSettlementEvent(_JsonMixin):
    """Structured funding cashflow event for one slot and one 8h epoch."""

    epoch_ts: str
    symbol: str
    rate_8h: float
    perp_notional_usd: float
    accrued_usd: float
    cumulative_accrued_usd: float


def _is_finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _is_valid_quote(quote: MarketQuote | None) -> bool:
    if quote is None:
        return False
    numeric_fields = (
        quote.spot_bid,
        quote.spot_ask,
        quote.perp_bid,
        quote.perp_ask,
        quote.mark_price,
        quote.funding_rate_8h,
        quote.open_interest_usd,
        quote.basis_bps,
    )
    if not all(_is_finite(v) for v in numeric_fields):
        return False
    if quote.mark_price <= 0 or quote.spot_bid <= 0 or quote.perp_bid <= 0:
        return False
    if quote.spot_ask < quote.spot_bid or quote.perp_ask < quote.perp_bid:
        return False
    return True


def _live_spread_bps(quote: MarketQuote) -> float:
    spot_mid = 0.5 * (quote.spot_bid + quote.spot_ask)
    perp_mid = 0.5 * (quote.perp_bid + quote.perp_ask)
    spot_spread = ((quote.spot_ask - quote.spot_bid) / spot_mid) * 10_000.0
    perp_spread = ((quote.perp_ask - quote.perp_bid) / perp_mid) * 10_000.0
    return max(spot_spread, perp_spread)


def _extract_rates(funding_history: Any, symbol: str) -> list[float]:
    """Extract chronological finite 8h funding rates from a dict or DataFrame."""
    raw: Any = None
    if hasattr(funding_history, "columns"):
        if symbol in funding_history.columns:
            raw = funding_history[symbol].tolist()
    elif isinstance(funding_history, Mapping):
        if symbol in funding_history:
            raw = funding_history[symbol]
    if raw is None:
        return []
    return [float(x) for x in raw if _is_finite(x)]


def _trailing_apr(rates: Sequence[float], window: int, *, require_full: bool) -> float | None:
    if not rates:
        return None
    if require_full and len(rates) < window:
        return None
    tail = rates[-window:] if len(rates) >= window else rates
    avg_rate = sum(tail) / len(tail)
    return avg_rate * EPOCHS_PER_YEAR


def _quantize_qty(qty: float, lot_step: float | None) -> float:
    if qty <= 0.0 or not math.isfinite(qty):
        return 0.0
    if lot_step is None or lot_step <= 0.0:
        return qty
    d_qty = Decimal(str(qty))
    d_step = Decimal(str(lot_step))
    steps = (d_qty / d_step).to_integral_value(rounding=ROUND_DOWN)
    return float(steps * d_step)


class HysteresisCarryEngine:
    """Sleeve 2 1x isolated delta-neutral Spot-Long / Perp-Short carry engine.

    Enforces:
      - Multi-window entry gates (24h & 72h APR, non-negative basis, OI, spread)
      - Emergency immediate exit on single-epoch negative funding or missing quote
      - Hysteresis minimum hold before normal low-funding exits or rotations
      - Anti-churn swap buffer requiring >= swap_bonus_apr differential
      - Equal spot/perp leg quantities and idle-cash allocation capping
      - Idempotent 8h funding settlement and perp margin drawdown health checks
    """

    def __init__(
        self,
        config: ApexConfig | None = None,
        *,
        entry_apr_min: float | None = None,
        entry_apr_72h_min: float | None = None,
        exit_72h_apr_min: float | None = None,
        emergency_single_8h: float | None = None,
        swap_bonus_apr: float | None = None,
        min_hold_epochs: int | None = None,
        min_oi_usd: float | None = None,
        min_basis_bps: float | None = None,
        max_spread_bps: float = DEFAULT_MAX_SPREAD_BPS,
        max_slots: int | None = None,
        capital_eff: float | None = None,
        max_carry_fraction: float = DEFAULT_MAX_CARRY_FRACTION,
        margin_drawdown_threshold: float = DEFAULT_MARGIN_DRAWDOWN_THRESHOLD,
        universe: Sequence[str] | None = None,
    ) -> None:
        cfg = config if config is not None else ApexConfig()

        self.entry_apr_min = (
            cfg.carry_entry_apr_24h if entry_apr_min is None else float(entry_apr_min)
        )
        if entry_apr_72h_min is not None:
            self.entry_apr_72h_min = float(entry_apr_72h_min)
        elif entry_apr_min is not None:
            self.entry_apr_72h_min = 0.90 * self.entry_apr_min
        else:
            self.entry_apr_72h_min = cfg.carry_entry_apr_72h

        self.exit_72h_apr_min = (
            cfg.carry_exit_apr_72h if exit_72h_apr_min is None else float(exit_72h_apr_min)
        )
        self.emergency_single_8h = (
            cfg.carry_emergency_rate_8h
            if emergency_single_8h is None
            else float(emergency_single_8h)
        )
        self.swap_bonus_apr = (
            cfg.carry_swap_buffer_apr if swap_bonus_apr is None else float(swap_bonus_apr)
        )
        self.min_hold_epochs = (
            cfg.carry_min_hold_epochs if min_hold_epochs is None else int(min_hold_epochs)
        )
        self.min_oi_usd = cfg.carry_min_oi_usd if min_oi_usd is None else float(min_oi_usd)
        self.min_basis_bps = (
            cfg.carry_min_basis_bps if min_basis_bps is None else float(min_basis_bps)
        )
        self.max_spread_bps = float(max_spread_bps)
        self.max_slots = cfg.carry_max_slots if max_slots is None else int(max_slots)
        self.capital_eff = (
            cfg.carry_capital_eff if capital_eff is None else float(capital_eff)
        )
        self.max_carry_fraction = float(max_carry_fraction)
        self.margin_drawdown_threshold = float(margin_drawdown_threshold)
        self.universe: frozenset[str] = frozenset(
            cfg.carry_universe if universe is None else universe
        )

        if not (0.0 < self.capital_eff <= 1.0):
            raise ValueError(f"capital_eff must be in (0, 1], got {self.capital_eff}")
        if not (0.0 <= self.max_carry_fraction <= 1.0):
            raise ValueError(
                f"max_carry_fraction must be in [0, 1], got {self.max_carry_fraction}"
            )
        if not (0.0 < self.margin_drawdown_threshold < 1.0):
            raise ValueError(
                "margin_drawdown_threshold must be in (0, 1), "
                f"got {self.margin_drawdown_threshold}"
            )
        if self.max_slots < 1:
            raise ValueError(f"max_slots must be >= 1, got {self.max_slots}")
        if self.min_hold_epochs < 0:
            raise ValueError(f"min_hold_epochs must be >= 0, got {self.min_hold_epochs}")
        if self.max_spread_bps < 0:
            raise ValueError(f"max_spread_bps must be >= 0, got {self.max_spread_bps}")

        self._settled_epochs: set[str] = set()

    @property
    def settled_epochs(self) -> frozenset[str]:
        """Immutable view of epoch timestamps already settled by this engine."""
        return frozenset(self._settled_epochs)

    def _effective_budget(self, idle_budget_usd: float, total_equity_usd: float) -> float:
        if idle_budget_usd <= 0.0 or total_equity_usd <= 0.0:
            return 0.0
        return min(float(idle_budget_usd), self.max_carry_fraction * float(total_equity_usd))

    def _build_slot(
        self,
        *,
        symbol: str,
        quote: MarketQuote,
        ts: str,
        epoch_idx: int,
        slot_budget_usd: float,
        avg_24h_apr: float,
        avg_72h_apr: float,
        lot_step: float | None,
    ) -> CarrySlot | None:
        if slot_budget_usd <= 0.0:
            return None
        spot_mid = 0.5 * (quote.spot_bid + quote.spot_ask)
        raw_notional = slot_budget_usd * self.capital_eff
        qty = _quantize_qty(raw_notional / spot_mid, lot_step)
        if qty <= 0.0:
            return None
        notional_usd = qty * spot_mid
        perp_margin_usd = slot_budget_usd - notional_usd
        return CarrySlot(
            symbol=symbol,
            notional_usd=notional_usd,
            spot_qty=qty,
            perp_qty=qty,
            entry_ts=ts,
            entry_epoch_idx=epoch_idx,
            entry_basis_bps=quote.basis_bps,
            avg_24h_apr=avg_24h_apr,
            avg_72h_apr=avg_72h_apr,
            accrued_funding_usd=0.0,
            perp_margin_usd=perp_margin_usd,
        )

    def _is_entry_eligible(
        self,
        symbol: str,
        quote: MarketQuote | None,
        avg_24h_apr: float | None,
        avg_72h_apr: float | None,
    ) -> bool:
        if symbol not in self.universe:
            return False
        if not _is_valid_quote(quote):
            return False
        assert quote is not None
        if avg_24h_apr is None or avg_72h_apr is None:
            return False
        if quote.funding_rate_8h < self.emergency_single_8h:
            return False
        if avg_24h_apr + _RATE_EPS < self.entry_apr_min:
            return False
        if avg_72h_apr + _RATE_EPS < self.entry_apr_72h_min:
            return False
        if quote.basis_bps + _BPS_EPS < self.min_basis_bps:
            return False
        if quote.open_interest_usd < self.min_oi_usd:
            return False
        if _live_spread_bps(quote) > self.max_spread_bps + _BPS_EPS:
            return False
        return True

    def evaluate(
        self,
        ts: str,
        epoch_idx: int,
        quotes: Mapping[str, MarketQuote],
        funding_history: Mapping[str, Sequence[float]] | Any,
        active_slots: Mapping[str, CarrySlot],
        idle_budget_usd: float,
        total_equity_usd: float,
        lot_steps: Mapping[str, float] | None = None,
    ) -> CarryDecision:
        """Evaluate one 8h funding epoch and emit entries, exits, and swaps."""
        effective_budget_usd = self._effective_budget(idle_budget_usd, total_equity_usd)
        slot_budget_usd = effective_budget_usd / self.max_slots

        surviving_slots: dict[str, CarrySlot] = {}
        exits: list[tuple[str, str]] = []
        exited_symbols: set[str] = set()

        # 1. Exit evaluation (emergency first, then hysteresis normal exit)
        for symbol, slot in active_slots.items():
            quote = quotes.get(symbol)
            if not _is_valid_quote(quote):
                exits.append((symbol, "emergency_missing_quote"))
                exited_symbols.add(symbol)
                continue
            assert quote is not None
            if quote.funding_rate_8h < self.emergency_single_8h:
                exits.append((symbol, "emergency_negative_funding"))
                exited_symbols.add(symbol)
                continue

            rates = _extract_rates(funding_history, symbol)
            avg_24h = _trailing_apr(rates, EPOCHS_24H, require_full=False)
            avg_72h = _trailing_apr(rates, EPOCHS_72H, require_full=False)
            eff_24h = slot.avg_24h_apr if avg_24h is None else avg_24h
            eff_72h = slot.avg_72h_apr if avg_72h is None else avg_72h

            held_epochs = epoch_idx - slot.entry_epoch_idx
            if held_epochs >= self.min_hold_epochs and eff_72h < self.exit_72h_apr_min:
                exits.append((symbol, "normal_low_funding_72h"))
                exited_symbols.add(symbol)
                continue

            surviving_slots[symbol] = replace(
                slot,
                avg_24h_apr=eff_24h,
                avg_72h_apr=eff_72h,
            )

        # 2. Collect & rank eligible entry candidates
        candidates: list[tuple[str, float, float, MarketQuote]] = []
        for symbol in sorted(self.universe):
            if symbol in surviving_slots or symbol in exited_symbols:
                continue
            quote = quotes.get(symbol)
            rates = _extract_rates(funding_history, symbol)
            avg_24h = _trailing_apr(rates, EPOCHS_24H, require_full=True)
            avg_72h = _trailing_apr(rates, EPOCHS_72H, require_full=True)
            if not self._is_entry_eligible(symbol, quote, avg_24h, avg_72h):
                continue
            assert quote is not None and avg_24h is not None and avg_72h is not None
            candidates.append((symbol, avg_24h, avg_72h, quote))

        candidates.sort(key=lambda item: (-item[2], -item[1], -item[3].open_interest_usd, item[0]))

        # 3. Fill open slots up to max_slots
        entries: list[str] = []
        remaining_candidates: list[tuple[str, float, float, MarketQuote]] = []
        for cand in candidates:
            symbol, avg_24h, avg_72h, quote = cand
            if len(surviving_slots) >= self.max_slots:
                remaining_candidates.append(cand)
                continue
            lot_step = None if lot_steps is None else lot_steps.get(symbol)
            new_slot = self._build_slot(
                symbol=symbol,
                quote=quote,
                ts=ts,
                epoch_idx=epoch_idx,
                slot_budget_usd=slot_budget_usd,
                avg_24h_apr=avg_24h,
                avg_72h_apr=avg_72h,
                lot_step=lot_step,
            )
            if new_slot is None:
                continue
            surviving_slots[symbol] = new_slot
            entries.append(symbol)

        # 4. Anti-churn swap rotation when full
        swaps: list[tuple[str, str]] = []
        if len(surviving_slots) == self.max_slots and remaining_candidates:
            eligible_held = sorted(
                (
                    slot
                    for slot in surviving_slots.values()
                    if (epoch_idx - slot.entry_epoch_idx) >= self.min_hold_epochs
                ),
                key=lambda s: (s.avg_72h_apr, s.symbol),
            )
            cand_idx = 0
            for held in eligible_held:
                if cand_idx >= len(remaining_candidates):
                    break
                cand_sym, cand_24h, cand_72h, cand_quote = remaining_candidates[cand_idx]
                if (cand_72h - held.avg_72h_apr) + _RATE_EPS < self.swap_bonus_apr:
                    break
                lot_step = None if lot_steps is None else lot_steps.get(cand_sym)
                replacement = self._build_slot(
                    symbol=cand_sym,
                    quote=cand_quote,
                    ts=ts,
                    epoch_idx=epoch_idx,
                    slot_budget_usd=slot_budget_usd,
                    avg_24h_apr=cand_24h,
                    avg_72h_apr=cand_72h,
                    lot_step=lot_step,
                )
                if replacement is None:
                    cand_idx += 1
                    continue
                del surviving_slots[held.symbol]
                surviving_slots[cand_sym] = replacement
                swaps.append((held.symbol, cand_sym))
                cand_idx += 1

        return CarryDecision(
            ts=ts,
            active_slots=surviving_slots,
            entries=entries,
            exits=exits,
            swaps=swaps,
            idle_budget_usd=effective_budget_usd,
        )

    def check_margin_health(
        self,
        slot: CarrySlot,
        spot_price: float,
        perp_price: float,
    ) -> MarginHealthReport:
        """Flag REBALANCE_MARGIN if short perp unrealized loss exceeds threshold."""
        if not (_is_finite(spot_price) and spot_price > 0):
            raise ValueError(f"spot_price must be finite and > 0, got {spot_price}")
        if not (_is_finite(perp_price) and perp_price > 0):
            raise ValueError(f"perp_price must be finite and > 0, got {perp_price}")
        perp_qty = abs(slot.perp_qty)
        if perp_qty <= 0.0:
            raise ValueError(f"slot.perp_qty must be non-zero for {slot.symbol}")

        perp_margin_usd = slot.perp_margin_usd if slot.perp_margin_usd > 0.0 else slot.notional_usd
        if perp_margin_usd <= 0.0:
            raise ValueError(f"perp margin must be > 0 for {slot.symbol}")

        entry_perp_price = abs(slot.notional_usd) / perp_qty
        perp_upnl_usd = (entry_perp_price - perp_price) * perp_qty
        loss_usd = max(0.0, -perp_upnl_usd)
        margin_drawdown_pct = loss_usd / perp_margin_usd
        live_basis_bps = ((perp_price - spot_price) / spot_price) * 10_000.0

        rebalance_required = margin_drawdown_pct > self.margin_drawdown_threshold + _RATE_EPS
        status = "REBALANCE_MARGIN" if rebalance_required else "OK"
        reason = (
            f"perp margin drawdown {margin_drawdown_pct:.1%} > "
            f"{self.margin_drawdown_threshold:.1%}"
            if rebalance_required
            else "margin healthy"
        )
        return MarginHealthReport(
            symbol=slot.symbol,
            status=status,
            rebalance_required=rebalance_required,
            spot_price=float(spot_price),
            perp_price=float(perp_price),
            entry_perp_price=entry_perp_price,
            perp_upnl_usd=perp_upnl_usd,
            perp_margin_usd=perp_margin_usd,
            margin_drawdown_pct=margin_drawdown_pct,
            live_basis_bps=live_basis_bps,
            reason=reason,
        )

    def settle_funding_epoch(
        self,
        active_slots: Mapping[str, CarrySlot],
        funding_rates_8h: Mapping[str, float],
        epoch_ts: str,
        mark_prices: Mapping[str, float] | None = None,
    ) -> tuple[dict[str, CarrySlot], list[FundingSettlementEvent]]:
        """Settle one 8h funding epoch with strict epoch timestamp deduplication.

        For a short perp, positive ``rate_8h`` accrues positive USD cashflow and
        negative ``rate_8h`` deducts USD cashflow:
            ``accrued_usd = abs(perp_notional) * rate_8h``.
        """
        key = epoch_ts.strip()
        if not key:
            raise ValueError("epoch_ts must be a non-empty string")
        if key in self._settled_epochs:
            return dict(active_slots), []

        updated_slots: dict[str, CarrySlot] = {}
        events: list[FundingSettlementEvent] = []

        for symbol, slot in active_slots.items():
            rate = funding_rates_8h.get(symbol)
            if not _is_finite(rate):
                updated_slots[symbol] = slot
                continue
            rate_f = float(rate)

            price = None if mark_prices is None else mark_prices.get(symbol)
            if _is_finite(price) and float(price) > 0:
                perp_notional = abs(slot.perp_qty) * float(price)
            else:
                perp_notional = abs(slot.notional_usd)

            accrued_usd = perp_notional * rate_f
            cumulative = slot.accrued_funding_usd + accrued_usd
            updated_slots[symbol] = replace(slot, accrued_funding_usd=cumulative)
            events.append(
                FundingSettlementEvent(
                    epoch_ts=key,
                    symbol=symbol,
                    rate_8h=rate_f,
                    perp_notional_usd=perp_notional,
                    accrued_usd=accrued_usd,
                    cumulative_accrued_usd=cumulative,
                )
            )

        self._settled_epochs.add(key)
        return updated_slots, events
