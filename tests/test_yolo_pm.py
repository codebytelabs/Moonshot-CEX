"""PM unit tests — cut-loss, rotate, actions (no network)."""

from __future__ import annotations

from pathlib import Path

from yolo.actions import Action, rate_holding
from yolo.basket import build_basket
from yolo.config import YoloConfig
from yolo.ledger import Ledger
from yolo.models import Candidate, GateResult, RankedAsset, ScoreBreakdown
from yolo.pm import manage_portfolio


def _asset(cid, sym, mcap, price, composite, cat="layer-1", gate=True):
    c = Candidate(coin_id=cid, symbol=sym, name=sym, market_cap=mcap, price=price, category=cat, volume_24h=mcap * 0.1)
    sc = ScoreBreakdown(
        momentum=composite,
        onchain=composite,
        narrative=composite,
        fundamentals=composite,
        liquidity_depth=composite,
        potential=composite,  # rocket floors use potential
    )
    sc.compute()
    # override composite exactly
    sc.composite = composite
    sc.quality = composite
    sc.potential = composite
    return RankedAsset(c, GateResult(gate), sc)


def test_strong_sell_on_gate_fail():
    a, r = rate_holding(
        composite=90,
        gate_passed=False,
        threshold=55,
        pnl_pct=10,
        target_weight=0.05,
        current_weight=0.05,
        cut_loss_pct=-20,
        is_held=True,
    )
    assert a == Action.STRONG_SELL
    assert r == "gate_fail"


def test_cut_loss():
    a, r = rate_holding(
        composite=70,
        gate_passed=True,
        threshold=55,
        pnl_pct=-22,
        target_weight=0.05,
        current_weight=0.05,
        cut_loss_pct=-20,
        is_held=True,
    )
    assert a == Action.STRONG_SELL
    assert "cut_loss" in r


def test_pm_opens_and_rotates(tmp_path: Path):
    db = tmp_path / "t.db"
    cfg = YoloConfig(db_path=db, equity_usd=10_000, composite_threshold=55, paper_mode=True)
    ranked = [
        _asset("bitcoin", "BTC", 1e12, 60000, 60),
        _asset("ethereum", "ETH", 4e11, 2000, 60),
        _asset("alpha", "ALPHA", 2e8, 1.0, 80, cat="artificial-intelligence"),
        _asset("weak", "WEAK", 1.5e8, 1.0, 56, cat="meme-token"),
    ]
    basket = build_basket(ranked, cfg)
    ledger = Ledger(db)
    snap1 = manage_portfolio(cfg=cfg, ledger=ledger, ranked=ranked, basket=basket)
    assert snap1["fills"], "expected paper opens"
    assert snap1["equity_usd"] > 0

    # Second pass: weak score collapses → sell; new strong buy appears
    ranked2 = [
        _asset("bitcoin", "BTC", 1e12, 61000, 62),
        _asset("ethereum", "ETH", 4e11, 2100, 62),
        _asset("alpha", "ALPHA", 2e8, 1.2, 82, cat="artificial-intelligence"),
        _asset("weak", "WEAK", 1.5e8, 0.7, 30, cat="meme-token"),  # collapse
        _asset("newgem", "GEM", 2e8, 2.0, 85, cat="depin"),
    ]
    basket2 = build_basket(ranked2, cfg)
    snap2 = manage_portfolio(cfg=cfg, ledger=ledger, ranked=ranked2, basket=basket2)
    actions = {h["symbol"]: h["action"] for h in snap2["holdings"]}
    # weak should be gone or StrongSell/Sell filled
    assert "WEAK" not in actions or actions.get("WEAK") in ("Sell", "StrongSell")
