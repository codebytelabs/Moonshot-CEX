import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.portfolio.intent import HedgeRole, IntentType, LegIntent, StrategyIntent
from src.portfolio.shadow_logger import ShadowIntentLogger


def _sample_intent() -> StrategyIntent:
    return StrategyIntent(
        engine_name="funding_carry",
        intent_type=IntentType.CARRY,
        legs=[
            LegIntent(
                symbol="BTC/USDT:USDT",
                side="short",
                target_notional_usd=1000,
                target_margin_usd=500,
                leverage=2,
                hedge_role=HedgeRole.CARRY_LEG,
            )
        ],
        confidence=0.7,
        risk_budget_pct=0.01,
    )


def test_logger_appends_jsonl():
    root = Path(tempfile.mkdtemp())
    logger = ShadowIntentLogger(log_dir=root)
    logger.log(_sample_intent(), regime="sideways", meta={"source": "test"})

    files = list(root.glob("*.jsonl"))
    assert len(files) == 1
    lines = files[0].read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1


def test_read_recent_filters_by_window():
    root = Path(tempfile.mkdtemp())
    logger = ShadowIntentLogger(log_dir=root)
    logger.log(_sample_intent(), regime="sideways", meta={"source": "test"})
    recents = logger.read_recent(hours=24)
    assert len(recents) >= 1

    # sanity: absurdly low window still includes immediately written item
    recents_short = logger.read_recent(hours=1)
    assert len(recents_short) >= 1
