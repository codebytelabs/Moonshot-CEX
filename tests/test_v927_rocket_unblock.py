"""v9.27 — rocket unblock: FAST-TRACK pullback + green-tape confluence half."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.config import Settings
from src.live_playbook import is_green_tape_rocket
from src.position_sizing import is_live_playbook_blocked


def _finalize_setup_type(setup_type: str, fast_track: bool, direction: str = "long"):
    """Mirror src/analyzer.py v9.27 logic for unit test without loguru dep."""
    if setup_type != "neutral":
        if fast_track and direction == "long" and setup_type == "momentum":
            return "pullback"
        return setup_type
    if fast_track:
        return "momentum_short" if direction == "short" else "pullback"
    return None


@pytest.fixture
def cfg():
    return Settings()


def test_fast_track_neutral_becomes_pullback_not_momentum():
    assert _finalize_setup_type("neutral", True, "long") == "pullback"


def test_fast_track_momentum_relabeled_pullback():
    assert _finalize_setup_type("momentum", True, "long") == "pullback"


def test_fast_track_short_still_momentum_short():
    assert _finalize_setup_type("neutral", True, "short") == "momentum_short"


def test_pullback_not_blocked_live(cfg):
    assert is_live_playbook_blocked("pullback", cfg, regime="bull") is False


def test_green_tape_rocket_active_at_20pct_breadth(cfg):
    assert is_green_tape_rocket("bull", 20.0, cfg) is True


def test_momentum_still_blocked_on_bull(cfg):
    assert is_live_playbook_blocked("momentum", cfg, regime="bull") is True
