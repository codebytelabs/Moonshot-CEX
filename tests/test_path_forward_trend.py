"""Tests: trend core signal + trend sleeve (path-forward P1)."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from src.portfolio.risk_off import cash_dial
from src.portfolio.trend_sleeve import TrendConfig, target_weights
from src.strategies.trend_core import lookback_return, signal


def test_trend_cash_on_negative_lookback():
    closes = [100.0] + [100.0 - i * 0.5 for i in range(1, 60)]
    assert lookback_return(closes, 50) < 0
    assert signal("BTC/USDT", lookback_days=50, closes=closes) == "cash"


def test_trend_long_on_positive_lookback():
    closes = [100.0] + [100.0 + i * 0.5 for i in range(1, 60)]
    assert lookback_return(closes, 50) > 0
    assert signal("ETH/USDT", lookback_days=50, closes=closes) == "long"


def test_trend_sleeve_no_leverage_and_spot_only(tmp_path: Path, monkeypatch):
    wh = tmp_path / "ohlcv"
    wh.mkdir()
    # Rising series → long
    n = 50 * 24 + 10
    closes = [100.0 + i * 0.01 for i in range(n)]
    for sym, stem in [("BTC/USDT", "BTC_USDT"), ("ETH/USDT", "ETH_USDT")]:
        df = pd.DataFrame({
            "ts": list(range(n)),
            "open": closes,
            "high": closes,
            "low": closes,
            "close": closes,
            "volume": [1.0] * n,
        })
        df.to_parquet(wh / f"{stem}_1h.parquet", index=False)

    monkeypatch.setenv("TREND_LIVE", "0")
    monkeypatch.setenv("TREND_SYMBOLS", "BTC/USDT,ETH/USDT")
    monkeypatch.setenv("TREND_LOOKBACK", "50")
    monkeypatch.setenv("TREND_WAREHOUSE", str(wh))
    monkeypatch.setenv("TREND_STATE", str(tmp_path / "state.json"))
    monkeypatch.setenv("DEX_LIVE", "0")

    cfg = TrendConfig()
    assert cfg.live is False
    w = target_weights(cfg)
    assert all(v >= 0 for v in w.values())
    # Both rising → both long, equal 1/N slots (N=2)
    assert w["BTC/USDT"] == w["ETH/USDT"] == 0.5
    assert abs(sum(w.values()) - 1.0) < 1e-9

    from src.portfolio.trend_sleeve import run_once

    plan = run_once(cfg, force=True)
    assert plan["leverage"] == 1
    assert plan["mode"] == "spot"
    assert plan["live"] is False
    assert all(a.get("leverage") == 1 and a.get("mode") == "spot" for a in plan["actions"])
    assert all(a.get("dry_run") for a in plan["actions"])


def test_trend_sleeve_cash_when_down(tmp_path: Path, monkeypatch):
    wh = tmp_path / "ohlcv"
    wh.mkdir()
    n = 50 * 24 + 10
    closes = [200.0 - i * 0.01 for i in range(n)]
    df = pd.DataFrame({
        "ts": list(range(n)),
        "open": closes,
        "high": closes,
        "low": closes,
        "close": closes,
        "volume": [1.0] * n,
    })
    df.to_parquet(wh / "BTC_USDT_1h.parquet", index=False)
    monkeypatch.setenv("TREND_SYMBOLS", "BTC/USDT")
    monkeypatch.setenv("TREND_WAREHOUSE", str(wh))
    monkeypatch.setenv("TREND_LOOKBACK", "50")
    cfg = TrendConfig()
    w = target_weights(cfg)
    assert w["BTC/USDT"] == 0.0


def test_risk_off_dial():
    assert cash_dial("bull") == 0.0
    assert cash_dial("bear") == 1.0
    assert cash_dial("choppy") == 0.66
