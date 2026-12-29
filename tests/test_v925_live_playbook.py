"""v9.25 — green-tape rocket, directional funding, shadow queue drop."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.config import Settings
from src.live_playbook import (
    filter_shadow_blocked_from_queue,
    is_green_tape_rocket,
    passes_directional_funding_gate,
)
from src.signal_merge import merge_pipeline_setups


@pytest.fixture
def cfg():
    return Settings()


def test_directional_funding_long_negative_rate_passes():
    # Longs receive funding (negative rate) — should NOT block
    assert passes_directional_funding_gate("long", -0.002, 0.40) is True


def test_directional_funding_long_positive_high_rate_blocks():
    threshold = 0.40 / (3 * 365)
    assert passes_directional_funding_gate("long", threshold * 2, 0.40) is False


def test_directional_funding_short_negative_high_rate_blocks():
    threshold = 0.40 / (3 * 365)
    assert passes_directional_funding_gate("short", -threshold * 2, 0.40) is False


def test_green_tape_rocket_bull_and_breadth(cfg):
    assert is_green_tape_rocket("bull", 20.0, cfg) is True
    assert is_green_tape_rocket("bull", 10.0, cfg) is False
    assert is_green_tape_rocket("bear", 50.0, cfg) is False


def test_merge_drops_shadow_blocked_when_no_allowed_alt(cfg):
    regime = [
        {
            "symbol": "BTC/USDT",
            "direction": "long",
            "setup_type": "vwap_momentum_breakout",
        }
    ]
    result = merge_pipeline_setups(
        regime,
        [],
        [],
        current_regime="bull",
        live_gate_active=True,
        cfg=cfg,
        breadth_pct_up5=5.0,
    )
    assert result["approved"] == []
    dropped = result["trace"]["shadow_dropped_from_queue"]
    assert len(dropped) == 1
    assert dropped[0]["setup_type"] == "vwap_momentum_breakout"


def test_rocket_mode_legacy_first_and_more_slots(cfg):
    legacy = [
        {"symbol": f"SYM{i}/USDT", "direction": "long", "setup_type": "pullback"}
        for i in range(5)
    ]
    result = merge_pipeline_setups(
        [],
        [],
        legacy,
        current_regime="bull",
        live_gate_active=True,
        cfg=cfg,
        breadth_pct_up5=25.0,
    )
    assert result["trace"]["rocket_mode"] is True
    assert result["trace"]["legacy_slots"] == 4
    assert len(result["approved"]) == 4


def test_filter_shadow_blocked_from_queue(cfg):
    setups = [
        {"symbol": "A/USDT", "direction": "long", "setup_type": "pullback"},
        {"symbol": "B/USDT", "direction": "long", "setup_type": "vwap_momentum_breakout"},
    ]
    kept, dropped = filter_shadow_blocked_from_queue(setups, cfg)
    assert len(kept) == 1
    assert kept[0]["symbol"] == "A/USDT"
    assert len(dropped) == 1
