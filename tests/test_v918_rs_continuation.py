"""v9.18 — RS continuation strategy gates."""
import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.config import Settings
from src.strategies.rs_continuation import RSContinuationStrategy


class _FakeExchange:
    async def fetch_tickers(self):
        return {
            "EVAA/USDT:USDT": {
                "quoteVolume": 600_000_000,
                "last": 1.12,
                "percentage": 95.0,
                "bid": 1.119,
                "ask": 1.121,
            },
            "DEAD/USDT:USDT": {
                "quoteVolume": 100_000,
                "last": 0.01,
                "percentage": 50.0,
                "bid": 0.01,
                "ask": 0.0102,
            },
        }


def _make_rising_5m(n: int = 100) -> np.ndarray:
    rows = []
    price = 1.0
    for i in range(n):
        price *= 1.002
        rows.append([i, price * 0.999, price * 1.001, price * 0.998, price, 1000.0])
    return np.array(rows, dtype=float)


@pytest.fixture
def rs_cfg():
    return Settings(
        RS_CONTINUATION_ENABLED=True,
        RS_CONTINUATION_MIN_BREADTH_PCT=40.0,
        RS_CONTINUATION_MIN_PCT_24H=8.0,
        RS_CONTINUATION_MAX_PULLBACK_PCT=2.5,
        RS_CONTINUATION_MIN_VOLUME_USD=5_000_000,
        RS_CONTINUATION_SCAN_TOP_N=5,
    )


@pytest.mark.asyncio
async def test_leader_scan_requires_breadth(rs_cfg, monkeypatch):
    monkeypatch.setattr("src.strategies.rs_continuation.get_settings", lambda: rs_cfg)
    strat = RSContinuationStrategy(_FakeExchange())
    cold = await strat.fetch_extra_candidates("bull", {"pct_up5": 0.25})
    assert cold == []
    hot = await strat.fetch_extra_candidates("bull", {"pct_up5": 0.55})
    assert len(hot) == 1
    assert hot[0]["symbol"] == "EVAA/USDT:USDT"


def test_analyze_rejects_wide_pullback(rs_cfg, monkeypatch):
    monkeypatch.setattr("src.strategies.rs_continuation.get_settings", lambda: rs_cfg)
    strat = RSContinuationStrategy(_FakeExchange())
    data_5m = _make_rising_5m()
    data_5m[-1, 4] = data_5m[-13, 4] * 1.03
    data_5m[-1, 2] = data_5m[-1, 4] * 1.08
    tf = {"5m": data_5m, "1h": data_5m, "4h": data_5m}
    assert strat._analyze_one("TEST/USDT:USDT", tf, "bull") is None


def test_analyze_rejects_low_1h_momentum(rs_cfg, monkeypatch):
    monkeypatch.setattr("src.strategies.rs_continuation.get_settings", lambda: rs_cfg)
    strat = RSContinuationStrategy(_FakeExchange())
    data_5m = _make_rising_5m(100)
    data_5m[-1, 4] = data_5m[-13, 4] * 1.005
    tf = {"5m": data_5m, "1h": data_5m, "4h": data_5m}
    assert strat._analyze_one("TEST/USDT:USDT", tf, "bull") is None
