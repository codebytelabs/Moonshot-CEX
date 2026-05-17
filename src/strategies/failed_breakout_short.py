"""
Failed-Breakout Short Strategy (Rec #10 — v9.1 Shadow Mode Only)

Entry logic: fundamentally different from mirror-VWAP shorts.
- Price breaks ABOVE a key resistance level (VWAP + recent 20-bar high)
- Then FAILS to hold — closes back below that level within 2 bars
- This is a confirmed distribution pattern (not momentum chasing)

Why this works:
- Mirror-VWAP failed because it shorted assets breaking DOWN (bounce risk)
- Failed-breakout shorts have a defined invalidation level (above the high)
- Entry confirmation requires the price to reject resistance, not chase a breakdown

SHADOW MODE ONLY — minimum 30-day shadow test before live deployment.
Do NOT enable shorts_enabled=True until shadow validation is complete.

WR target: ≥60%, PF target: ≥1.3
"""
from __future__ import annotations

from typing import Optional

import numpy as np
from loguru import logger

from .base import BaseStrategy, StrategySignal


class FailedBreakoutShortStrategy(BaseStrategy):
    name = "failed_breakout_short"
    max_signals_per_cycle = 2

    # ── Parameters ───────────────────────────────────────────────────────────
    RESISTANCE_LOOKBACK = 20    # bars to find resistance level (recent high)
    VWAP_LOOKBACK = 24          # bars for VWAP calculation
    BREAKOUT_CONFIRM_BARS = 2   # bars price must hold above resistance to "confirm"
    REJECTION_BUFFER_PCT = 0.15 # price must close back ≥0.15% below resistance
    ATR_SL_MULT = 0.5           # SL above the failed breakout high (0.5× ATR buffer)
    ATR_TP_MULT = 2.0           # Target = 2× ATR below entry
    MAX_HOLD_MINUTES = 120      # 2h max — failed breakouts resolve quickly
    MIN_VOL_RATIO = 1.5         # Volume must confirm the rejection

    async def analyze(
        self, symbol_data: dict[str, dict[str, np.ndarray]], regime: str = "sideways"
    ) -> list[StrategySignal]:
        signals = []
        for symbol, tf_data in symbol_data.items():
            sig = self._analyze_one(symbol, tf_data, regime)
            if sig:
                signals.append(sig)
        signals.sort(key=lambda s: s.score, reverse=True)
        return signals[: self.max_signals_per_cycle]

    def _analyze_one(
        self, symbol: str, tf_data: dict[str, np.ndarray], regime: str
    ) -> Optional[StrategySignal]:
        # Only run in bear/sideways — no shorting in bull regime
        if regime == "bull":
            return None

        data_1h = tf_data.get("1h")
        if data_1h is None or len(data_1h) < max(self.RESISTANCE_LOOKBACK + 5, 30):
            return None

        highs_1h = data_1h[:, 2].tolist()
        lows_1h = data_1h[:, 3].tolist()
        closes_1h = data_1h[:, 4].tolist()
        volumes_1h = data_1h[:, 5].tolist()

        price = closes_1h[-1]
        if price <= 0:
            return None

        # ── VWAP calculation ─────────────────────────────────────────────────
        vwap_len = min(self.VWAP_LOOKBACK, len(closes_1h))
        h = highs_1h[-vwap_len:]
        l = lows_1h[-vwap_len:]
        c = closes_1h[-vwap_len:]
        v = volumes_1h[-vwap_len:]
        cum_tp_vol = sum((h[i] + l[i] + c[i]) / 3 * v[i] for i in range(len(c)))
        cum_vol = sum(v)
        vwap_val = cum_tp_vol / cum_vol if cum_vol > 0 else price

        # ── Resistance level: max high in lookback window (excl. last 2 bars) ──
        resistance_highs = highs_1h[-(self.RESISTANCE_LOOKBACK + 2):-2]
        if not resistance_highs:
            return None
        resistance_level = max(resistance_highs)

        # Resistance must be meaningful: at least 0.5% above current price
        if resistance_level < price * 1.005:
            return None

        # ── Failed breakout detection ─────────────────────────────────────────
        # Look at the last BREAKOUT_CONFIRM_BARS + 1 bars
        # Bar pattern: price broke ABOVE resistance... then closed back BELOW
        lookback_bars = min(self.BREAKOUT_CONFIRM_BARS + 2, len(highs_1h))
        recent_highs = highs_1h[-lookback_bars:]
        recent_closes = closes_1h[-lookback_bars:]

        # Check if any recent bar went above resistance (the "breakout attempt")
        had_breakout = any(h > resistance_level for h in recent_highs[:-1])
        if not had_breakout:
            return None

        # Current close must be BELOW resistance (the "failure")
        rejection_threshold = resistance_level * (1 - self.REJECTION_BUFFER_PCT / 100)
        if price >= rejection_threshold:
            return None  # Still above resistance — not yet a failed breakout

        # ── Volume confirmation: rejection bar must have elevated volume ─────
        avg_vol = np.mean(volumes_1h[-20:]) if len(volumes_1h) >= 20 else np.mean(volumes_1h)
        current_vol = volumes_1h[-1]
        vol_ratio = current_vol / avg_vol if avg_vol > 0 else 1.0
        if vol_ratio < self.MIN_VOL_RATIO:
            return None  # Weak volume = weak rejection

        # ── RSI filter — don't short oversold conditions ──────────────────────
        rsi_val = self.rsi(closes_1h, 14)
        if rsi_val < 35:
            return None  # Already oversold — bounce risk high

        # ── ATR-based stops ──────────────────────────────────────────────────
        atr_val = self.atr(highs_1h, lows_1h, closes_1h, 14)
        if atr_val <= 0:
            return None

        # SL: just above the failed breakout high (gives a clear invalidation)
        failed_breakout_high = max(recent_highs)
        sl = failed_breakout_high + atr_val * self.ATR_SL_MULT
        sl_pct = -abs((sl - price) / price * 100)

        # Hard SL cap at -2.5% for shorts (slightly wider than longs due to volatility)
        if sl_pct < -2.5:
            sl_pct = -2.5
            sl = price * (1 - sl_pct / 100)

        # Targets: VWAP first, then next support
        tp1 = max(vwap_val, price - atr_val * self.ATR_TP_MULT)
        tp2 = price - atr_val * self.ATR_TP_MULT * 1.5

        # ── Score ────────────────────────────────────────────────────────────
        score = 40.0

        # Volume confirmation of rejection
        vol_score = min(20.0, (vol_ratio - self.MIN_VOL_RATIO) / 1.0 * 15)
        score += vol_score

        # RSI momentum zone for shorts (50-65 = sells into overbought)
        if 50 <= rsi_val <= 72:
            score += 10.0

        # Regime alignment bonus
        if regime in ("bear", "sideways"):
            score += 8.0
        if regime == "bear":
            score += 5.0

        # Price < VWAP confirms broader weakness
        if price < vwap_val:
            score += 7.0

        score = min(100.0, score)

        logger.debug(
            f"[FailedBreakoutShort] {symbol} resistance={resistance_level:.4f} "
            f"price={price:.4f} rsi={rsi_val:.1f} vol={vol_ratio:.1f}x score={score:.1f}"
        )

        return StrategySignal(
            symbol=symbol,
            strategy=self.name,
            direction="short",
            score=score,
            entry_price=price,
            stop_loss=sl,
            stop_loss_pct=sl_pct,
            take_profit_1=tp1,
            take_profit_2=tp2,
            tp1_pct=abs((tp1 - price) / price * 100),
            tp2_pct=abs((tp2 - price) / price * 100),
            confidence=score / 100.0,
            setup_type="failed_breakout_short",
            reason=(
                f"Failed breakout: high={failed_breakout_high:.4f} "
                f"resistance={resistance_level:.4f} rejection={((resistance_level - price)/resistance_level*100):.2f}%"
            ),
            timeframe="1h",
            trail_activate_pct=1.0,
            trail_distance_pct=0.8,
            trail_distance_price=atr_val * 0.5,
            max_hold_minutes=self.MAX_HOLD_MINUTES,
        )

    async def scan(self, regime: str = "sideways") -> list[StrategySignal]:
        """Not used directly — analyze() is called by the strategy manager."""
        return []

    def check_exit(self, position: dict, current_price: float, regime: str = "sideways") -> Optional[str]:
        entry = float(position.get("entry_price", 0))
        if entry <= 0 or current_price <= 0:
            return None
        # For shorts: profit when price goes DOWN
        pnl_pct = (entry - current_price) / entry * 100
        highest = float(position.get("highest_price", current_price))
        peak_pnl = (entry - highest) / entry * 100  # for shorts, peak is lowest price
        hold_h = float(position.get("hold_time_hours", 0))

        # Tight trailing stop on profits
        if peak_pnl >= 1.0:
            drawdown = peak_pnl - pnl_pct
            if drawdown >= 0.8:
                return "failed_breakout_trail"

        # Time exit — thesis must play out quickly
        if hold_h >= (self.MAX_HOLD_MINUTES / 60) and pnl_pct <= 0:
            return "failed_breakout_time"

        return None
