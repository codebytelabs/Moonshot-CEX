"""v9.14 Phase B — filtered bear short promotion gates."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.config import Settings
from src.entry_confluence import ConfluenceResult, passes_short_live_gates


@pytest.fixture
def v914_cfg():
    return Settings(
        SHORT_CONFLUENCE_FULL_MIN=85.0,
        SHORT_POSTERIOR_MIN=0.80,
        SHORT_BTC_MAX_SCORE=0.45,
        SHORT_SIZE_MULT=0.5,
        SHORT_MAX_LEVERAGE=2,
        SHORT_PROMOTION_MIN_N=50,
        SHORT_PROMOTION_MIN_WR=0.55,
        SHORT_PROMOTION_MIN_PF=1.2,
    )


def _conf(score: float, macro_veto: bool = False) -> ConfluenceResult:
    return ConfluenceResult(
        score=score,
        action="full",
        macro_veto=macro_veto,
    )


def test_short_live_gates_pass_bear(v914_cfg):
    setup = {"decision": {"posterior": 0.85}}
    ok, reason = passes_short_live_gates(
        setup, _conf(88.0), "bear", btc_score=0.35, cfg=v914_cfg
    )
    assert ok is True
    assert reason == "ok"


def test_short_live_gates_block_wrong_regime(v914_cfg):
    setup = {"decision": {"posterior": 0.85}}
    ok, reason = passes_short_live_gates(
        setup, _conf(90.0), "sideways", btc_score=0.35, cfg=v914_cfg
    )
    assert ok is False
    assert reason == "regime_not_bear"


def test_short_live_gates_block_low_confluence(v914_cfg):
    setup = {"decision": {"posterior": 0.85}}
    ok, reason = passes_short_live_gates(
        setup, _conf(80.0), "bear", btc_score=0.35, cfg=v914_cfg
    )
    assert ok is False
    assert "confluence" in reason


def test_short_live_gates_block_high_btc(v914_cfg):
    setup = {"decision": {"posterior": 0.85}}
    ok, reason = passes_short_live_gates(
        setup, _conf(90.0), "bear", btc_score=0.55, cfg=v914_cfg
    )
    assert ok is False
    assert "btc" in reason


def test_short_live_gates_block_macro_veto(v914_cfg):
    setup = {"decision": {"posterior": 0.85}}
    ok, reason = passes_short_live_gates(
        setup, _conf(90.0, macro_veto=True), "bear", btc_score=0.35, cfg=v914_cfg
    )
    assert ok is False
    assert reason == "macro_not_bearish"


def test_replay_promotion_gate_logic(v914_cfg):
    """Promotion requires n≥50, WR≥55%, PF≥1.2."""
    n = 50
    wr = 0.56
    pf = 1.25
    promoted = (
        n >= v914_cfg.short_promotion_min_n
        and wr >= v914_cfg.short_promotion_min_wr
        and pf >= v914_cfg.short_promotion_min_pf
    )
    assert promoted is True

    n = 30
    promoted = n >= v914_cfg.short_promotion_min_n
    assert promoted is False
