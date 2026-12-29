"""
Relative Strength Continuation — bull-market complement to pullback/VWAP entries.

Edge: when broad market breadth is strong, top 24h performers that are STILL
pressing 1h highs (not fading) tend to keep running short-term. This is the
lane the legacy watcher/analyzer pipeline misses — watcher penalizes overextended
pumps; analyzer blocks >5% off the 1h high.

Entry mirrors the analyzer fast-track rules (proven on live JTO signals).
Only active when market breadth exceeds a configurable floor.
"""
from __future__ import annotations

import time
from typing import Optional

import numpy as np
from loguru import logger

from src.config import get_settings
from src.tradfi_filter import is_tradfi_blocked_symbol
from .base import BaseStrategy, StrategySignal

_STABLE_BASES = frozenset({"USDT", "USDC", "BUSD", "DAI", "TUSD", "FDUSD"})


class RSContinuationStrategy(BaseStrategy):
    name = "rs_continuation"
    max_signals_per_cycle = 3

    ATR_SL_MULT = 1.0
    ATR_TP1_MULT = 1.0
    ATR_TP_MULT = 2.5
    ATR_TRAIL_MULT = 1.5
    TRAIL_ACTIVATE_PCT = 1.2
    TRAIL_DISTANCE_PCT = 1.2
    MAX_HOLD_MINUTES = 180

    async def fetch_extra_candidates(
        self,
        regime: str,
        breadth: Optional[dict] = None,
    ) -> list[dict]:
        """Top 24h gainers — independent of watcher pullback ranking."""
        cfg = get_settings()
        if not cfg.rs_continuation_enabled:
            return []
        if regime not in ("bull", "sideways"):
            return []

        pct_up5 = float((breadth or {}).get("pct_up5") or 0.0)
        min_breadth = float(cfg.rs_continuation_min_breadth_pct) / 100.0
        if pct_up5 < min_breadth:
            return []

        try:
            tickers = await self.exchange.fetch_tickers()
        except Exception as exc:
            logger.warning(f"[{self.name}] ticker fetch failed: {exc}")
            return []

        min_vol = float(cfg.rs_continuation_min_volume_usd)
        min_pct = float(cfg.rs_continuation_min_pct_24h)
        max_spread = float(cfg.rs_continuation_max_spread_pct)
        top_n = int(cfg.rs_continuation_scan_top_n)

        ranked: list[tuple[float, dict]] = []
        for symbol, tk in tickers.items():
            if "/USDT" not in symbol:
                continue
            base = symbol.split("/")[0].split(":")[0].upper()
            if base in _STABLE_BASES:
                continue
            if is_tradfi_blocked_symbol(symbol, cfg):
                continue
            vol = float(tk.get("quoteVolume") or 0)
            last = float(tk.get("last") or 0)
            pct = float(tk.get("percentage") or 0)
            if vol < min_vol or last <= 0 or pct < min_pct:
                continue
            bid = float(tk.get("bid") or last)
            ask = float(tk.get("ask") or last)
            mid = (bid + ask) / 2.0
            if mid > 0 and (ask - bid) / mid * 100.0 > max_spread:
                continue
            ranked.append(
                (
                    pct,
                    {
                        "symbol": symbol,
                        "ticker": tk,
                        "vol_usd": vol,
                        "direction": "long",
                        "pct_24h": pct,
                    },
                )
            )

        ranked.sort(key=lambda x: x[0], reverse=True)
        leaders = [c for _, c in ranked[:top_n]]
        if leaders:
            syms = [c["symbol"].split("/")[0] for c in leaders[:5]]
            logger.info(
                f"[{self.name}] Leader scan: {len(leaders)} candidates "
                f"(breadth={pct_up5:.1%}, top={','.join(syms)})"
            )
        return leaders

    async def analyze(
        self, symbol_data: dict[str, dict[str, np.ndarray]], regime: str = "sideways"
    ) -> list[StrategySignal]:
        signals: list[StrategySignal] = []
        for symbol, tf_data in symbol_data.items():
            sig = self._analyze_one(symbol, tf_data, regime)
            if sig:
                signals.append(sig)
        signals.sort(key=lambda s: s.score, reverse=True)
        return signals[: self.max_signals_per_cycle]

    def _analyze_one(
        self, symbol: str, tf_data: dict[str, np.ndarray], regime: str
    ) -> Optional[StrategySignal]:
        data_5m = tf_data.get("5m")
        data_1h = tf_data.get("1h")
        data_4h = tf_data.get("4h")
        if data_5m is None or len(data_5m) < 20:
            return None
        if data_1h is None or len(data_1h) < 30:
            return None

        closes_5m = data_5m[:, 4]
        highs_5m = data_5m[:, 2]
        lows_5m = data_5m[:, 3]
        price = float(closes_5m[-1])

        if len(closes_5m) < 13:
            return None
        return_1h = (closes_5m[-1] - closes_5m[-13]) / closes_5m[-13] * 100.0
        if return_1h < 2.0:
            return None

        recent_high = float(np.max(highs_5m[-12:]))
        pullback = (recent_high - price) / recent_high * 100.0 if recent_high > 0 else 99.0
        max_pb = float(get_settings().rs_continuation_max_pullback_pct)
        if pullback >= max_pb:
            return None

        green_count = sum(
            1 for i in range(-3, 0) if closes_5m[i] > closes_5m[i - 1]
        )
        candles_ok = green_count >= 2 or (return_1h >= 3.0 and green_count >= 1)
        if not candles_ok:
            return None

        rsi_5m = self.rsi(closes_5m.tolist(), 14)
        rsi_cap = 96.0 if return_1h >= 5.0 else 92.0
        if not (45 < rsi_5m < rsi_cap):
            return None

        closes_4h = data_4h[:, 4] if data_4h is not None and len(data_4h) >= 50 else None
        if closes_4h is not None:
            ema50 = self.ema(closes_4h.tolist(), 50)
            if ema50 and price < ema50[-1] * 0.97:
                return None

        highs_1h = data_1h[:, 2]
        lows_1h = data_1h[:, 3]
        closes_1h = data_1h[:, 4]
        atr_val = self.atr(
            highs_1h.tolist(), lows_1h.tolist(), closes_1h.tolist(), 14
        )
        if atr_val <= 0:
            return None

        sl = price - atr_val * self.ATR_SL_MULT
        tp1 = price + atr_val * self.ATR_TP1_MULT
        tp2 = price + atr_val * self.ATR_TP_MULT
        sl_pct = -abs((price - sl) / price * 100)
        _min_sl = float(get_settings().rs_continuation_min_stop_loss_pct)
        if sl_pct < _min_sl:
            sl_pct = _min_sl
            sl = price * (1 + sl_pct / 100)

        score = 55.0
        score += min(20.0, return_1h * 2.0)
        score += min(15.0, max(0.0, (max_pb - pullback) * 3.0))
        score += min(10.0, green_count * 3.0)
        score = min(95.0, score)

        return StrategySignal(
            symbol=symbol,
            strategy=self.name,
            direction="long",
            score=score,
            entry_price=price,
            stop_loss=sl,
            stop_loss_pct=sl_pct,
            take_profit_1=tp1,
            take_profit_2=tp2,
            tp1_pct=abs((tp1 - price) / price * 100),
            tp2_pct=abs((tp2 - price) / price * 100),
            confidence=min(0.88, score / 100.0),
            setup_type="rs_continuation",
            reason=(
                f"RS continuation: 1h +{return_1h:.1f}%, "
                f"pullback={pullback:.1f}%, green={green_count}/3 RSI={rsi_5m:.0f}"
            ),
            timeframe="5m",
            trail_activate_pct=self.TRAIL_ACTIVATE_PCT,
            trail_distance_pct=self.TRAIL_DISTANCE_PCT,
            trail_distance_price=atr_val * self.ATR_TRAIL_MULT,
            max_hold_minutes=self.MAX_HOLD_MINUTES,
        )

    async def scan(self, regime: str = "sideways") -> list[StrategySignal]:
        return []

    def check_exit(
        self, position: dict, current_price: float, regime: str = "sideways"
    ) -> Optional[str]:
        entry = float(position.get("entry_price", 0))
        if entry <= 0 or current_price <= 0:
            return None
        pnl_pct = (current_price - entry) / entry * 100
        highest = float(position.get("highest_price", current_price))
        peak_pnl = (highest - entry) / entry * 100
        hold_h = float(position.get("hold_time_hours", 0))

        if pnl_pct <= float(position.get("stop_loss_pct", -2.0)):
            return "rs_sl"
        if peak_pnl >= self.TRAIL_ACTIVATE_PCT and (peak_pnl - pnl_pct) >= self.TRAIL_DISTANCE_PCT:
            return "rs_trail"
        if hold_h >= self.MAX_HOLD_MINUTES / 60.0 and pnl_pct <= 0:
            return "rs_time"
        if hold_h >= 4.0:
            return "rs_time_max"
        return None
