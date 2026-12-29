"""v9.24 — restart PnL backfill helpers (P0-2)."""
import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.restart_pnl import (
    CLOSE_REASON_RESTART_RECONCILED,
    income_rows_to_exit_result,
    try_backfill_restart_pnl,
)


def _pos(**kwargs):
    defaults = {
        "id": "abc12345",
        "setup_type": "pullback",
        "entry_price": 100.0,
        "amount": 1.0,
        "amount_usd": 100.0,
        "stop_loss": 95.0,
        "side": "long",
        "opened_at": 1_700_000_000,
        "decision": {},
    }
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


def _income_row(pnl: float, *, time_ms: int = 1_700_000_600_000) -> dict:
    return {
        "symbol": "BTCUSDT",
        "incomeType": "REALIZED_PNL",
        "income": str(pnl),
        "time": time_ms,
    }


def test_restart_pnl_backfill_returns_none_on_ambiguous_income():
    pos = _pos()
    symbol = "BTC/USDT:USDT"

    assert income_rows_to_exit_result(pos, symbol, []) is None

    ambiguous = [
        _income_row(1.25, time_ms=1_700_000_600_000),
        _income_row(-0.50, time_ms=1_700_000_700_000),
    ]
    assert income_rows_to_exit_result(pos, symbol, ambiguous) is None


def test_restart_pnl_backfill_returns_exit_result_on_single_match():
    pos = _pos()
    symbol = "BTC/USDT:USDT"
    rows = [_income_row(2.50, time_ms=1_700_000_600_000)]

    result = income_rows_to_exit_result(pos, symbol, rows)

    assert result is not None
    assert result["id"] == "abc12345"
    assert result["setup_type"] == "pullback"
    assert result["symbol"] == symbol
    assert result["pnl_usd"] == pytest.approx(2.50)
    assert result["pnl_pct"] == pytest.approx(2.5)
    assert result["close_reason"] == CLOSE_REASON_RESTART_RECONCILED
    assert result["closed_at"] == 1_700_000_600


@pytest.mark.asyncio
async def test_restart_pnl_backfill_disabled_by_flag():
    pos = _pos()
    exchange = SimpleNamespace(
        fapiPrivateGetIncome=AsyncMock(return_value=[_income_row(3.0)])
    )

    result = await try_backfill_restart_pnl(
        pos,
        "BTC/USDT:USDT",
        exchange,
        enabled=False,
    )

    assert result is None
    exchange.fapiPrivateGetIncome.assert_not_called()
