"""
AnalyzerAgent — Multi-timeframe technical analysis.
Takes watcher candidates and performs deep TA across 5m/15m/1h/4h.
Outputs setup type, ta_score, entry_zone, and ML features.
"""
import time
from typing import Optional
from loguru import logger
import numpy as np

from .config import get_settings
from .exchange_ccxt import ExchangeConnector
from .redis_client import RedisClient
from .watcher import _compute_rsi, _compute_macd_hist, _compute_obv, _ema
from .metrics import signals_generated


SETUP_TYPES = [
    "breakout",
    "momentum",
    "pullback",
    "mean_reversion",
    "consolidation_breakout",
    "neutral",
]


class AnalyzerAgent:
    """Multi-timeframe TA agent producing scored setups with entry zones."""

    def __init__(
        self,
        exchange: ExchangeConnector,
        redis: Optional[RedisClient] = None,
        timeframes: list[str] = None,
        min_score: float = 30.0,
        top_n: int = 5,
    ):
        self.exchange = exchange
        self.redis = redis
        self.timeframes = timeframes or ["5m", "15m", "1h", "4h"]
        self.min_score = min_score
        self.top_n = top_n

    async def is_long_dump_blocked(self, symbol: str) -> bool:
        """Return True when 5m structure is actively dumping (0/5 green candles)."""
        try:
            ohlcv = await self.exchange.fetch_ohlcv(symbol, "5m", limit=10)
            if not ohlcv or len(ohlcv) < 6:
                return False
            closes = [float(c[4]) for c in ohlcv]
            green_count = sum(
                1 for i in range(-5, 0) if closes[i] > closes[i - 1]
            )
            return green_count < 1
        except Exception as e:
            logger.debug(f"[Analyzer] dump gate check failed for {symbol}: {e}")
            return False

    async def analyze(
        self,
        candidates: list[dict],
        regime: str = "sideways",
        breadth: Optional[dict] = None,
    ) -> list[dict]:
        """
        Run multi-timeframe TA on top watcher candidates.
        Returns list of setups sorted by ta_score descending.
        """
        t0 = time.monotonic()
        results = []

        # Regime boost removed — RSI/EMA/MACD hard gates handle quality control.
        # Small bear-only penalty (3 pts) prevents worst setups without freezing everything.
        # Sideways boost removed: individual tokens can momentum-run even in flat markets.
        regime_boost = {"bull": 0, "sideways": 0, "bear": 3, "choppy": 5}.get(regime, 0)
        effective_min_score = self.min_score + regime_boost

        for candidate in candidates:
            setup = await self._analyze_symbol(candidate, regime=regime, breadth=breadth)
            if setup and setup["ta_score"] >= effective_min_score:
                results.append(setup)

        results.sort(key=lambda x: x["ta_score"], reverse=True)
        top = results[: self.top_n]

        elapsed = time.monotonic() - t0
        signals_generated.labels(agent="analyzer").inc(len(top))
        logger.info(f"[Analyzer] Analyzed {len(candidates)} candidates → {len(top)} setups [{elapsed:.1f}s]")
        return top

    async def _analyze_symbol(
        self,
        candidate: dict,
        regime: str = "sideways",
        breadth: Optional[dict] = None,
    ) -> Optional[dict]:
        symbol = candidate["symbol"]
        price = candidate.get("price", 0.0)
        if price <= 0:
            logger.debug(f"[Analyzer] {symbol} skip: price={price}")
            return None

        tf_data = {}
        tf_counts = {}
        for tf in self.timeframes:
            candles = await self._fetch_ohlcv_cached(symbol, tf, 200)
            count = len(candles) if candles else 0
            tf_counts[tf] = count
            if candles and count >= 50:
                tf_data[tf] = np.array(candles, dtype=float)

        if not tf_data or "5m" not in tf_data:
            logger.info(f"[Analyzer] {symbol} skip: insufficient OHLCV {tf_counts}")
            return None

        direction = candidate.get("direction", "long")

        ta_scores = {}
        for tf, data in tf_data.items():
            ta_scores[tf] = self._compute_tf_score(data, direction=direction)

        # Momentum trading: 15m + 1h dominate — they catch real-time moves.
        # 4h defines trend direction but lags too much for entry timing.
        # 5m captures immediate momentum (higher than before — momentum is NOW).
        weights = {"5m": 0.15, "15m": 0.30, "1h": 0.35, "4h": 0.20}
        total_weight = sum(weights[tf] for tf in ta_scores)
        ta_score = sum(ta_scores[tf] * weights[tf] for tf in ta_scores) / total_weight

        # ATR from 1h for stop sizing — 5m ATR is too noisy and places stops
        # within normal market microstructure, causing immediate stop-outs.
        # 1h ATR captures meaningful volatility over a tradeable timeframe.
        data_5m = tf_data["5m"]
        atr_src = tf_data.get("1h", data_5m)
        atr = _compute_atr(atr_src[:, 2], atr_src[:, 3], atr_src[:, 4], 14)

        # Support / resistance from 1h or 15m
        sr_tf = tf_data.get("1h", tf_data.get("15m", data_5m))
        support, resistance = _compute_support_resistance(sr_tf[:, 2], sr_tf[:, 3], sr_tf[:, 4])

        # ── v6.0 OVERHAUL: 4H EMA99 trend filter ──────────────────────────
        # Only go long when price is above 4H EMA99 (or within 2% tolerance).
        # Only go short when price is below 4H EMA99 (or within 2% tolerance).
        # EMA99 captures the macro trend — trading against it is the #1 loss source.
        if "4h" in tf_data:
            closes_4h = tf_data["4h"][:, 4]
            if len(closes_4h) >= 99:
                ema99_4h = _ema(closes_4h, 99)
                cfg = get_settings()
                _rally = bool(
                    breadth
                    and float(breadth.get("pct_up5") or 0) >= cfg.breadth_rally_pct_up5
                    and float(breadth.get("median_24h") or 0) >= cfg.breadth_rally_median_24h
                )
                _tol = cfg.ema99_rally_tolerance if _rally else 0.98
                if direction == "long" and closes_4h[-1] < ema99_4h * _tol:
                    logger.info(
                        f"[Analyzer] {symbol} BLOCKED: price {closes_4h[-1]:.6f} "
                        f"< 4H EMA99 {ema99_4h:.6f} * {_tol:.2f} (below macro trend)"
                    )
                    return None
                elif (
                    direction == "long"
                    and _rally
                    and closes_4h[-1] < ema99_4h * 0.98
                ):
                    logger.info(
                        f"[Analyzer] {symbol} EMA99 RALLY TOLERANCE: price {closes_4h[-1]:.6f} "
                        f"between EMA99*{cfg.ema99_rally_tolerance:.2f} and EMA99*0.98 "
                        f"(ema99={ema99_4h:.6f}, breadth pct_up5={float(breadth.get('pct_up5') or 0):.1%})"
                    )
                elif direction == "short" and closes_4h[-1] > ema99_4h * 1.02:
                    logger.info(
                        f"[Analyzer] {symbol} SHORT BLOCKED: price {closes_4h[-1]:.6f} "
                        f"> 4H EMA99 {ema99_4h:.6f} * 1.02 (above macro trend)"
                    )
                    return None

        # ── ANTI-CHASE: hard pullback-from-high gate ──────────────────────────
        # If price has already peaked and pulled back >3% from recent high,
        # the pump is OVER — do NOT enter regardless of other signals.
        # This is the #1 fix for DUSDT/PROMPTUSDT "bought the top" entries.
        _closes_5m = data_5m[:, 4]
        _highs_5m = data_5m[:, 2]
        _lows_5m = data_5m[:, 3]
        if direction == "long" and len(_highs_5m) >= 12:
            _recent_high = float(np.max(_highs_5m[-12:]))
            _current = float(_closes_5m[-1])
            if _recent_high > 0:
                _pullback_pct = (_recent_high - _current) / _recent_high * 100.0
                if _pullback_pct >= 5.0:
                    logger.info(
                        f"[Analyzer] {symbol} BLOCKED: price {_current:.6f} is {_pullback_pct:.1f}% "
                        f"below 1h high {_recent_high:.6f} — pump already topped"
                    )
                    return None
        # ── SHORT: anti-chase bounce gate — block shorting tokens recovering from lows ──
        elif direction == "short" and len(_lows_5m) >= 12:
            _recent_low = float(np.min(_lows_5m[-12:]))
            _current = float(_closes_5m[-1])
            if _recent_low > 0:
                _bounce_pct = (_current - _recent_low) / _recent_low * 100.0
                if _bounce_pct >= 3.0:
                    logger.info(
                        f"[Analyzer] {symbol} SHORT BLOCKED: price {_current:.6f} is {_bounce_pct:.1f}% "
                        f"above 1h low {_recent_low:.6f} — dump already bottomed"
                    )
                    return None

        # ── SHORT: Anti-Squeeze Volatility Filter & Majors restriction ──
        if direction == "short":
            base_coin = symbol.split("/")[0].split(":")[0]
            _major_short_pairs = {"BTC", "ETH", "SOL", "BNB", "DOGE", "XRP", "ADA"}
            
            data_1h = tf_data.get("1h")
            if data_1h is None:
                return None
                
            if base_coin not in _major_short_pairs:
                # If it's a minor altcoin, apply extremely strict volatility filter to prevent squeezes
                _highs_1h = data_1h[:, 2]
                _lows_1h = data_1h[:, 3]
                if len(_highs_1h) >= 4:
                    _recent_max_high = float(np.max(_highs_1h[-4:]))
                    _recent_min_low = float(np.min(_lows_1h[-4:]))
                    if _recent_min_low > 0:
                        _volatility_pct = (_recent_max_high - _recent_min_low) / _recent_min_low * 100.0
                        if _volatility_pct > 8.0:
                            logger.info(
                                f"[Analyzer] {symbol} SHORT BLOCKED: Minor altcoin high volatility ({_volatility_pct:.1f}% spread in 4h) — prone to short squeezes"
                            )
                            return None
                        
                # Additional strict filter for altcoins: 1H return shouldn't be positive at all (squeeze in progress)
                _current_1h_close = float(data_1h[-1, 4])
                _current_1h_open = float(data_1h[-1, 1])
                if _current_1h_open > 0:
                    _return_1h_alt = (_current_1h_close - _current_1h_open) / _current_1h_open * 100.0
                    if _return_1h_alt > 0.5:
                        logger.info(f"[Analyzer] {symbol} SHORT BLOCKED: Minor altcoin showing relief bounce ({_return_1h_alt:.1f}%)")
                        return None

        # ── Momentum fast-track: >2% 1h return bypasses EMA/MACD gates ────────
        # When price is ACTUALLY pumping NOW, lagging indicators haven't confirmed.
        # But fast-track must verify the move is STILL ACTIVE — not a completed pump.
        # Exhaustion checks prevent entering dying pumps (DUSDT/PROMPTUSDT pattern).
        _fast_track = False
        _return_1h = 0.0
        if len(_closes_5m) >= 13:
            _return_1h = (_closes_5m[-1] - _closes_5m[-13]) / _closes_5m[-13] * 100.0
            # ── SHORT fast-track: < -2% 1h return = active dump ──────────────
            if direction == "short" and _return_1h <= -2.0:
                _ft_low = float(np.min(_lows_5m[-12:])) if len(_lows_5m) >= 12 else _closes_5m[-1]
                _ft_bounce = (_closes_5m[-1] - _ft_low) / _ft_low * 100.0 if _ft_low > 0 else 0
                _ft_near_low = _ft_bounce < 2.5
                _ft_red_count = 0
                if len(_closes_5m) >= 4:
                    _ft_red_count = sum(1 for i in range(-3, 0) if _closes_5m[i] < _closes_5m[i - 1])
                _ft_candles_ok = _ft_red_count >= 2 or (_return_1h <= -5.0 and _ft_red_count >= 1)
                _ft_rsi = _compute_rsi(_closes_5m, 14) if len(_closes_5m) >= 15 else 50.0
                _ft_rsi_ok = 10 < _ft_rsi < 55  # bearish zone, not yet totally oversold
                if _ft_near_low and _ft_candles_ok and _ft_rsi_ok:
                    _fast_track = True
                    logger.info(
                        f"[Analyzer] {symbol} SHORT FAST-TRACK: 1h return {_return_1h:.1f}% "
                        f"bounce={_ft_bounce:.1f}% red={_ft_red_count}/3 RSI={_ft_rsi:.0f} — approved"
                    )
                else:
                    logger.info(
                        f"[Analyzer] {symbol} SHORT FAST-TRACK DENIED: 1h return {_return_1h:.1f}% "
                        f"but bounce={_ft_bounce:.1f}% red={_ft_red_count}/3 RSI={_ft_rsi:.0f} — "
                        f"dump exhausting, applying normal gates"
                    )
            elif direction != "short" and _return_1h >= 2.0:
                # Exhaustion check 1: price must be within 2.5% of recent 1h high
                # If it's already pulled back more, the move is dying
                _ft_high = float(np.max(_highs_5m[-12:])) if len(_highs_5m) >= 12 else _closes_5m[-1]
                _ft_pullback = (_ft_high - _closes_5m[-1]) / _ft_high * 100.0 if _ft_high > 0 else 0
                _ft_near_high = _ft_pullback < 2.5

                # Exhaustion check 2: candle quality — at least 2/3 green candles required
                # green=1/3 means 2 of last 3 candles are red = topping pattern (GUA/SAHARA bug).
                # Exception: very strong pumps (>=5% 1h) tolerate 1/3 green — move is so powerful
                # one doji is acceptable.
                _ft_green_count = 0
                if len(_closes_5m) >= 4:
                    _ft_green_count = sum(1 for i in range(-3, 0) if _closes_5m[i] > _closes_5m[i - 1])
                _ft_candles_ok = _ft_green_count >= 2 or (_return_1h >= 3.0 and _ft_green_count >= 1)

                # Exhaustion check 3: 5m RSI must be in momentum zone (>45)
                # Pullback + candle checks are the REAL dying-pump protection.
                # RSI cap is tiered by strength: strong pumps (≥5%) tolerate RSI up to 96,
                # moderate (2-5%) up to 92. CYS +15.2%/RSI=94 was blocked at 82 — lost profits.
                # RSI <45 = momentum has already faded
                _ft_rsi = _compute_rsi(_closes_5m, 14) if len(_closes_5m) >= 15 else 50.0
                _ft_rsi_cap = 96.0 if _return_1h >= 5.0 else 92.0
                _ft_rsi_ok = 45 < _ft_rsi < _ft_rsi_cap

                if _ft_near_high and _ft_candles_ok and _ft_rsi_ok:
                    _fast_track = True
                    logger.info(
                        f"[Analyzer] {symbol} FAST-TRACK: 1h return +{_return_1h:.1f}% "
                        f"pullback={_ft_pullback:.1f}% green={_ft_green_count}/3 RSI={_ft_rsi:.0f} — approved"
                    )
                else:
                    logger.info(
                        f"[Analyzer] {symbol} FAST-TRACK DENIED: 1h return +{_return_1h:.1f}% "
                        f"but pullback={_ft_pullback:.1f}% green={_ft_green_count}/3 RSI={_ft_rsi:.0f} — "
                        f"pump exhausting, applying normal gates"
                    )

        # ── Global Safety Filters (Replaced strict EMA gates to support multi-strategy) ──
        if direction == "long" and not _fast_track:
            if "1h" not in tf_data:
                logger.debug(f"[Analyzer] {symbol} filtered: missing 1h data")
                return None
            _c1h = tf_data["1h"][:, 4]
            if len(_c1h) < 30:
                logger.debug(f"[Analyzer] {symbol} filtered: insufficient 1h data")
                return None
                
            # Basic Safety 1: No active dump catching (free-falling knives)
            _green_count = sum(1 for i in range(-5, 0) if _closes_5m[i] > _closes_5m[i - 1])
            if _green_count < 1:
                logger.info(f"[Analyzer] {symbol} BLOCKED: 5m candles actively dumping (0/5 green)")
                return None
                
            # Basic Safety 2: Market hasn't completely died (RSI > 30)
            _rsi_1h = _compute_rsi(_c1h, 14)
            if _rsi_1h < 30:
                logger.info(f"[Analyzer] {symbol} BLOCKED: 1H RSI {_rsi_1h:.1f} severely oversold, trend structure broken")
                return None
                
        elif direction == "short" and not _fast_track:
            if "1h" not in tf_data:
                logger.debug(f"[Analyzer] {symbol} SHORT filtered: missing 1h data")
                return None
            _c1h = tf_data["1h"][:, 4]
            if len(_c1h) < 30:
                logger.debug(f"[Analyzer] {symbol} SHORT filtered: insufficient 1h data")
                return None
                
            # Basic Safety 1: No active pump catching (rockets)
            _red_count = sum(1 for i in range(-5, 0) if _closes_5m[i] < _closes_5m[i - 1])
            if _red_count < 1:
                logger.info(f"[Analyzer] {symbol} SHORT BLOCKED: 5m candles actively pumping (0/5 red)")
                return None
                
            # Basic Safety 2: Market isn't insanely overbought (RSI < 70)
            # If RSI is 80+, it's a parabolic pump and too dangerous to short without fast-track
            _rsi_1h = _compute_rsi(_c1h, 14)
            if _rsi_1h > 70:
                logger.info(f"[Analyzer] {symbol} SHORT BLOCKED: 1H RSI {_rsi_1h:.1f} severely overbought, wait for break")
                return None

        # Setup classification
        setup_type = self._finalize_setup_type(
            self._classify_setup(tf_data, ta_scores, direction), _fast_track, direction
        )
        if setup_type is None:
            return None

        # Entry zone
        entry_zone = self._compute_entry_zone(price, atr, support, resistance, setup_type)
        if entry_zone is None:
            return None

        # Fast-track bonus: lagging TA indicators (EMA/MACD/OBV) haven't caught up
        # with the rapid momentum move. The fast-track approval (2%+ return, near high,
        # green candles, RSI in zone) IS the quality signal. +15 pts compensates for lag.
        if _fast_track:
            ta_score = min(100.0, ta_score + 15.0)

        # Funding Bias Filter (Phase 3)
        # Check 8h funding rate. If > 0.1%, longs are paying heavily (crowded long). Deduct 20 pts.
        funding_rate = 0.0
        try:
            if hasattr(self.exchange, "fetch_funding_rate"):
                funding_rate = await self.exchange.fetch_funding_rate(symbol)
        except Exception as e:
            logger.debug(f"[Analyzer] Failed to fetch funding rate for {symbol}: {e}")

        if direction == "long" and funding_rate > 0.001:
            logger.info(f"[Analyzer] {symbol} FUNDING PENALTY: 8h funding {funding_rate*100:.3f}% > 0.1%. Deducting 20 pts.")
            ta_score -= 20.0
        elif direction == "short" and funding_rate < -0.001:
            logger.info(f"[Analyzer] {symbol} SHORT FUNDING PENALTY: 8h funding {funding_rate*100:.3f}% < -0.1%. Deducting 20 pts.")
            ta_score -= 20.0

        # ML features
        features = self._extract_ml_features(tf_data, candidate)

        return {
            "symbol": symbol,
            "setup_type": setup_type,
            "ta_score": round(ta_score, 2),
            "ta_scores_by_tf": {k: round(v, 2) for k, v in ta_scores.items()},
            "entry_zone": entry_zone,
            "atr": round(atr, 8),
            "support": round(support, 8),
            "resistance": round(resistance, 8),
            "price": price,
            "watcher_score": candidate.get("score", 0.0),
            "rsi_5m": candidate.get("rsi", 50.0),
            "passed_5m_dump_gate": True,
            "vol_usd": candidate.get("vol_usd", 0.0),
            "vol_ratio": candidate.get("vol_ratio", 1.0),
            "pct_change_24h": candidate.get("pct_change_24h", 0.0),
            "direction": direction,
            "features": features,
            "timestamp": int(time.time()),
        }

    def _compute_tf_score(self, data: np.ndarray, direction: str = "long") -> float:
        closes = data[:, 4]
        volumes = data[:, 5]
        score = 0.0

        # RSI
        rsi = _compute_rsi(closes, 14)
        if direction == "long":
            if 45 <= rsi <= 70:
                score += 20.0 * (1.0 - abs(rsi - 57.5) / 12.5)
            elif rsi < 45:
                score += max(0.0, 20.0 * (rsi - 30) / 15.0)
            else:
                score += max(0.0, 20.0 * (80 - rsi) / 10.0)
        else:
            # Short direction: reward lower RSI (but not extreme oversold)
            if 30 <= rsi <= 55:
                score += 20.0 * (1.0 - abs(rsi - 42.5) / 12.5)
            elif rsi > 55:
                score += max(0.0, 20.0 * (70 - rsi) / 15.0)
            else:
                score += max(0.0, 20.0 * (rsi - 20) / 10.0)

        # MACD
        macd_hist = _compute_macd_hist(closes, 12, 26, 9)
        if direction == "long":
            score += min(20.0, max(0.0, macd_hist * 100.0)) if macd_hist > 0 else 0.0
        else:
            score += min(20.0, max(0.0, -macd_hist * 100.0)) if macd_hist < 0 else 0.0

        # EMA alignment
        ema9 = _ema(closes, 9)
        ema21 = _ema(closes, 21)
        ema50 = _ema(closes, 50) if len(closes) >= 50 else None
        if direction == "long":
            if ema50 is not None and ema9 > ema21 > ema50:
                score += 20.0
            elif ema9 > ema21:
                score += 10.0
        else:
            if ema50 is not None and ema9 < ema21 < ema50:
                score += 20.0
            elif ema9 < ema21:
                score += 10.0

        # Volume spike
        avg_vol = float(np.mean(volumes[-20:])) if len(volumes) >= 20 else float(np.mean(volumes))
        vol_ratio = float(volumes[-1]) / avg_vol if avg_vol > 0 else 1.0
        score += min(20.0, max(0.0, (vol_ratio - 1.0) * 10.0))

        # OBV trend
        obv = _compute_obv(closes, volumes)
        if len(obv) >= 10:
            obv_slope = (obv[-1] - obv[-10]) / (abs(obv[-10]) + 1e-9)
            if direction == "long":
                score += min(20.0, max(0.0, obv_slope * 20.0))
            else:
                score += min(20.0, max(0.0, -obv_slope * 20.0))

        return min(100.0, score)

    def _finalize_setup_type(self, setup_type: str, fast_track: bool, direction: str = "long") -> Optional[str]:
        if setup_type != "neutral":
            # v9.27: FAST-TRACK approves pullback-shaped entries — relabel momentum
            # so live playbook does not shadow-drop at merge (merged=0 bug).
            if fast_track and direction == "long" and setup_type == "momentum":
                return "pullback"
            return setup_type
        if fast_track:
            return "momentum_short" if direction == "short" else "pullback"
        return None

    def _classify_setup(self, tf_data: dict, ta_scores: dict, direction: str = "long") -> str:
        score_5m = ta_scores.get("5m", 0.0)
        score_1h = ta_scores.get("1h", 0.0)
        score_4h = ta_scores.get("4h", 0.0)

        data_5m = tf_data.get("5m")
        if data_5m is None:
            return "neutral"

        closes = data_5m[:, 4]
        volumes = data_5m[:, 5]
        rsi = _compute_rsi(closes, 14)
        avg_vol = float(np.mean(volumes[-20:])) if len(volumes) >= 20 else 1.0
        vol_spike = float(volumes[-1]) / avg_vol if avg_vol > 0 else 1.0

        # Bollinger Band width for consolidation
        if len(closes) >= 20:
            bb_mean = float(np.mean(closes[-20:]))
            bb_std = float(np.std(closes[-20:]))
            bb_width = (2 * bb_std) / bb_mean if bb_mean > 0 else 0.1
        else:
            bb_width = 0.05

        # ── Setup classification — CALIBRATED for actual market conditions ────
        # Old thresholds (score_4h>=60, score_1h>=55) were only met in strong bull
        # runs, causing 100% neutral classification in sideways/bear markets.
        # New thresholds: achievable with moderate signals across timeframes.

        if direction == "long":
            # BREAKOUT: strong 4h + 1h alignment + volume expansion
            if score_4h >= 50 and score_1h >= 40 and rsi >= 50 and vol_spike >= 1.3:
                return "breakout"

            # MOMENTUM: 4h trend established OR 1h+5m confluence OR relative-strength intra-day surge.
            # RSI bounds match the 40-92 filter gate — tokens at RSI 72-90 are peak momentum, not top.
            elif (
                (score_4h >= 40 and score_1h >= 35 and 42 <= rsi <= 92)
                or (score_4h >= 35 and score_5m >= 30 and 48 <= rsi <= 92)
                or (score_5m >= 42 and score_1h >= 30 and 50 <= rsi <= 92)
            ):
                return "momentum"

            # PULLBACK: strong 4h trend but RSI dipped — potential re-entry
            elif score_4h >= 45 and rsi < 48:
                return "pullback"

            # CONSOLIDATION BREAKOUT: volume surge out of tight range
            elif bb_width < 0.035 and vol_spike >= 1.8:
                return "consolidation_breakout"
        else:
            # MOMENTUM SHORT: 4h downtrend established OR 1h+5m bearish confluence
            # RSI bounds mirror long momentum: peak downside momentum is RSI 15-35.
            if (
                (score_4h >= 40 and score_1h >= 35 and 8 <= rsi <= 58)
                or (score_4h >= 35 and score_5m >= 30 and 8 <= rsi <= 52)
                or (score_5m >= 42 and score_1h >= 30 and 8 <= rsi <= 50)
            ):
                return "momentum_short"

        return "neutral"

    def _compute_entry_zone(
        self,
        price: float,
        atr: float,
        support: float,
        resistance: float,
        setup_type: str,
    ) -> Optional[dict]:
        if atr <= 0:
            return None

        if setup_type in ("breakout", "consolidation_breakout"):
            entry = price
            stop_loss = price - 1.5 * atr
            take_profit_1 = price + 2.0 * (price - stop_loss)
            take_profit_2 = price + 5.0 * (price - stop_loss)
        elif setup_type == "momentum":
            entry = price
            stop_loss = price - 1.8 * atr
            take_profit_1 = price + 2.0 * (price - stop_loss)
            take_profit_2 = price + 4.0 * (price - stop_loss)
        elif setup_type == "momentum_short":
            entry = price
            stop_loss = price + 1.8 * atr
            take_profit_1 = price - 2.0 * (stop_loss - price)
            take_profit_2 = price - 4.0 * (stop_loss - price)
        elif setup_type == "pullback":
            entry = price
            stop_loss = max(support - 0.5 * atr, price - 2.0 * atr)
            take_profit_1 = price + 2.0 * (price - stop_loss)
            take_profit_2 = price + 5.0 * (price - stop_loss)
        elif setup_type == "mean_reversion":
            entry = price
            stop_loss = price - 1.2 * atr
            take_profit_1 = price + 1.5 * (price - stop_loss)
            take_profit_2 = price + 3.0 * (price - stop_loss)
        else:
            entry = price
            stop_loss = price - 2.0 * atr
            take_profit_1 = price + 2.0 * (price - stop_loss)
            take_profit_2 = price + 4.0 * (price - stop_loss)

        _is_short = setup_type == "momentum_short"

        if _is_short:
            if stop_loss <= entry:
                return None
            risk_per_unit = stop_loss - entry
        else:
            if stop_loss >= entry:
                return None
            risk_per_unit = entry - stop_loss

        # ── Enforce minimum 2% stop distance ──────────────────────────────────
        # ATR-based stops can be <1% on low-volatility tokens — these get hit
        # on normal market noise, creating constant stop-outs. Minimum = 2%.
        min_risk = entry * 0.02
        if risk_per_unit < min_risk:
            risk_per_unit = min_risk
            if _is_short:
                stop_loss = entry + risk_per_unit
                take_profit_1 = entry - 2.0 * risk_per_unit
                take_profit_2 = entry - 4.0 * risk_per_unit
            else:
                stop_loss = entry - risk_per_unit
                take_profit_1 = entry + 2.0 * risk_per_unit
                take_profit_2 = entry + 4.0 * risk_per_unit
        # ── Enforce maximum 2% stop distance (v9.2 universal SL cap) ────
        # vwap_momentum_breakout already caps at -2.0% in its own strategy file.
        # This applies the same cap to all legacy setups (momentum, pullback, breakout)
        # so no setup can carry a stop wider than 2% regardless of ATR. Live evidence:
        # HYPE bear-momentum 2026-05-18 used 3% uncapped SL → -$3.59.
        max_risk = entry * 0.02
        if risk_per_unit > max_risk:
            risk_per_unit = max_risk
            if _is_short:
                stop_loss = entry + risk_per_unit
                take_profit_1 = entry - 2.0 * risk_per_unit
                take_profit_2 = entry - 4.0 * risk_per_unit
            else:
                stop_loss = entry - risk_per_unit
                take_profit_1 = entry + 2.0 * risk_per_unit
                take_profit_2 = entry + 4.0 * risk_per_unit

        if _is_short:
            rr_ratio = (entry - take_profit_1) / risk_per_unit if risk_per_unit > 0 else 0.0
        else:
            rr_ratio = (take_profit_1 - entry) / risk_per_unit if risk_per_unit > 0 else 0.0

        # Reject setups where R:R is below 1.8 — not worth the risk
        if rr_ratio < 1.8:
            return None

        return {
            "entry": round(entry, 8),
            "stop_loss": round(stop_loss, 8),
            "take_profit_1": round(take_profit_1, 8),
            "take_profit_2": round(take_profit_2, 8),
            "risk_per_unit": round(risk_per_unit, 8),
            "rr_ratio": round(rr_ratio, 2),
        }

    def _extract_ml_features(self, tf_data: dict, candidate: dict) -> dict:
        features = {
            "rsi_5m": candidate.get("rsi", 50.0),
            "passed_5m_dump_gate": True,
            "vol_ratio_5m": candidate.get("vol_ratio", 1.0),
            "pct_change_24h": candidate.get("pct_change_24h", 0.0),
            "ema_aligned": float(candidate.get("ema_aligned", False)),
        }
        for tf, data in tf_data.items():
            closes = data[:, 4]
            features[f"rsi_{tf}"] = round(_compute_rsi(closes, 14), 1)
            features[f"macd_{tf}"] = round(_compute_macd_hist(closes, 12, 26, 9), 6)
        return features

    async def _fetch_ohlcv_cached(self, symbol: str, timeframe: str, limit: int) -> Optional[list]:
        if self.redis:
            cached = await self.redis.get_ohlcv(symbol, timeframe)
            if cached:
                return cached
        try:
            candles = await self.exchange.fetch_ohlcv(symbol, timeframe, limit=limit)
            if self.redis and candles:
                await self.redis.cache_ohlcv(symbol, timeframe, candles, ttl=240)
            return candles
        except Exception as e:
            logger.debug(f"[Analyzer] OHLCV fetch failed {symbol}/{timeframe}: {e}")
            return None


# ── Indicator helpers ────────────────────────────────────────────────────────

def _compute_atr(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, period: int = 14) -> float:
    if len(closes) < 2:
        return 0.0
    tr_list = []
    for i in range(1, len(closes)):
        hl = highs[i] - lows[i]
        hc = abs(highs[i] - closes[i - 1])
        lc = abs(lows[i] - closes[i - 1])
        tr_list.append(max(hl, hc, lc))
    tr = np.array(tr_list)
    if len(tr) < period:
        return float(np.mean(tr))
    return float(np.mean(tr[-period:]))


def _compute_support_resistance(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, lookback: int = 50) -> tuple:
    window = min(lookback, len(closes))
    recent_lows = lows[-window:]
    recent_highs = highs[-window:]
    support = float(np.min(recent_lows)) if len(recent_lows) > 0 else float(closes[-1]) * 0.95
    resistance = float(np.max(recent_highs)) if len(recent_highs) > 0 else float(closes[-1]) * 1.05
    return support, resistance
