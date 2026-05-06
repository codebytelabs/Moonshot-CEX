"""Regression tests for v8.2.3 profit-lock time_exit logic.

Bug being fixed: time_exit_max was force-closing ALL positions at 2× time limit
regardless of P&L. Live 2026-05-06 data showed 11 profitable positions
(PAXG +$42, ERA +$17, BCH +$15, MORPHO +$93, etc.) killed at the 5h mark,
capping wins at $9 avg vs losses at $29 avg (Profit Factor 0.80).

DEGEN — accidentally held >24h via zombie state — proved momentum breakouts
compound past 5h when given runway.

Fix: Only force-close at 2× if pnl_pct < +1.0%. Profitable positions are
exempt until the absolute 4× hard cap. Stop-loss and trailing-stop still
always apply, so winners are never fully unprotected.

These tests verify the boundary conditions of the new logic.
"""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest


def _make_pm(time_exit_hours: float = 4.0):
    """Build a minimal PositionManager with mocked execution."""
    from src.position_manager import PositionManager

    pm = PositionManager.__new__(PositionManager)
    pm.execution = MagicMock()
    pm._positions = {}
    pm._positions_being_exited = set()
    pm._exit_failure_count = {}
    pm._closed_history = []
    pm._symbol_cooldowns = {}
    pm._symbol_entry_times = {}
    pm.time_exit_hours = time_exit_hours
    pm.trailing_activate_pct = 0.8
    pm.trailing_distance_pct = 0.7
    pm.tier1_exit_pct = 0.20
    pm.tier2_exit_pct = 0.25
    pm.symbol_cooldown_minutes = 30
    pm.pyramid_enabled = False
    pm.pyramid_max_adds = 0
    pm.pyramid_min_r = 1.5
    pm.stop_loss_pct = -3.0
    pm._cancel_exchange_sl = AsyncMock()
    pm._update_exchange_sl = AsyncMock()
    return pm


def _make_position(
    symbol: str = "TEST/USDT:USDT",
    entry_price: float = 100.0,
    current_pnl_pct: float = 0.0,
    hold_hours: float = 5.0,
    side: str = "long",
    setup_type: str = "vwap_momentum_breakout",
):
    """Build a minimal Position with the relevant attrs the tick uses."""
    pos = SimpleNamespace()
    pos.id = "p1"
    pos.symbol = symbol
    pos.side = side
    pos.entry_price = entry_price
    pos.amount = 10.0
    pos.amount_usd = 1000.0
    pos.setup_type = setup_type
    pos.status = "open"
    pos.opened_at = time.time() - hold_hours * 3600
    # current_price implied by current_pnl_pct
    pos.current_price = entry_price * (1 + current_pnl_pct / 100.0)
    pos.highest_price = max(entry_price, pos.current_price)
    pos.lowest_price = min(entry_price, pos.current_price)
    pos.stop_loss = entry_price * 0.97  # -3% sl, far from current
    pos.take_profit_1 = entry_price * 1.10  # far away
    pos.take_profit_2 = entry_price * 1.20
    pos.trailing_stop = None
    pos.tier1_done = False
    pos.tier2_done = False
    pos.pyramid_count = 0
    pos.realized_pnl_usd = 0.0
    pos.total_fees_usd = 0.0
    pos.strategy_exit_params = {}

    pos.hold_time_hours = lambda: (time.time() - pos.opened_at) / 3600.0
    pos.current_pnl_pct = lambda p: ((p - pos.entry_price) / pos.entry_price * 100.0) * (
        -1 if pos.side == "short" else 1
    )
    pos.current_r_multiple = lambda p: 0.0
    pos.unrealized_pnl_usd = lambda p: (p - pos.entry_price) * pos.amount
    pos.to_dict = lambda: {"id": pos.id, "symbol": pos.symbol}
    return pos


@pytest.mark.asyncio
async def test_profitable_position_at_5h_NOT_killed_by_time_exit():
    """Position at +2% pnl, 5h hold (>2× of 4h base) must NOT trigger time_exit.

    Profit-lock should let it run. Trailing stop will protect it.
    """
    pm = _make_pm(time_exit_hours=4.0)
    pos = _make_position(current_pnl_pct=2.0, hold_hours=5.0)
    pm.execution.get_current_price = AsyncMock(return_value=pos.current_price)

    # No exit should fire. Captured by ensuring _execute_exit was NOT called
    # with a time_exit reason.
    exits_called = []

    async def capture_exit(pos_, price_, reason_, amount_):
        exits_called.append(reason_)
        return {"reason": reason_}

    pm._execute_exit = capture_exit
    pm._execute_partial_exit = AsyncMock(return_value=None)
    pm.pyramid_add = AsyncMock()

    await pm._tick_position(pos, regime_params=None)

    assert "time_exit_max" not in exits_called, (
        f"Profitable position at +2%/5h should NOT be force-closed. "
        f"Got exits: {exits_called}"
    )
    assert "time_exit_hard_cap" not in exits_called


@pytest.mark.asyncio
async def test_flat_position_at_5h_KILLED_by_time_exit():
    """Position at +0.5% pnl (below +1% threshold), 5h hold MUST trigger time_exit_max."""
    pm = _make_pm(time_exit_hours=4.0)
    pos = _make_position(current_pnl_pct=0.5, hold_hours=8.5)  # 8.5h >= 4*2
    pm.execution.get_current_price = AsyncMock(return_value=pos.current_price)

    exits_called = []

    async def capture_exit(pos_, price_, reason_, amount_):
        exits_called.append(reason_)
        return {"reason": reason_}

    pm._execute_exit = capture_exit
    pm._execute_partial_exit = AsyncMock(return_value=None)
    pm.pyramid_add = AsyncMock()

    await pm._tick_position(pos, regime_params=None)

    assert "time_exit_max" in exits_called, (
        f"Flat position at +0.5%/8.5h should be force-closed by time_exit_max. "
        f"Got exits: {exits_called}"
    )


@pytest.mark.asyncio
async def test_profitable_position_at_16h_KILLED_by_hard_cap():
    """Position profitable but at 16h (>= 4× base) MUST trigger time_exit_hard_cap.

    Even winners need a hard ceiling to prevent true zombie positions.
    """
    pm = _make_pm(time_exit_hours=4.0)
    pos = _make_position(current_pnl_pct=5.0, hold_hours=17.0)  # 17h >= 4*4
    pm.execution.get_current_price = AsyncMock(return_value=pos.current_price)

    exits_called = []

    async def capture_exit(pos_, price_, reason_, amount_):
        exits_called.append(reason_)
        return {"reason": reason_}

    pm._execute_exit = capture_exit
    pm._execute_partial_exit = AsyncMock(return_value=None)
    pm.pyramid_add = AsyncMock()

    await pm._tick_position(pos, regime_params=None)

    assert "time_exit_hard_cap" in exits_called, (
        f"Profitable position at +5%/17h should hit hard_cap (4×). "
        f"Got exits: {exits_called}"
    )


@pytest.mark.asyncio
async def test_losing_position_at_5h_killed_immediately():
    """Position at -1% pnl, 5h hold (>2×) MUST trigger time_exit_max regardless of profit-lock."""
    pm = _make_pm(time_exit_hours=4.0)
    pos = _make_position(current_pnl_pct=-1.0, hold_hours=8.5)
    pm.execution.get_current_price = AsyncMock(return_value=pos.current_price)

    exits_called = []

    async def capture_exit(pos_, price_, reason_, amount_):
        exits_called.append(reason_)
        return {"reason": reason_}

    pm._execute_exit = capture_exit
    pm._execute_partial_exit = AsyncMock(return_value=None)
    pm.pyramid_add = AsyncMock()

    await pm._tick_position(pos, regime_params=None)

    assert "time_exit_max" in exits_called, (
        f"Losing position at -1%/8.5h MUST be force-closed. Got exits: {exits_called}"
    )


@pytest.mark.asyncio
async def test_profitable_position_just_under_4x_NOT_killed():
    """Boundary: profitable position at exactly 15h (< 4× of 4h = 16h) should still run."""
    pm = _make_pm(time_exit_hours=4.0)
    pos = _make_position(current_pnl_pct=3.0, hold_hours=15.0)
    pm.execution.get_current_price = AsyncMock(return_value=pos.current_price)

    exits_called = []

    async def capture_exit(pos_, price_, reason_, amount_):
        exits_called.append(reason_)
        return {"reason": reason_}

    pm._execute_exit = capture_exit
    pm._execute_partial_exit = AsyncMock(return_value=None)
    pm.pyramid_add = AsyncMock()

    await pm._tick_position(pos, regime_params=None)

    assert "time_exit_max" not in exits_called
    assert "time_exit_hard_cap" not in exits_called, (
        f"Profitable position at +3%/15h (< 4× cap) should still run. "
        f"Got exits: {exits_called}"
    )


@pytest.mark.asyncio
async def test_short_profitable_position_protected():
    """Short side: profitable short at +2% (price went down), 5h hold should NOT exit."""
    pm = _make_pm(time_exit_hours=4.0)
    pos = _make_position(current_pnl_pct=2.0, hold_hours=5.0, side="short")
    pm.execution.get_current_price = AsyncMock(return_value=pos.current_price)

    exits_called = []

    async def capture_exit(pos_, price_, reason_, amount_):
        exits_called.append(reason_)
        return {"reason": reason_}

    pm._execute_exit = capture_exit
    pm._execute_partial_exit = AsyncMock(return_value=None)
    pm.pyramid_add = AsyncMock()

    await pm._tick_position(pos, regime_params=None)

    assert "time_exit_max" not in exits_called
    assert "time_exit_hard_cap" not in exits_called
