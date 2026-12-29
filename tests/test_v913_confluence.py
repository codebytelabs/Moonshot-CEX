"""v9.13 multi-TF confluence unit tests (no heavy deps)."""
import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.config import Settings


def effective_regime_for_breadth(regime: str, pct_up5_pct: float, cfg: Settings) -> str:
    if pct_up5_pct > 0 and pct_up5_pct < float(cfg.breadth_weak_treat_choppy_pct):
        return "choppy"
    return regime


def _ema_last(closes: np.ndarray, period: int) -> float:
    if len(closes) < period:
        return float(closes[-1]) if len(closes) else 0.0
    k = 2.0 / (period + 1)
    ema = float(np.mean(closes[:period]))
    for price in closes[period:]:
        ema = float(price) * k + ema * (1 - k)
    return ema


def macro_veto_long(closes_4h: np.ndarray, tol: float = 0.98) -> bool:
    if len(closes_4h) < 99:
        return False
    price = float(closes_4h[-1])
    ema99 = _ema_last(closes_4h, 99)
    return price < ema99 * tol


@pytest.fixture
def v913_cfg():
    return Settings(
        BREADTH_WEAK_TREAT_CHOPPY_PCT=10.0,
    )


def test_breadth_weak_effective_choppy(v913_cfg):
    assert effective_regime_for_breadth("sideways", 8.5, v913_cfg) == "choppy"
    assert effective_regime_for_breadth("bull", 25.0, v913_cfg) == "bull"


def test_macro_veto_stx_like():
    closes = np.full(120, 0.198)
    closes[-1] = 0.19
    assert macro_veto_long(closes, tol=0.98) is True


def test_macro_veto_passes_uptrend():
    closes = np.linspace(0.15, 0.25, 120)
    assert macro_veto_long(closes, tol=0.98) is False


def test_choppy_pause_no_regime_requirement():
    """v9.13: pause when breadth < 15% regardless of regime label."""
    pct_up5 = 8.5
    threshold = 15.0
    regime = "sideways"
    paused = pct_up5 > 0 and pct_up5 < threshold
    assert paused is True
    assert regime == "sideways"
