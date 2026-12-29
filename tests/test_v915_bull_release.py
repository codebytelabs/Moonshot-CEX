"""v9.15 bull reversal release — pause threshold + confluence loosening."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.config import Settings
from src.entry_confluence import (
    _resolve_action,
    choppy_pause_breadth_threshold,
    score_from_tf_data,
)


@pytest.fixture
def v915_cfg():
    return Settings(
        CHOPPY_PAUSE_BREADTH_PCT=15.0,
        CHOPPY_PAUSE_BREADTH_BULL_PCT=10.0,
        CHOPPY_PAUSE_BULL_RELEASE_MEDIAN_24H=0.0,
        CONFLUENCE_BULL_FULL_MIN=65.0,
        CONFLUENCE_BULL_HALF_MIN=52.0,
        CONFLUENCE_BULL_SKIP_MIN=40.0,
        CONFLUENCE_FULL_MIN=75.0,
        CONFLUENCE_HALF_MIN=60.0,
        CONFLUENCE_SKIP_MIN=45.0,
        CONFLUENCE_BULL_REVERSAL_MODE=True,
    )


def test_pause_15pct_sideways_weak_median(v915_cfg):
    assert choppy_pause_breadth_threshold("sideways", {"median_24h": -0.5}, v915_cfg) == 15.0


def test_pause_10pct_bull_positive_median(v915_cfg):
    assert choppy_pause_breadth_threshold("bull", {"median_24h": 1.2}, v915_cfg) == 10.0


def test_pause_15pct_bull_negative_median(v915_cfg):
    assert choppy_pause_breadth_threshold("bull", {"median_24h": -0.5}, v915_cfg) == 15.0


def test_bull_reversal_allows_half_at_55(v915_cfg):
    breadth = {"median_24h": 1.5, "pct_up5": 0.11}
    assert _resolve_action(55.0, "long", False, v915_cfg, regime="bull", breadth=breadth) == "half"


def test_non_bull_still_needs_60_for_half(v915_cfg):
    assert _resolve_action(55.0, "long", False, v915_cfg, regime="sideways") == "skip"


def test_bull_reversal_releases_at_11pct_breadth(v915_cfg):
    """11% breadth clears 10% bull bar — the reversal miss scenario."""
    threshold = choppy_pause_breadth_threshold("bull", {"median_24h": 1.6}, v915_cfg)
    pct_up5 = 11.5
    paused = pct_up5 > 0 and pct_up5 < threshold
    assert threshold == 10.0
    assert paused is False
