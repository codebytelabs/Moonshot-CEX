"""v9.23 — Live playbook reset + deferred sizing order fix."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.config import Settings
from src.entry_confluence import is_mean_rev_setup
from src.position_sizing import (
    apply_deferred_size_adjustments,
    is_live_playbook_blocked,
    parse_setup_type_csv,
    should_apply_margin_floor,
)


@pytest.fixture
def cfg():
    return Settings()


def test_posterior_veto_half_size_halves_when_flag_set_late(cfg):
    """Flags set after base sizing must still halve final notional."""
    setup = {"posterior_veto_half_size": True}
    base = 100.0
    final, mults = apply_deferred_size_adjustments(base, setup, cfg)
    assert final == pytest.approx(50.0)
    assert mults["posterior_veto_half"] == 0.5
    assert mults["combined"] == pytest.approx(0.5)


def test_choppy_pause_bypass_half_size_halves_when_flag_set_late(cfg):
    setup = {"choppy_pause_bypass_half_size": True}
    base = 80.0
    final, mults = apply_deferred_size_adjustments(base, setup, cfg)
    assert final == pytest.approx(40.0)
    assert mults["choppy_pause_bypass_half"] == 0.5


def test_late_flags_stack_with_early_flags(cfg):
    setup = {
        "confluence_half_size": True,
        "posterior_veto_half_size": True,
        "choppy_pause_bypass_half_size": True,
    }
    final, mults = apply_deferred_size_adjustments(100.0, setup, cfg)
    assert final == pytest.approx(12.5)
    assert mults["combined"] == pytest.approx(0.125)


def test_margin_floor_does_not_undo_de_risking(cfg):
    final, mults = apply_deferred_size_adjustments(
        60.0,
        {"posterior_veto_half_size": True},
        cfg,
    )
    assert final == pytest.approx(30.0)
    assert should_apply_margin_floor(mults) is False


def test_margin_floor_applies_when_not_de_risked(cfg):
    final, mults = apply_deferred_size_adjustments(60.0, {}, cfg)
    assert final == pytest.approx(60.0)
    assert should_apply_margin_floor(mults) is True


def test_live_playbook_blocks_bad_families(cfg):
    assert is_live_playbook_blocked("vwap_momentum_breakout", cfg) is True
    assert is_live_playbook_blocked("rs_continuation", cfg) is True
    assert is_live_playbook_blocked("breakout", cfg) is True
    assert is_live_playbook_blocked("pullback", cfg) is False
    assert is_live_playbook_blocked("ema_ribbon_pullback", cfg) is False


def test_live_playbook_allows_synced_holding(cfg):
    assert is_live_playbook_blocked("synced_holding", cfg) is False
    assert is_live_playbook_blocked("exchange_holding", cfg) is False


def test_live_playbook_custom_allowlist(cfg):
    cfg.live_allowed_setup_types = "pullback"
    cfg.live_blocked_setup_types = ""
    assert is_live_playbook_blocked("pullback", cfg) is False
    assert is_live_playbook_blocked("ema_ribbon_pullback", cfg) is True


def test_bb_mean_reversion_is_mean_rev_setup():
    assert is_mean_rev_setup({"setup_type": "bb_mean_reversion", "direction": "long"})
    assert is_mean_rev_setup(
        {"setup_type": "mean_reversion", "strategy": "bb_mean_rev", "direction": "long"}
    )


def test_parse_setup_type_csv():
    assert parse_setup_type_csv("a, b ,c") == frozenset({"a", "b", "c"})


def test_v924_settings_defaults():
    """v9.24 merge guard, restart PnL backfill; v9.28 raised legacy slots to 3."""
    cfg = Settings()
    assert cfg.live_playbook_merge_guard_enabled is True
    assert cfg.restart_pnl_backfill_enabled is True
    assert cfg.live_allowed_legacy_slots == 3
