"""v9.17 — Bull-capture mode: posterior waive, churn relax, blue-chip rank."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.config import Settings


def _bull_capture_majors(cfg) -> frozenset[str]:
    raw = str(getattr(cfg, "bull_capture_majors", "") or "")
    return frozenset(s.strip().upper() for s in raw.split(",") if s.strip())


def _is_bull_capture_tape(regime: str, breadth_pct_up5: float, cfg) -> bool:
    if not cfg.bull_capture_mode:
        return False
    if regime != "bull":
        return False
    return breadth_pct_up5 >= float(cfg.bull_capture_min_breadth_pct)


def _get_setup_posterior(setup: dict) -> float:
    return float(
        setup.get("decision", {}).get("posterior", setup.get("confidence", 0.0)) or 0.0
    )


def _bull_capture_waives_posterior_half(
    regime: str,
    breadth_pct_up5: float,
    setup: dict,
    cfg,
) -> bool:
    if not _is_bull_capture_tape(regime, breadth_pct_up5, cfg):
        return False
    if cfg.bull_capture_waive_toxic_half_size:
        return True
    return _get_setup_posterior(setup) >= float(cfg.bull_capture_posterior_full_min)


@pytest.fixture
def v917_cfg():
    return Settings(
        BULL_CAPTURE_MODE=True,
        BULL_CAPTURE_MIN_BREADTH_PCT=30.0,
        BULL_CAPTURE_POSTERIOR_FULL_MIN=0.90,
        BULL_CAPTURE_WAIVE_TOXIC_HALF_SIZE=True,
        BULL_CAPTURE_MAJORS="BTC,ETH,SOL,BNB",
    )


def test_bull_capture_majors_parses(v917_cfg):
    assert _bull_capture_majors(v917_cfg) == frozenset({"BTC", "ETH", "SOL", "BNB"})


def test_bull_capture_tape_requires_bull_and_breadth(v917_cfg):
    assert _is_bull_capture_tape("bull", 35.0, v917_cfg) is True
    assert _is_bull_capture_tape("bull", 29.9, v917_cfg) is False
    assert _is_bull_capture_tape("sideways", 50.0, v917_cfg) is False


def test_bull_capture_disabled(v917_cfg):
    off = Settings(BULL_CAPTURE_MODE=False, BULL_CAPTURE_MIN_BREADTH_PCT=30.0)
    assert _is_bull_capture_tape("bull", 50.0, off) is False


def test_waives_toxic_half_when_enabled(v917_cfg):
    setup = {"decision": {"posterior": 0.78}}
    assert _bull_capture_waives_posterior_half("bull", 35.0, setup, v917_cfg) is True


def test_no_waive_below_breadth(v917_cfg):
    setup = {"decision": {"posterior": 0.95}}
    assert _bull_capture_waives_posterior_half("bull", 20.0, setup, v917_cfg) is False


def test_waive_requires_high_posterior_when_toxic_disabled(v917_cfg):
    cfg = Settings(
        BULL_CAPTURE_MODE=True,
        BULL_CAPTURE_MIN_BREADTH_PCT=30.0,
        BULL_CAPTURE_WAIVE_TOXIC_HALF_SIZE=False,
        BULL_CAPTURE_POSTERIOR_FULL_MIN=0.90,
    )
    low = {"decision": {"posterior": 0.85}}
    high = {"decision": {"posterior": 0.92}}
    assert _bull_capture_waives_posterior_half("bull", 40.0, low, cfg) is False
    assert _bull_capture_waives_posterior_half("bull", 40.0, high, cfg) is True
