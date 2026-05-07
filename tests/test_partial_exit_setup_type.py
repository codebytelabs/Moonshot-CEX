"""Regression tests for v8.2.4 partial-exit setup_type fix.

Bug being fixed: _execute_partial_exit returned a minimal dict missing
setup_type, id, entry_price, hold_time_hours, etc. This caused 63+ tier1/tier2
partial trades to be saved to MongoDB with setup_type=None, which then
aggregated under "unknown" in Chiron's by-setup analysis.

Tier1/tier2 partials are 90%+ winners by design (always fire when TP hits),
so the "unknown" bucket showed strong positive expectancy and Chiron
proposed boosting it. But "unknown" is not a real setup — boosting it is a
no-op tautology.

Fix: enrich return dict with all relevant fields (setup_type, id, entry_price,
side, posterior, ta_score, hold_time_hours, opened_at, closed_at, fee_usd,
exit_price, amount_usd, pnl_pct). Now Chiron sees partials correctly
attributed to their parent setup_type and can make accurate proposals.
"""
from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest


def _make_pm():
    from src.position_manager import PositionManager

    pm = PositionManager.__new__(PositionManager)
    pm.execution = MagicMock()
    pm._positions = {}
    pm._positions_being_exited = set()
    pm._exit_failure_count = {}
    pm._closed_history = []
    pm._symbol_cooldowns = {}
    pm.symbol_cooldown_minutes = 30
    return pm


def _make_position(setup_type: str = "vwap_momentum_breakout", side: str = "long"):
    pos = SimpleNamespace()
    pos.id = "p1"
    pos.symbol = "BTC/USDT:USDT"
    pos.side = side
    pos.entry_price = 100.0
    pos.amount = 10.0
    pos.amount_usd = 1000.0
    pos.setup_type = setup_type
    pos.status = "open"
    pos.opened_at = time.time() - 3600  # 1h ago
    pos.realized_pnl_usd = 0.0
    pos.total_fees_usd = 0.0
    pos.posterior = 0.78
    pos.ta_score = 72.5
    pos.hold_time_hours = lambda: (time.time() - pos.opened_at) / 3600.0
    return pos


@pytest.mark.asyncio
async def test_partial_exit_dict_includes_setup_type():
    """tier1/tier2 partial exit dict MUST contain setup_type for Chiron."""
    pm = _make_pm()
    pos = _make_position(setup_type="vwap_momentum_breakout")

    pm.execution.exit_position = AsyncMock(
        return_value={"filled_amount": 2.0, "filled_price": 102.0, "fee_usd": 0.10}
    )

    result = await pm._execute_partial_exit(pos, 102.0, "tier1", 2.0)

    assert result is not None, "partial exit returned None"
    assert result["setup_type"] == "vwap_momentum_breakout", (
        f"setup_type missing or wrong: {result.get('setup_type')}"
    )
    assert result["type"] == "partial"
    assert result["close_reason"] == "tier1"


@pytest.mark.asyncio
async def test_partial_exit_dict_includes_all_required_fields():
    """All fields needed for trade-record save and Chiron analysis are present."""
    pm = _make_pm()
    pos = _make_position(setup_type="momentum")

    pm.execution.exit_position = AsyncMock(
        return_value={"filled_amount": 2.5, "filled_price": 105.0, "fee_usd": 0.13}
    )

    result = await pm._execute_partial_exit(pos, 105.0, "tier2", 2.5)

    required = {
        "id", "symbol", "side", "setup_type",
        "reason", "close_reason",
        "entry_price", "exit_price",
        "amount", "amount_usd",
        "pnl_usd", "pnl_pct",
        "hold_time_hours", "opened_at", "closed_at",
        "fee_usd",
    }
    missing = required - set(result.keys())
    assert not missing, f"Missing required fields: {missing}"

    # PnL math: long, exit 105 from entry 100, amount 2.5
    # pnl = (105 - 100) * 2.5 = 12.50
    assert abs(result["pnl_usd"] - 12.50) < 0.01
    # pnl_pct = (105-100)/100 * 100 = 5.0%
    assert abs(result["pnl_pct"] - 5.0) < 0.01
    assert result["exit_price"] == 105.0
    assert result["entry_price"] == 100.0


@pytest.mark.asyncio
async def test_partial_exit_short_pnl_calculation():
    """Short side: pnl_pct should be inverted."""
    pm = _make_pm()
    pos = _make_position(setup_type="vwap_momentum_breakout", side="short")

    # Short profits when price falls. Entry 100, exit 95.
    pm.execution.exit_position = AsyncMock(
        return_value={"filled_amount": 2.0, "filled_price": 95.0, "fee_usd": 0.10}
    )

    result = await pm._execute_partial_exit(pos, 95.0, "tier1", 2.0)

    # Short pnl: (entry - exit) * amount = (100 - 95) * 2 = 10
    assert abs(result["pnl_usd"] - 10.0) < 0.01
    # Short pnl_pct: -(exit-entry)/entry * 100 = -(-5)/100 * 100 = 5%
    assert abs(result["pnl_pct"] - 5.0) < 0.01
    assert result["side"] == "short"


@pytest.mark.asyncio
async def test_partial_exit_propagates_optional_fields():
    """posterior and ta_score are propagated when present on Position."""
    pm = _make_pm()
    pos = _make_position()

    pm.execution.exit_position = AsyncMock(
        return_value={"filled_amount": 2.0, "filled_price": 102.0, "fee_usd": 0.10}
    )

    result = await pm._execute_partial_exit(pos, 102.0, "tier1", 2.0)

    assert result["posterior"] == 0.78
    assert result["ta_score"] == 72.5


@pytest.mark.asyncio
async def test_partial_exit_handles_missing_optional_fields():
    """Position without posterior/ta_score still produces valid dict (None values)."""
    pm = _make_pm()
    pos = _make_position()
    # Strip optional fields
    del pos.posterior
    del pos.ta_score

    pm.execution.exit_position = AsyncMock(
        return_value={"filled_amount": 2.0, "filled_price": 102.0, "fee_usd": 0.10}
    )

    result = await pm._execute_partial_exit(pos, 102.0, "tier1", 2.0)

    assert result is not None
    assert result["posterior"] is None
    assert result["ta_score"] is None
    assert result["setup_type"] == "vwap_momentum_breakout"  # still present


@pytest.mark.asyncio
async def test_partial_exit_chiron_can_aggregate_correctly():
    """Verify multiple partials with same setup_type aggregate consistently for Chiron."""
    pm = _make_pm()

    pm.execution.exit_position = AsyncMock(
        return_value={"filled_amount": 1.0, "filled_price": 102.0, "fee_usd": 0.05}
    )

    results = []
    for _ in range(5):
        pos = _make_position(setup_type="vwap_momentum_breakout")
        result = await pm._execute_partial_exit(pos, 102.0, "tier1", 1.0)
        results.append(result)

    # All should report same setup_type (Chiron will bucket correctly)
    setup_types = {r["setup_type"] for r in results}
    assert setup_types == {"vwap_momentum_breakout"}, (
        f"Expected all partials to have same setup_type, got: {setup_types}"
    )
    # No "unknown" pollution
    assert None not in setup_types
    assert "unknown" not in setup_types
