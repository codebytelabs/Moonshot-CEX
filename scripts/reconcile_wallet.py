#!/usr/bin/env python3
"""Read-only wallet vs trades reconciliation for Binance futures live accounts.

Compares:
  - Binance USDT wallet balance (total / free / used)
  - Sum of REALIZED_PNL + COMMISSION + FUNDING_FEE income (lookback window)
  - MongoDB apex_swarm.trades closed pnl_usd sum (exchange_mode=live)

Does NOT modify any data.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv
from pymongo import MongoClient

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

load_dotenv(os.path.join(ROOT, ".env"))


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Reconcile Binance futures wallet vs DB trades")
    p.add_argument("--days", type=int, default=35, help="Income lookback days")
    p.add_argument("--mongo-url", default=os.getenv("MONGO_URL", "mongodb://localhost:27017"))
    p.add_argument("--db-name", default=os.getenv("DB_NAME", "apex_swarm"))
    p.add_argument("--exchange-mode", default=os.getenv("EXCHANGE_MODE", "live"))
    return p.parse_args()


def _db_trade_summary(db_name: str, mongo_url: str, exchange_mode: str) -> dict:
    db = MongoClient(mongo_url)[db_name]
    filt = {"exchange_mode": exchange_mode, "status": "closed", "pnl_usd": {"$exists": True}}
    trades = list(
        db.trades.find(
            filt,
            {"_id": 0, "pnl_usd": 1, "total_fees_usd": 1, "close_reason": 1, "saved_at": 1},
        )
    )
    pnl_sum = sum(float(t.get("pnl_usd") or 0) for t in trades)
    fees_sum = sum(float(t.get("total_fees_usd") or 0) for t in trades)
    exchange_closed = sum(
        1 for t in trades if "exchange_closed" in str(t.get("close_reason", ""))
    )
    ghost = sum(1 for t in trades if "ghost" in str(t.get("close_reason", "")).lower())
    restart = db.positions.count_documents({"status": "closed_on_restart"})
    return {
        "trade_count": len(trades),
        "pnl_usd_sum": round(pnl_sum, 2),
        "fees_usd_sum": round(fees_sum, 2),
        "exchange_closed_count": exchange_closed,
        "ghost_close_count": ghost,
        "closed_on_restart_positions": restart,
    }


async def _binance_summary(days: int) -> dict:
    from src.exchange_ccxt import FuturesExchangeConnector

    api_key = os.getenv("BINANCE_API_KEY")
    api_secret = os.getenv("BINANCE_API_SECRET")
    if not api_key or not api_secret:
        return {"error": "BINANCE_API_KEY / BINANCE_API_SECRET not set"}

    client = FuturesExchangeConnector(
        name="binance", api_key=api_key, api_secret=api_secret
    )
    await client.initialize()
    try:
        bal = await client.exchange.fetch_balance()
        usdt = bal.get("USDT", {})
        wallet = {
            "total": round(float(usdt.get("total", 0) or 0), 2),
            "free": round(float(usdt.get("free", 0) or 0), 2),
            "used": round(float(usdt.get("used", 0) or 0), 2),
        }
        since = int((datetime.now(timezone.utc) - timedelta(days=days)).timestamp() * 1000)
        income: dict[str, float] = {}
        records: dict[str, int] = {}
        for itype in ("REALIZED_PNL", "COMMISSION", "FUNDING_FEE"):
            rows = await client.exchange.fapiPrivateGetIncome(
                {"incomeType": itype, "startTime": since, "limit": 1000}
            )
            income[itype] = round(sum(float(r.get("income", 0) or 0) for r in rows), 2)
            records[itype] = len(rows)
        income["NET"] = round(sum(income.values()), 2)
        return {"wallet_usdt": wallet, "income": income, "income_records": records, "days": days}
    finally:
        await client.close()


def main() -> None:
    args = _parse_args()
    print("=== Moonshot Wallet Reconciliation (read-only) ===")
    print(f"DB: {args.db_name} @ {args.mongo_url}")
    print(f"exchange_mode filter: {args.exchange_mode}\n")

    db_stats = _db_trade_summary(args.db_name, args.mongo_url, args.exchange_mode)
    print("--- MongoDB trades (closed) ---")
    for k, v in db_stats.items():
        print(f"  {k}: {v}")

    binance = asyncio.run(_binance_summary(args.days))
    print(f"\n--- Binance futures ({args.days}d income) ---")
    if "error" in binance:
        print(f"  {binance['error']}")
        return
    w = binance["wallet_usdt"]
    print(f"  wallet total: ${w['total']:.2f}  free: ${w['free']:.2f}  used: ${w['used']:.2f}")
    for k in ("REALIZED_PNL", "COMMISSION", "FUNDING_FEE", "NET"):
        print(f"  {k}: ${binance['income'][k]:+.2f} ({binance['income_records'].get(k, 0)} rows)")

    gap = round(binance["income"]["REALIZED_PNL"] - db_stats["pnl_usd_sum"], 2)
    print("\n--- Gap analysis ---")
    print(f"  Binance REALIZED_PNL − DB pnl_usd sum = ${gap:+.2f}")
    print(
        "  Note: gap includes untracked exchange closes, partial fills, manual trades, "
        "and fee timing. Re-run after v9.11 orphan-sweep / exchange-closed fixes."
    )


if __name__ == "__main__":
    main()
