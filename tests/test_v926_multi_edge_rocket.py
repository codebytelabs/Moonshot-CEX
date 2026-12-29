"""v9.26 — Multi-edge rocket: sideways VWAP promotion + slot cap."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.config import Settings
from src.live_playbook import filter_shadow_blocked_from_queue
from src.position_sizing import is_live_playbook_blocked
from src.signal_merge import merge_pipeline_setups


@pytest.fixture
def cfg():
    return Settings()


def test_sideways_vwap_allowed_when_flag_on_and_regime_sideways(cfg):
    assert cfg.live_sideways_vwap_promoted is True
    assert (
        is_live_playbook_blocked(
            "vwap_momentum_breakout", cfg, regime="sideways"
        )
        is False
    )


def test_sideways_vwap_blocked_when_regime_bull_even_with_flag_on(cfg):
    assert cfg.live_sideways_vwap_promoted is True
    assert (
        is_live_playbook_blocked("vwap_momentum_breakout", cfg, regime="bull")
        is True
    )


def test_flag_off_blocks_vwap_everywhere_regression(cfg):
    cfg.live_sideways_vwap_promoted = False
    assert (
        is_live_playbook_blocked(
            "vwap_momentum_breakout", cfg, regime="sideways"
        )
        is True
    )
    assert (
        is_live_playbook_blocked("vwap_momentum_breakout", cfg, regime="bull")
        is True
    )
    assert is_live_playbook_blocked("vwap_momentum_breakout", cfg) is True


def test_merge_keeps_promoted_sideways_vwap(cfg):
    regime = [
        {
            "symbol": "ADA/USDT",
            "direction": "long",
            "setup_type": "vwap_momentum_breakout",
        }
    ]
    result = merge_pipeline_setups(
        regime,
        [],
        [],
        current_regime="sideways",
        live_gate_active=True,
        cfg=cfg,
        breadth_pct_up5=5.0,
    )
    assert len(result["approved"]) == 1
    assert result["approved"][0]["setup_type"] == "vwap_momentum_breakout"
    assert result["trace"]["shadow_dropped_from_queue"] == []


def test_max_slots_cap(cfg):
    cfg.live_sideways_vwap_max_slots = 1
    regime = [
        {
            "symbol": f"SYM{i}/USDT",
            "direction": "long",
            "setup_type": "vwap_momentum_breakout",
        }
        for i in range(3)
    ]
    result = merge_pipeline_setups(
        regime,
        [],
        [],
        current_regime="sideways",
        live_gate_active=True,
        cfg=cfg,
        breadth_pct_up5=5.0,
    )
    assert len(result["approved"]) == 1
    capped = result["trace"]["sideways_vwap_slot_capped"]
    assert len(capped) == 2
    assert all(c["setup_type"] == "vwap_momentum_breakout" for c in capped)


def test_filter_shadow_blocked_respects_sideways_promotion(cfg):
    setups = [
        {
            "symbol": "A/USDT",
            "direction": "long",
            "setup_type": "vwap_momentum_breakout",
        },
    ]
    kept, dropped = filter_shadow_blocked_from_queue(setups, cfg, regime="sideways")
    assert len(kept) == 1
    assert dropped == []

    kept_bull, dropped_bull = filter_shadow_blocked_from_queue(
        setups, cfg, regime="bull"
    )
    assert len(kept_bull) == 0
    assert len(dropped_bull) == 1
