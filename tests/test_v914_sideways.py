"""v9.14 Phase A — sideways playbook unit tests."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.config import Settings
from src.entry_confluence import is_mean_rev_setup, is_vwap_long_setup


@pytest.fixture
def v914_cfg():
    return Settings(
        SIDEWAYS_BB_MEAN_REV_RANK_MULT=1.5,
        SIDEWAYS_VWAP_MIN_CONFLUENCE=80.0,
        SIDEWAYS_VWAP_MAX_ADX=25.0,
        CHOPPY_PAUSE_BREADTH_PCT=15.0,
    )


def test_vwap_long_setup_detection():
    assert is_vwap_long_setup({"setup_type": "vwap_momentum_breakout"}) is True
    assert is_vwap_long_setup({"strategy": "vwap_momentum"}) is True
    assert is_vwap_long_setup({"setup_type": "pullback"}) is False


def test_mean_rev_setup_detection():
    assert is_mean_rev_setup({"strategy": "bb_mean_rev"}) is True
    assert is_mean_rev_setup({"setup_type": "mean_reversion"}) is True
    assert is_mean_rev_setup({"setup_type": "vwap_momentum_breakout"}) is False


def test_sideways_bb_mean_rev_rank_boost(v914_cfg):
    base_score = 0.8 * 70.0
    mean_rev = base_score * float(v914_cfg.sideways_bb_mean_rev_rank_mult)
    assert mean_rev == pytest.approx(base_score * 1.5)


def test_sideways_vwap_gate_requires_confluence_and_adx(v914_cfg):
    """Sideways VWAP allowed only when confluence≥80 and ADX≤25."""
    conf_score = 75.0
    adx_1h = 20.0
    blocked_conf = conf_score < float(v914_cfg.sideways_vwap_min_confluence)
    blocked_adx = adx_1h > float(v914_cfg.sideways_vwap_max_adx)
    assert blocked_conf is True
    assert blocked_adx is False

    conf_score = 82.0
    blocked_conf = conf_score < float(v914_cfg.sideways_vwap_min_confluence)
    assert blocked_conf is False


def test_sideways_vwap_only_when_breadth_ok(v914_cfg):
  pct_up5 = 18.0
  breadth_ok = pct_up5 >= float(v914_cfg.choppy_pause_breadth_pct)
  assert breadth_ok is True
  pct_up5 = 12.0
  breadth_ok = pct_up5 >= float(v914_cfg.choppy_pause_breadth_pct)
  assert breadth_ok is False
