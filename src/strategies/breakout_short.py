"""
Breakout ORB Short Strategy
Inverted from breakout.py to capture downward momentum moves.
"""
from __future__ import annotations
import asyncio
import time
from typing import Optional
from loguru import logger
from .base import BaseStrategy, StrategySignal


class BreakoutShortStrategy(BaseStrategy):
    name = "breakout_short"
    max_signals_per_cycle = 3

    DEFAULTS = {
        "scan_interval_seconds": 30,
        "min_volume_24h": 2_000_000,
        "top_n_scan": 30,
        "consolidation_candles": 6,
        "breakout_threshold_pct": 0.3,
        "volume_breakout_mult": 1.5,
        "ema_fast": 9,
        "ema_slow": 21,
        "rsi_min": 45,
        "rsi_max": 78,
        "bb_period": 20,
        "bb_width_min": 0.5,
        "tp1_pct": 1.5,
        "tp2_pct": 3.0,
        "sl_pct": -1.5,
        "trail_activate_pct": 1.5,
        "trail_distance_pct": 1.0,
        "tp1_exit_frac": 0.30,
        "tp2_exit_frac": 0.25,
        "max_hold_minutes_loser": 120,
        "max_hold_minutes_hard": 240,
        "min_score": 55,
    }

    def __init__(self, exchange, config=None):
        merged = {**self.DEFAULTS, **(config or {})}
        super().__init__(exchange, merged)
        self._scan_interval = merged["scan_interval_seconds"]
        self._pair_cache: list[str] = []
        self._cache_time = 0.0
        self._recent_breakouts: dict[str, float] = {}

    async def _get_pairs(self) -> list[str]:
        now = time.time()
        if self._pair_cache and now - self._cache_time < 300:
            return self._pair_cache
        pairs = self.exchange.get_usdt_pairs()
        self._pair_cache = pairs
        self._cache_time = now
        return pairs


    async def scan(self, regime: str = "sideways") -> list[StrategySignal]:
        # Satisfy BaseStrategy abstract method
        return []

    async def analyze(
        self, symbol_data: dict[str, dict[str, list]], regime: str = "sideways"
    ) -> list[StrategySignal]:
        if not self.enabled or not self.should_scan():
            return []

        pairs = list(symbol_data.keys())
        if not pairs:
            return []

        try:
            tickers = await self.exchange.fetch_tickers()  # Keep this for volume/price filter
        except Exception as e:
            logger.warning(f"[breakout_short] ticker fetch failed: {e}")
            return []

        min_vol = self.config["min_volume_24h"]
        short_candidates = []
        pair_set = set(pairs)
        for sym, tk in tickers.items():
            if "/USDT" not in sym or sym not in pair_set:
                continue
            vol = float(tk.get("quoteVolume") or 0)
            last = float(tk.get("last") or 0)
            pct = float(tk.get("percentage") or 0)
            if vol < min_vol or last <= 0:
                continue
            # Short: breakdown candidates (weak or falling)
            if pct < 2:
                short_candidates.append((sym, vol, last, pct))

        short_candidates.sort(key=lambda x: x[1], reverse=True)
        short_candidates = short_candidates[: self.config["top_n_scan"]]

        now = time.time()
        self._recent_breakouts = {
            k: v for k, v in self._recent_breakouts.items() if now - v < 3600
        }

        signals = []
        short_tasks = [self._analyze_breakdown(sym, vol, last, symbol_data.get(sym, {})) for sym, vol, last, _ in short_candidates[:12]]
        results = await asyncio.gather(*short_tasks, return_exceptions=True)
        for r in results:
            if isinstance(r, StrategySignal):
                if r.symbol not in self._recent_breakouts:
                    signals.append(r)

        signals.sort(key=lambda s: s.score, reverse=True)
        out = signals[: self.max_signals_per_cycle]
        for s in out:
            self._recent_breakouts[s.symbol] = now
        if out:
            logger.info(f"[breakout_short] {len(out)} signals: {[(s.symbol, s.direction) for s in out]}")
        return out

    async def _analyze_breakdown(self, symbol: str, vol_usd: float, last_price: float, sym_data: dict) -> Optional[StrategySignal]:
        candles_15m = sym_data.get("15m", [])
        candles_1h = sym_data.get("1h", [])
        if not candles_15m or not candles_1h:
            # Fallback if missing
            candles_15m, candles_1h = await asyncio.gather(
                self._fetch_candles(symbol, "15m", 50),
                self._fetch_candles(symbol, "1h", 30),
            )
        if len(candles_15m) < 20 or len(candles_1h) < 15:
            return None

        closes_15 = [c[4] for c in candles_15m]
        highs_15 = [c[2] for c in candles_15m]
        lows_15 = [c[3] for c in candles_15m]
        volumes_15 = [c[5] for c in candles_15m]
        price = closes_15[-1]
        closes_1h = [c[4] for c in candles_1h]

        ema_f_1h = self.ema(closes_1h, self.config["ema_fast"])
        ema_s_1h = self.ema(closes_1h, self.config["ema_slow"])
        if not ema_f_1h or not ema_s_1h:
            return None
        trend_bearish = ema_f_1h[-1] < ema_s_1h[-1]

        n = self.config["consolidation_candles"]
        if len(lows_15) < n + 2:
            return None
        range_highs = highs_15[-(n + 1):-1]
        range_lows = lows_15[-(n + 1):-1]
        range_high = max(range_highs)
        range_low = min(range_lows)
        range_pct = (range_high - range_low) / range_low * 100 if range_low > 0 else 999
        if range_pct > 3.0:
            return None

        breakout_thresh = self.config["breakout_threshold_pct"]
        breakdown = price < range_low * (1 - breakout_thresh / 100)
        if not breakdown:
            return None

        score = 0.0
        reasons = []

        if trend_bearish:
            score += 25
            reasons.append("1h_trend_bear")
        else:
            score += 5

        breakdown_dist = (range_low - price) / range_low * 100
        if breakdown_dist >= 0.5:
            score += 20
            reasons.append(f"breakdown(-{breakdown_dist:.2f}%)")
        elif breakdown_dist >= 0.3:
            score += 15
        else:
            score += 10

        avg_vol = sum(volumes_15[-20:]) / 20 if len(volumes_15) >= 20 else sum(volumes_15) / max(len(volumes_15), 1)
        vol_ratio = volumes_15[-1] / avg_vol if avg_vol > 0 else 0
        if vol_ratio >= self.config["volume_breakout_mult"]:
            score += 20
            reasons.append(f"vol({vol_ratio:.1f}x)")
        elif vol_ratio >= 1.0:
            score += 10
        else:
            return None

        rsi_val = self.rsi(closes_15, 14)
        if 20 <= rsi_val <= 55:
            score += 15
            reasons.append(f"rsi({rsi_val:.0f})")
        elif rsi_val < 20:
            return None  # too oversold

        upper, mid, lower = self.bollinger_bands(closes_15, self.config["bb_period"])
        bb_width = (upper - lower) / mid * 100 if mid > 0 else 0
        if bb_width >= self.config["bb_width_min"]:
            score += 15
            reasons.append(f"bb_expanding({bb_width:.2f}%)")

        if score < self.config["min_score"]:
            return None

        sl_pct = abs(self.config["sl_pct"])
        atr_val = self.atr(highs_15, lows_15, closes_15, 14)
        if atr_val > 0 and price > 0:
            atr_stop = atr_val * 2.0 / price * 100
            sl_pct = min(sl_pct, atr_stop)
            sl_pct = min(sl_pct, 2.5)
            sl_pct = max(sl_pct, 0.8)

        range_stop_pct = (range_high - price) / price * 100
        if 0 < range_stop_pct < sl_pct:
            sl_pct = range_stop_pct

        tp1_pct = self.config["tp1_pct"]
        tp2_pct = self.config["tp2_pct"]
        stop_price = price * (1 + sl_pct / 100)
        tp1_price = price * (1 - tp1_pct / 100)
        tp2_price = price * (1 - tp2_pct / 100)

        return StrategySignal(
            symbol=symbol,
            strategy=self.name,
            direction="short",
            score=min(score, 100),
            entry_price=price,
            stop_loss=stop_price,
            stop_loss_pct=sl_pct,
            take_profit_1=tp1_price,
            take_profit_2=tp2_price,
            tp1_pct=tp1_pct,
            tp2_pct=tp2_pct,
            confidence=min(score / 100, 0.95),
            vol_usd=vol_usd,
            timeframe="15m",
            setup_type="breakdown_orb",
            reason=" | ".join(reasons),
            trail_activate_pct=self.config["trail_activate_pct"],
            trail_distance_pct=self.config["trail_distance_pct"],
            max_hold_minutes=self.config["max_hold_minutes_loser"],
        )

    def check_exit(self, position: dict, current_price: float, regime: str = "sideways") -> Optional[str]:
        entry = float(position.get("entry_price", 0))
        if entry <= 0 or current_price <= 0:
            return None

        pnl_pct = (entry - current_price) / entry * 100
        lowest = float(position.get("lowest_price", current_price))
        peak_pnl = (entry - lowest) / entry * 100 if entry > 0 else 0
        hold_secs = float(position.get("hold_time_seconds", 0))
        hold_min = hold_secs / 60.0

        sl = self.config["sl_pct"]
        trail_act = self.config["trail_activate_pct"]
        trail_dist = self.config["trail_distance_pct"]
        max_hold_loser = self.config["max_hold_minutes_loser"]
        max_hold_hard = self.config["max_hold_minutes_hard"]

        if pnl_pct <= sl:
            return "breakout_sl"

        if peak_pnl >= trail_act:
            drawdown = peak_pnl - pnl_pct
            if drawdown >= trail_dist:
                return "breakout_trail"

        if hold_min >= max_hold_loser and pnl_pct <= 0:
            return "breakout_time_exit"

        if hold_min >= max_hold_hard:
            return "breakout_time_max"

        range_low_est = entry * (1 + sl / 100 * 0.6)
        if hold_min >= 30 and pnl_pct < -0.3 and current_price > entry * 1.003:
            return "breakout_failed"

        return None
