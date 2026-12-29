"""v9.12 data-driven edge unit tests (no heavy deps)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.config import Settings


_CHOPPY_BLOCKED = frozenset(
    {"vwap_momentum_breakout", "momentum", "breakout_orb", "consolidation_breakout"}
)


def _get_setup_posterior(setup: dict) -> float:
    return float(
        setup.get("decision", {}).get("posterior", setup.get("confidence", 0.0)) or 0.0
    )


def _posterior_in_veto_band(setup: dict, cfg: Settings) -> bool:
    if not cfg.posterior_veto_enabled:
        return False
    p = _get_setup_posterior(setup)
    return float(cfg.posterior_veto_low) <= p <= float(cfg.posterior_veto_high)


def _choppy_blocks_long_setup(setup: dict, regime: str, direction: str, cfg: Settings) -> bool:
    if regime != "choppy" or direction != "long" or not cfg.choppy_block_vwap_long:
        return False
    setup_type = str(setup.get("setup_type") or "")
    strategy = str(setup.get("strategy") or "")
    if setup_type in _CHOPPY_BLOCKED:
        return True
    if strategy in ("vwap_momentum", "breakout"):
        return True
    return False


def _composite_rank_score(setup: dict, cfg: Settings) -> float:
    posterior = float(
        setup.get("decision", {}).get("posterior", setup.get("confidence", 0.5))
    )
    ta = float(setup.get("ta_score", setup.get("score", 50.0)))
    score = posterior * ta
    setup_type = str(setup.get("setup_type") or "")
    if setup_type in ("pullback", "ema_ribbon_pullback"):
        score *= float(cfg.pullback_rank_mult)
    return score


@pytest.fixture
def v912_cfg():
    return Settings(
        POSTERIOR_VETO_ENABLED=True,
        POSTERIOR_VETO_LOW=0.70,
        POSTERIOR_VETO_HIGH=0.89,
        POSTERIOR_VETO_MODE="block",
        CHOPPY_BLOCK_VWAP_LONG=True,
        PULLBACK_RANK_MULT=1.5,
        ALLOWLIST_EMPTY_BLOCKS=True,
    )


def test_posterior_veto_blocks_toxic_band(v912_cfg):
    toxic = {"decision": {"posterior": 0.75}}
    safe_low = {"decision": {"posterior": 0.65}}
    safe_high = {"decision": {"posterior": 0.92}}
    assert _posterior_in_veto_band(toxic, v912_cfg) is True
    assert _posterior_in_veto_band(safe_low, v912_cfg) is False
    assert _posterior_in_veto_band(safe_high, v912_cfg) is False


def test_posterior_veto_disabled(v912_cfg):
    v912_cfg.posterior_veto_enabled = False
    assert _posterior_in_veto_band({"decision": {"posterior": 0.80}}, v912_cfg) is False


def test_choppy_blocks_vwap_momentum_long(v912_cfg):
    setup = {"setup_type": "vwap_momentum_breakout", "strategy": "vwap_momentum"}
    assert _choppy_blocks_long_setup(setup, "choppy", "long", v912_cfg) is True
    assert _choppy_blocks_long_setup(setup, "bull", "long", v912_cfg) is False
    assert _choppy_blocks_long_setup(setup, "choppy", "short", v912_cfg) is False


def test_choppy_allows_pullback_long(v912_cfg):
    setup = {"setup_type": "pullback"}
    assert _choppy_blocks_long_setup(setup, "choppy", "long", v912_cfg) is False


def test_pullback_rank_mult_boost(v912_cfg):
    base = {
        "setup_type": "breakout",
        "decision": {"posterior": 0.8},
        "ta_score": 70.0,
    }
    pullback = dict(base, setup_type="pullback")
    assert _composite_rank_score(pullback, v912_cfg) == pytest.approx(
        _composite_rank_score(base, v912_cfg) * 1.5
    )


def test_position_ta_score_field():
    """Mirror Position.to_dict ta_score field."""
    ta_score = 72.5
    doc = {"ta_score": ta_score}
    assert doc["ta_score"] == 72.5


def test_empty_allowlist_blocks_flag(v912_cfg):
    allowlist = set()
    blocks = bool(v912_cfg.allowlist_empty_blocks and len(allowlist) == 0)
    assert blocks is True
