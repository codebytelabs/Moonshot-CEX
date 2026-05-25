import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Optional
import numpy as np
import pandas as pd

from src.execution_core import FuturesExecutionCore
from src.exchange_ccxt import FuturesExchangeConnector
from .stat_arb_engine import StatArbEngine, PairCandidate

logger = logging.getLogger(__name__)

@dataclass
class ActivePairPosition:
    y_symbol: str
    x_symbol: str
    y_side: str
    x_side: str
    y_amount: float
    x_amount: float
    entry_zscore: float
    hedge_ratio: float
    capital_usd: float
    entry_time: float

class LiveStatArbEngine:
    def __init__(
        self,
        execution_core: FuturesExecutionCore,
        exchange: FuturesExchangeConnector,
        entry_z: float = 2.0,
        exit_z: float = 0.5,
        stop_z: float = 3.0,
        max_pairs: int = 2
    ):
        self.execution = execution_core
        self.exchange = exchange
        self.entry_z = entry_z
        self.exit_z = exit_z
        self.stop_z = stop_z
        self.max_pairs = max_pairs
        
        self.is_active = False
        self.active_positions: dict[str, ActivePairPosition] = {}
        
        self.candidate_pairs = [
            ("BTC/USDT", "ETH/USDT"),
            ("SOL/USDT", "ETH/USDT"),
            ("ADA/USDT", "XRP/USDT"),
            ("DOGE/USDT", "SHIB/USDT")
        ]

    async def fetch_pair_data(self, y_symbol: str, x_symbol: str) -> Optional[PairCandidate]:
        try:
            # fetch 100 1h candles
            y_ohlcv = await self.exchange.fetch_ohlcv(y_symbol, timeframe="1h", limit=100)
            x_ohlcv = await self.exchange.fetch_ohlcv(x_symbol, timeframe="1h", limit=100)
            if len(y_ohlcv) < 50 or len(x_ohlcv) < 50:
                return None
                
            y_df = pd.DataFrame(y_ohlcv, columns=["timestamp", "open", "high", "low", "close", "volume"])
            x_df = pd.DataFrame(x_ohlcv, columns=["timestamp", "open", "high", "low", "close", "volume"])
            
            y_df.set_index("timestamp", inplace=True)
            x_df.set_index("timestamp", inplace=True)
            
            return PairCandidate(
                y_symbol=y_symbol,
                x_symbol=x_symbol,
                y_prices=y_df["close"],
                x_prices=x_df["close"],
            )
        except Exception as e:
            logger.debug(f"[LiveStatArb] Error fetching data for {y_symbol}/{x_symbol}: {e}")
            return None

    async def activate(self, capital: float):
        if self.is_active:
            return
        self.is_active = True
        logger.info(f"[LiveStatArb] Activated with capital limit: ${capital:.2f}")
        self._loop_task = asyncio.create_task(self._run_loop(capital_per_pair=capital / max(1, self.max_pairs)))
        
    async def deactivate(self):
        if not self.is_active:
            return
        self.is_active = False
        logger.info(f"[LiveStatArb] Deactivated. No new pairs will be opened, existing pairs will naturally exit.")
        if hasattr(self, "_loop_task"):
            self._loop_task.cancel()

    async def _run_loop(self, capital_per_pair: float):
        while self.is_active:
            try:
                await self.update(capital_per_pair)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[LiveStatArb] Run loop error: {e}")
            await asyncio.sleep(60 * 15)  # Update every 15 minutes

    async def update(self, capital_per_pair: float = 100.0):
        stat_engine = StatArbEngine(self.entry_z, self.exit_z, self.stop_z)
        
        # 1. Update existing positions
        closed_keys = []
        for pair_key, pos in self.active_positions.items():
            candidate = await self.fetch_pair_data(pos.y_symbol, pos.x_symbol)
            if not candidate:
                continue
                
            spread = stat_engine.compute_spread_stats(candidate)
            if not spread:
                continue
                
            current_z = spread.zscore
            elapsed_hours = (time.time() - pos.entry_time) / 3600.0
            
            logger.info(f"[LiveStatArb] Monitoring {pair_key} - Current Z: {current_z:.2f} (Entry Z: {pos.entry_zscore:.2f}, Hedge: {spread.hedge_ratio:.3f})")
            
            if stat_engine.should_exit(current_z, elapsed_hours, spread.half_life):
                logger.info(f"[LiveStatArb] Exiting pair {pair_key}. Z-score: {current_z:.2f}")
                try:
                    y_price = await self.execution.get_current_price(pos.y_symbol)
                    x_price = await self.execution.get_current_price(pos.x_symbol)
                    
                    await self.execution.exit_position(pos.y_symbol, pos.y_amount, y_price, reason="stat_arb_exit", direction=pos.y_side)
                    await self.execution.exit_position(pos.x_symbol, pos.x_amount, x_price, reason="stat_arb_exit", direction=pos.x_side)
                    closed_keys.append(pair_key)
                except Exception as e:
                    logger.error(f"[LiveStatArb] Error exiting {pair_key}: {e}")

        for k in closed_keys:
            if k in self.active_positions:
                del self.active_positions[k]

        # 2. Open new positions if active and below capacity
        if self.is_active and len(self.active_positions) < self.max_pairs:
            for y_sym, x_sym in self.candidate_pairs:
                if len(self.active_positions) >= self.max_pairs:
                    break
                
                pair_key = f"{y_sym}-{x_sym}"
                if pair_key in self.active_positions:
                    continue
                    
                candidate = await self.fetch_pair_data(y_sym, x_sym)
                if not candidate:
                    continue
                    
                spread = stat_engine.compute_spread_stats(candidate)
                if not spread:
                    continue
                    
                if abs(spread.zscore) >= self.entry_z and spread.correlation >= candidate.min_correlation:
                    logger.info(f"[LiveStatArb] Entering {pair_key} with Z: {spread.zscore:.2f}")
                    leverage = 2
                    # Use a portion of the capital for this pair
                    y_notional = capital_per_pair * leverage / 2
                    x_notional = y_notional * abs(spread.hedge_ratio)
                    
                    if spread.zscore > 0:
                        y_side, x_side = "short", "long"
                    else:
                        y_side, x_side = "long", "short"
                        
                    try:
                        y_price = await self.execution.get_current_price(y_sym)
                        y_fill = await self.execution.enter_position(y_sym, "sell" if y_side=="short" else "buy", y_notional, y_price, setup_type="stat_arb", leverage=leverage, direction=y_side)
                        
                        x_price = await self.execution.get_current_price(x_sym)
                        x_fill = await self.execution.enter_position(x_sym, "sell" if x_side=="short" else "buy", x_notional, x_price, setup_type="stat_arb", leverage=leverage, direction=x_side)
                        
                        self.active_positions[pair_key] = ActivePairPosition(
                            y_symbol=y_sym, x_symbol=x_sym,
                            y_side=y_side, x_side=x_side,
                            y_amount=y_fill["filled_amount"], x_amount=x_fill["filled_amount"],
                            entry_zscore=spread.zscore, hedge_ratio=spread.hedge_ratio,
                            capital_usd=capital_per_pair, entry_time=time.time()
                        )
                    except Exception as e:
                        logger.error(f"[LiveStatArb] Error entering {pair_key}: {e}")
