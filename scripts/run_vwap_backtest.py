#!/usr/bin/env python3
"""
Fetch 6 months of Binance 1h OHLCV data and run VWAP momentum backtest.

Usage:
  python scripts/run_vwap_backtest.py --fetch-only     # Download data
  python scripts/run_vwap_backtest.py --backtest       # Run on existing data
  python scripts/run_vwap_backtest.py                  # Fetch + backtest
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.research.backtest import BacktestRunner, BacktestResult
from src.research.engine_backtest import vwap_momentum_signal_fn


def fetch_ohlcv(exchange, symbol: str, timeframe: str = "1h", months: int = 6) -> pd.DataFrame | None:
    """Fetch OHLCV from Binance via CCXT."""
    since = int((datetime.now() - timedelta(days=30 * months)).timestamp() * 1000)
    all_candles = []
    limit = 1000  # Max per request

    print(f"  Fetching {symbol} {timeframe} ({months}mo)...", end="", flush=True)

    while True:
        try:
            candles = exchange.fetch_ohlcv(symbol, timeframe, since=since, limit=limit)
            if not candles:
                break
            all_candles.extend(candles)
            since = candles[-1][0] + 1  # Next batch starts after last
            if len(candles) < limit:
                break
            time.sleep(0.5)  # Rate limit
            print(".", end="", flush=True)
        except Exception as e:
            print(f"\n  Error: {e}")
            break

    if not all_candles:
        return None

    df = pd.DataFrame(all_candles, columns=["ts", "open", "high", "low", "close", "volume"])
    df["ts"] = df["ts"] // 1000  # ms to s
    df["symbol"] = symbol
    print(f" {len(df)} candles")
    return df


def save_to_parquet(df: pd.DataFrame, path: str) -> None:
    """Save DataFrame to parquet."""
    df.to_parquet(path, index=False)


def load_from_parquet(path: str) -> pd.DataFrame | None:
    """Load DataFrame from parquet if exists."""
    if not os.path.exists(path):
        return None
    return pd.read_parquet(path)


def run_backtest(df: pd.DataFrame, name: str = "vwap_momentum") -> BacktestResult:
    """Run walk-forward backtest: train 4mo, test 2mo."""
    runner = BacktestRunner(initial_equity_usd=10_000.0)

    # Sort by timestamp
    df = df.sort_values("ts").reset_index(drop=True)

    # Walk-forward: train 4 months, test 2 months
    # On 1h data: ~2880 bars = 4 months, ~1440 bars = 2 months
    train_bars = 2880
    test_bars = 1440

    result = runner.walk_forward(df, vwap_momentum_signal_fn, train_bars, test_bars, name)
    return result


def print_results(result: BacktestResult) -> None:
    """Pretty print backtest results."""
    m = result.metrics
    print(f"\n{'='*60}")
    print(f"BACKTEST RESULTS: {result.name}")
    print(f"{'='*60}")
    print(f"Total trades:       {int(m['total_trades'])}")
    print(f"Win rate:           {m['win_rate']*100:.1f}%")
    print(f"Total PnL:          ${m['total_pnl_usd']:+.2f}")
    print(f"Return:             {m['return_pct']:+.2f}%")
    print(f"Max drawdown:       {m['max_drawdown_pct']:+.2f}%")
    print(f"Sharpe ratio:       {m['sharpe']:.2f}")
    print(f"Calmar ratio:       {m['calmar']:.2f}")
    print(f"Avg win:            ${m['avg_win_usd']:+.2f}")
    print(f"Avg loss:           ${m['avg_loss_usd']:+.2f}")
    print(f"Expectancy:         ${m['expectancy_usd']:+.2f}")
    print(f"Cost total:         ${m['cost_usd']:+.2f}")
    print(f"{'='*60}")

    # Walk-forward gate check
    print(f"\nWalk-Forward Gates:")
    if result.passed:
        print("  ✅ PASSED all gates")
    else:
        for reason in result.failure_reasons:
            print(f"  ❌ {reason}")

    # Sharpe gate (our threshold: > 1.0)
    if m["sharpe"] >= 1.0:
        print(f"  ✅ Sharpe {m['sharpe']:.2f} >= 1.0")
    else:
        print(f"  ⚠️  Sharpe {m['sharpe']:.2f} < 1.0 (below target)")

    # Win rate gate (> 50% for momentum)
    if m["win_rate"] >= 0.50:
        print(f"  ✅ Win rate {m['win_rate']*100:.1f}% >= 50%")
    else:
        print(f"  ⚠️  Win rate {m['win_rate']*100:.1f}% < 50%")


def main() -> int:
    parser = argparse.ArgumentParser(description="VWAP Momentum Backtest")
    parser.add_argument("--symbols", default="BTC/USDT,ETH/USDT,SOL/USDT", help="Comma-separated symbols")
    parser.add_argument("--months", type=int, default=6, help="Months of data to fetch")
    parser.add_argument("--fetch-only", action="store_true", help="Only fetch data, don't backtest")
    parser.add_argument("--backtest-only", action="store_true", help="Only backtest existing data")
    parser.add_argument("--data-dir", default="/home/ubuntu/moonshot-cex/data/warehouse/ohlcv", help="Data directory")
    args = parser.parse_args()

    os.makedirs(args.data_dir, exist_ok=True)

    symbols = [s.strip() for s in args.symbols.split(",")]

    if not args.backtest_only:
        # Fetch data
        print(f"Fetching {args.months} months of 1h data from Binance...")
        try:
            import ccxt
            exchange = ccxt.binance()
        except ImportError:
            print("ERROR: ccxt not installed. pip install ccxt")
            return 1

        for symbol in symbols:
            path = os.path.join(args.data_dir, f"{symbol.replace('/', '_')}_1h.parquet")
            if os.path.exists(path):
                print(f"  {symbol}: already exists at {path}")
                continue

            df = fetch_ohlcv(exchange, symbol, "1h", args.months)
            if df is not None and len(df) > 100:
                save_to_parquet(df, path)
                print(f"  Saved {len(df)} rows to {path}")
            else:
                print(f"  Failed to fetch {symbol}")

        if args.fetch_only:
            return 0

    # Load and combine data
    print(f"\nLoading data from {args.data_dir}...")
    all_dfs = []
    for symbol in symbols:
        path = os.path.join(args.data_dir, f"{symbol.replace('/', '_')}_1h.parquet")
        df = load_from_parquet(path)
        if df is not None:
            all_dfs.append(df)
            print(f"  Loaded {symbol}: {len(df)} rows")
        else:
            print(f"  Missing data for {symbol}")

    if not all_dfs:
        print("ERROR: No data available. Run with --fetch-only first.")
        return 1

    combined = pd.concat(all_dfs, ignore_index=True)
    print(f"\nCombined dataset: {len(combined)} rows across {len(all_dfs)} symbols")

    # Run backtest
    print("\nRunning VWAP momentum backtest...")
    result = run_backtest(combined)
    print_results(result)

    # Exit code based on gates
    return 0 if result.passed else 1


if __name__ == "__main__":
    sys.exit(main())
