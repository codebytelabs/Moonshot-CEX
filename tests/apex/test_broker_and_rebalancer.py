"""Unit tests for PaperExchangeBroker, BinanceLiveBroker, and HysteresisRebalancer."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.apex.broker import (
    BROKER_STATE_COLLECTION,
    BinanceLiveBroker,
    BrokerAdapter,
    PaperExchangeBroker,
)
from src.apex.config import ApexConfig
from src.apex.models import DDGovernorState, MarketQuote, OrderIntent
from src.apex.rebalancer import (
    HysteresisRebalancer,
    execute_rebalance_plan,
    plan_trend_rebalance,
)
from src.apex.reconciler import reconcile_nav


def _quote(
    symbol: str,
    spot_mid: float,
    *,
    spread_bps: float = 4.0,
    basis_bps: float = 5.0,
    funding_rate_8h: float = 0.0002,
    open_interest_usd: float = 50_000_000.0,
    ts: str = "2026-12-01T00:00:00+00:00",
) -> MarketQuote:
    half = spot_mid * (spread_bps / 20_000.0)
    perp_mid = spot_mid * (1.0 + basis_bps / 10_000.0)
    perp_half = perp_mid * (spread_bps / 20_000.0)
    return MarketQuote(
        symbol=symbol,
        spot_bid=spot_mid - half,
        spot_ask=spot_mid + half,
        perp_bid=perp_mid - perp_half,
        perp_ask=perp_mid + perp_half,
        mark_price=perp_mid,
        funding_rate_8h=funding_rate_8h,
        next_funding_ts="2026-12-01T08:00:00+00:00",
        open_interest_usd=open_interest_usd,
        basis_bps=basis_bps,
        ts=ts,
    )


def _assert_accounting_invariant(
    broker: PaperExchangeBroker,
    quotes: dict[str, MarketQuote],
    tol: float = 0.01,
) -> None:
    snap = broker.get_portfolio_snapshot(quotes)
    spot_upnl = snap.spot_mv_usd - sum(broker._spot_cost_basis.values())
    total_upnl = spot_upnl + snap.perp_upnl_usd

    lhs = snap.cash_usd + snap.spot_mv_usd + snap.perp_margin_usd + snap.perp_upnl_usd
    rhs = (
        broker.starting_equity_usd
        + broker.realized_pnl_usd
        + total_upnl
        + broker.accrued_funding_usd
        - broker.cumulative_fees_usd
    )
    assert abs(lhs - rhs) < tol, f"NAV invariant broken: lhs={lhs:.6f}, rhs={rhs:.6f}, diff={lhs-rhs:+.6f}"
    assert abs(snap.nav_usd - lhs) < 1e-6

    mark_prices = {sym: q.mark_price for sym, q in quotes.items()}
    report = reconcile_nav(
        snapshot=snap,
        fills=broker.fills,
        funding_events=broker.funding_events,
        starting_equity_usd=broker.starting_equity_usd,
        tolerance_usd=tol,
        mark_prices=mark_prices,
    )
    assert report.passed, f"reconcile_nav failed: {report.notes}"


class _FakeCollection:
    def __init__(self) -> None:
        self.docs: dict[str, dict[str, Any]] = {}

    async def replace_one(self, flt: dict[str, Any], doc: dict[str, Any], upsert: bool = False) -> None:
        if upsert or flt["_id"] in self.docs:
            self.docs[str(flt["_id"])] = json.loads(json.dumps(doc))

    async def find_one(self, flt: dict[str, Any]) -> dict[str, Any] | None:
        doc = self.docs.get(str(flt["_id"]))
        return json.loads(json.dumps(doc)) if doc is not None else None


class _FakeDb:
    def __init__(self) -> None:
        self.collections: dict[str, _FakeCollection] = {}

    def __getitem__(self, name: str) -> _FakeCollection:
        return self.collections.setdefault(name, _FakeCollection())


# ── Rebalancer tests ──────────────────────────────────────────────────────────


def test_plan_trend_rebalance_hysteresis_exits_dust_and_ordering() -> None:
    current = {
        "BTCUSDT": 0.30,  # +0.05 -> inside 6% band -> skip
        "ETHUSDT": 0.20,  # -0.06 exact boundary -> skip
        "SOLUSDT": 0.03,  # full exit to 0.0 even though < 6% -> SELL
        "BNBUSDT": 0.10,  # +0.10 -> BUY
        "XRPUSDT": 0.15,  # -0.10 -> SELL
        "ADAUSDT": 0.00,  # +0.001 = $10 on $10k -> dust (and inside band) -> skip
    }
    target = {
        "BTCUSDT": 0.35,
        "ETHUSDT": 0.14,
        "SOLUSDT": 0.00,
        "BNBUSDT": 0.20,
        "XRPUSDT": 0.05,
        "ADAUSDT": 0.001,
    }
    intents = plan_trend_rebalance(current, target, equity_usd=10_000.0, hysteresis_band=0.06, min_order_usd=15.0)
    by_sym = {i.symbol: i for i in intents}

    assert "BTCUSDT" not in by_sym
    assert "ETHUSDT" not in by_sym
    assert "ADAUSDT" not in by_sym
    assert by_sym["SOLUSDT"].side == "SELL" and by_sym["SOLUSDT"].reduce_only is True
    assert by_sym["XRPUSDT"].side == "SELL"
    assert by_sym["BNBUSDT"].side == "BUY"

    # Strict ordering: ALL SELL intents precede ALL BUY intents.
    sides = [i.side for i in intents]
    assert sides == ["SELL", "SELL", "BUY"]


def test_plan_trend_rebalance_skips_dust_trades_even_above_band() -> None:
    # Equity $100: 10% delta is only $10 < $15 min_order_usd -> skipped.
    intents = plan_trend_rebalance(
        current_weights={"BTCUSDT": 0.10},
        target_weights={"BTCUSDT": 0.0, "ETHUSDT": 0.12},
        equity_usd=100.0,
        hysteresis_band=0.06,
        min_order_usd=15.0,
    )
    assert intents == []


def test_execute_rebalance_dry_run_and_idempotency() -> None:
    cfg = ApexConfig(starting_equity_usd=10_000.0)
    broker = PaperExchangeBroker(cfg)
    quotes = {
        "BTCUSDT": _quote("BTCUSDT", 50_000.0),
        "ETHUSDT": _quote("ETHUSDT", 2_500.0),
    }

    rebalancer = HysteresisRebalancer(hysteresis_band=0.06, min_order_usd=15.0)
    intents = rebalancer.plan({}, {"BTCUSDT": 0.50, "ETHUSDT": 0.50}, equity_usd=10_000.0)

    # Dry run must leave broker state untouched and not consume run_id.
    dry = rebalancer.execute(broker, intents, quotes, dry_run=True, run_id="reb-001")
    assert dry["dry_run"] is True
    assert dry["status"] == "dry_run"
    assert len(dry["planned_intents"]) == 2
    assert dry["executed_fills"] == []
    assert broker.cash_usd == 10_000.0
    assert broker.fills == []

    # Real run with same run_id executes and deploys cash without going negative.
    live = rebalancer.execute(broker, intents, quotes, dry_run=False, run_id="reb-001")
    assert live["dry_run"] is False
    assert live["skipped_duplicate"] is False
    assert len(live["executed_fills"]) == 2
    assert broker.cash_usd >= 0.0
    assert live["total_fees_usd"] == pytest.approx(broker.cumulative_fees_usd)

    # Duplicate run_id is a strict no-op.
    fill_count = len(broker.fills)
    cash_before = broker.cash_usd
    dup = rebalancer.execute(broker, intents, quotes, dry_run=False, run_id="reb-001")
    assert dup["skipped_duplicate"] is True
    assert dup["status"] == "duplicate"
    assert len(broker.fills) == fill_count
    assert broker.cash_usd == cash_before

    # Rotate 100% from BTC to ETH with BUY accidentally placed before SELL in input list.
    cur_w = broker.get_trend_spot_weights(quotes)
    rotate = [
        OrderIntent(symbol="ETHUSDT", side="BUY", leg="spot", qty=0.0, notional_usd=5_000.0),
        OrderIntent(symbol="BTCUSDT", side="SELL", leg="spot", qty=0.0, notional_usd=cur_w["BTCUSDT"] * 10_000.0, reduce_only=True),
    ]
    res = execute_rebalance_plan(broker, rotate, quotes, run_id="reb-002")
    assert res["executed_fills"][0]["side"] == "SELL"
    assert res["executed_fills"][1]["side"] == "BUY"
    assert broker.cash_usd >= -1e-9
    _assert_accounting_invariant(broker, quotes)


# ── PaperExchangeBroker tests ─────────────────────────────────────────────────


def test_paper_broker_implements_protocol_and_fill_cost_model() -> None:
    cfg = ApexConfig(starting_equity_usd=10_000.0, taker_fee_bps=5.0, slippage_bps=5.0, maker_fee_bps=2.0)
    broker = PaperExchangeBroker(cfg)
    assert isinstance(broker, BrokerAdapter)

    q = _quote("BTCUSDT", 100_000.0, spread_bps=4.0)
    # Taker BUY crosses spot_ask * (1 + slippage_bps).
    buy_fill = broker.execute_spot_order("BTCUSDT", "BUY", 1_000.0, q, prefer_maker=False)
    expected_buy_px = q.spot_ask * (1.0 + 5.0 / 10_000.0)
    assert buy_fill.fill_price == pytest.approx(expected_buy_px, rel=1e-9)
    assert buy_fill.fee_usd == pytest.approx(1_000.0 * 5.0 / 10_000.0, rel=1e-9)
    assert buy_fill.slippage_bps == pytest.approx(5.0)
    assert buy_fill.is_maker is False

    # Taker SELL crosses spot_bid * (1 - slippage_bps).
    sell_fill = broker.execute_spot_order("BTCUSDT", "SELL", 500.0, q, prefer_maker=False)
    expected_sell_px = q.spot_bid * (1.0 - 5.0 / 10_000.0)
    assert sell_fill.fill_price == pytest.approx(expected_sell_px, rel=1e-9)
    assert sell_fill.fee_usd == pytest.approx(sell_fill.notional_usd * 5.0 / 10_000.0, rel=1e-9)

    # Maker BUY fills at spot_bid with 0 slippage.
    maker_fill = broker.execute_spot_order("BTCUSDT", "BUY", 500.0, q, prefer_maker=True)
    assert maker_fill.fill_price == pytest.approx(q.spot_bid, rel=1e-9)
    assert maker_fill.slippage_bps == 0.0
    assert maker_fill.is_maker is True

    _assert_accounting_invariant(broker, {"BTCUSDT": q})


def test_paper_broker_carry_atomic_validation_and_funding_idempotency() -> None:
    cfg = ApexConfig(starting_equity_usd=5_000.0, min_order_usd=15.0)
    broker = PaperExchangeBroker(cfg)
    q_sol = _quote("SOLUSDT", 200.0, basis_bps=6.0, funding_rate_8h=0.0005)
    quotes = {"SOLUSDT": q_sol}

    # Dust slot (< min_order_usd per leg) rejected atomically.
    with pytest.raises(ValueError, match="min_order_usd"):
        broker.open_carry_pair("SOLUSDT", 25.0, q_sol)
    assert broker.cash_usd == 5_000.0
    assert broker.fills == []
    assert broker.carry_slots == {}

    # Insufficient cash rejected atomically.
    with pytest.raises(ValueError, match="Insufficient cash"):
        broker.open_carry_pair("SOLUSDT", 6_000.0, q_sol)
    assert broker.cash_usd == 5_000.0
    assert broker.fills == []
    assert broker.carry_slots == {}

    # Trend spot held on same symbol must survive carry open + close intact.
    broker.execute_spot_order("SOLUSDT", "BUY", 500.0, q_sol, prefer_maker=True, reason="trend_entry")
    trend_qty_before = broker._trend_spot_qty["SOLUSDT"]

    slot = broker.open_carry_pair("SOLUSDT", 2_000.0, q_sol, entry_epoch_idx=1, avg_24h_apr=0.14, avg_72h_apr=0.12)
    assert slot.spot_qty == pytest.approx(slot.perp_qty, rel=1e-12)
    assert broker.spot_positions["SOLUSDT"] == pytest.approx(trend_qty_before + slot.spot_qty)
    assert broker.get_portfolio_snapshot(quotes).perp_positions["SOLUSDT"] == pytest.approx(-slot.perp_qty)

    # Duplicate carry open on same symbol rejected atomically.
    with pytest.raises(ValueError, match="already open"):
        broker.open_carry_pair("SOLUSDT", 1_000.0, q_sol)

    # Positive funding epoch accrues cashflow; duplicate epoch_ts is ignored.
    ev1 = broker.apply_funding_settlement({"SOLUSDT": 0.0004}, "2026-12-01T08:00:00+00:00", {"SOLUSDT": 202.0})
    assert len(ev1) == 1
    assert ev1[0]["funding_usd"] > 0.0
    accrued_after_1 = broker.accrued_funding_usd
    cash_after_1 = broker.cash_usd

    ev_dup = broker.apply_funding_settlement({"SOLUSDT": 0.0004}, "2026-12-01T08:00:00+00:00", {"SOLUSDT": 202.0})
    assert ev_dup == []
    assert broker.accrued_funding_usd == accrued_after_1
    assert broker.cash_usd == cash_after_1

    # Negative funding epoch deducts cashflow properly.
    ev2 = broker.apply_funding_settlement({"SOLUSDT": -0.0002}, "2026-12-01T16:00:00+00:00", {"SOLUSDT": 210.0})
    assert len(ev2) == 1
    assert ev2[0]["funding_usd"] < 0.0

    # Price move + tie-out check while carry + trend both open.
    quotes_moved = {"SOLUSDT": _quote("SOLUSDT", 230.0, basis_bps=2.0, ts="2026-12-02T00:00:00+00:00")}
    _assert_accounting_invariant(broker, quotes_moved)

    # Close carry slot; trend spot remains untouched.
    spot_close, perp_close = broker.close_carry_pair("SOLUSDT", quotes_moved["SOLUSDT"], reason="carry_exit")
    assert spot_close.side == "SELL" and spot_close.leg == "spot"
    assert perp_close.side == "BUY" and perp_close.leg == "perp"
    assert "SOLUSDT" not in broker.carry_slots
    assert broker.spot_positions["SOLUSDT"] == pytest.approx(trend_qty_before, rel=1e-9)
    _assert_accounting_invariant(broker, quotes_moved)


def test_paper_broker_full_lifecycle_invariant_and_mongo_persistence() -> None:
    cfg = ApexConfig(starting_equity_usd=25_000.0)
    broker = PaperExchangeBroker(cfg)
    quotes = {
        "BTCUSDT": _quote("BTCUSDT", 90_000.0, ts="2026-12-01T00:00:00+00:00"),
        "ETHUSDT": _quote("ETHUSDT", 3_000.0, ts="2026-12-01T00:00:00+00:00"),
        "LINKUSDT": _quote("LINKUSDT", 20.0, ts="2026-12-01T00:00:00+00:00"),
        "AVAXUSDT": _quote("AVAXUSDT", 40.0, ts="2026-12-01T00:00:00+00:00"),
    }

    broker.execute_spot_order("BTCUSDT", "BUY", 4_000.0, quotes["BTCUSDT"], prefer_maker=False)
    broker.execute_spot_order("ETHUSDT", "BUY", 3_500.0, quotes["ETHUSDT"], prefer_maker=True)
    broker.open_carry_pair("LINKUSDT", 5_000.0, quotes["LINKUSDT"], entry_epoch_idx=1)
    broker.open_carry_pair("AVAXUSDT", 4_000.0, quotes["AVAXUSDT"], entry_epoch_idx=1)
    broker.apply_funding_settlement(
        {"LINKUSDT": 0.0003, "AVAXUSDT": 0.00015},
        "2026-12-01T08:00:00+00:00",
        {"LINKUSDT": 21.0, "AVAXUSDT": 39.0},
    )

    quotes_t2 = {
        "BTCUSDT": _quote("BTCUSDT", 95_000.0, ts="2026-12-02T00:00:00+00:00"),
        "ETHUSDT": _quote("ETHUSDT", 2_750.0, ts="2026-12-02T00:00:00+00:00"),
        "LINKUSDT": _quote("LINKUSDT", 24.0, basis_bps=-2.0, ts="2026-12-02T00:00:00+00:00"),
        "AVAXUSDT": _quote("AVAXUSDT", 35.0, basis_bps=8.0, ts="2026-12-02T00:00:00+00:00"),
    }
    broker.execute_spot_order("BTCUSDT", "SELL", 2_000.0, quotes_t2["BTCUSDT"], prefer_maker=False)
    broker.close_carry_pair("LINKUSDT", quotes_t2["LINKUSDT"])
    broker.apply_funding_settlement(
        {"AVAXUSDT": -0.0001},
        "2026-12-02T08:00:00+00:00",
        {"AVAXUSDT": 36.0},
    )
    snap_before = broker.get_portfolio_snapshot(
        quotes_t2,
        dd_governor_state=DDGovernorState.THROTTLED_L1,
        dd_multiplier=0.70,
    )
    _assert_accounting_invariant(broker, quotes_t2)

    # JSON round-trip
    raw_json = json.dumps(broker.to_state_dict())
    restored = PaperExchangeBroker.from_state_dict(json.loads(raw_json), cfg=cfg)
    assert restored.cash_usd == pytest.approx(broker.cash_usd)
    assert restored.accrued_funding_usd == pytest.approx(broker.accrued_funding_usd)
    assert restored.realized_pnl_usd == pytest.approx(broker.realized_pnl_usd)
    assert restored.apply_funding_settlement({"AVAXUSDT": 0.001}, "2026-12-02T08:00:00+00:00") == []
    _assert_accounting_invariant(restored, quotes_t2)

    # Async Mongo persist / load round-trip
    fake_db = _FakeDb()
    asyncio.run(broker.persist_state(fake_db))
    assert BROKER_STATE_COLLECTION in fake_db.collections

    reloaded = PaperExchangeBroker(cfg)
    assert asyncio.run(reloaded.load_state(fake_db)) is True
    snap_after = reloaded.get_portfolio_snapshot(
        quotes_t2,
        dd_governor_state=DDGovernorState.THROTTLED_L1,
        dd_multiplier=0.70,
    )
    assert snap_after.nav_usd == pytest.approx(snap_before.nav_usd, rel=1e-9)
    assert snap_after.carry_slots.keys() == snap_before.carry_slots.keys()

    empty_db = _FakeDb()
    assert asyncio.run(PaperExchangeBroker(cfg).load_state(empty_db)) is False


# ── BinanceLiveBroker double-lock tests ───────────────────────────────────────


def test_live_broker_double_lock_blocks_unless_all_flags_set(monkeypatch: pytest.MonkeyPatch) -> None:
    q = _quote("BTCUSDT", 90_000.0)

    # Case 1: Default paper config, env unset.
    monkeypatch.delenv("APEX_LIVE_ARMED", raising=False)
    with pytest.raises(RuntimeError, match="Live execution locked"):
        BinanceLiveBroker(ApexConfig())

    # Case 2: execution_mode="live", live_armed=False, env="true".
    monkeypatch.setenv("APEX_LIVE_ARMED", "true")
    with pytest.raises(RuntimeError, match="Live execution locked"):
        BinanceLiveBroker(ApexConfig(execution_mode="live", live_armed=False))

    # Case 3: execution_mode="live", live_armed=True, env missing/false.
    monkeypatch.setenv("APEX_LIVE_ARMED", "false")
    with pytest.raises(RuntimeError, match="Live execution locked"):
        BinanceLiveBroker(ApexConfig(execution_mode="live", live_armed=True))

    # Case 4: All locks explicitly enabled with mock connectors.
    monkeypatch.setenv("APEX_LIVE_ARMED", "true")
    spot = MagicMock()
    spot.cost_to_amount.return_value = 0.01
    spot.create_limit_buy = AsyncMock(return_value={"id": "live-1", "status": "closed"})
    futures = MagicMock()
    live_broker = BinanceLiveBroker(
        ApexConfig(execution_mode="live", live_armed=True),
        spot_connector=spot,
        futures_connector=futures,
    )
    res = asyncio.run(live_broker.execute_spot_order_live("BTCUSDT", "BUY", 900.0, q, prefer_maker=True))
    assert res["id"] == "live-1"
    spot.create_limit_buy.assert_awaited_once()

    # Case 5: Flipping env lock off after construction immediately re-locks every call.
    monkeypatch.setenv("APEX_LIVE_ARMED", "false")
    with pytest.raises(RuntimeError, match="Live execution locked"):
        live_broker.execute_spot_order("BTCUSDT", "BUY", 900.0, q)
    with pytest.raises(RuntimeError, match="Live execution locked"):
        live_broker.open_carry_pair("BTCUSDT", 900.0, q)
    with pytest.raises(RuntimeError, match="Live execution locked"):
        live_broker.close_carry_pair("BTCUSDT", q)
    with pytest.raises(RuntimeError, match="Live execution locked"):
        asyncio.run(live_broker.execute_spot_order_live("BTCUSDT", "BUY", 900.0, q))
