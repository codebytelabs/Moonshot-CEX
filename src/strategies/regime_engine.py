"""
RegimeEngine v7.0 — Regime-Adaptive Strategy Router

Path-forward (2026-07-28): intraday stack is demoted — timing / risk-off only.
It is NOT the capital allocator. Live capital → `src.portfolio.trend_sleeve`
(spot long-or-cash). See `src.portfolio.risk_off.cash_dial` for regime→cash.

Dynamically selects and weights trading strategies based on market regime.
Each strategy has proven edge in specific conditions:

  BULL:     EMA Trend Following (0.40) + VWAP Momentum (0.40) + BB Squeeze (0.20)
  BEAR:     EMA Trend Short (0.35) + BB Squeeze (0.35) + BB Mean Rev (0.30)
  SIDEWAYS: BB Mean Reversion (0.45) + BB Squeeze (0.30) + VWAP Momentum (0.25)
  CHOPPY:   BB Squeeze (0.50) + BB Mean Reversion (0.35) + EMA Trend (0.15)

Key improvements over v6.0:
  - ATR-based dynamic stops (not fixed %)
  - Multi-timeframe confirmation (4H trend + 1H signal)
  - Strategy confidence scoring (min 55 to emit)
  - Regime-weighted signal ranking
"""
from __future__ import annotations

import asyncio
import time
from typing import Optional

import numpy as np
from loguru import logger

from .base import BaseStrategy, StrategySignal


# ── Regime → Strategy Weights ────────────────────────────────────────────────
# v8.0: Data-driven regime weights.
# 7-day lifetime analysis of 153 closed trades (biggest sample available):
#   vwap_momentum_breakout: +$139 bull (39% WR), +$78 sideways (100% WR n=3),
#                          -$100 choppy (43% WR). Best in trending regimes.
#   consolidation_breakout: +$42 bull (57% WR n=7). Small positive sample.
#   breakout_orb: +$13 choppy (67% WR n=3). Tiny positive sample.
#   bb_squeeze: loses in every regime (-$34 choppy, -$144 bear, -$18 bull).
#   bb_mean_rev: +$19 choppy (2 trades) but -$156 bull (2 trades).
#   ema_trend: loses in ALL regimes including bull (-$648). Dead strategy.
#   ema_ribbon: 0% WR across all regimes. Dead strategy.
# Bear regime: 27% WR, -$273 total → ZERO WEIGHT (pause all entries).
#
# v8.7 CHOPPY KILL-SWITCH (2026-05-13, 91 live trades, $384→$352, -$15.66 from peak):
# Live data confirmed v8.0's lab finding: choppy is a guaranteed loser.
#   Bull:     7 trades, 86% WR, +$5.18  ✅
#   Sideways: 2 trades, 50% WR, +$1.05  ✅
#   Bear:     3 trades, 67% WR, +$14.99 ✅ (tiny sample, profitable)
#   CHOPPY:  79 trades, 39% WR, -$3.61  ❌ (87% of all volume, near-zero edge)
# stop_loss_exchange_closed (mostly choppy vwap): -$13.68 across 18 trades.
# time_exit_max (mostly choppy): -$12.76 across 8 trades.
# Without these two choppy-driven bleeds, live PnL would be +$31 instead of +$22.
# The fix: zero choppy weight entirely. Bot will sit in cash during chop and
# re-engage when regime flips to bull/sideways. This was meant to happen in
# v8.0 — the 0.50 weight was a "compromise" that turned out to be the bleed.
REGIME_WEIGHTS = {
    # v9.18: rs_continuation complements pullback/VWAP — leader lane when breadth hot.
    "bull":     {"ema_trend": 0.00, "vwap_momentum": 0.65, "rs_continuation": 0.35, "bb_squeeze": 0.00, "bb_mean_rev": 0.00},
    # v8.9 (2026-05-15): Reverted bear 1.00 → 0.00 after 1,069-signal shadow study.
    # Shadow result: 37.8% WR, PF 0.89, -58.95% hypothetical PnL. Bear shorts FAIL
    # all v8.9 promotion gates conclusively. Bear longs have only 5 lifetime trades
    # (60% WR, +$12.70) — too thin to lean on, and recent 2 trades were -$2.29.
    # Decision: bot stays silent in bear regime. Capital preservation matches the
    # v8.7 philosophy for choppy. Live shorts stay blocked by SHORTS_ENABLED=false
    # AND by zero strategy weight here.
    "bear":     {"ema_trend": 0.00, "vwap_momentum": 0.00, "bb_squeeze": 0.00, "bb_mean_rev": 0.00, "vwap_momentum_short": 1.00, "breakout_short": 1.00},
    "sideways": {"ema_trend": 0.00, "vwap_momentum": 0.55, "rs_continuation": 0.25, "bb_squeeze": 0.00, "bb_mean_rev": 0.45, "vwap_momentum_short": 0.00, "breakout_short": 0.00},
    "choppy":   {"ema_trend": 0.00, "vwap_momentum": 0.00, "bb_squeeze": 0.00, "bb_mean_rev": 0.00, "vwap_momentum_short": 0.50, "breakout_short": 0.50},
}

# Minimum combined score to emit a signal
MIN_SIGNAL_SCORE = 60.0


class RegimeEngine:
    """
    Master strategy router that dynamically weights sub-strategies per regime.

    Usage:
        engine = RegimeEngine(exchange)
        signals = await engine.scan(candidates, regime="bull")
    """

    def __init__(self, exchange, config: dict | None = None):
        self.exchange = exchange
        self.config = config or {}
        self._last_regime = "sideways"
        self._regime_switch_time = time.time()
        self._runtime_weight_mult: dict[str, dict[str, float]] = {}

        # Import strategies here to avoid circular imports
        from .ema_trend import EMATrendStrategy
        from .bb_mean_rev import BBMeanRevStrategy
        from .vwap_momentum import VWAPMomentumStrategy
        from .vwap_momentum_short import VWAPMomentumShortStrategy
        from .bb_squeeze import BBSqueezeStrategy
        from .breakout_short import BreakoutShortStrategy
        from .rs_continuation import RSContinuationStrategy

        self._strategies: dict[str, BaseStrategy] = {
            "ema_trend": EMATrendStrategy(exchange, config),
            "bb_mean_rev": BBMeanRevStrategy(exchange, config),
            "vwap_momentum": VWAPMomentumStrategy(exchange, config),
            "rs_continuation": RSContinuationStrategy(exchange, config),
            "vwap_momentum_short": VWAPMomentumShortStrategy(exchange, config),
            "bb_squeeze": BBSqueezeStrategy(exchange, config),
            "breakout_short": BreakoutShortStrategy(exchange, config),
        }
        logger.info(
            f"[RegimeEngine] Initialized with {len(self._strategies)} strategies: "
            f"{list(self._strategies.keys())}"
        )

    def set_runtime_weight_overrides(
        self, weight_mult: dict[str, dict[str, float]] | None = None
    ):
        cleaned: dict[str, dict[str, float]] = {}
        for regime, weights in (weight_mult or {}).items():
            if not isinstance(weights, dict):
                continue
            cleaned[str(regime)] = {
                str(strategy): max(0.0, min(1.25, float(mult)))
                for strategy, mult in weights.items()
            }
        self._runtime_weight_mult = cleaned

    def clear_runtime_weight_overrides(self):
        self._runtime_weight_mult = {}

    def get_runtime_weight_multiplier(self, regime: str, strategy: str) -> float:
        return float(self._runtime_weight_mult.get(regime, {}).get(strategy, 1.0))

    def get_effective_weights(self, regime: str = "sideways") -> dict[str, float]:
        base = REGIME_WEIGHTS.get(regime, REGIME_WEIGHTS["sideways"])
        mults = self._runtime_weight_mult.get(regime, {})
        return {
            name: max(0.0, min(1.0, float(weight) * max(0.0, float(mults.get(name, 1.0)))))
            for name, weight in base.items()
        }

    async def scan(
        self,
        candidates: list[dict],
        regime: str = "sideways",
        max_signals: int = 5,
        breadth: Optional[dict] = None,
    ) -> list[StrategySignal]:
        """
        Run all regime-appropriate strategies on candidates, merge and rank signals.

        Args:
            candidates: list of watcher candidate dicts with OHLCV data
            regime: current market regime from BigBrother
            max_signals: max signals to return

        Returns:
            List of StrategySignal sorted by weighted score
        """
        t0 = time.monotonic()

        # Track regime changes
        if regime != self._last_regime:
            logger.info(
                f"[RegimeEngine] Regime switch: {self._last_regime} → {regime} "
                f"(held {time.time() - self._regime_switch_time:.0f}s)"
            )
            self._last_regime = regime
            self._regime_switch_time = time.time()

        weights = self.get_effective_weights(regime)

        # v9.18: RS continuation only when breadth confirms broad rally
        rs_strat = self._strategies.get("rs_continuation")
        if rs_strat and weights.get("rs_continuation", 0) > 0:
            from src.config import get_settings

            cfg = get_settings()
            pct_up5 = float((breadth or {}).get("pct_up5") or 0.0)
            min_br = float(cfg.rs_continuation_min_breadth_pct) / 100.0
            if not cfg.rs_continuation_enabled or pct_up5 < min_br:
                weights = dict(weights)
                weights["rs_continuation"] = 0.0

        # Only run strategies with weight > 0 for this regime
        active = {name: strat for name, strat in self._strategies.items()
                  if weights.get(name, 0) > 0}

        if not active:
            return []

        # Merge watcher candidates with RS leader scan (independent of pullback rank)
        all_candidates = list(candidates)
        seen = {c.get("symbol") for c in all_candidates if c.get("symbol")}
        rs_active = active.get("rs_continuation")
        if rs_active and hasattr(rs_active, "fetch_extra_candidates"):
            extra = await rs_active.fetch_extra_candidates(regime, breadth)
            for cand in extra:
                sym = cand.get("symbol")
                if sym and sym not in seen:
                    seen.add(sym)
                    all_candidates.append(cand)

        need_5m = "rs_continuation" in active
        symbol_data = await self._fetch_all_ohlcv(all_candidates, include_5m=need_5m)

        # Run active strategies in parallel
        tasks = {
            name: strat.analyze(symbol_data, regime)
            for name, strat in active.items()
        }
        results = await asyncio.gather(*tasks.values(), return_exceptions=True)

        # Collect and weight signals
        all_signals: list[tuple[float, StrategySignal]] = []
        for name, result in zip(tasks.keys(), results):
            if isinstance(result, Exception):
                logger.warning(f"[RegimeEngine] {name} error: {result}")
                continue
            if not isinstance(result, list):
                continue
            w = weights.get(name, 0)
            for sig in result:
                # Weighted score = strategy confidence × regime weight
                weighted = sig.score * (0.5 + 0.5 * w)  # weight boosts, doesn't dominate
                all_signals.append((weighted, sig))

        # Deduplicate: keep best per symbol
        best_per_symbol: dict[str, tuple[float, StrategySignal]] = {}
        for weighted, sig in all_signals:
            existing = best_per_symbol.get(sig.symbol)
            if existing is None or weighted > existing[0]:
                best_per_symbol[sig.symbol] = (weighted, sig)

        # Filter by minimum score and sort
        qualified = [
            (w, s) for w, s in best_per_symbol.values()
            if s.score >= MIN_SIGNAL_SCORE
        ]
        qualified.sort(key=lambda x: x[0], reverse=True)
        top = [sig for _, sig in qualified[:max_signals]]

        elapsed = time.monotonic() - t0
        if top:
            summary = [(s.symbol, s.strategy, f"{s.score:.0f}") for s in top]
            logger.info(
                f"[RegimeEngine] {regime} regime | {len(top)} signals from "
                f"{list(active.keys())} [{elapsed:.1f}s]: {summary}"
            )
        else:
            logger.debug(
                f"[RegimeEngine] {regime} regime | 0 signals from "
                f"{list(active.keys())} [{elapsed:.1f}s]"
            )

        return top

    async def _fetch_all_ohlcv(
        self, candidates: list[dict], include_5m: bool = False
    ) -> dict[str, dict[str, np.ndarray]]:
        """
        Fetch OHLCV for all candidate symbols.
        Returns: {symbol: {"1h": np.ndarray, "4h": np.ndarray, "5m": ...}}
        """
        symbol_data: dict[str, dict[str, np.ndarray]] = {}
        timeframes = ["1h", "4h"]
        if include_5m:
            timeframes = ["5m", "1h", "4h"]

        async def _fetch_one(symbol: str, tf: str):
            try:
                candles = await self.exchange.fetch_ohlcv(symbol, tf, limit=200)
                if candles and len(candles) >= 30:
                    return symbol, tf, np.array(candles, dtype=float)
            except Exception:
                pass
            return symbol, tf, None

        # Batch fetch — limit concurrency to avoid rate limits
        tasks = []
        for cand in candidates:
            sym = cand["symbol"]
            for tf in timeframes:
                tasks.append(_fetch_one(sym, tf))

        results = await asyncio.gather(*tasks)
        for sym, tf, data in results:
            if data is not None:
                if sym not in symbol_data:
                    symbol_data[sym] = {}
                symbol_data[sym][tf] = data

        return symbol_data

    def check_exit(self, symbol: str, position: dict, current_price: float,
                   regime: str = "sideways") -> Optional[str]:
        """Route exit check to the strategy that opened this position."""
        strat_name = position.get("strategy", "")
        strat = self._strategies.get(strat_name)
        if strat:
            return strat.check_exit(position, current_price, regime)
        return None

    @property
    def strategy_names(self) -> list[str]:
        return list(self._strategies.keys())

    def get_status(self, regime: str = "sideways") -> dict:
        weights = self.get_effective_weights(regime)
        return {
            "regime": regime,
            "weights": weights,
            "runtime_weight_mult": self._runtime_weight_mult.get(regime, {}),
            "strategies": list(self._strategies.keys()),
            "active": [n for n, w in weights.items() if w > 0],
            "last_regime_switch": self._regime_switch_time,
        }
