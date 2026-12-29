"""MoonshotDEX v2 — blacklist, shadow costs, hygiene, circuit, minOut."""

from __future__ import annotations

from pathlib import Path

from dex.blacklist import FailBlacklist
from dex.circuit import check_daily_loss
from dex.config import DexConfig
from dex.hygiene import name_is_toxic
from dex.quality import passes_quality
from dex.shadow import apply_buy_costs, shadow_annotate_fill
from dex.store import DexStore
from dex.uniswap_exec import _min_out_from_usd
from dex.models import DexCandidate


def test_toxic_dollar_one_and_scam():
    bad, reason = name_is_toxic("$1", "One Dollar")
    assert bad and "blocked" in reason
    bad2, _ = name_is_toxic("SCAM", "Scam Altman")
    assert bad2


def test_extended_h24_rejected():
    cfg = DexConfig()
    cfg.max_entry_h24 = 80.0
    cfg.min_price_change_h6 = -999
    cfg.min_price_change_h24 = -999
    cfg.min_vol_mcap_pct = 0
    cfg.min_vol_h6_share = 0
    c = DexCandidate(
        chain="robinhood",
        address="0x1",
        symbol="LATE",
        name="Late",
        market_cap=2_000_000,
        volume_24h=500_000,
        volume_h6=100_000,
        liquidity_usd=100_000,
        price_change_h6=10,
        price_change_h24=120,
        age_days=5,
    )
    ok, reasons = passes_quality(c, cfg)
    assert not ok
    assert any("extended_h24" in r for r in reasons)


def test_fail_blacklist_roundtrip(tmp_path: Path):
    store = DexStore(tmp_path / "t.db")
    bl = FailBlacklist(store, ttl_sec=3600)
    assert not bl.blocked("rh:0xabc")
    bl.ban("rh:0xabc", reason="estimateGas")
    assert bl.blocked("rh:0xabc")
    assert "rh:0xabc" in bl.snapshot()


def test_shadow_buy_worse_than_notionals():
    c = apply_buy_costs(100, fee_bps=100, slip_bps=800)
    assert c["usd_filled"] < 100
    fill = shadow_annotate_fill(
        {"side": "buy", "usd": 100, "price": 1.0, "qty": 100},
        side="buy",
        fee_bps=100,
        slip_bps=800,
    )
    assert fill["shadow_mode"] is True
    assert fill["qty"] < 100


def test_daily_circuit_pauses(tmp_path: Path):
    store = DexStore(tmp_path / "c.db")
    cfg = DexConfig()
    cfg.daily_max_loss_pct = 0.08
    a = check_daily_loss(store, cfg, 200.0)
    assert not a["paused"]
    b = check_daily_loss(store, cfg, 180.0)  # -10%
    assert b["paused"]


def test_min_out_never_zero():
    assert _min_out_from_usd(0, 1, 18, 1000) == 1
    assert _min_out_from_usd(10, 0.01, 18, 1000) > 1
