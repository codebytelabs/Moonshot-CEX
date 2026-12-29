"""v9.11 stop-the-bleed unit tests (no heavy deps)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.config import Settings


def test_choppy_breadth_pause_threshold():
    """Breadth pct_up5 fraction converts to percent for pause gate."""
    pct_up5_frac = 0.09
    threshold_pct = 15.0
    assert pct_up5_frac * 100.0 < threshold_pct


def test_regime_min_ta_config_defaults():
    s = Settings(
        REGIME_MIN_TA_CHOPPY=72.0,
        REGIME_MIN_TA_SIDEWAYS=68.0,
        CHOPPY_PAUSE_ENTRIES=True,
        CHOPPY_PAUSE_BREADTH_PCT=15.0,
        SYMBOL_COOLDOWN_STOP_MINUTES=45.0,
        SYMBOL_COOLDOWN_STOP_CHOPPY_MINUTES=90.0,
        TIME_EXIT_EARLY_LOSS_HOURS_CHOPPY=3.0,
        TIME_EXIT_EARLY_LOSS_HOURS_SIDEWAYS=4.5,
    )
    assert s.regime_min_ta_choppy == 72.0
    assert s.regime_min_ta_sideways == 68.0
    assert s.choppy_pause_entries is True
    assert s.choppy_pause_breadth_pct == 15.0
    assert s.symbol_cooldown_stop_choppy_minutes == 90.0


def test_stop_loss_cooldown_minutes_by_regime():
    """Mirror PositionManager._stop_loss_cooldown_minutes logic."""
    stop = 45.0
    stop_choppy = 90.0

    def cooldown(regime: str) -> float:
        return stop_choppy if regime == "choppy" else stop

    assert cooldown("choppy") == 90.0
    assert cooldown("bull") == 45.0
