"""Unit tests for Apex v10 config profiles, safety locks, and models."""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError

import pytest

from src.apex.config import (
    CARRY_UNIVERSE_20,
    CORE_MAJORS,
    VALID_TREND_MODES,
    ApexConfig,
)
from src.apex.models import (
    CarryDecision,
    CarrySlot,
    DDGovernorState,
    FillRecord,
    MarketQuote,
    NavTieOutReport,
    OrderIntent,
    PortfolioSnapshot,
    PromotionGateReport,
    TrendAllocation,
)


def test_default_config_is_balanced_paper_and_locked():
    cfg = ApexConfig.from_env({})
    assert cfg.profile == "balanced"
    assert cfg.vol_target == pytest.approx(0.35)
    assert cfg.trend_mode == "dual_momentum_top2"
    assert cfg.carry_capital_eff == pytest.approx(0.50)
    assert cfg.dd_step1 == pytest.approx(-0.09)
    assert cfg.dd_step2 == pytest.approx(-0.15)
    assert cfg.execution_mode == "paper"
    assert cfg.live_armed is False
    assert cfg.is_live_unlocked() is False
    assert cfg.starting_equity_usd == pytest.approx(10_000.0)
    assert cfg.hysteresis_band == pytest.approx(0.06)
    assert cfg.min_order_usd == pytest.approx(15.0)
    assert cfg.mongo_db == "moonshot_cex_apex"
    assert cfg.api_port == 8003
    assert cfg.core_majors == CORE_MAJORS
    assert len(CORE_MAJORS) == 5
    assert cfg.carry_universe == CARRY_UNIVERSE_20
    assert len(CARRY_UNIVERSE_20) == 20
    assert len(set(CARRY_UNIVERSE_20)) == 20


@pytest.mark.parametrize(
    ("profile", "vol_target", "dd_step1", "dd_step2"),
    [
        ("shield", 0.25, -0.07, -0.12),
        ("balanced", 0.35, -0.09, -0.15),
        ("growth", 0.50, -0.12, -0.20),
    ],
)
def test_profile_presets(profile: str, vol_target: float, dd_step1: float, dd_step2: float):
    cfg = ApexConfig.from_env({"APEX_PROFILE": profile})
    assert cfg.profile == profile
    assert cfg.vol_target == pytest.approx(vol_target)
    assert cfg.dd_step1 == pytest.approx(dd_step1)
    assert cfg.dd_step2 == pytest.approx(dd_step2)
    assert cfg.trend_mode == "dual_momentum_top2"
    assert cfg.carry_capital_eff == pytest.approx(0.50)


@pytest.mark.parametrize("trend_mode", VALID_TREND_MODES)
def test_supported_trend_modes(trend_mode: str):
    cfg = ApexConfig.from_env({"APEX_TREND_MODE": trend_mode})
    assert cfg.trend_mode == trend_mode


def test_invalid_env_values_raise():
    with pytest.raises(ValueError, match="APEX_PROFILE"):
        ApexConfig.from_env({"APEX_PROFILE": "turbo"})
    with pytest.raises(ValueError, match="APEX_TREND_MODE"):
        ApexConfig.from_env({"APEX_TREND_MODE": "rsi_scalp"})
    with pytest.raises(ValueError, match="APEX_EXECUTION_MODE"):
        ApexConfig.from_env({"APEX_EXECUTION_MODE": "margin"})


def test_live_mode_is_double_locked():
    only_mode = ApexConfig.from_env({"APEX_EXECUTION_MODE": "live"})
    assert only_mode.is_live_unlocked() is False
    with pytest.raises(PermissionError):
        only_mode.require_live_unlocked()

    only_armed = ApexConfig.from_env({"APEX_LIVE_ARMED": "true"})
    assert only_armed.is_live_unlocked() is False
    with pytest.raises(PermissionError):
        only_armed.require_live_unlocked()

    both = ApexConfig.from_env(
        {"APEX_EXECUTION_MODE": "live", "APEX_LIVE_ARMED": "true"}
    )
    assert both.is_live_unlocked() is True
    both.require_live_unlocked()  # must not raise


def test_config_is_immutable_and_json_serializable():
    cfg = ApexConfig.from_env({})
    with pytest.raises(FrozenInstanceError):
        cfg.vol_target = 0.99  # type: ignore[misc]
    encoded = json.dumps(cfg.to_dict())
    decoded = json.loads(encoded)
    assert decoded["profile"] == "balanced"
    assert decoded["live_unlocked"] is False
    assert isinstance(decoded["core_majors"], list)
    assert isinstance(decoded["carry_universe"], list)


def test_all_models_serialize_cleanly_to_json():
    ts = "2026-12-29T00:05:00Z"
    quote = MarketQuote(
        symbol="BTCUSDT",
        spot_bid=90000.0,
        spot_ask=90005.0,
        perp_bid=90015.0,
        perp_ask=90020.0,
        mark_price=90017.5,
        funding_rate_8h=0.00012,
        next_funding_ts="2026-12-29T08:00:00Z",
        open_interest_usd=5_000_000_000.0,
        basis_bps=1.67,
        ts=ts,
    )
    trend = TrendAllocation(
        ts=ts,
        target_weights={"BTCUSDT": 0.35, "ETHUSDT": 0.25},
        hrp_weights={"BTCUSDT": 0.58, "ETHUSDT": 0.42},
        ex_ante_vol=0.33,
        vol_7d=0.38,
        vol_30d=0.34,
        vol_90d=0.31,
        dd_governor_state=DDGovernorState.NOMINAL,
        dd_multiplier=1.0,
        gross_exposure=0.60,
        idle_cash_pct=0.40,
        signal_breakdown={"BTCUSDT": {"score": 0.24, "eligible": True}},
    )
    slot = CarrySlot(
        symbol="SOLUSDT",
        notional_usd=1000.0,
        spot_qty=5.0,
        perp_qty=5.0,
        entry_ts=ts,
        entry_epoch_idx=12,
        entry_basis_bps=4.2,
        avg_24h_apr=0.14,
        avg_72h_apr=0.11,
        accrued_funding_usd=1.25,
        perp_margin_usd=1000.0,
    )
    carry = CarryDecision(
        ts=ts,
        active_slots={"SOLUSDT": slot},
        entries=["SOLUSDT"],
        exits=[("DOGEUSDT", "hysteresis_exit")],
        swaps=[("ADAUSDT", "XRPUSDT")],
        idle_budget_usd=4000.0,
    )
    intent = OrderIntent(
        symbol="BTCUSDT",
        side="buy",
        leg="spot",
        qty=0.01,
        notional_usd=900.0,
        limit_price=90000.0,
        reason="rebalance",
        ts=ts,
    )
    fill = FillRecord(
        order_id="paper-1",
        symbol="BTCUSDT",
        side="buy",
        leg="spot",
        qty=0.01,
        fill_price=90005.0,
        notional_usd=900.05,
        fee_usd=0.45,
        slippage_bps=0.55,
        is_maker=False,
        ts=ts,
    )
    snapshot = PortfolioSnapshot(
        ts=ts,
        nav_usd=10000.0,
        cash_usd=4000.0,
        spot_mv_usd=5000.0,
        perp_margin_usd=1000.0,
        perp_upnl_usd=0.0,
        accrued_funding_usd=1.25,
        cumulative_fees_usd=1.25,
        high_water_mark_usd=10050.0,
        drawdown_pct=-0.005,
        dd_governor_state=DDGovernorState.V_REBOUND_RELEASED,
        dd_multiplier=1.0,
        spot_positions={"BTCUSDT": 0.05},
        perp_positions={"SOLUSDT": -5.0},
        carry_slots={"SOLUSDT": slot},
    )
    tieout = NavTieOutReport(
        ts=ts,
        reported_nav_usd=10000.0,
        computed_nav_usd=10000.0,
        cash_usd=4000.0,
        spot_mv_usd=5000.0,
        perp_margin_usd=1000.0,
        perp_upnl_usd=0.0,
        accrued_funding_usd=1.25,
        cumulative_fees_usd=1.25,
        diff_usd=0.0,
        tolerance_usd=0.05,
        passed=True,
        break_count=0,
    )
    gate = PromotionGateReport(
        ts=ts,
        ready_for_live=False,
        paper_days=12.0,
        min_paper_days=30.0,
        funding_epochs=36,
        min_funding_epochs=30,
        tieout_breaks=0,
        failed_unwinds=0,
        realized_max_dd_pct=-2.1,
        mc_dd95_pct=-12.4,
        realized_sharpe=1.2,
        checks={"paper_days": False, "tieout_breaks": True},
        blocking_reasons=["paper_days < 30"],
    )

    for obj in (quote, trend, slot, carry, intent, fill, snapshot, tieout, gate):
        payload = json.loads(json.dumps(obj.to_dict()))
        assert isinstance(payload, dict)

    assert trend.to_dict()["dd_governor_state"] == "NOMINAL"
    assert snapshot.to_dict()["dd_governor_state"] == "V_REBOUND_RELEASED"
    assert carry.to_dict()["exits"] == [["DOGEUSDT", "hysteresis_exit"]]
    assert carry.to_dict()["swaps"] == [["ADAUSDT", "XRPUSDT"]]
    assert carry.to_dict()["active_slots"]["SOLUSDT"]["symbol"] == "SOLUSDT"

    with pytest.raises(FrozenInstanceError):
        quote.spot_bid = 1.0  # type: ignore[misc]
