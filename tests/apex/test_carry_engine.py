"""Unit tests for Sleeve 2 Hysteresis Delta-Neutral Funding Carry Engine."""

from __future__ import annotations

import pytest

from src.apex.carry_engine import (
    EPOCHS_PER_YEAR,
    FundingSettlementEvent,
    HysteresisCarryEngine,
    MarginHealthReport,
)
from src.apex.models import CarryDecision, CarrySlot, MarketQuote


def _rate_for_apr(apr: float) -> float:
    return apr / EPOCHS_PER_YEAR


def _make_quote(
    symbol: str,
    *,
    spot_mid: float = 100.0,
    spread_bps: float = 4.0,
    funding_apr: float = 0.15,
    funding_rate_8h: float | None = None,
    open_interest_usd: float = 50_000_000.0,
    basis_bps: float = 5.0,
    ts: str = "2026-12-29T00:00:00Z",
) -> MarketQuote:
    half = spot_mid * (spread_bps / 20_000.0)
    perp_mid = spot_mid * (1.0 + basis_bps / 10_000.0)
    perp_half = perp_mid * (spread_bps / 20_000.0)
    rate = _rate_for_apr(funding_apr) if funding_rate_8h is None else funding_rate_8h
    return MarketQuote(
        symbol=symbol,
        spot_bid=spot_mid - half,
        spot_ask=spot_mid + half,
        perp_bid=perp_mid - perp_half,
        perp_ask=perp_mid + perp_half,
        mark_price=perp_mid,
        funding_rate_8h=rate,
        next_funding_ts="2026-12-29T08:00:00Z",
        open_interest_usd=open_interest_usd,
        basis_bps=basis_bps,
        ts=ts,
    )


def _make_slot(
    symbol: str,
    *,
    entry_epoch_idx: int = 0,
    notional_usd: float = 900.0,
    perp_margin_usd: float = 900.0,
    price: float = 100.0,
    avg_24h_apr: float = 0.12,
    avg_72h_apr: float = 0.12,
    accrued_funding_usd: float = 0.0,
) -> CarrySlot:
    qty = notional_usd / price
    return CarrySlot(
        symbol=symbol,
        notional_usd=notional_usd,
        spot_qty=qty,
        perp_qty=qty,
        entry_ts="2026-12-26T00:00:00Z",
        entry_epoch_idx=entry_epoch_idx,
        entry_basis_bps=5.0,
        avg_24h_apr=avg_24h_apr,
        avg_72h_apr=avg_72h_apr,
        accrued_funding_usd=accrued_funding_usd,
        perp_margin_usd=perp_margin_usd,
    )


def _const_rates(apr: float, n: int = 9) -> list[float]:
    return [_rate_for_apr(apr)] * n


class TestEntryGates:
    def test_enters_when_all_gates_pass(self) -> None:
        engine = HysteresisCarryEngine()
        quotes = {"BTCUSDT": _make_quote("BTCUSDT", basis_bps=2.0, open_interest_usd=30_000_000.0)}
        history = {"BTCUSDT": _const_rates(0.12, 9)}

        decision = engine.evaluate(
            ts="2026-12-29T00:00:00Z",
            epoch_idx=10,
            quotes=quotes,
            funding_history=history,
            active_slots={},
            idle_budget_usd=10_000.0,
            total_equity_usd=10_000.0,
        )

        assert isinstance(decision, CarryDecision)
        assert decision.entries == ["BTCUSDT"]
        assert decision.exits == []
        assert decision.swaps == []
        assert decision.idle_budget_usd == pytest.approx(9_000.0)
        slot = decision.active_slots["BTCUSDT"]
        assert slot.spot_qty == slot.perp_qty
        assert slot.notional_usd == pytest.approx(900.0)
        assert slot.perp_margin_usd == pytest.approx(900.0)

    def test_rejects_low_24h_or_72h_apr(self) -> None:
        engine = HysteresisCarryEngine()
        # 72h avg = (6*0.15 + 3*0.09) / 9 = 0.13 >= 8.55%, but 24h avg = 0.09 < 9.5%
        low_24h = _const_rates(0.15, 6) + _const_rates(0.09, 3)
        # 24h avg = 0.10 >= 9.5%, but 72h avg = (6*0.07 + 3*0.10) / 9 = 0.08 < 8.55%
        low_72h = _const_rates(0.07, 6) + _const_rates(0.10, 3)
        quotes = {
            "BTCUSDT": _make_quote("BTCUSDT"),
            "ETHUSDT": _make_quote("ETHUSDT"),
            "SOLUSDT": _make_quote("SOLUSDT"),  # insufficient history (<9 epochs)
        }
        history = {
            "BTCUSDT": low_24h,
            "ETHUSDT": low_72h,
            "SOLUSDT": _const_rates(0.20, 8),
        }

        decision = engine.evaluate(
            ts="2026-12-29T00:00:00Z",
            epoch_idx=10,
            quotes=quotes,
            funding_history=history,
            active_slots={},
            idle_budget_usd=10_000.0,
            total_equity_usd=10_000.0,
        )

        assert decision.entries == []
        assert decision.active_slots == {}

    def test_rejects_negative_basis_low_oi_and_wide_spread(self) -> None:
        engine = HysteresisCarryEngine()
        quotes = {
            "BTCUSDT": _make_quote("BTCUSDT", basis_bps=-0.1),
            "ETHUSDT": _make_quote("ETHUSDT", open_interest_usd=24_999_999.0),
            "SOLUSDT": _make_quote("SOLUSDT", spread_bps=16.0),
            "BNBUSDT": _make_quote("BNBUSDT", funding_rate_8h=-0.0003),
            "XRPUSDT": _make_quote("XRPUSDT", basis_bps=0.0, spread_bps=15.0, open_interest_usd=25_000_000.0),
        }
        history = {sym: _const_rates(0.18, 9) for sym in quotes}

        decision = engine.evaluate(
            ts="2026-12-29T00:00:00Z",
            epoch_idx=10,
            quotes=quotes,
            funding_history=history,
            active_slots={},
            idle_budget_usd=10_000.0,
            total_equity_usd=10_000.0,
        )

        assert decision.entries == ["XRPUSDT"]

    def test_respects_max_slots_and_idle_cash_cap_with_lot_precision(self) -> None:
        engine = HysteresisCarryEngine(max_slots=5, max_carry_fraction=0.90)
        syms = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT"]
        quotes = {s: _make_quote(s, spot_mid=100.0) for s in syms}
        history = {s: _const_rates(0.10 + i * 0.01, 9) for i, s in enumerate(syms)}
        lot_steps = {s: 0.1 for s in syms}

        decision = engine.evaluate(
            ts="2026-12-29T00:00:00Z",
            epoch_idx=10,
            quotes=quotes,
            funding_history=history,
            active_slots={},
            idle_budget_usd=20_000.0,  # exceeds 90% of equity
            total_equity_usd=10_000.0,
            lot_steps=lot_steps,
        )

        assert len(decision.entries) == 5
        assert len(decision.active_slots) == 5
        # Ranked highest 72h APR first
        assert decision.entries == ["ADAUSDT", "DOGEUSDT", "XRPUSDT", "BNBUSDT", "SOLUSDT"]
        assert decision.idle_budget_usd == pytest.approx(9_000.0)
        for slot in decision.active_slots.values():
            assert slot.spot_qty == slot.perp_qty
            assert slot.notional_usd <= 900.0 + 1e-9

    def test_supports_dataframe_like_funding_history(self) -> None:
        class _FakeSeries:
            def __init__(self, values: list[float]) -> None:
                self._values = values

            def tolist(self) -> list[float]:
                return list(self._values)

        class _FakeFrame:
            def __init__(self, data: dict[str, list[float]]) -> None:
                self._data = data
                self.columns = list(data.keys())

            def __getitem__(self, key: str) -> _FakeSeries:
                return _FakeSeries(self._data[key])

        engine = HysteresisCarryEngine()
        frame = _FakeFrame({"BTCUSDT": _const_rates(0.14, 9)})
        decision = engine.evaluate(
            ts="2026-12-29T00:00:00Z",
            epoch_idx=10,
            quotes={"BTCUSDT": _make_quote("BTCUSDT")},
            funding_history=frame,
            active_slots={},
            idle_budget_usd=5_000.0,
            total_equity_usd=10_000.0,
        )
        assert decision.entries == ["BTCUSDT"]
        assert decision.idle_budget_usd == pytest.approx(5_000.0)


class TestExitsAndHysteresis:
    def test_holds_through_transient_dip_during_min_hold(self) -> None:
        engine = HysteresisCarryEngine(min_hold_epochs=9)
        active = {"BTCUSDT": _make_slot("BTCUSDT", entry_epoch_idx=10)}
        # Mild negative rate above emergency threshold (-0.0002), 72h APR < 0.5%
        quotes = {"BTCUSDT": _make_quote("BTCUSDT", funding_rate_8h=-0.0001)}
        history = {"BTCUSDT": _const_rates(0.001, 9)}

        decision = engine.evaluate(
            ts="2026-12-29T08:00:00Z",
            epoch_idx=18,  # held 8 < 9 epochs
            quotes=quotes,
            funding_history=history,
            active_slots=active,
            idle_budget_usd=10_000.0,
            total_equity_usd=10_000.0,
        )

        assert decision.exits == []
        assert "BTCUSDT" in decision.active_slots

    def test_normal_exit_after_min_hold_when_72h_apr_below_threshold(self) -> None:
        engine = HysteresisCarryEngine(min_hold_epochs=9, exit_72h_apr_min=0.005)
        active = {"BTCUSDT": _make_slot("BTCUSDT", entry_epoch_idx=10)}
        quotes = {"BTCUSDT": _make_quote("BTCUSDT", funding_rate_8h=0.000001)}
        history = {"BTCUSDT": _const_rates(0.004, 9)}

        decision = engine.evaluate(
            ts="2026-12-29T08:00:00Z",
            epoch_idx=19,  # held 9 >= 9 epochs
            quotes=quotes,
            funding_history=history,
            active_slots=active,
            idle_budget_usd=10_000.0,
            total_equity_usd=10_000.0,
        )

        assert decision.exits == [("BTCUSDT", "normal_low_funding_72h")]
        assert "BTCUSDT" not in decision.active_slots

    def test_emergency_exit_on_negative_spike_bypasses_min_hold(self) -> None:
        engine = HysteresisCarryEngine(min_hold_epochs=9, emergency_single_8h=-0.0002)
        active = {"BTCUSDT": _make_slot("BTCUSDT", entry_epoch_idx=10)}
        quotes = {"BTCUSDT": _make_quote("BTCUSDT", funding_rate_8h=-0.00025)}
        history = {"BTCUSDT": _const_rates(0.20, 9)}

        decision = engine.evaluate(
            ts="2026-12-29T08:00:00Z",
            epoch_idx=11,  # held only 1 epoch
            quotes=quotes,
            funding_history=history,
            active_slots=active,
            idle_budget_usd=10_000.0,
            total_equity_usd=10_000.0,
        )

        assert decision.exits == [("BTCUSDT", "emergency_negative_funding")]
        assert decision.active_slots == {}
        assert decision.entries == []  # must not re-enter same epoch

    def test_emergency_exit_on_missing_quote(self) -> None:
        engine = HysteresisCarryEngine(min_hold_epochs=9)
        active = {"BTCUSDT": _make_slot("BTCUSDT", entry_epoch_idx=10)}

        decision = engine.evaluate(
            ts="2026-12-29T08:00:00Z",
            epoch_idx=11,
            quotes={},
            funding_history={"BTCUSDT": _const_rates(0.20, 9)},
            active_slots=active,
            idle_budget_usd=10_000.0,
            total_equity_usd=10_000.0,
        )

        assert decision.exits == [("BTCUSDT", "emergency_missing_quote")]
        assert decision.active_slots == {}


class TestSwapBuffer:
    def _full_book(self, entry_epoch_idx: int) -> dict[str, CarrySlot]:
        syms = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"]
        return {
            s: _make_slot(s, entry_epoch_idx=entry_epoch_idx, avg_72h_apr=0.10)
            for s in syms
        }

    def test_refuses_swap_below_12pct_differential(self) -> None:
        engine = HysteresisCarryEngine(max_slots=5, min_hold_epochs=9, swap_bonus_apr=0.12)
        active = self._full_book(entry_epoch_idx=0)
        quotes = {s: _make_quote(s) for s in [*active.keys(), "DOGEUSDT"]}
        history = {s: _const_rates(0.10, 9) for s in active}
        history["DOGEUSDT"] = _const_rates(0.219, 9)  # +11.9% < +12.0%

        decision = engine.evaluate(
            ts="2026-12-29T00:00:00Z",
            epoch_idx=10,
            quotes=quotes,
            funding_history=history,
            active_slots=active,
            idle_budget_usd=10_000.0,
            total_equity_usd=10_000.0,
        )

        assert decision.swaps == []
        assert "DOGEUSDT" not in decision.active_slots

    def test_refuses_swap_before_min_hold(self) -> None:
        engine = HysteresisCarryEngine(max_slots=5, min_hold_epochs=9, swap_bonus_apr=0.12)
        active = self._full_book(entry_epoch_idx=5)
        quotes = {s: _make_quote(s) for s in [*active.keys(), "DOGEUSDT"]}
        history = {s: _const_rates(0.10, 9) for s in active}
        history["DOGEUSDT"] = _const_rates(0.30, 9)

        decision = engine.evaluate(
            ts="2026-12-29T00:00:00Z",
            epoch_idx=13,  # held 8 < 9
            quotes=quotes,
            funding_history=history,
            active_slots=active,
            idle_budget_usd=10_000.0,
            total_equity_usd=10_000.0,
        )

        assert decision.swaps == []
        assert "DOGEUSDT" not in decision.active_slots

    def test_executes_swap_at_12pct_differential_after_min_hold(self) -> None:
        engine = HysteresisCarryEngine(max_slots=5, min_hold_epochs=9, swap_bonus_apr=0.12)
        active = self._full_book(entry_epoch_idx=0)
        quotes = {s: _make_quote(s) for s in [*active.keys(), "DOGEUSDT"]}
        history = {s: _const_rates(0.10, 9) for s in active}
        history["XRPUSDT"] = _const_rates(0.08, 9)  # worst held
        history["DOGEUSDT"] = _const_rates(0.20, 9)  # +12.0% exact differential

        decision = engine.evaluate(
            ts="2026-12-29T00:00:00Z",
            epoch_idx=9,  # held 9 >= 9
            quotes=quotes,
            funding_history=history,
            active_slots=active,
            idle_budget_usd=10_000.0,
            total_equity_usd=10_000.0,
        )

        assert decision.swaps == [("XRPUSDT", "DOGEUSDT")]
        assert decision.entries == []
        assert decision.exits == []
        assert "XRPUSDT" not in decision.active_slots
        assert "DOGEUSDT" in decision.active_slots
        assert len(decision.active_slots) == 5


class TestSettlementAndMarginHealth:
    def test_settle_funding_epoch_exact_cashflows_and_idempotency(self) -> None:
        engine = HysteresisCarryEngine()
        active = {
            "BTCUSDT": _make_slot("BTCUSDT", notional_usd=1_000.0, price=100.0),
            "ETHUSDT": _make_slot("ETHUSDT", notional_usd=2_000.0, price=200.0),
        }
        rates = {"BTCUSDT": 0.0005, "ETHUSDT": -0.0001}

        updated, events = engine.settle_funding_epoch(active, rates, epoch_ts="2026-12-29T08:00:00Z")

        assert len(events) == 2
        assert all(isinstance(e, FundingSettlementEvent) for e in events)
        by_sym = {e.symbol: e for e in events}
        assert by_sym["BTCUSDT"].accrued_usd == pytest.approx(0.50)
        assert by_sym["ETHUSDT"].accrued_usd == pytest.approx(-0.20)
        assert updated["BTCUSDT"].accrued_funding_usd == pytest.approx(0.50)
        assert updated["ETHUSDT"].accrued_funding_usd == pytest.approx(-0.20)

        # Duplicate epoch_ts must be a no-op
        updated_dup, events_dup = engine.settle_funding_epoch(
            updated, rates, epoch_ts="2026-12-29T08:00:00Z"
        )
        assert events_dup == []
        assert updated_dup["BTCUSDT"].accrued_funding_usd == pytest.approx(0.50)
        assert updated_dup["ETHUSDT"].accrued_funding_usd == pytest.approx(-0.20)

        # Next distinct epoch accumulates normally with mark price scaling
        updated2, events2 = engine.settle_funding_epoch(
            updated_dup,
            {"BTCUSDT": 0.001},
            epoch_ts="2026-12-29T16:00:00Z",
            mark_prices={"BTCUSDT": 110.0},
        )
        assert len(events2) == 1
        assert events2[0].perp_notional_usd == pytest.approx(1_100.0)
        assert events2[0].accrued_usd == pytest.approx(1.10)
        assert updated2["BTCUSDT"].accrued_funding_usd == pytest.approx(1.60)
        assert updated2["ETHUSDT"].accrued_funding_usd == pytest.approx(-0.20)

    def test_check_margin_health_ok_and_rebalance_flag(self) -> None:
        engine = HysteresisCarryEngine(margin_drawdown_threshold=0.35)
        slot = _make_slot("BTCUSDT", notional_usd=1_000.0, perp_margin_usd=1_000.0, price=100.0)

        ok_report = engine.check_margin_health(slot, spot_price=135.0, perp_price=135.0)
        assert isinstance(ok_report, MarginHealthReport)
        assert ok_report.status == "OK"
        assert ok_report.rebalance_required is False
        assert ok_report.margin_drawdown_pct == pytest.approx(0.35)

        alert_report = engine.check_margin_health(slot, spot_price=136.0, perp_price=136.0)
        assert alert_report.status == "REBALANCE_MARGIN"
        assert alert_report.rebalance_required is True
        assert alert_report.perp_upnl_usd == pytest.approx(-360.0)
        assert alert_report.margin_drawdown_pct == pytest.approx(0.36)

        profit_report = engine.check_margin_health(slot, spot_price=80.0, perp_price=80.0)
        assert profit_report.status == "OK"
        assert profit_report.margin_drawdown_pct == 0.0
        assert profit_report.perp_upnl_usd == pytest.approx(200.0)

    def test_check_margin_health_rejects_invalid_prices(self) -> None:
        engine = HysteresisCarryEngine()
        slot = _make_slot("BTCUSDT")
        with pytest.raises(ValueError):
            engine.check_margin_health(slot, spot_price=0.0, perp_price=100.0)
        with pytest.raises(ValueError):
            engine.check_margin_health(slot, spot_price=100.0, perp_price=-1.0)
