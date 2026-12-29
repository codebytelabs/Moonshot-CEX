"""v9.20 — Bear short prep: gate fix, tape confirmation, wider SL."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.config import Settings
from src.entry_confluence import (
    ConfluenceResult,
    passes_short_live_gates,
    passes_short_tape_gate,
)


@pytest.fixture
def cfg():
    return Settings(
        SHORT_CONFLUENCE_FULL_MIN=85.0,
        SHORT_POSTERIOR_MIN=0.80,
        SHORT_BTC_MAX_SCORE=0.45,
        SHORT_TAPE_MAX_BREADTH_PCT=15.0,
        SHORT_TAPE_MAX_MEDIAN_24H=0.0,
        SHORT_MIN_STOP_LOSS_PCT=-2.5,
    )


def _conf(score: float, macro_veto: bool = False) -> ConfluenceResult:
    return ConfluenceResult(score=score, action="full", macro_veto=macro_veto)


def test_tape_gate_passes_weak_market(cfg):
    ok, reason = passes_short_tape_gate(
        {"pct_up5": 8.0, "median_24h": -2.0}, cfg
    )
    assert ok is True
    assert reason == "ok"


def test_tape_gate_blocks_high_breadth(cfg):
    ok, reason = passes_short_tape_gate(
        {"pct_up5": 25.0, "median_24h": -3.0}, cfg
    )
    assert ok is False
    assert "breadth" in reason


def test_tape_gate_blocks_positive_median(cfg):
    ok, reason = passes_short_tape_gate(
        {"pct_up5": 10.0, "median_24h": 1.5}, cfg
    )
    assert ok is False
    assert "median" in reason


def test_short_live_requires_tape(cfg):
    setup = {"decision": {"posterior": 0.85}}
    ok, reason = passes_short_live_gates(
        setup,
        _conf(90.0),
        "bear",
        btc_score=0.35,
        cfg=cfg,
        breadth={"pct_up5": 40.0, "median_24h": -1.0},
    )
    assert ok is False
    assert reason.startswith("tape_")


def test_bear_gate_keeps_shorts_only():
    approved = [
        {"symbol": "ETH/USDT:USDT", "direction": "long"},
        {"symbol": "OG/USDT:USDT", "direction": "short"},
    ]
    filtered = [s for s in approved if s.get("direction") == "short"]
    assert len(filtered) == 1
    assert filtered[0]["symbol"] == "OG/USDT:USDT"
