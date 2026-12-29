#!/usr/bin/env python3
"""Reconcile equity vs trade PnL on VM4."""
from __future__ import annotations

import asyncio
import json
import os
import urllib.request
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv
from pymongo import MongoClient
import pandas as pd

load_dotenv(".env")
os.environ["EXCHANGE_MODE"] = "live"


def main() -> None:
    p = json.loads(urllib.request.urlopen("http://localhost:8080/api/portfolio", timeout=15).read())
    print("=== PORTFOLIO ===")
    print("equity:", p.get("equity"))
    print("peak_equity:", p.get("peak_equity"))
    print("total_pnl_usd:", p.get("total_pnl_usd"))
    print("day_pnl_usd:", p.get("day_pnl_usd"))
    print("open_count:", p.get("open_count"))
    opens = p.get("open_positions") or []
    print("open_positions:", len(opens))
    for pos in opens:
        print(
            " ",
            pos.get("symbol"),
            pos.get("side"),
            "entry=",
            pos.get("entry_price"),
            "upnl=",
            pos.get("pnl_usd", 0),
        )

    db = MongoClient("mongodb://localhost:27017")["apex_swarm"]
    live = list(db.trades.find({"exchange_mode": "live", "status": "closed"}))
    df = pd.DataFrame(live)
    print("\n=== LIVE CLOSED TRADES ===")
    print("count:", len(df))
    print("pnl_usd sum:", round(df["pnl_usd"].sum(), 2))
    if "total_fees_usd" in df.columns:
        print("fees sum:", round(df["total_fees_usd"].sum(), 2))

    restart = list(db.positions.find({"status": "closed_on_restart"}))
    print("\nclosed_on_restart:", len(restart))

    for pat in ["人生", "PAXG", "NIGHT", "MMT"]:
        hits = list(db.trades.find({"symbol": {"$regex": pat}, "exchange_mode": "live"}))
        if hits:
            print("\nSymbol pattern", pat, ":", len(hits))
            for t in hits:
                ca = t.get("closed_at") or 0
                ts = datetime.fromtimestamp(ca, tz=timezone.utc).strftime("%Y-%m-%d") if ca else "open"
                print(" ", ts, t.get("symbol"), "pnl=", t.get("pnl_usd"), t.get("close_reason"))


async def binance_income() -> None:
    from src.exchange_ccxt import FuturesExchangeConnector

    api_key = os.getenv("BINANCE_API_KEY")
    api_secret = os.getenv("BINANCE_API_SECRET")
    if not api_key:
        print("\nNo Binance API key")
        return
    client = FuturesExchangeConnector(name="binance", api_key=api_key, api_secret=api_secret)
    await client.initialize()
    bal = await client.exchange.fetch_balance()
    usdt = bal.get("USDT", {})
    print("\n=== BINANCE USDT ===")
    print("total:", round(float(usdt.get("total", 0)), 2))
    print("free:", round(float(usdt.get("free", 0)), 2))
    print("used:", round(float(usdt.get("used", 0)), 2))

    since = int((datetime.now() - timedelta(days=35)).timestamp() * 1000)
    for itype in ["REALIZED_PNL", "COMMISSION", "FUNDING_FEE"]:
        income = await client.exchange.fapiPrivateGetIncome(
            {"incomeType": itype, "startTime": since, "limit": 1000}
        )
        total = sum(float(i.get("income", 0)) for i in income)
        print(itype, "35d:", round(total, 2), "records:", len(income))
    await client.close()


if __name__ == "__main__":
    main()
    asyncio.run(binance_income())
