"""Unit tests for Apex v10 NAV tie-out reconciler, Bayesian decay tracker, and promotion gate."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import pytest

from src.apex.bayesian_tracker import BayesianDecayTracker
from src.apex.models import (
    CarrySlot,
    DDGovernorState,
    FillRecord,
    NavTieOutReport,
    PortfolioSnapshot,
    PromotionGateReport,
)
from src.apex.promotion_gate import evaluate_paper_to_live_gate
from src.apex.reconciler import (
    audit_fill_slippage,
    format_tieout_markdown,
    reconcile_nav,
)


def _balanced_fixture() -> tuple[PortfolioSnapshot, list[FillRecord], list[dict[str, Any]], float, dict[str, float]]:
    """Build a balanced spot trend + 1x isolated carry portfolio with funding and fees."""
    starting_equity = 10_000.0
    fills = [
        # Trend spot buy: 0.1 BTC @ 50,000 = 5,000 (fee 5)
        FillRecord(
            order_id="o1",
            symbol="BTCUSDT",
            side="buy",
            leg="spot",
            qty=0.1,
            fill_price=50_000.0,
            notional_usd=5_000.0,
            fee_usd=5.0,
            slippage_bps=1.5,
            is_maker=True,
            ts="2026-01-01T00:00:00Z",
            reason="trend_entry",
        ),
        # Carry spot buy: 0.5 ETH @ 2,000 = 1,000 (fee 1)
        FillRecord(
            order_id="o2",
            symbol="ETHUSDT",
            side="buy",
            leg="spot",
            qty=0.5,
            fill_price=2_000.0,
            notional_usd=1_000.0,
            fee_usd=1.0,
            slippage_bps=2.0,
            is_maker=True,
            ts="2026-01-01T00:00:00Z",
            reason="carry_entry",
        ),
        # Carry perp short: 0.5 ETH @ 2,000 = 1,000 (fee 1, 1x margin 1,000)
        FillRecord(
            order_id="o3",
            symbol="ETHUSDT",
            side="sell",
            leg="perp",
            qty=0.5,
            fill_price=2_000.0,
            notional_usd=1_000.0,
            fee_usd=1.0,
            slippage_bps=4.0,
            is_maker=False,
            ts="2026-01-01T00:00:00Z",
            reason="carry_entry",
        ),
    ]
    funding_events = [
        {"symbol": "ETHUSDT", "funding_usd": 2.50, "ts": "2026-01-01T08:00:00Z"},
        {"symbol": "ETHUSDT", "amount_usd": 1.25, "ts": "2026-01-01T16:00:00Z"},
    ]
    # Mark prices: BTC = 51,000 (+100 spot uPnL), ETH = 2,100 (+50 spot uPnL, -50 perp uPnL)
    mark_prices = {"BTCUSDT": 51_000.0, "ETHUSDT": 2_100.0}

    # Cash = 10,000 - 5,000 - 1,000 - 1,000 (perp margin) + 3.75 (funding) - 7.0 (fees) = 2,996.75
    cash = 2_996.75
    spot_mv = 0.1 * 51_000.0 + 0.5 * 2_100.0  # 6,150.0
    perp_margin = 1_000.0
    perp_upnl = -50.0
    nav = cash + spot_mv + perp_margin + perp_upnl  # 10,096.75

    carry_slot = CarrySlot(
        symbol="ETHUSDT",
        notional_usd=1_000.0,
        spot_qty=0.5,
        perp_qty=0.5,
        entry_ts="2026-01-01T00:00:00Z",
        entry_epoch_idx=0,
        entry_basis_bps=12.0,
        avg_24h_apr=0.14,
        avg_72h_apr=0.12,
        accrued_funding_usd=3.75,
        perp_margin_usd=1_000.0,
    )

    snapshot = PortfolioSnapshot(
        ts="2026-01-01T16:00:00Z",
        nav_usd=nav,
        cash_usd=cash,
        spot_mv_usd=spot_mv,
        perp_margin_usd=perp_margin,
        perp_upnl_usd=perp_upnl,
        accrued_funding_usd=3.75,
        cumulative_fees_usd=7.0,
        high_water_mark_usd=nav,
        drawdown_pct=0.0,
        dd_governor_state=DDGovernorState.NOMINAL,
        dd_multiplier=1.0,
        spot_positions={"BTCUSDT": 0.1, "ETHUSDT": 0.5},
        perp_positions={"ETHUSDT": -0.5},
        carry_slots={"ETHUSDT": carry_slot},
    )
    return snapshot, fills, funding_events, starting_equity, mark_prices


# ---------------------------------------------------------------------------
# Reconciler tests
# ---------------------------------------------------------------------------


def test_reconcile_nav_balanced_ledger_passes() -> None:
    snapshot, fills, funding_events, start_eq, marks = _balanced_fixture()
    report = reconcile_nav(snapshot, fills, funding_events, start_eq, mark_prices=marks)

    assert isinstance(report, NavTieOutReport)
    assert report.passed is True
    assert report.break_count == 0
    assert report.breaks == []
    assert abs(report.diff_usd) <= 0.05

    check_lines = {c["line"] for c in report.checks}
    assert check_lines == {
        "cash_balance",
        "spot_market_value",
        "carry_delta_neutrality",
        "perp_equity",
        "total_nav",
        "cumulative_pnl_identity",
    }

    md = report.to_markdown()
    assert md == format_tieout_markdown(report)
    assert "PASSED" in md
    assert "cash_balance" in md
    assert report.to_dict()["passed"] is True


def test_reconcile_nav_empty_ledger_and_closed_roundtrip() -> None:
    empty_snap = PortfolioSnapshot(
        ts="2026-01-01T00:00:00Z",
        nav_usd=10_000.0,
        cash_usd=10_000.0,
        spot_mv_usd=0.0,
        perp_margin_usd=0.0,
        perp_upnl_usd=0.0,
        accrued_funding_usd=0.0,
        cumulative_fees_usd=0.0,
        high_water_mark_usd=10_000.0,
        drawdown_pct=0.0,
        dd_governor_state=DDGovernorState.NOMINAL,
        dd_multiplier=1.0,
    )
    rep_empty = reconcile_nav(empty_snap, [], [], 10_000.0)
    assert rep_empty.passed is True
    assert rep_empty.break_count == 0

    # Closed carry + spot round-trip with realized PnL
    fills = [
        FillRecord("1", "ETHUSDT", "buy", "spot", 1.0, 2_000.0, 2_000.0, 2.0, 1.0, True, "t1"),
        FillRecord("2", "ETHUSDT", "sell", "perp", 1.0, 2_000.0, 2_000.0, 2.0, 1.0, True, "t1"),
        FillRecord("3", "ETHUSDT", "sell", "spot", 1.0, 2_100.0, 2_100.0, 2.1, 2.0, False, "t2"),
        FillRecord("4", "ETHUSDT", "buy", "perp", 1.0, 2_100.0, 2_100.0, 2.1, 2.0, False, "t2"),
    ]
    funding = [{"funding_usd": 5.0, "ts": "t1"}]
    # Spot realized = +100, perp realized = -100, fees = 8.2, funding = +5.0 -> ending = 9,996.80
    closed_snap = replace(
        empty_snap,
        ts="t2",
        cash_usd=9_996.80,
        nav_usd=9_996.80,
        accrued_funding_usd=5.0,
        cumulative_fees_usd=8.20,
    )
    rep_closed = reconcile_nav(closed_snap, fills, funding, 10_000.0)
    assert rep_closed.passed is True
    assert rep_closed.break_count == 0


def test_reconcile_nav_catches_cash_mismatch_and_allows_within_tolerance() -> None:
    snapshot, fills, funding_events, start_eq, marks = _balanced_fixture()

    ok_snap = replace(snapshot, cash_usd=snapshot.cash_usd + 0.04, nav_usd=snapshot.nav_usd + 0.04)
    rep_ok = reconcile_nav(ok_snap, fills, funding_events, start_eq, mark_prices=marks)
    assert rep_ok.passed is True

    bad_snap = replace(snapshot, cash_usd=snapshot.cash_usd + 1.00)
    rep_bad = reconcile_nav(bad_snap, fills, funding_events, start_eq, mark_prices=marks)
    assert rep_bad.passed is False
    break_lines = {b["line"] for b in rep_bad.breaks}
    assert "cash_balance" in break_lines
    assert "total_nav" in break_lines
    assert "FAILED" in format_tieout_markdown(rep_bad)


def test_reconcile_nav_catches_unhedged_carry_delta() -> None:
    snapshot, fills, funding_events, start_eq, marks = _balanced_fixture()
    slot = snapshot.carry_slots["ETHUSDT"]

    # 1.5% drift should pass
    within_slot = replace(slot, perp_qty=0.5 * 0.985)
    rep_ok = reconcile_nav(
        replace(snapshot, carry_slots={"ETHUSDT": within_slot}),
        fills,
        funding_events,
        start_eq,
        mark_prices=marks,
    )
    assert rep_ok.passed is True

    # 5% drift must fail
    drifted_slot = replace(slot, perp_qty=0.5 * 0.95)
    rep_bad = reconcile_nav(
        replace(snapshot, carry_slots={"ETHUSDT": drifted_slot}),
        fills,
        funding_events,
        start_eq,
        mark_prices=marks,
    )
    assert rep_bad.passed is False
    assert any(b["line"] == "carry_delta_neutrality" and b.get("symbol") == "ETHUSDT" for b in rep_bad.breaks)


def test_reconcile_nav_catches_missing_fee_deduction() -> None:
    snapshot, fills, funding_events, start_eq, marks = _balanced_fixture()

    # Fee omitted from cash (inflated by $7) and cumulative_fees_usd left at 0
    bad_snap = replace(
        snapshot,
        cash_usd=snapshot.cash_usd + 7.0,
        nav_usd=snapshot.nav_usd + 7.0,
        cumulative_fees_usd=0.0,
    )
    rep = reconcile_nav(bad_snap, fills, funding_events, start_eq, mark_prices=marks)
    assert rep.passed is False
    assert any(b["line"] == "cash_balance" for b in rep.breaks)
    assert any(b["line"] == "cumulative_pnl_identity" for b in rep.breaks)
    assert any("cumulative_fees_usd" in n for n in rep.notes)


def test_reconcile_nav_catches_phantom_pnl_and_spot_mv_break() -> None:
    snapshot, fills, funding_events, start_eq, marks = _balanced_fixture()

    # Phantom PnL injected into nav_usd only
    rep_nav = reconcile_nav(
        replace(snapshot, nav_usd=snapshot.nav_usd + 25.0),
        fills,
        funding_events,
        start_eq,
        mark_prices=marks,
    )
    assert rep_nav.passed is False
    assert {"total_nav", "cumulative_pnl_identity"} <= {b["line"] for b in rep_nav.breaks}

    # Phantom spot MV inflation caught via mark_prices
    rep_mv = reconcile_nav(
        replace(
            snapshot,
            spot_mv_usd=snapshot.spot_mv_usd + 50.0,
            nav_usd=snapshot.nav_usd + 50.0,
        ),
        fills,
        funding_events,
        start_eq,
        mark_prices=marks,
    )
    assert rep_mv.passed is False
    assert any(b["line"] == "spot_market_value" for b in rep_mv.breaks)

    # Phantom perp equity inflation caught via mark_prices
    rep_perp = reconcile_nav(
        replace(
            snapshot,
            perp_upnl_usd=snapshot.perp_upnl_usd + 40.0,
            nav_usd=snapshot.nav_usd + 40.0,
        ),
        fills,
        funding_events,
        start_eq,
        mark_prices=marks,
    )
    assert rep_perp.passed is False
    assert any(b["line"] == "perp_equity" for b in rep_perp.breaks)


def test_audit_fill_slippage_metrics() -> None:
    empty = audit_fill_slippage([])
    assert empty["fill_count"] == 0
    assert empty["mean_slippage_bps"] == 0.0
    assert empty["maker_ratio"] == 0.0

    fills = [
        FillRecord("1", "BTCUSDT", "buy", "spot", 0.1, 50_000.0, 5_000.0, 1.0, 1.0, True, "t1", reason="entry"),
        FillRecord("2", "ETHUSDT", "sell", "perp", 1.0, 2_000.0, 2_000.0, 1.0, 3.0, False, "t2", reason="entry"),
        FillRecord("3", "BTCUSDT", "sell", "spot", 0.1, 51_000.0, 5_100.0, 2.5, 5.0, False, "t3", reason="exit"),
        FillRecord("4", "ETHUSDT", "buy", "perp", 1.0, 2_100.0, 2_100.0, 0.5, 9.0, True, "t4", reason="exit"),
    ]
    stats = audit_fill_slippage(fills)
    assert stats["fill_count"] == 4
    assert stats["entry_count"] == 2
    assert stats["exit_count"] == 2
    assert stats["entry_mean_slippage_bps"] == pytest.approx(2.0)
    assert stats["exit_mean_slippage_bps"] == pytest.approx(7.0)
    assert stats["mean_slippage_bps"] == pytest.approx(4.5)
    assert stats["p95_slippage_bps"] == pytest.approx(8.4)
    assert stats["maker_count"] == 2
    assert stats["taker_count"] == 2
    assert stats["maker_ratio"] == pytest.approx(0.5)
    assert stats["total_fees_usd"] == pytest.approx(5.0)


# ---------------------------------------------------------------------------
# BayesianDecayTracker tests
# ---------------------------------------------------------------------------


class _FakeCursor:
    def __init__(self, docs: list[dict[str, Any]]) -> None:
        self._docs = list(docs)

    async def to_list(self, length: int | None = None) -> list[dict[str, Any]]:
        if length is None:
            return list(self._docs)
        return list(self._docs[:length])


class _FakeCollection:
    def __init__(self) -> None:
        self.store: dict[tuple[str, str], dict[str, Any]] = {}

    def find(self, query: dict[str, Any]) -> _FakeCursor:
        return _FakeCursor(list(self.store.values()))

    async def update_one(
        self, filter_doc: dict[str, Any], update_doc: dict[str, Any], upsert: bool = False
    ) -> None:
        key = (filter_doc["sleeve"], filter_doc["regime"])
        if "$set" in update_doc:
            existing = self.store.get(key, {}) if not upsert else dict(self.store.get(key, {}))
            existing.update(update_doc["$set"])
            self.store[key] = existing


class _FakeDB:
    def __init__(self) -> None:
        self.apex_bayesian_priors = _FakeCollection()


def test_bayesian_tracker_decay_and_regime_shift_recovery() -> None:
    tracker = BayesianDecayTracker()
    assert tracker._PRIOR_STRENGTH == 10.0
    assert tracker._DECAY == 0.985
    assert tracker.diagnostic_only is True

    # Unseen prior is Beta(5, 5) -> mean 0.5
    initial = tracker.get_prior("trend", "bull")
    assert initial["alpha"] == pytest.approx(5.0)
    assert initial["beta"] == pytest.approx(5.0)
    assert initial["posterior_mean"] == pytest.approx(0.5)
    assert initial["diagnostic_only"] is True

    # Exact decay check across 2 observations
    tracker.record_outcome("trend", "bull", won=True, r_multiple=2.0)
    second = tracker.record_outcome("trend", "bull", won=False, r_multiple=-1.0)
    assert second["decayed_wins"] == pytest.approx(0.985, abs=1e-6)
    assert second["decayed_losses"] == pytest.approx(1.0, abs=1e-6)
    assert second["avg_r"] == pytest.approx((2.0 * 0.985 - 1.0) / (0.985 + 1.0), abs=1e-5)

    # Regime shift recovery: 40 wins then 80 losses -> posterior shifts cleanly below 0.5
    shifted = BayesianDecayTracker()
    for _ in range(40):
        shifted.record_outcome("carry", "high_funding", won=True, r_multiple=1.0)
    peak_mean = shifted.posterior_mean("carry", "high_funding")
    assert peak_mean > 0.80

    for _ in range(80):
        shifted.record_outcome("carry", "high_funding", won=False, r_multiple=-0.5)
    recovered_mean = shifted.posterior_mean("carry", "high_funding")
    assert recovered_mean < 0.30
    assert shifted.posterior_mean("carry", "low_funding") == pytest.approx(0.5)


def test_bayesian_tracker_mongo_roundtrip_and_none_db_safety() -> None:
    async def _run() -> None:
        db = _FakeDB()
        t1 = BayesianDecayTracker()

        assert await t1.load_priors(None) == 0
        assert await t1.save_prior(None, "trend", "bull") is False
        assert await t1.save_all_priors(None) == 0

        for _ in range(5):
            t1.record_outcome("trend", "bull", won=True, r_multiple=1.5, ts="2026-01-02T00:00:00Z")
        t1.record_outcome("carry", "neutral", won=False, r_multiple=-0.25, ts="2026-01-02T00:00:00Z")

        assert await t1.save_all_priors(db) == 2

        t2 = BayesianDecayTracker()
        loaded = await t2.load_priors(db)
        assert loaded == 2
        assert t2.get_prior("trend", "bull")["posterior_mean"] == pytest.approx(
            t1.get_prior("trend", "bull")["posterior_mean"]
        )
        assert t2.get_prior("trend", "bull")["observations"] == 5
        assert t2.get_prior("carry", "neutral")["avg_r"] == pytest.approx(-0.25)

    asyncio.run(_run())


def test_bayesian_tracker_invalid_hyperparams() -> None:
    with pytest.raises(ValueError):
        BayesianDecayTracker(prior_strength=0.0)
    with pytest.raises(ValueError):
        BayesianDecayTracker(decay=1.5)
    with pytest.raises(ValueError):
        BayesianDecayTracker(prior_win_rate=1.0)


# ---------------------------------------------------------------------------
# Promotion gate tests
# ---------------------------------------------------------------------------


def _passing_gate_kwargs() -> dict[str, Any]:
    return {
        "runtime_days": 30.0,
        "carry_epochs": 30,
        "tieout_breaks": 0,
        "failed_unwinds": 0,
        "critical_errors": 0,
        "realized_max_dd_pct": -0.08,
        "mc_dd95_pct": -0.15,
        "backtest_corr": 0.82,
        "human_approved": True,
    }


def test_promotion_gate_passes_only_when_all_eight_hold() -> None:
    report = evaluate_paper_to_live_gate(**_passing_gate_kwargs(), realized_sharpe=1.45)
    assert isinstance(report, PromotionGateReport)
    assert report.ready_for_live is True
    assert report.blocking_reasons == []
    assert all(report.checks.values())
    assert len(report.checks) == 8
    assert report.overall_progress_pct == 100.0
    assert report.realized_sharpe == pytest.approx(1.45)
    assert report.to_dict()["ready_for_live"] is True


@pytest.mark.parametrize(
    ("override", "expected_failed_gate"),
    [
        ({"runtime_days": 29.9}, "runtime_days"),
        ({"carry_epochs": 29}, "carry_epochs"),
        ({"tieout_breaks": 1}, "tieout_breaks"),
        ({"failed_unwinds": 1}, "failed_unwinds"),
        ({"critical_errors": 1}, "critical_errors"),
        ({"realized_max_dd_pct": -0.16, "mc_dd95_pct": -0.15}, "drawdown_within_mc95"),
        ({"backtest_corr": 0.69}, "backtest_corr"),
        ({"human_approved": False}, "human_approved"),
        ({"human_approved": 1}, "human_approved"),  # type: ignore[dict-item]
        ({"human_approved": "yes"}, "human_approved"),  # type: ignore[dict-item]
        ({"backtest_corr": float("nan")}, "backtest_corr"),
    ],
)
def test_promotion_gate_blocks_on_any_single_failure(
    override: dict[str, Any], expected_failed_gate: str
) -> None:
    kwargs = _passing_gate_kwargs()
    kwargs.update(override)
    report = evaluate_paper_to_live_gate(**kwargs)

    assert report.ready_for_live is False
    assert report.checks[expected_failed_gate] is False
    assert len(report.blocking_reasons) >= 1
    assert report.overall_progress_pct < 100.0


def test_promotion_gate_progress_percentages() -> None:
    report = evaluate_paper_to_live_gate(
        runtime_days=15.0,
        carry_epochs=18,
        tieout_breaks=0,
        failed_unwinds=0,
        critical_errors=0,
        realized_max_dd_pct=-0.20,
        mc_dd95_pct=-0.10,
        backtest_corr=0.35,
        human_approved=False,
    )
    assert report.ready_for_live is False
    assert report.progress_pct["runtime_days"] == pytest.approx(50.0)
    assert report.progress_pct["carry_epochs"] == pytest.approx(60.0)
    assert report.progress_pct["tieout_breaks"] == pytest.approx(100.0)
    assert report.progress_pct["failed_unwinds"] == pytest.approx(100.0)
    assert report.progress_pct["critical_errors"] == pytest.approx(100.0)
    assert report.progress_pct["drawdown_within_mc95"] == pytest.approx(50.0)
    assert report.progress_pct["backtest_corr"] == pytest.approx(50.0)
    assert report.progress_pct["human_approved"] == pytest.approx(0.0)
    assert len(report.gate_details) == 8
