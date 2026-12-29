"""v9.15.1 — sideways breadth release, posterior half on high confluence."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.config import Settings
from src.entry_confluence import choppy_pause_breadth_threshold


@pytest.fixture
def cfg():
    return Settings(
        CHOPPY_PAUSE_BREADTH_PCT=15.0,
        CHOPPY_PAUSE_BREADTH_BULL_PCT=10.0,
        CHOPPY_PAUSE_BULL_RELEASE_MEDIAN_24H=0.0,
    )


def test_sideways_negative_median_stays_15(cfg):
    assert choppy_pause_breadth_threshold("sideways", {"median_24h": -0.3}, cfg) == 15.0


def test_sideways_positive_median_releases_10(cfg):
    assert choppy_pause_breadth_threshold("sideways", {"median_24h": 1.4}, cfg) == 10.0


def test_choppy_never_releases(cfg):
    assert choppy_pause_breadth_threshold("choppy", {"median_24h": 2.0}, cfg) == 15.0
