"""v9.24 — merge_pipeline_setups live-playbook slot guard."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.config import Settings
from src.signal_merge import merge_pipeline_setups


@pytest.fixture
def cfg():
    return Settings()


def test_merge_defers_blocked_regime_signal_when_allowed_legacy_alt_exists(cfg):
    regime = [
        {
            "symbol": "BTC/USDT",
            "direction": "long",
            "setup_type": "vwap_momentum_breakout",
        }
    ]
    legacy = [
        {"symbol": "BTC/USDT", "direction": "long", "setup_type": "pullback"},
    ]
    result = merge_pipeline_setups(
        regime,
        [],
        legacy,
        current_regime="bull",
        live_gate_active=True,
        cfg=cfg,
    )
    assert len(result["approved"]) == 1
    assert result["approved"][0]["setup_type"] == "pullback"
    # v9.25 drop_shadow: VWAP dropped from queue (not deferred) when pullback wins symbol
    dropped = result["trace"]["shadow_dropped_from_queue"]
    assert len(dropped) == 1
    assert dropped[0]["setup_type"] == "vwap_momentum_breakout"
    assert result["trace"]["legacy_slots"] == 1


def test_merge_keeps_blocked_regime_signal_when_no_allowed_alt(cfg):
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
    )
    # v9.25: shadow-blocked families dropped from queue (not sized)
    assert len(result["approved"]) == 0
    assert len(result["trace"]["shadow_dropped_from_queue"]) == 1
    assert result["trace"]["regime_added"] == 0


def test_merge_noop_when_live_gate_disabled(cfg):
    regime = [
        {
            "symbol": "BTC/USDT",
            "direction": "long",
            "setup_type": "vwap_momentum_breakout",
        }
    ]
    legacy = [
        {"symbol": "BTC/USDT", "direction": "long", "setup_type": "pullback"},
    ]
    result = merge_pipeline_setups(
        regime,
        [],
        legacy,
        current_regime="bull",
        live_gate_active=False,
        cfg=cfg,
    )
    assert len(result["approved"]) == 1
    assert result["approved"][0]["setup_type"] == "vwap_momentum_breakout"
    assert result["trace"]["merge_deferred_for_allowed_alt"] == []
    assert result["trace"]["legacy_slots"] == 0


def test_merge_respects_legacy_slot_cap(cfg):
    legacy = [
        {"symbol": "ETH/USDT", "direction": "long", "setup_type": "pullback"},
        {"symbol": "SOL/USDT", "direction": "long", "setup_type": "pullback"},
        {"symbol": "ADA/USDT", "direction": "long", "setup_type": "pullback"},
    ]
    result = merge_pipeline_setups(
        [],
        [],
        legacy,
        current_regime="bull",
        live_gate_active=True,
        cfg=cfg,
    )
    assert result["trace"]["legacy_slots"] == 2
    assert len(result["approved"]) == 2
    symbols = {s["symbol"] for s in result["approved"]}
    assert symbols == {"ETH/USDT", "SOL/USDT"}
