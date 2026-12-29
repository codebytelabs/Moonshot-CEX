"""v9.19 — Profitability pack: TradFi filter, RS SL, cooldown, correlation hot bump."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.config import Settings
from src.position_manager import Position, PositionManager
from src.risk_manager import RiskManager
from src.tradfi_filter import is_tradfi_blocked_symbol


def test_tradfi_blocklist_includes_sndk_tsm_nvda():
    cfg = Settings(
        TRADFI_SYMBOL_BLOCKLIST=(
            "LITE,TSLA,ORCL,TSM,NFLX,COIN,MSTR,SNDK,NVDA,MSFT,AAPL,AMZN,META,GOOG"
        )
    )
    assert is_tradfi_blocked_symbol("SNDK/USDT:USDT", cfg)
    assert is_tradfi_blocked_symbol("TSM/USDT:USDT", cfg)
    assert is_tradfi_blocked_symbol("NVDA/USDT:USDT", cfg)
    assert not is_tradfi_blocked_symbol("EVAA/USDT:USDT", cfg)


def test_correlation_guard_bull_hot_breadth_allows_fifth():
    rm = RiskManager(
        max_positions=6,
        correlation_guard_max_alts_bull=4,
        correlation_guard_max_alts_bull_hot=5,
        correlation_guard_bull_hot_breadth_pct=50.0,
    )
    open_syms = {
        "A/USDT:USDT",
        "B/USDT:USDT",
        "C/USDT:USDT",
        "D/USDT:USDT",
    }
    allowed_cold, _ = rm.can_open_position(
        current_equity=1000.0,
        open_count=4,
        current_exposure_usd=200.0,
        symbol="E/USDT:USDT",
        open_symbols=open_syms,
        regime_max_positions=6,
        regime="bull",
        breadth_pct_up5=40.0,
    )
    assert allowed_cold is False

    allowed_hot, reason = rm.can_open_position(
        current_equity=1000.0,
        open_count=4,
        current_exposure_usd=200.0,
        symbol="E/USDT:USDT",
        open_symbols=open_syms,
        regime_max_positions=6,
        regime="bull",
        breadth_pct_up5=55.0,
    )
    assert allowed_hot is True, reason


def test_correlation_guard_hot_blocks_sixth():
    rm = RiskManager(
        max_positions=6,
        correlation_guard_max_alts_bull=4,
        correlation_guard_max_alts_bull_hot=5,
        correlation_guard_bull_hot_breadth_pct=50.0,
    )
    open_syms = {f"{c}/USDT:USDT" for c in "ABCDE"}
    allowed, reason = rm.can_open_position(
        current_equity=1000.0,
        open_count=5,
        current_exposure_usd=250.0,
        symbol="F/USDT:USDT",
        open_symbols=open_syms,
        regime_max_positions=6,
        regime="bull",
        breadth_pct_up5=60.0,
    )
    assert allowed is False
    assert "correlation_guard" in reason


def test_rs_continuation_sl_cap_uses_config():
    cfg = Settings(RS_CONTINUATION_MIN_STOP_LOSS_PCT=-2.5)
    sl_pct = -3.0
    _min_sl = float(cfg.rs_continuation_min_stop_loss_pct)
    if sl_pct < _min_sl:
        sl_pct = _min_sl
    assert sl_pct == -2.5


def test_rs_continuation_bull_cooldown_short_on_soft_loss():
    pm = PositionManager(execution=object())
    pm._active_regime = "bull"
    pm._breadth_pct_up5 = 55.0
    pm.symbol_cooldown_stop_minutes = 45.0

    pos = Position(
        symbol="LEAD/USDT:USDT",
        entry_price=1.0,
        amount=10.0,
        amount_usd=10.0,
        stop_loss=0.98,
        take_profit_1=1.04,
        take_profit_2=1.08,
        setup_type="rs_continuation",
    )
    mins = pm._resolve_cooldown_minutes(pos, "stop_loss", -1.0)
    assert mins == 20.0


def test_rs_continuation_bull_cooldown_full_stop_stays_long():
    pm = PositionManager(execution=object())
    pm._active_regime = "bull"
    pm._breadth_pct_up5 = 55.0
    pm.symbol_cooldown_stop_minutes = 45.0

    pos = Position(
        symbol="LEAD/USDT:USDT",
        entry_price=1.0,
        amount=10.0,
        amount_usd=10.0,
        stop_loss=0.975,
        take_profit_1=1.04,
        take_profit_2=1.08,
        setup_type="rs_continuation",
    )
    mins = pm._resolve_cooldown_minutes(pos, "stop_loss", -2.6)
    assert mins == 45.0
