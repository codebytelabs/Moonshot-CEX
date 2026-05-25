"""
LiveFundingCarryEngine — delta-neutral carry during bear/choppy regimes.
Collects funding payments from perp futures every 8h.
"""
import asyncio
import logging
from dataclasses import dataclass
from typing import Optional
import aiohttp
from .carry_position import CarryPosition

logger = logging.getLogger(__name__)

BINANCE_FAPI = "https://fapi.binance.com/fapi/v1"

@dataclass
class CarryOpportunity:
    symbol: str
    funding_rate: float       # annualised
    funding_rate_8h: float    # raw 8h rate
    next_funding_time: int    # ms unix
    open_interest_usd: float  # liquidity proxy

async def scan_funding_opportunities(
    min_apr: float = 0.15,          # 15% APR minimum
    min_oi_usd: float = 1_000_000,  # $1M open interest floor (liquidity)
    session: Optional[aiohttp.ClientSession] = None,
) -> list[CarryOpportunity]:
    """
    Fetch all USDT-M perp funding rates. Return symbols with annualised rate >= min_apr.
    """
    close_session = session is None
    if session is None:
        session = aiohttp.ClientSession()
    try:
        async with session.get(f"{BINANCE_FAPI}/premiumIndex") as r:
            data = await r.json()
        async with session.get(f"{BINANCE_FAPI}/openInterest", params={"symbol": "BTCUSDT"}) as _:
            pass  # just to test connectivity
        
        results = []
        for item in data:
            symbol = item.get("symbol", "")
            if not symbol.endswith("USDT"):
                continue
            rate_8h = float(item.get("lastFundingRate", 0))
            rate_apr = rate_8h * 3 * 365  # 3 payments/day × 365
            if abs(rate_apr) < min_apr:
                continue
            results.append(CarryOpportunity(
                symbol=symbol,
                funding_rate=rate_apr,
                funding_rate_8h=rate_8h,
                next_funding_time=int(item.get("nextFundingTime", 0)),
                open_interest_usd=0.0,  # populated in enrichment pass
            ))
        return sorted(results, key=lambda x: abs(x.funding_rate), reverse=True)
    except Exception as e:
        logger.error(f"[LiveCarryEngine] Error fetching funding rates: {e}")
        return []
    finally:
        if close_session:
            await session.close()

class LiveFundingCarryEngine:
    def __init__(self, config):
        self.config = config
        self.active_positions: dict[str, CarryPosition] = {}
        self.is_active = False

    async def activate(self, capital: float):
        if self.is_active:
            return
        self.is_active = True
        logger.info(f"[LiveCarryEngine] Activated with capital limit: ${capital:.2f}")
        
        # Paper trading simulation of scanning and deploying
        try:
            opps = await scan_funding_opportunities(min_apr=0.15)
            if opps:
                best = opps[0]
                notional = min(capital, 500) # $500 max per symbol in paper mode
                pos = CarryPosition(best.symbol, notional, best.funding_rate)
                self.active_positions[best.symbol] = pos
                logger.info(f"[LiveCarryEngine] Paper deployed ${notional:.2f} to {best.symbol} (APR {best.funding_rate*100:.1f}%)")
        except Exception as e:
            logger.error(f"[LiveCarryEngine] Activation error: {e}")
        
    async def deactivate(self):
        if not self.is_active:
            return
        self.is_active = False
        logger.info(f"[LiveCarryEngine] Deactivated. Unwinding {len(self.active_positions)} positions.")
        self.active_positions.clear()
