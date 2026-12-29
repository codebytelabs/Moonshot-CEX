"""v9.16 — VWAP choppy audit, bull posterior half-size, pullback rank."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.config import Settings
from src.entry_confluence import is_vwap_long_setup, should_block_vwap_long


@pytest.fixture
def cfg():
    return Settings(CHOPPY_BLOCK_VWAP_LONG=True)


def test_block_vwap_when_effective_choppy(cfg):
    setup = {"setup_type": "vwap_momentum_breakout", "strategy": "vwap_momentum", "direction": "long"}
    assert should_block_vwap_long(setup, "bull", "choppy", cfg) is True


def test_block_vwap_when_regime_choppy(cfg):
    setup = {"setup_type": "breakout", "strategy": "breakout", "direction": "long"}
    assert should_block_vwap_long(setup, "choppy", "bull", cfg) is True


def test_allow_vwap_in_bull(cfg):
    setup = {"setup_type": "vwap_momentum_breakout", "strategy": "vwap_momentum", "direction": "long"}
    assert should_block_vwap_long(setup, "bull", "bull", cfg) is False


def test_breakout_is_vwap_long(cfg):
    assert is_vwap_long_setup({"setup_type": "breakout", "direction": "long"}) is True
