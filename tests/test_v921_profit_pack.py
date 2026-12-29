"""v9.21 — Profit pack: half-size posterior default, VWAP demote, weak-breadth correlation."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.config import Settings
from src.risk_manager import RiskManager
from src.tradfi_filter import is_tradfi_blocked_symbol


@pytest.fixture
def cfg():
    return Settings()


def test_posterior_veto_default_half_size(cfg):
    assert str(cfg.posterior_veto_mode).lower() == "half_size"


def test_pullback_rank_boosted(cfg):
    assert cfg.pullback_rank_mult >= 2.5
    assert cfg.bull_pullback_rank_mult >= 2.5


def test_tradfi_blocklist_includes_amd_googl_natgas(cfg):
    assert is_tradfi_blocked_symbol("AMD/USDT:USDT", cfg)
    assert is_tradfi_blocked_symbol("GOOGL/USDT:USDT", cfg)
    assert is_tradfi_blocked_symbol("NATGAS/USDT:USDT", cfg)
    assert is_tradfi_blocked_symbol("CRCL/USDT:USDT", cfg)


def test_weak_breadth_correlation_cap():
    rm = RiskManager(
        max_positions=6,
        correlation_guard_max_alts_bull=4,
        correlation_guard_weak_breadth_pct=15.0,
        correlation_guard_max_alts_weak_breadth=2,
    )
    assert rm.correlation_max_alts("bull", 6, breadth_pct_up5=8.0) == 2
    assert rm.correlation_max_alts("bull", 6, breadth_pct_up5=20.0) == 4


def test_rs_continuation_min_confluence(cfg):
    assert cfg.rs_continuation_min_confluence >= 75.0
    assert cfg.rs_continuation_min_pct_24h >= 12.0
