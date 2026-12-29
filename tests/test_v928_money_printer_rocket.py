"""v9.28 — money-printer rocket: concurrency + green-tape size waive + exit harvest."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.config import Settings
from src.position_sizing import apply_deferred_size_adjustments
from src.risk_manager import RiskManager


def test_green_tape_waives_half_stacks():
    cfg = Settings(
        GREEN_TAPE_WAIVE_HALF_STACKS=True,
    )
    setup = {
        "ta_score": 70,
        "posterior_veto_half_size": True,
        "choppy_pause_bypass_half_size": True,
        "decision": {"posterior": 0.75},
    }
    final, mults = apply_deferred_size_adjustments(
        100.0,
        setup,
        cfg,
        btc_size_scale=0.25,
        green_tape_rocket=True,
    )
    assert final == pytest.approx(100.0)
    assert mults.get("combined") == pytest.approx(1.0)
    assert "posterior_veto_waived" in mults
    assert "choppy_bypass_waived" in mults
    assert "btc_scale_waived" in mults


def test_half_stacks_apply_off_green_tape():
    cfg = Settings(GREEN_TAPE_WAIVE_HALF_STACKS=True)
    setup = {
        "posterior_veto_half_size": True,
        "choppy_pause_bypass_half_size": True,
    }
    final, mults = apply_deferred_size_adjustments(
        100.0,
        setup,
        cfg,
        btc_size_scale=1.0,
        green_tape_rocket=False,
    )
    assert final == pytest.approx(25.0)
    assert mults["posterior_veto_half"] == 0.5
    assert mults["choppy_pause_bypass_half"] == 0.5


def test_max_entries_per_cycle_env():
    rm = RiskManager(max_entries_per_cycle=3)
    assert rm._max_entries_per_cycle == 3
    assert rm.can_enter_this_cycle()[0] is True
    rm.record_entry()
    rm.record_entry()
    assert rm.can_enter_this_cycle()[0] is True
    rm.record_entry()
    ok, reason = rm.can_enter_this_cycle()
    assert ok is False
    assert "max_entries_per_cycle" in reason


def test_live_allowlist_includes_mean_rev():
    cfg = Settings()
    allowed = {s.strip() for s in cfg.live_allowed_setup_types.split(",") if s.strip()}
    assert "pullback" in allowed
    assert "bb_mean_reversion" in allowed or "mean_reversion" in allowed


def test_correlation_sideways_default_four():
    cfg = Settings()
    assert cfg.correlation_guard_max_alts_sideways == 4
    assert cfg.max_entries_per_cycle == 3
    assert cfg.live_allowed_legacy_slots == 3
    assert cfg.symbol_cooldown_trail_minutes == 15.0
    assert cfg.early_breakeven_mfe_pct_bull == 1.2
    assert cfg.breakeven_r_multiple_bull == 1.5
