"""Tests: shadow close + research promotion gates (path-forward P0)."""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from src.research.promotion_gates import evaluate_shadow_promotion, filter_entry_cohort
from src.shadow_logger import (
    close_shadow_record,
    forward_mark_open_shadows,
    load_shadow_records,
    log_short_signal,
    make_signal_id,
)


def test_shadow_close_by_signal_id(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MOONSHOT_DATA_DIR", str(tmp_path))
    # Re-bind module paths after env (functions use module-level Path captured at import)
    import src.shadow_logger as sl

    monkeypatch.setattr(sl, "_SHADOW_DIR", tmp_path)
    monkeypatch.setattr(sl, "_SHADOW_FILE", tmp_path / "shadow_shorts.jsonl")
    monkeypatch.setattr(sl, "_CLOSED_FILE", tmp_path / "shadow_closed.jsonl")

    sid = log_short_signal(
        "SOL/USDT",
        {
            "direction": "short",
            "entry": 100.0,
            "stop_loss": 105.0,
            "take_profit_1": 95.0,
            "setup_type": "test",
            "score": 70,
        },
        {"regime": "bear"},
    )
    assert sid
    closed = close_shadow_record(
        sid,
        exit_ts=1_700_000_100,
        exit_price=95.0,
        exit_reason="tp1_hit",
        pnl_pct=5.0,
        pnl_usd=5.0,
        mfe_pct=6.0,
        mae_pct=-1.0,
        path=tmp_path / "shadow_shorts.jsonl",
    )
    assert closed is not None
    assert closed["closed"] is True
    assert closed["signal_id"] == sid
    assert closed["pnl_pct"] == 5.0
    assert closed["exit_reason"] == "tp1_hit"
    rows = load_shadow_records(tmp_path / "shadow_shorts.jsonl")
    assert len(rows) == 1 and rows[0]["closed"] is True


def test_forward_mark_from_warehouse(tmp_path: Path, monkeypatch):
    import src.shadow_logger as sl

    monkeypatch.setattr(sl, "_SHADOW_DIR", tmp_path)
    monkeypatch.setattr(sl, "_SHADOW_FILE", tmp_path / "shadow_shorts.jsonl")
    monkeypatch.setattr(sl, "_CLOSED_FILE", tmp_path / "shadow_closed.jsonl")

    wh = tmp_path / "ohlcv"
    wh.mkdir()
    # Entry at ts=1000 @ 100; next bars hit SL at 105 for short
    df = pd.DataFrame({
        "ts": [900, 1000, 4600, 8200],
        "open": [100.0, 100.0, 102.0, 106.0],
        "high": [101.0, 101.0, 106.0, 107.0],
        "low": [99.0, 99.0, 101.0, 105.0],
        "close": [100.0, 100.0, 105.0, 106.0],
        "volume": [1.0, 1.0, 1.0, 1.0],
    })
    df.to_parquet(wh / "SOL_USDT_1h.parquet", index=False)

    sid = make_signal_id("SOL/USDT", 1000, 100.0, "test")
    rec = {
        "signal_id": sid,
        "ts": 1000,
        "symbol": "SOL/USDT",
        "direction": "short",
        "entry": 100.0,
        "stop_loss": 105.0,
        "take_profit_1": 90.0,
        "max_hold_minutes": 180,
        "setup_type": "test",
        "closed": False,
    }
    (tmp_path / "shadow_shorts.jsonl").write_text(json.dumps(rec) + "\n")
    stats = forward_mark_open_shadows(
        path=tmp_path / "shadow_shorts.jsonl",
        warehouse_dir=wh,
        notional_usd=100.0,
        timeframe="1h",
    )
    assert stats["closed"] == 1
    rows = load_shadow_records(tmp_path / "shadow_shorts.jsonl")
    assert rows[0]["closed"] is True
    assert rows[0]["exit_reason"] == "stop_loss"
    assert rows[0]["pnl_pct"] < 0


def test_promotion_gate_denies_outcome_filters():
    recs = [
        {"setup_type": "pullback", "regime": "bull", "closed": True, "pnl_pct": 2.0, "score": 80},
        {"setup_type": "pullback", "regime": "bull", "closed": True, "pnl_pct": -1.0, "score": 70},
    ]
    # Pad to avoid n check dominating
    recs = recs * 60
    bad = evaluate_shadow_promotion(recs, filters={"pnl_pct": 2.0}, min_n=10)
    assert bad.passed is False
    assert any("outcome" in r for r in bad.reasons)

    ok_cohort, denies = filter_entry_cohort(recs, {"setup_type": "pullback", "regime": "bull"})
    assert not denies and len(ok_cohort) == 120
    good = evaluate_shadow_promotion(recs, filters={"setup_type": "pullback"}, min_n=100)
    assert good.passed is True
    assert good.n >= 100
