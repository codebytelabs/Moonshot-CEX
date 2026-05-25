"""
Manages a delta-neutral carry position:
  - Long perp (low leverage: 1x) + Short perp (equal size) = net 0 delta
  - Earns funding payment every 8 hours
  - Unwinds if funding rate drops below min_apr or regime changes
"""
import time
from typing import Optional

class CarryPosition:
    def __init__(self, symbol: str, notional_usd: float, funding_rate_apr: float):
        self.symbol = symbol
        self.notional_usd = notional_usd
        self.funding_rate_apr = funding_rate_apr
        self.long_order_id: Optional[str] = None
        self.short_order_id: Optional[str] = None
        self.opened_at: float = time.time()
        self.pnl_collected: float = 0.0

    def expected_8h_pnl(self) -> float:
        """Estimated funding payment for next 8h cycle."""
        return self.notional_usd * (self.funding_rate_apr / (3 * 365))

    def should_unwind(self, current_rate_apr: float, min_apr: float) -> bool:
        """Unwind if funding rate drops below threshold."""
        return abs(current_rate_apr) < min_apr * 0.5  # 50% grace band
