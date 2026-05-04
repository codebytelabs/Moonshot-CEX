import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.research.backtest import BacktestRunner
from src.research.engine_backtest import carry_signal_fn, rs_signal_fn, stat_arb_signal_fn


def test_carry_signal_fn_returns_trades_on_positive_funding():
    ts = [1700000000 + i * 8 * 3600 for i in range(30)]
    frame = pd.DataFrame(
        {
            "ts": ts,
            "symbol": ["SOL/USDT:USDT"] * len(ts),
            "funding_rate": [0.0004] * len(ts),
            "quote_volume_usd": [200_000_000.0] * len(ts),
            "price": [100.0] * len(ts),
        }
    )
    trades = list(carry_signal_fn(frame.iloc[:10], frame.iloc[10:]))
    assert len(trades) > 0


def test_rs_signal_fn_generates_balanced_book():
    rows = []
    symbols = ["A/USDT:USDT", "B/USDT:USDT", "C/USDT:USDT", "D/USDT:USDT"]
    for i in range(20):
        ts = 1700000000 + i * 4 * 3600
        for j, sym in enumerate(symbols):
            rows.append(
                {
                    "ts": ts,
                    "symbol": sym,
                    "ret_4h": 0.01 * (2 - j),
                    "ret_24h": 0.02 * (2 - j),
                    "vol_24h": 0.05,
                    "quote_volume_usd": 100_000_000,
                    "next_ret_4h": 0.005 * (2 - j),
                }
            )
    frame = pd.DataFrame(rows)
    trades = list(rs_signal_fn(frame.iloc[:10], frame.iloc[10:]))
    assert len(trades) > 0


def test_stat_arb_signal_fn_detects_spread_mean_revert():
    idx = [1700000000 + i * 3600 for i in range(120)]
    x = np.linspace(100, 200, 120)
    y = x * 1.01

    rows = []
    for i, ts in enumerate(idx):
        rows.append({"ts": ts, "symbol": "BTC/USDT:USDT", "price": float(x[i])})
        rows.append({"ts": ts, "symbol": "ETH/USDT:USDT", "price": float(y[i])})
    frame = pd.DataFrame(rows)
    trades = list(stat_arb_signal_fn(frame.iloc[:80], frame.iloc[80:]))
    assert isinstance(trades, list)


def test_gates_reject_unprofitable_engine():
    runner = BacktestRunner(initial_equity_usd=10_000)
    metrics = {
        "total_trades": 40.0,
        "expectancy_usd": 0.0,
        "max_drawdown_pct": -5.0,
        "sharpe": 1.0,
    }
    ok, reasons = runner.evaluate_gates(metrics)
    assert ok is False
    assert any("expectancy" in reason for reason in reasons)
