import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.chiron import ChironCoach


def _base_snapshot(trades: int = 40, win_rate: float = 0.2):
    return {
        "by_setup": {
            "vwap_momentum": {
                "trades": trades,
                "smoothed_win_rate": win_rate,
                "pnl_usd": -100.0,
                "profit_factor": 0.6,
            }
        },
        "by_regime_strategy": {},
        "overall": {
            "trades": trades,
            "smoothed_win_rate": win_rate,
            "pnl_usd": -100.0,
            "profit_factor": 0.6,
        },
    }


def test_credible_interval_wide_blocks_auto_apply():
    coach = ChironCoach(db=None, auto_apply_low_risk=True)
    assert coach._credible_interval_excludes_50pct(wins=3, n=5) is False


def test_credible_interval_tight_allows_auto_apply():
    coach = ChironCoach(db=None, auto_apply_low_risk=True)
    assert coach._credible_interval_excludes_50pct(wins=28, n=40) is True


def test_bayesian_threshold_always_suggest():
    coach = ChironCoach(db=None, auto_apply_low_risk=True)
    proposals = coach.propose(
        snapshot=_base_snapshot(trades=50, win_rate=0.20),
        current_min_score=40.0,
        current_bayesian_threshold=0.45,
    )
    bayes = [p for p in proposals if p.kind == "bayesian_threshold"]
    assert bayes
    assert all(p.action == "suggest" for p in bayes)


def test_consecutive_run_requirement():
    coach = ChironCoach(db=None, auto_apply_low_risk=True, require_consecutive_runs=2)
    snapshot = _base_snapshot(trades=40, win_rate=0.20)

    first = coach.propose(snapshot=snapshot, current_min_score=40.0, current_bayesian_threshold=0.45)
    first_setup = [p for p in first if p.kind in {"setup_size_mult", "setup_pause"}]
    assert first_setup
    assert all(p.action == "suggest" for p in first_setup)

    coach._last_run = {"proposals": [{"key": p.key} for p in first_setup]}
    second = coach.propose(snapshot=snapshot, current_min_score=40.0, current_bayesian_threshold=0.45)
    second_setup = [p for p in second if p.kind in {"setup_size_mult", "setup_pause"}]
    assert second_setup
    assert any(p.action == "auto_apply" for p in second_setup)
