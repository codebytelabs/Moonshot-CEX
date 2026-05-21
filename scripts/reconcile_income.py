import asyncio
import os
import sys
from datetime import datetime, timedelta

# Add parent directory to path so we can import from src
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.database import get_db
from src.exchange_ccxt import FuturesExchangeConnector
from loguru import logger

async def run_reconciliation():
from dotenv import load_dotenv
load_dotenv()
    logger.info("Starting Binance Income Reconciliation")
    db = get_db()
    
    # 1. Init Exchange
    api_key = os.getenv("EXCHANGE_API_KEY")
    api_secret = os.getenv("EXCHANGE_API_SECRET")
    
    if not api_key or not api_secret:
        logger.error("Missing exchange credentials. Exiting.")
        return
        
    exchange = FuturesExchangeConnector(
        name="binance",
        api_key=api_key,
        api_secret=api_secret,
        futures_url=os.getenv("EXCHANGE_URL", "https://fapi.binance.com")
    )
    
    # We want to check trades that were closed in the last 24h
    cutoff = datetime.utcnow() - timedelta(days=2)
    cutoff_ts = int(cutoff.timestamp())
    
    # Find all trades in DB that are closed and closed > cutoff
    trades = await db.trades.find({
        "status": "closed",
        "exit_time": {"$gte": cutoff_ts}
    }).to_list(length=1000)
    
    if not trades:
        logger.info("No recent trades to reconcile.")
        await exchange.close()
        return
        
    logger.info(f"Found {len(trades)} recent trades. Fetching Binance income...")
    
    # Fetch income from Binance for last 2 days
    # GET /fapi/v1/income returns REALIZED_PNL, COMMISSION, FUNDING_FEE
    try:
        # ccxt exposes implicitly mapped endpoints
        # fapiPrivateGetIncome
        startTime = int(cutoff_ts * 1000)
        income_history = await exchange.exchange.fapiPrivateGetIncome({"startTime": startTime, "limit": 1000})
    except Exception as e:
        logger.error(f"Failed to fetch income from Binance: {e}")
        await exchange.close()
        return

    # Group income by symbol
    # Unfortunately Binance income does not easily map to specific open/close trade IDs
    # But it does give REALIZED_PNL and COMMISSION per symbol per time.
    # Since our trades hold for short times, we can just look up the trade's timeframe.
    
    logger.info(f"Fetched {len(income_history)} income records from Binance.")
    
    for trade in trades:
        sym = trade.get("symbol", "").replace("/", "")
        if ":" in sym:
            sym = sym.split(":")[0]  # BTC/USDT:USDT -> BTCUSDT
            
        trade_id = trade["_id"]
        entry_ts = trade.get("entry_time", 0) * 1000
        exit_ts = trade.get("exit_time", 0) * 1000
        
        # Add a 10s buffer
        t_start = entry_ts - 10000
        t_end = exit_ts + 10000
        
        realized_pnl = 0.0
        commission = 0.0
        funding = 0.0
        
        for record in income_history:
            if record["symbol"] == sym and t_start <= int(record["time"]) <= t_end:
                val = float(record["income"])
                itype = record["incomeType"]
                if itype == "REALIZED_PNL":
                    realized_pnl += val
                elif itype == "COMMISSION":
                    commission += abs(val) # Commissions are negative in income
                elif itype == "FUNDING_FEE":
                    funding += abs(val)
                    
        # Compare with DB
        db_pnl = trade.get("realized_pnl_usd", 0.0)
        db_fee = trade.get("fee_usd", 0.0)
        
        if abs(db_pnl - realized_pnl) > 0.05 or abs(db_fee - commission) > 0.05:
            logger.info(f"Mismatch Trade {sym} {trade_id}:")
            logger.info(f"  DB: PnL={db_pnl:.4f}, Fee={db_fee:.4f}")
            logger.info(f"  BINANCE: PnL={realized_pnl:.4f}, Fee={commission:.4f}")
            
            # Update DB to match Binance exactly
            await db.trades.update_one(
                {"_id": trade_id},
                {"$set": {
                    "realized_pnl_usd_reconciled": realized_pnl,
                    "fee_usd_reconciled": commission,
                    "funding_fee_reconciled": funding,
                    "reconciled": True
                }}
            )
            logger.info(f"  -> Updated DB with reconciled values.")

    await exchange.close()
    logger.info("Reconciliation complete.")

if __name__ == "__main__":
    asyncio.run(run_reconciliation())
