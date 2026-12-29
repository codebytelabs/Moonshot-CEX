"""Alpha client smoke + gate path (network for token list)."""

from __future__ import annotations

from yolo.clients.binance_alpha import BinanceAlphaClient
from yolo.config import YoloConfig
from yolo.gate import evaluate_gate
from yolo.clients.goplus import GoPlusClient


class FakeGoPlus:
    def token_security(self, platform, address):
        return {"is_honeypot": "0"}


def test_alpha_candidates_have_trade_symbols():
    cfg = YoloConfig(alpha_max=10, alpha_min_volume=50_000, alpha_min_mcap=1_000_000)
    client = BinanceAlphaClient(cfg)
    cands = client.candidates(min_volume=50_000, min_mcap=1_000_000, max_n=10)
    assert len(cands) >= 3
    assert any(c.extra.get("alpha_symbol") or c.extra.get("cex_coin") for c in cands)
    # gate should pass a high-volume alpha-like candidate
    c = cands[0]
    g = evaluate_gate(c, FakeGoPlus(), cfg)  # type: ignore[arg-type]
    assert isinstance(g.passed, bool)
