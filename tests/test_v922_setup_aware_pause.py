"""v9.22 — Setup-aware choppy pause bypass for pullback/mean-rev."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.config import Settings
from src.entry_confluence import (
    is_pullback_setup,
    passes_choppy_pause_bypass,
)


@pytest.fixture
def cfg():
    return Settings(
        CHOPPY_PAUSE_BYPASS_ENABLED=True,
        CHOPPY_PAUSE_BYPASS_HALF_SIZE=True,
    )


def test_pullback_setup_detected():
    assert is_pullback_setup({"setup_type": "pullback", "direction": "long"})
    assert is_pullback_setup({"setup_type": "ema_ribbon_pullback", "direction": "long"})
    assert not is_pullback_setup({"setup_type": "vwap_momentum_breakout"})


def test_bypass_pullback_on_weak_tape(cfg):
    ok = passes_choppy_pause_bypass(
        {"setup_type": "pullback", "direction": "long"}, cfg
    )
    assert ok is True


def test_bypass_mean_rev_on_weak_tape(cfg):
    ok = passes_choppy_pause_bypass(
        {"setup_type": "mean_reversion", "strategy": "bb_mean_rev", "direction": "long"},
        cfg,
    )
    assert ok is True


def test_no_bypass_vwap_chase(cfg):
    ok = passes_choppy_pause_bypass(
        {"setup_type": "vwap_momentum_breakout", "strategy": "vwap_momentum", "direction": "long"},
        cfg,
    )
    assert ok is False


def test_no_bypass_rs_continuation(cfg):
    ok = passes_choppy_pause_bypass(
        {"setup_type": "rs_continuation", "direction": "long"}, cfg
    )
    assert ok is False


def test_bypass_disabled(cfg):
    cfg.choppy_pause_bypass_enabled = False
    ok = passes_choppy_pause_bypass({"setup_type": "pullback", "direction": "long"}, cfg)
    assert ok is False
