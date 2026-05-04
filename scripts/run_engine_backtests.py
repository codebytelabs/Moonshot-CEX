from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.research.backtest import BacktestRunner
from src.research.engine_backtest import carry_signal_fn, rs_signal_fn, stat_arb_signal_fn
from src.research.warehouse import Warehouse


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run engine backtests from warehouse data")
    parser.add_argument("--days", type=int, default=730)
    parser.add_argument("--equity", type=float, default=10_000)
    return parser.parse_args()


def _build_carry_frame(wh: Warehouse, symbols: list[str], start_ts: int) -> pd.DataFrame:
    rows: list[dict] = []
    for symbol in symbols:
        funding = wh.read_funding(symbol, start_ts=start_ts)
        if funding.empty:
            continue
        ohlcv = wh.read_ohlcv(symbol, start_ts=start_ts)
        if ohlcv.empty:
            continue
        ohlcv_map = dict(zip(ohlcv["ts"].astype(int), ohlcv["close"].astype(float)))
        for _, row in funding.iterrows():
            ts = int(row["ts"])
            rows.append(
                {
                    "ts": ts,
                    "symbol": symbol,
                    "funding_rate": float(row["funding_rate"]),
                    "quote_volume_usd": 100_000_000.0,
                    "price": float(ohlcv_map.get(ts, ohlcv["close"].iloc[-1])),
                }
            )
    return pd.DataFrame(rows).sort_values(["ts", "symbol"]).reset_index(drop=True)


def _build_rs_frame(wh: Warehouse, symbols: list[str], start_ts: int) -> pd.DataFrame:
    rows: list[dict] = []
    for symbol in symbols:
        ohlcv = wh.read_ohlcv(symbol, start_ts=start_ts)
        if ohlcv.empty or len(ohlcv) < 32:
            continue
        close = ohlcv["close"].astype(float)
        ret_4h = close.pct_change(4)
        ret_24h = close.pct_change(24)
        vol_24h = close.pct_change().rolling(24).std()
        next_ret_4h = close.shift(-4) / close - 1.0
        frame = pd.DataFrame(
            {
                "ts": ohlcv["ts"].astype(int),
                "symbol": symbol,
                "ret_4h": ret_4h,
                "ret_24h": ret_24h,
                "vol_24h": vol_24h,
                "quote_volume_usd": 100_000_000.0,
                "next_ret_4h": next_ret_4h,
            }
        ).dropna()
        rows.extend(frame.to_dict("records"))
    if not rows:
        return pd.DataFrame(columns=["ts", "symbol", "ret_4h", "ret_24h", "vol_24h", "quote_volume_usd", "next_ret_4h"])
    return pd.DataFrame(rows).sort_values(["ts", "symbol"]).reset_index(drop=True)


def _build_stat_arb_frame(wh: Warehouse, symbols: list[str], start_ts: int) -> pd.DataFrame:
    rows: list[dict] = []
    for symbol in symbols:
        ohlcv = wh.read_ohlcv(symbol, start_ts=start_ts)
        if ohlcv.empty:
            continue
        for _, row in ohlcv.iterrows():
            rows.append({"ts": int(row["ts"]), "symbol": symbol, "price": float(row["close"])})
    if not rows:
        return pd.DataFrame(columns=["ts", "symbol", "price"])
    return pd.DataFrame(rows).sort_values(["ts", "symbol"]).reset_index(drop=True)


def _render_report(results: dict, output_path: Path) -> None:
    lines = ["# Engine Backtest Report", ""]
    for name, payload in results.items():
        result = payload["result"]
        lines.append(f"## {name}")
        lines.append("")
        lines.append(f"- Passed gates: {'YES' if result.passed else 'NO'}")
        lines.append(f"- Failure reasons: {', '.join(result.failure_reasons) if result.failure_reasons else 'none'}")
        lines.append(f"- Metrics: `{json.dumps(result.metrics, default=float)}`")
        lines.append("- Stress:")
        for key, stress in payload["stress"].items():
            lines.append(f"  - `{key}`: `{json.dumps(stress.metrics, default=float)}`")
        lines.append("")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    args = parse_args()
    wh = Warehouse(Path("data/historical"))
    symbols = wh.list_symbols("ohlcv")[:30]
    if not symbols:
        raise SystemExit("No warehouse symbols found. Run refresh_warehouse first.")

    end_ts = int(pd.Timestamp.utcnow().timestamp())
    start_ts = end_ts - int(args.days) * 24 * 3600

    carry_frame = _build_carry_frame(wh, symbols, start_ts=start_ts)
    rs_frame = _build_rs_frame(wh, symbols, start_ts=start_ts)
    stat_frame = _build_stat_arb_frame(wh, symbols, start_ts=start_ts)

    runner = BacktestRunner(initial_equity_usd=float(args.equity))

    carry_result = runner.walk_forward(carry_frame, carry_signal_fn, train_size=30, test_size=7, name="carry")
    rs_result = runner.walk_forward(rs_frame, rs_signal_fn, train_size=90, test_size=14, name="relative_strength")

    # Stat-arb is long-format with multiple symbols per timestamp, so scale the
    # walk-forward window by symbol cardinality to get ~240h train + 168h test.
    stat_unique_ts = stat_frame["ts"].nunique() if not stat_frame.empty else 0
    stat_syms = (stat_frame["symbol"].nunique() or 1) if not stat_frame.empty else 1
    stat_train_hours = 240  # ~10d spread model window
    stat_test_hours = 168   # ~7d test window
    stat_train_rows = stat_train_hours * stat_syms
    stat_test_rows = stat_test_hours * stat_syms
    stat_result = runner.walk_forward(
        stat_frame,
        stat_arb_signal_fn,
        train_size=stat_train_rows,
        test_size=stat_test_rows,
        name="stat_arb",
    )

    results = {
        "carry": {"result": carry_result, "stress": runner.stress_costs("carry", carry_result.trades, multipliers=(1.5, 2.0))},
        "relative_strength": {"result": rs_result, "stress": runner.stress_costs("relative_strength", rs_result.trades, multipliers=(1.5, 2.0))},
        "stat_arb": {"result": stat_result, "stress": runner.stress_costs("stat_arb", stat_result.trades, multipliers=(1.5, 2.0))},
    }

    report_path = Path("reports/backtest_report.md")
    _render_report(results, report_path)
    print(json.dumps({name: payload["result"].metrics for name, payload in results.items()}, indent=2, default=float))
    print(f"Wrote report: {report_path}")


if __name__ == "__main__":
    main()
