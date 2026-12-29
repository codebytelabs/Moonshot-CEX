"""Paper and double-locked live broker adapters for Moonshot-CEX v10 (Apex Crypto)."""

from __future__ import annotations

import math
import os
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Mapping, Protocol, runtime_checkable

from src.apex.config import ApexConfig
from src.apex.models import (
    CarrySlot,
    DDGovernorState,
    FillRecord,
    MarketQuote,
    PortfolioSnapshot,
)

BROKER_STATE_COLLECTION = "apex_broker_state"
_BROKER_STATE_DOC_ID = "default"
_EPS = 1e-9
_FUNDING_DUST_EPS = 1e-12


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_finite_pos(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value)) and float(value) > 0.0


def _mark_price_from_quote(quote: MarketQuote) -> float:
    if _is_finite_pos(quote.mark_price):
        return float(quote.mark_price)
    if _is_finite_pos(quote.spot_bid) and _is_finite_pos(quote.spot_ask):
        return 0.5 * (float(quote.spot_bid) + float(quote.spot_ask))
    raise ValueError(f"Invalid quote prices for {quote.symbol}")


def _validate_quote(quote: MarketQuote | None, symbol: str) -> MarketQuote:
    if quote is None:
        raise ValueError(f"Missing MarketQuote for {symbol}")
    if not (_is_finite_pos(quote.spot_bid) and _is_finite_pos(quote.spot_ask)):
        raise ValueError(f"Invalid spot bid/ask in MarketQuote for {symbol}")
    if quote.spot_ask < quote.spot_bid:
        raise ValueError(f"Crossed spot book for {symbol}: bid={quote.spot_bid} > ask={quote.spot_ask}")
    if not (_is_finite_pos(quote.perp_bid) and _is_finite_pos(quote.perp_ask)):
        raise ValueError(f"Invalid perp bid/ask in MarketQuote for {symbol}")
    if quote.perp_ask < quote.perp_bid:
        raise ValueError(f"Crossed perp book for {symbol}: bid={quote.perp_bid} > ask={quote.perp_ask}")
    return quote


@runtime_checkable
class BrokerAdapter(Protocol):
    """Unified broker interface for paper and live Apex Crypto execution."""

    def get_portfolio_snapshot(
        self,
        quotes: Mapping[str, MarketQuote],
        dd_governor_state: DDGovernorState = DDGovernorState.NOMINAL,
        dd_multiplier: float = 1.0,
    ) -> PortfolioSnapshot: ...

    def execute_spot_order(
        self,
        symbol: str,
        side: str,
        notional_usd: float,
        quote: MarketQuote,
        prefer_maker: bool = True,
        reason: str = "trend_rebalance",
        ts: str | None = None,
        reduce_only: bool = False,
        client_order_id: str = "",
    ) -> FillRecord: ...

    def open_carry_pair(
        self,
        symbol: str,
        total_slot_usd: float,
        quote: MarketQuote,
        entry_epoch_idx: int = 0,
        avg_24h_apr: float = 0.0,
        avg_72h_apr: float = 0.0,
    ) -> CarrySlot: ...

    def close_carry_pair(
        self,
        symbol: str,
        quote: MarketQuote,
        reason: str = "carry_exit",
    ) -> tuple[FillRecord, FillRecord]: ...

    def apply_funding_settlement(
        self,
        funding_rates_8h: Mapping[str, float],
        epoch_ts: str,
        mark_prices: Mapping[str, float] | None = None,
    ) -> list[dict[str, Any]]: ...

    async def persist_state(self, db: Any) -> None: ...

    async def load_state(self, db: Any) -> bool: ...


class PaperExchangeBroker:
    """Zero-API-key double-entry paper ledger driven by live MarketQuote spreads."""

    def __init__(
        self,
        cfg: ApexConfig | None = None,
        *,
        spot_taker_fee_bps: float | None = None,
        spot_maker_fee_bps: float | None = None,
        spot_slippage_bps: float | None = None,
        perp_maker_fee_bps: float | None = None,
        perp_taker_fee_bps: float | None = None,
        perp_slippage_bps: float | None = None,
        state_doc_id: str = _BROKER_STATE_DOC_ID,
    ) -> None:
        self.cfg = cfg if cfg is not None else ApexConfig()
        self.mode = "paper"
        self.state_doc_id = state_doc_id

        # Cost model defaults aligned with ApexConfig & Binance VIP0 spot/USDM perp tiers.
        self.spot_taker_fee_bps = (
            float(self.cfg.taker_fee_bps) if spot_taker_fee_bps is None else float(spot_taker_fee_bps)
        )
        default_spot_maker = max(float(self.cfg.maker_fee_bps), float(self.cfg.spot_cost_bps_side) - 2.0)
        self.spot_maker_fee_bps = default_spot_maker if spot_maker_fee_bps is None else float(spot_maker_fee_bps)
        self.spot_slippage_bps = (
            float(self.cfg.slippage_bps) if spot_slippage_bps is None else float(spot_slippage_bps)
        )
        self.perp_maker_fee_bps = (
            float(self.cfg.maker_fee_bps) if perp_maker_fee_bps is None else float(perp_maker_fee_bps)
        )
        self.perp_taker_fee_bps = (
            float(self.cfg.taker_fee_bps) if perp_taker_fee_bps is None else float(perp_taker_fee_bps)
        )
        self.perp_slippage_bps = (
            float(self.cfg.slippage_bps) if perp_slippage_bps is None else float(perp_slippage_bps)
        )

        # Double-entry ledger state
        self.starting_equity_usd: float = float(self.cfg.starting_equity_usd)
        self.cash_usd: float = self.starting_equity_usd
        self.spot_positions: dict[str, float] = {}
        self.carry_slots: dict[str, CarrySlot] = {}
        self.cumulative_fees_usd: float = 0.0
        self.accrued_funding_usd: float = 0.0
        self.realized_pnl_usd: float = 0.0
        self.high_water_mark_usd: float = self.starting_equity_usd
        self.fills: list[FillRecord] = []
        self.funding_events: list[dict[str, Any]] = []

        # Internal reconciliation / sleeve-isolation state
        self._trend_spot_qty: dict[str, float] = {}
        self._spot_cost_basis: dict[str, float] = {}
        self._perp_short_cost: dict[str, float] = {}
        self._perp_margin_posted_usd: float = 0.0
        self._perp_margin_released_usd: float = 0.0
        self._last_mark_prices: dict[str, float] = {}
        self._settled_epochs: set[str] = set()
        self._order_seq: int = 0
        self._executed_run_ids: dict[str, dict[str, Any]] = {}

    @property
    def usdt_cash(self) -> float:
        """Alias for cash_usd matching Ticket 06 terminology."""
        return self.cash_usd

    @property
    def cumulative_funding_usd(self) -> float:
        """Alias for accrued_funding_usd matching Ticket 06 terminology."""
        return self.accrued_funding_usd

    def _next_order_id(self) -> str:
        self._order_seq += 1
        return f"paper-{self._order_seq:08d}"

    def _spot_fill_params(self, side: str, quote: MarketQuote, prefer_maker: bool) -> tuple[float, float, float, bool]:
        if prefer_maker:
            price = float(quote.spot_bid) if side == "BUY" else float(quote.spot_ask)
            return price, self.spot_maker_fee_bps, 0.0, True
        slip = self.spot_slippage_bps
        if side == "BUY":
            price = float(quote.spot_ask) * (1.0 + slip / 10_000.0)
        else:
            price = float(quote.spot_bid) * (1.0 - slip / 10_000.0)
        return price, self.spot_taker_fee_bps, slip, False

    def _perp_fill_params(self, side: str, quote: MarketQuote, prefer_maker: bool) -> tuple[float, float, float, bool]:
        if prefer_maker:
            price = float(quote.perp_ask) if side == "SELL" else float(quote.perp_bid)
            return price, self.perp_maker_fee_bps, 0.0, True
        slip = self.perp_slippage_bps
        if side == "SELL":
            price = float(quote.perp_bid) * (1.0 - slip / 10_000.0)
        else:
            price = float(quote.perp_ask) * (1.0 + slip / 10_000.0)
        return price, self.perp_taker_fee_bps, slip, False

    def _record_spot_buy(self, symbol: str, qty: float, notional_usd: float, fee_usd: float, *, is_carry: bool) -> None:
        self.spot_positions[symbol] = self.spot_positions.get(symbol, 0.0) + qty
        self._spot_cost_basis[symbol] = self._spot_cost_basis.get(symbol, 0.0) + notional_usd
        if not is_carry:
            self._trend_spot_qty[symbol] = self._trend_spot_qty.get(symbol, 0.0) + qty
        self.cash_usd -= notional_usd + fee_usd
        self.cumulative_fees_usd += fee_usd

    def _record_spot_sell(
        self,
        symbol: str,
        qty: float,
        fill_price: float,
        notional_usd: float,
        fee_usd: float,
        *,
        is_carry: bool,
    ) -> float:
        cur_qty = self.spot_positions.get(symbol, 0.0)
        cur_cost = self._spot_cost_basis.get(symbol, 0.0)
        if qty > cur_qty + _EPS:
            raise ValueError(f"Insufficient spot quantity for {symbol}: need {qty}, have {cur_qty}")
        closed = min(qty, cur_qty)
        avg_cost = cur_cost / cur_qty if cur_qty > _EPS else 0.0
        realized = (fill_price - avg_cost) * closed
        rem_qty = cur_qty - closed
        if rem_qty <= _EPS:
            self.spot_positions.pop(symbol, None)
            self._spot_cost_basis.pop(symbol, None)
        else:
            self.spot_positions[symbol] = rem_qty
            self._spot_cost_basis[symbol] = max(0.0, cur_cost - avg_cost * closed)

        if not is_carry:
            trend_rem = self._trend_spot_qty.get(symbol, 0.0) - closed
            if trend_rem <= _EPS:
                self._trend_spot_qty.pop(symbol, None)
            else:
                self._trend_spot_qty[symbol] = trend_rem

        self.realized_pnl_usd += realized
        self.cash_usd += notional_usd - fee_usd
        self.cumulative_fees_usd += fee_usd
        return realized

    def get_trend_spot_weights(self, quotes: Mapping[str, MarketQuote]) -> dict[str, float]:
        """Return Sleeve 1 trend-only spot weights against total portfolio NAV."""
        snap = self.get_portfolio_snapshot(quotes)
        if snap.nav_usd <= _EPS:
            return {}
        weights: dict[str, float] = {}
        for sym, qty in sorted(self._trend_spot_qty.items()):
            if qty <= _EPS:
                continue
            price = self._price_for_symbol(sym, quotes)
            weights[sym] = (qty * price) / snap.nav_usd
        return weights

    def _price_for_symbol(self, symbol: str, quotes: Mapping[str, MarketQuote]) -> float:
        quote = quotes.get(symbol)
        if quote is not None:
            price = _mark_price_from_quote(quote)
            self._last_mark_prices[symbol] = price
            return price
        if symbol in self._last_mark_prices:
            return self._last_mark_prices[symbol]
        qty = self.spot_positions.get(symbol, 0.0)
        if qty > _EPS and symbol in self._spot_cost_basis:
            return self._spot_cost_basis[symbol] / qty
        if symbol in self.carry_slots:
            slot = self.carry_slots[symbol]
            if slot.perp_qty > _EPS:
                return slot.perp_margin_usd / slot.perp_qty
        raise ValueError(f"No mark price available for held symbol {symbol}")

    def execute_spot_order(
        self,
        symbol: str,
        side: str,
        notional_usd: float,
        quote: MarketQuote,
        prefer_maker: bool = True,
        reason: str = "trend_rebalance",
        ts: str | None = None,
        reduce_only: bool = False,
        client_order_id: str = "",
    ) -> FillRecord:
        """Simulate a single spot leg fill with spread, slippage, and fee accounting."""
        norm_side = side.strip().upper()
        if norm_side not in {"BUY", "SELL"}:
            raise ValueError(f"Invalid spot order side '{side}'; expected BUY or SELL")
        quote = _validate_quote(quote, symbol)
        req_notional = float(notional_usd)
        if not math.isfinite(req_notional) or req_notional <= 0.0:
            raise ValueError(f"notional_usd must be finite and > 0, got {notional_usd}")
        if not reduce_only and req_notional < self.cfg.min_order_usd - _EPS:
            raise ValueError(
                f"Order notional ${req_notional:.2f} below min_order_usd ${self.cfg.min_order_usd:.2f}"
            )

        fill_price, fee_bps, slip_bps, is_maker = self._spot_fill_params(norm_side, quote, prefer_maker)
        order_ts = ts or quote.ts or _utc_now_iso()
        mark_price = _mark_price_from_quote(quote)
        self._last_mark_prices[symbol] = mark_price

        if norm_side == "BUY":
            fee_usd = req_notional * (fee_bps / 10_000.0)
            total_debit = req_notional + fee_usd
            if total_debit > self.cash_usd + _EPS:
                raise ValueError(
                    f"Insufficient cash for BUY {symbol}: need ${total_debit:.2f}, have ${self.cash_usd:.2f}"
                )
            qty = req_notional / fill_price
            exec_notional = qty * fill_price
            self._record_spot_buy(symbol, qty, exec_notional, fee_usd, is_carry=False)
        else:
            avail_qty = self._trend_spot_qty.get(symbol, 0.0)
            if avail_qty <= _EPS:
                raise ValueError(f"No trend spot inventory available to SELL for {symbol}")
            desired_qty = req_notional / fill_price
            if reduce_only or desired_qty >= avail_qty * (1.0 - 1e-6):
                qty = avail_qty if desired_qty >= avail_qty * (1.0 - 1e-6) else desired_qty
            else:
                qty = min(desired_qty, avail_qty)
            exec_notional = qty * fill_price
            if not reduce_only and exec_notional < self.cfg.min_order_usd - _EPS:
                raise ValueError(
                    f"Sell notional ${exec_notional:.2f} below min_order_usd ${self.cfg.min_order_usd:.2f}"
                )
            fee_usd = exec_notional * (fee_bps / 10_000.0)
            self._record_spot_sell(symbol, qty, fill_price, exec_notional, fee_usd, is_carry=False)

        fill = FillRecord(
            order_id=self._next_order_id(),
            symbol=symbol,
            side=norm_side,
            leg="spot",
            qty=qty,
            fill_price=fill_price,
            notional_usd=exec_notional,
            fee_usd=fee_usd,
            slippage_bps=slip_bps,
            is_maker=is_maker,
            ts=order_ts,
            mode=self.mode,
            client_order_id=client_order_id,
            reason=reason,
        )
        self.fills.append(fill)
        return fill

    def open_carry_pair(
        self,
        symbol: str,
        total_slot_usd: float,
        quote: MarketQuote,
        entry_epoch_idx: int = 0,
        avg_24h_apr: float = 0.0,
        avg_72h_apr: float = 0.0,
    ) -> CarrySlot:
        """Atomically open a 1x isolated delta-neutral Spot-Long / Perp-Short carry slot."""
        quote = _validate_quote(quote, symbol)
        if symbol in self.carry_slots:
            raise ValueError(f"Carry slot already open for {symbol}")
        budget = float(total_slot_usd)
        if not math.isfinite(budget) or budget <= 0.0:
            raise ValueError(f"total_slot_usd must be finite and > 0, got {total_slot_usd}")
        if budget < self.cfg.min_order_usd - _EPS:
            raise ValueError(
                f"Carry slot budget ${budget:.2f} below min_order_usd ${self.cfg.min_order_usd:.2f}"
            )
        if budget > self.cash_usd + _EPS:
            raise ValueError(
                f"Insufficient cash for carry pair {symbol}: need ${budget:.2f}, have ${self.cash_usd:.2f}"
            )

        spot_price, spot_fee_bps, spot_slip_bps, spot_maker = self._spot_fill_params("BUY", quote, prefer_maker=True)
        perp_price, perp_fee_bps, perp_slip_bps, perp_maker = self._perp_fill_params("SELL", quote, prefer_maker=True)
        spot_fee_rate = spot_fee_bps / 10_000.0
        perp_fee_rate = perp_fee_bps / 10_000.0

        # Solve equal quantity q so spot_notional + spot_fee + perp_notional + perp_fee == budget
        denom = spot_price * (1.0 + spot_fee_rate) + perp_price * (1.0 + perp_fee_rate)
        if denom <= 0.0:
            raise ValueError(f"Invalid carry pricing denominator for {symbol}")
        qty = budget / denom
        spot_notional = qty * spot_price
        perp_notional = qty * perp_price
        spot_fee = spot_notional * spot_fee_rate
        perp_fee = perp_notional * perp_fee_rate
        total_cash_required = spot_notional + spot_fee + perp_notional + perp_fee

        # Atomic pre-mutation validation (zero partial state changes on reject)
        if spot_notional < self.cfg.min_order_usd - _EPS or perp_notional < self.cfg.min_order_usd - _EPS:
            raise ValueError(
                f"Carry leg notional below min_order_usd ${self.cfg.min_order_usd:.2f} "
                f"(spot=${spot_notional:.2f}, perp=${perp_notional:.2f})"
            )
        if total_cash_required > self.cash_usd + _EPS:
            raise ValueError(
                f"Insufficient cash for carry pair {symbol}: need ${total_cash_required:.2f}, "
                f"have ${self.cash_usd:.2f}"
            )

        entry_ts = quote.ts or _utc_now_iso()
        entry_basis_bps = ((perp_price - spot_price) / spot_price) * 10_000.0
        self._last_mark_prices[symbol] = _mark_price_from_quote(quote)

        # Commit spot leg + perp leg atomically
        self._record_spot_buy(symbol, qty, spot_notional, spot_fee, is_carry=True)
        self.cash_usd -= perp_notional + perp_fee
        self.cumulative_fees_usd += perp_fee
        self._perp_short_cost[symbol] = perp_notional
        self._perp_margin_posted_usd += perp_notional

        slot = CarrySlot(
            symbol=symbol,
            notional_usd=perp_notional,
            spot_qty=qty,
            perp_qty=qty,
            entry_ts=entry_ts,
            entry_epoch_idx=int(entry_epoch_idx),
            entry_basis_bps=entry_basis_bps,
            avg_24h_apr=float(avg_24h_apr),
            avg_72h_apr=float(avg_72h_apr),
            accrued_funding_usd=0.0,
            perp_margin_usd=perp_notional,
        )
        self.carry_slots[symbol] = slot

        self.fills.append(
            FillRecord(
                order_id=self._next_order_id(),
                symbol=symbol,
                side="BUY",
                leg="spot",
                qty=qty,
                fill_price=spot_price,
                notional_usd=spot_notional,
                fee_usd=spot_fee,
                slippage_bps=spot_slip_bps,
                is_maker=spot_maker,
                ts=entry_ts,
                mode=self.mode,
                reason="carry_entry",
            )
        )
        self.fills.append(
            FillRecord(
                order_id=self._next_order_id(),
                symbol=symbol,
                side="SELL",
                leg="perp",
                qty=qty,
                fill_price=perp_price,
                notional_usd=perp_notional,
                fee_usd=perp_fee,
                slippage_bps=perp_slip_bps,
                is_maker=perp_maker,
                ts=entry_ts,
                mode=self.mode,
                reason="carry_entry",
            )
        )
        return slot

    def close_carry_pair(
        self,
        symbol: str,
        quote: MarketQuote,
        reason: str = "carry_exit",
    ) -> tuple[FillRecord, FillRecord]:
        """Atomically unwind both legs of an open delta-neutral carry slot."""
        if symbol not in self.carry_slots:
            raise KeyError(f"No open carry slot for {symbol}")
        quote = _validate_quote(quote, symbol)
        slot = self.carry_slots[symbol]
        exit_ts = quote.ts or _utc_now_iso()
        self._last_mark_prices[symbol] = _mark_price_from_quote(quote)

        spot_price, spot_fee_bps, spot_slip_bps, spot_maker = self._spot_fill_params("SELL", quote, prefer_maker=True)
        perp_price, perp_fee_bps, perp_slip_bps, perp_maker = self._perp_fill_params("BUY", quote, prefer_maker=True)

        spot_qty = float(slot.spot_qty)
        perp_qty = float(slot.perp_qty)
        spot_notional = spot_qty * spot_price
        perp_notional = perp_qty * perp_price
        spot_fee = spot_notional * (spot_fee_bps / 10_000.0)
        perp_fee = perp_notional * (perp_fee_bps / 10_000.0)

        # Spot sell leg
        self._record_spot_sell(symbol, spot_qty, spot_price, spot_notional, spot_fee, is_carry=True)

        # Short perp buy-to-cover leg
        margin_released = self._perp_short_cost.pop(symbol, float(slot.perp_margin_usd))
        avg_perp_entry = margin_released / perp_qty if perp_qty > _EPS else perp_price
        perp_realized = (avg_perp_entry - perp_price) * perp_qty
        self._perp_margin_released_usd += margin_released
        self.realized_pnl_usd += perp_realized
        self.cash_usd += margin_released + perp_realized - perp_fee
        self.cumulative_fees_usd += perp_fee

        del self.carry_slots[symbol]

        spot_fill = FillRecord(
            order_id=self._next_order_id(),
            symbol=symbol,
            side="SELL",
            leg="spot",
            qty=spot_qty,
            fill_price=spot_price,
            notional_usd=spot_notional,
            fee_usd=spot_fee,
            slippage_bps=spot_slip_bps,
            is_maker=spot_maker,
            ts=exit_ts,
            mode=self.mode,
            reason=reason,
        )
        perp_fill = FillRecord(
            order_id=self._next_order_id(),
            symbol=symbol,
            side="BUY",
            leg="perp",
            qty=perp_qty,
            fill_price=perp_price,
            notional_usd=perp_notional,
            fee_usd=perp_fee,
            slippage_bps=perp_slip_bps,
            is_maker=perp_maker,
            ts=exit_ts,
            mode=self.mode,
            reason=reason,
        )
        self.fills.append(spot_fill)
        self.fills.append(perp_fill)
        return spot_fill, perp_fill

    def apply_funding_settlement(
        self,
        funding_rates_8h: Mapping[str, float],
        epoch_ts: str,
        mark_prices: Mapping[str, float] | None = None,
    ) -> list[dict[str, Any]]:
        """Apply one 8h funding settlement epoch idempotently across open carry slots.

        Positive rate_8h credits short perp carry slots with positive USD cashflow
        directly to cash_usd and accrued_funding_usd so NAV tie-out stays exact.
        """
        key = str(epoch_ts).strip()
        if not key:
            raise ValueError("epoch_ts must be a non-empty string")
        if key in self._settled_epochs:
            return []

        events: list[dict[str, Any]] = []
        for symbol in sorted(self.carry_slots):
            rate = funding_rates_8h.get(symbol)
            if rate is None or isinstance(rate, bool) or not math.isfinite(float(rate)):
                continue
            rate_f = float(rate)
            slot = self.carry_slots[symbol]

            mark = None if mark_prices is None else mark_prices.get(symbol)
            if _is_finite_pos(mark):
                perp_notional = abs(float(slot.perp_qty)) * float(mark)
                self._last_mark_prices[symbol] = float(mark)
            elif symbol in self._last_mark_prices:
                perp_notional = abs(float(slot.perp_qty)) * self._last_mark_prices[symbol]
            else:
                perp_notional = abs(float(slot.perp_margin_usd or slot.notional_usd))

            accrued_usd = perp_notional * rate_f
            if abs(accrued_usd) <= _FUNDING_DUST_EPS:
                accrued_usd = 0.0

            new_cum = slot.accrued_funding_usd + accrued_usd
            self.carry_slots[symbol] = replace(slot, accrued_funding_usd=new_cum)
            self.cash_usd += accrued_usd
            self.accrued_funding_usd += accrued_usd

            event = {
                "epoch_ts": key,
                "symbol": symbol,
                "rate_8h": rate_f,
                "perp_notional_usd": perp_notional,
                "funding_usd": accrued_usd,
                "accrued_usd": accrued_usd,
                "cumulative_accrued_usd": new_cum,
            }
            self.funding_events.append(event)
            events.append(event)

        self._settled_epochs.add(key)
        return events

    def get_portfolio_snapshot(
        self,
        quotes: Mapping[str, MarketQuote],
        dd_governor_state: DDGovernorState = DDGovernorState.NOMINAL,
        dd_multiplier: float = 1.0,
    ) -> PortfolioSnapshot:
        """Compute point-in-time PortfolioSnapshot and update high-water mark."""
        spot_mv = 0.0
        for sym, qty in self.spot_positions.items():
            if abs(qty) <= _EPS:
                continue
            spot_mv += qty * self._price_for_symbol(sym, quotes)

        perp_margin = sum(self._perp_short_cost.values())
        perp_upnl = 0.0
        perp_positions: dict[str, float] = {}
        for sym, slot in self.carry_slots.items():
            price = self._price_for_symbol(sym, quotes)
            short_cost = self._perp_short_cost.get(sym, float(slot.perp_margin_usd))
            perp_upnl += short_cost - float(slot.perp_qty) * price
            perp_positions[sym] = -float(slot.perp_qty)

        nav = self.cash_usd + spot_mv + perp_margin + perp_upnl
        if nav > self.high_water_mark_usd:
            self.high_water_mark_usd = nav
        drawdown_pct = (
            (nav - self.high_water_mark_usd) / self.high_water_mark_usd
            if self.high_water_mark_usd > _EPS
            else 0.0
        )

        # Pick newest quote timestamp if available, else UTC now.
        quote_ts = max((q.ts for q in quotes.values() if q.ts), default="")
        ts = quote_ts or _utc_now_iso()

        return PortfolioSnapshot(
            ts=ts,
            nav_usd=nav,
            cash_usd=self.cash_usd,
            spot_mv_usd=spot_mv,
            perp_margin_usd=perp_margin,
            perp_upnl_usd=perp_upnl,
            accrued_funding_usd=self.accrued_funding_usd,
            cumulative_fees_usd=self.cumulative_fees_usd,
            high_water_mark_usd=self.high_water_mark_usd,
            drawdown_pct=drawdown_pct,
            dd_governor_state=dd_governor_state,
            dd_multiplier=float(dd_multiplier),
            spot_positions=dict(self.spot_positions),
            perp_positions=perp_positions,
            carry_slots=dict(self.carry_slots),
            mode=self.mode,
        )

    def to_state_dict(self) -> dict[str, Any]:
        """Serialize full broker ledger state to a JSON-compatible dictionary."""
        return {
            "_id": self.state_doc_id,
            "mode": self.mode,
            "starting_equity_usd": self.starting_equity_usd,
            "cash_usd": self.cash_usd,
            "spot_positions": dict(self.spot_positions),
            "carry_slots": {sym: slot.to_dict() for sym, slot in self.carry_slots.items()},
            "cumulative_fees_usd": self.cumulative_fees_usd,
            "accrued_funding_usd": self.accrued_funding_usd,
            "realized_pnl_usd": self.realized_pnl_usd,
            "high_water_mark_usd": self.high_water_mark_usd,
            "fills": [fill.to_dict() for fill in self.fills],
            "funding_events": list(self.funding_events),
            "_trend_spot_qty": dict(self._trend_spot_qty),
            "_spot_cost_basis": dict(self._spot_cost_basis),
            "_perp_short_cost": dict(self._perp_short_cost),
            "_perp_margin_posted_usd": self._perp_margin_posted_usd,
            "_perp_margin_released_usd": self._perp_margin_released_usd,
            "_last_mark_prices": dict(self._last_mark_prices),
            "_settled_epochs": sorted(self._settled_epochs),
            "_order_seq": self._order_seq,
            "_executed_run_ids": dict(self._executed_run_ids),
            "updated_at": _utc_now_iso(),
        }

    @classmethod
    def from_state_dict(cls, data: Mapping[str, Any], cfg: ApexConfig | None = None) -> "PaperExchangeBroker":
        """Reconstruct a PaperExchangeBroker from a serialized state dictionary."""
        broker = cls(cfg=cfg, state_doc_id=str(data.get("_id", _BROKER_STATE_DOC_ID)))
        broker.starting_equity_usd = float(data.get("starting_equity_usd", broker.cfg.starting_equity_usd))
        broker.cash_usd = float(data.get("cash_usd", broker.starting_equity_usd))
        broker.spot_positions = {str(k): float(v) for k, v in (data.get("spot_positions") or {}).items()}
        broker.carry_slots = {
            str(sym): CarrySlot(
                symbol=str(raw["symbol"]),
                notional_usd=float(raw["notional_usd"]),
                spot_qty=float(raw["spot_qty"]),
                perp_qty=float(raw["perp_qty"]),
                entry_ts=str(raw["entry_ts"]),
                entry_epoch_idx=int(raw["entry_epoch_idx"]),
                entry_basis_bps=float(raw["entry_basis_bps"]),
                avg_24h_apr=float(raw["avg_24h_apr"]),
                avg_72h_apr=float(raw["avg_72h_apr"]),
                accrued_funding_usd=float(raw.get("accrued_funding_usd", 0.0)),
                perp_margin_usd=float(raw.get("perp_margin_usd", 0.0)),
            )
            for sym, raw in (data.get("carry_slots") or {}).items()
        }
        broker.cumulative_fees_usd = float(data.get("cumulative_fees_usd", 0.0))
        broker.accrued_funding_usd = float(data.get("accrued_funding_usd", 0.0))
        broker.realized_pnl_usd = float(data.get("realized_pnl_usd", 0.0))
        broker.high_water_mark_usd = float(data.get("high_water_mark_usd", broker.starting_equity_usd))
        broker.fills = [
            FillRecord(
                order_id=str(raw["order_id"]),
                symbol=str(raw["symbol"]),
                side=str(raw["side"]),
                leg=str(raw["leg"]),
                qty=float(raw["qty"]),
                fill_price=float(raw["fill_price"]),
                notional_usd=float(raw["notional_usd"]),
                fee_usd=float(raw["fee_usd"]),
                slippage_bps=float(raw["slippage_bps"]),
                is_maker=bool(raw["is_maker"]),
                ts=str(raw["ts"]),
                mode=str(raw.get("mode", "paper")),
                client_order_id=str(raw.get("client_order_id", "")),
                reason=str(raw.get("reason", "")),
            )
            for raw in (data.get("fills") or [])
        ]
        broker.funding_events = [dict(ev) for ev in (data.get("funding_events") or [])]

        broker._trend_spot_qty = {str(k): float(v) for k, v in (data.get("_trend_spot_qty") or {}).items()}
        broker._spot_cost_basis = {str(k): float(v) for k, v in (data.get("_spot_cost_basis") or {}).items()}
        broker._perp_short_cost = {str(k): float(v) for k, v in (data.get("_perp_short_cost") or {}).items()}
        broker._perp_margin_posted_usd = float(data.get("_perp_margin_posted_usd", 0.0))
        broker._perp_margin_released_usd = float(data.get("_perp_margin_released_usd", 0.0))
        broker._last_mark_prices = {str(k): float(v) for k, v in (data.get("_last_mark_prices") or {}).items()}
        broker._settled_epochs = {str(ts) for ts in (data.get("_settled_epochs") or [])}
        broker._order_seq = int(data.get("_order_seq", len(broker.fills)))
        broker._executed_run_ids = {
            str(k): dict(v) for k, v in (data.get("_executed_run_ids") or {}).items()
        }
        return broker

    def _apply_state_dict(self, data: Mapping[str, Any]) -> None:
        loaded = self.from_state_dict(data, cfg=self.cfg)
        self.__dict__.update(loaded.__dict__)

    async def persist_state(self, db: Any) -> None:
        """Persist ledger state to MongoDB collection ``apex_broker_state``."""
        col = db[BROKER_STATE_COLLECTION]
        doc = self.to_state_dict()
        await col.replace_one({"_id": self.state_doc_id}, doc, upsert=True)

    async def load_state(self, db: Any) -> bool:
        """Load ledger state from MongoDB collection ``apex_broker_state``."""
        col = db[BROKER_STATE_COLLECTION]
        doc = await col.find_one({"_id": self.state_doc_id})
        if not doc:
            return False
        self._apply_state_dict(doc)
        return True


class BinanceLiveBroker:
    """Double-locked live Binance broker wrapping ExchangeConnector & FuturesExchangeConnector."""

    def __init__(
        self,
        cfg: ApexConfig | None = None,
        *,
        spot_connector: Any | None = None,
        futures_connector: Any | None = None,
        api_key: str | None = None,
        api_secret: str | None = None,
    ) -> None:
        self.cfg = cfg if cfg is not None else ApexConfig()
        self.mode = "live"
        self._assert_live_unlocked()

        if spot_connector is None or futures_connector is None:
            from src.exchange_ccxt import ExchangeConnector, FuturesExchangeConnector

            key = api_key or os.getenv("BINANCE_API_KEY")
            secret = api_secret or os.getenv("BINANCE_API_SECRET")
            self.spot_connector = spot_connector or ExchangeConnector(
                name="binance", api_key=key, api_secret=secret, sandbox=False
            )
            self.futures_connector = futures_connector or FuturesExchangeConnector(
                name="binance",
                api_key=key,
                api_secret=secret,
                default_leverage=1,
                margin_type="isolated",
                sandbox=False,
            )
        else:
            self.spot_connector = spot_connector
            self.futures_connector = futures_connector

    def _assert_live_unlocked(self) -> None:
        env_armed = os.getenv("APEX_LIVE_ARMED", "").strip().lower() == "true"
        if not (self.cfg.is_live_unlocked() and env_armed):
            raise RuntimeError("Live execution locked")

    def get_portfolio_snapshot(
        self,
        quotes: Mapping[str, MarketQuote],
        dd_governor_state: DDGovernorState = DDGovernorState.NOMINAL,
        dd_multiplier: float = 1.0,
    ) -> PortfolioSnapshot:
        self._assert_live_unlocked()
        raise NotImplementedError("Use async exchange balance sync when promoting to live execution.")

    def execute_spot_order(
        self,
        symbol: str,
        side: str,
        notional_usd: float,
        quote: MarketQuote,
        prefer_maker: bool = True,
        reason: str = "trend_rebalance",
        ts: str | None = None,
        reduce_only: bool = False,
        client_order_id: str = "",
    ) -> FillRecord:
        self._assert_live_unlocked()
        raise NotImplementedError("Use async execute_spot_order_live when promoting to live execution.")

    async def execute_spot_order_live(
        self,
        symbol: str,
        side: str,
        notional_usd: float,
        quote: MarketQuote,
        prefer_maker: bool = True,
        reason: str = "trend_rebalance",
    ) -> dict[str, Any]:
        """Submit spot order with post-only limit attempt and IOC/market fallback."""
        self._assert_live_unlocked()
        norm_side = side.strip().upper()
        if norm_side not in {"BUY", "SELL"}:
            raise ValueError(f"Invalid side '{side}'")
        price = float(quote.spot_bid if norm_side == "BUY" else quote.spot_ask)
        amount = float(self.spot_connector.cost_to_amount(symbol, float(notional_usd), price))

        if prefer_maker:
            try:
                if norm_side == "BUY":
                    return await self.spot_connector.create_limit_buy(symbol, amount, price)
                return await self.spot_connector.create_limit_sell(symbol, amount, price, time_in_force="PO")
            except Exception:
                # Fallback to IOC limit / market order on post-only reject.
                pass

        if norm_side == "BUY":
            return await self.spot_connector.create_market_buy(symbol, amount, price)
        return await self.spot_connector.create_limit_sell(symbol, amount, price, time_in_force="IOC")

    def open_carry_pair(
        self,
        symbol: str,
        total_slot_usd: float,
        quote: MarketQuote,
        entry_epoch_idx: int = 0,
        avg_24h_apr: float = 0.0,
        avg_72h_apr: float = 0.0,
    ) -> CarrySlot:
        self._assert_live_unlocked()
        raise NotImplementedError("Live carry pair execution requires explicit mainnet promotion.")

    def close_carry_pair(
        self,
        symbol: str,
        quote: MarketQuote,
        reason: str = "carry_exit",
    ) -> tuple[FillRecord, FillRecord]:
        self._assert_live_unlocked()
        raise NotImplementedError("Live carry unwind execution requires explicit mainnet promotion.")

    def apply_funding_settlement(
        self,
        funding_rates_8h: Mapping[str, float],
        epoch_ts: str,
        mark_prices: Mapping[str, float] | None = None,
    ) -> list[dict[str, Any]]:
        self._assert_live_unlocked()
        return []

    async def persist_state(self, db: Any) -> None:
        self._assert_live_unlocked()

    async def load_state(self, db: Any) -> bool:
        self._assert_live_unlocked()
        return False
