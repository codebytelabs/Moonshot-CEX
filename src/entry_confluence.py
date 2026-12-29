"""
v9.13 — Multi-timeframe entry confluence scorer.

Fuses 1m / 5m / 15m / 1h / 4h context into a single 0–100 confidence score
so the bot can distinguish healthy pullbacks from rollover traps (e.g. STX).
"""
from __future__ import annotations

import logging
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Optional

import numpy as np

from .config import Settings, get_settings
from .watcher import _compute_macd_hist, _compute_rsi, _ema

logger = logging.getLogger(__name__)

TF_WEIGHTS = {
    "4h": 0.15,
    "1h": 0.30,
    "15m": 0.25,
    "5m": 0.20,
    "1m": 0.10,
}

# v9.15: On bull reversals, faster TFs lead; 15m structure lags the rip.
BULL_REVERSAL_TF_WEIGHTS = {
    "4h": 0.10,
    "1h": 0.25,
    "15m": 0.15,
    "5m": 0.30,
    "1m": 0.20,
}


@dataclass
class ConfluenceResult:
    score: float
    action: str  # full | half | skip | block
    macro_veto: bool
    tf_scores: dict[str, float] = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)
    adx_1h: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _clamp(v: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, v))


def _ohlcv_arrays(candles: np.ndarray) -> tuple[np.ndarray, ...]:
    return candles[:, 2], candles[:, 3], candles[:, 4], candles[:, 5]


def _rolling_vwap(highs, lows, closes, volumes, n: int = 24) -> float:
    h = highs[-n:]
    l = lows[-n:]
    c = closes[-n:]
    v = volumes[-n:]
    if len(v) == 0 or float(np.sum(v)) <= 0:
        return float(c[-1]) if len(c) else 0.0
    typical = (h + l + c) / 3.0
    return float(np.sum(typical * v) / np.sum(v))


def _higher_lows(lows: np.ndarray, n: int = 6) -> bool:
    seg = lows[-n:]
    if len(seg) < 3:
        return False
    return bool(seg[-1] > seg[-2] > seg[-3])


def _compute_adx(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, period: int = 14) -> float:
    if len(highs) < period + 2:
        return 0.0
    plus_dm: list[float] = []
    minus_dm: list[float] = []
    tr_list: list[float] = []
    for i in range(1, len(highs)):
        high_diff = float(highs[i] - highs[i - 1])
        low_diff = float(lows[i - 1] - lows[i])
        pdm = high_diff if high_diff > low_diff and high_diff > 0 else 0.0
        mdm = low_diff if low_diff > high_diff and low_diff > 0 else 0.0
        plus_dm.append(pdm)
        minus_dm.append(mdm)
        tr = max(
            float(highs[i] - lows[i]),
            abs(float(highs[i] - closes[i - 1])),
            abs(float(lows[i] - lows[i - 1])),
        )
        tr_list.append(tr)
    if len(tr_list) < period:
        return 0.0
    atr_s = sum(tr_list[:period])
    pdm_s = sum(plus_dm[:period])
    mdm_s = sum(minus_dm[:period])
    dx_list: list[float] = []
    for i in range(period, len(tr_list)):
        atr_s = atr_s - atr_s / period + tr_list[i]
        pdm_s = pdm_s - pdm_s / period + plus_dm[i]
        mdm_s = mdm_s - mdm_s / period + minus_dm[i]
        if atr_s <= 0:
            continue
        pdi = 100.0 * pdm_s / atr_s
        mdi = 100.0 * mdm_s / atr_s
        denom = pdi + mdi
        dx_list.append(abs(pdi - mdi) / denom * 100.0 if denom > 0 else 0.0)
    return float(sum(dx_list[-period:]) / min(period, len(dx_list))) if dx_list else 0.0


def compute_adx_1h(tf_data: dict[str, np.ndarray]) -> float:
    candles = tf_data.get("1h")
    if candles is None or len(candles) < 20:
        return 99.0
    highs, lows, closes, _ = _ohlcv_arrays(candles)
    return _compute_adx(highs, lows, closes, 14)


_VWAP_LONG_SETUPS = frozenset(
    {
        "vwap_momentum_breakout",
        "momentum",
        "breakout",
        "breakout_orb",
        "consolidation_breakout",
    }
)
_VWAP_LONG_STRATEGIES = frozenset({"vwap_momentum", "breakout"})


def is_vwap_long_setup(setup: dict) -> bool:
    setup_type = str(setup.get("setup_type") or "")
    strategy = str(setup.get("strategy") or "")
    return setup_type in _VWAP_LONG_SETUPS or strategy in _VWAP_LONG_STRATEGIES


def should_block_vwap_long(
    setup: dict,
    regime: str,
    effective_regime: str,
    cfg: Settings,
) -> bool:
    """Hard-block VWAP/momentum longs in choppy tape (v9.12 / v9.16 audit)."""
    if not cfg.choppy_block_vwap_long:
        return False
    if str(setup.get("direction", "long")) != "long":
        return False
    if not is_vwap_long_setup(setup):
        return False
    return regime == "choppy" or effective_regime == "choppy"


def is_mean_rev_setup(setup: dict) -> bool:
    setup_type = str(setup.get("setup_type") or "")
    strategy = str(setup.get("strategy") or "")
    return (
        setup_type in ("mean_reversion", "bb_mean_reversion")
        or strategy == "bb_mean_rev"
    )


def is_pullback_setup(setup: dict) -> bool:
    setup_type = str(setup.get("setup_type") or "")
    strategy = str(setup.get("strategy") or "")
    return setup_type in ("pullback", "ema_ribbon_pullback") or strategy == "pullback"


def passes_choppy_pause_bypass(setup: dict, cfg: Settings) -> bool:
    """v9.22: High-edge setups on weak tape — chase paths remain pause-blocked."""
    if not cfg.choppy_pause_bypass_enabled:
        return False
    if str(setup.get("direction", "long")) != "long":
        return False
    return is_pullback_setup(setup) or is_mean_rev_setup(setup)


def _median_tape_improving(breadth: Optional[dict], cfg: Settings) -> bool:
    median = float((breadth or {}).get("median_24h") or 0.0)
    return median > float(cfg.choppy_pause_bull_release_median_24h)


def _is_bull_reversal(regime: str, breadth: Optional[dict], cfg: Settings) -> bool:
    if regime != "bull" or not cfg.confluence_bull_reversal_mode:
        return False
    return _median_tape_improving(breadth, cfg)


def _breadth_lagging_release_regime(regime: str, breadth: Optional[dict], cfg: Settings) -> bool:
    """v9.15.1: Bull or sideways tape with positive 24h median — leaders rip before breadth."""
    if not _median_tape_improving(breadth, cfg):
        return False
    return regime in ("bull", "sideways")


def choppy_pause_breadth_threshold(
    regime: str,
    breadth: Optional[dict],
    cfg: Optional[Settings] = None,
) -> float:
    """v9.15: Lower pause bar when 24h median confirms tape improvement."""
    cfg = cfg or get_settings()
    base = float(cfg.choppy_pause_breadth_pct)
    if _breadth_lagging_release_regime(regime, breadth, cfg):
        return float(cfg.choppy_pause_breadth_bull_pct)
    return base


def _resolve_action(
    total: float,
    direction: str,
    macro_veto: bool,
    cfg: Settings,
    regime: str = "sideways",
    breadth: Optional[dict] = None,
) -> str:
    if macro_veto and cfg.confluence_macro_veto:
        return "block"
    if direction == "short":
        if total >= cfg.short_confluence_full_min:
            return "full"
        if total >= cfg.short_confluence_half_min:
            return "half"
        return "block"
    if _is_bull_reversal(regime, breadth, cfg):
        if total >= cfg.confluence_bull_full_min:
            return "full"
        if total >= cfg.confluence_bull_half_min:
            return "half"
        if total >= cfg.confluence_bull_skip_min:
            return "skip"
        return "block"
    if total >= cfg.confluence_full_min:
        return "full"
    if total >= cfg.confluence_half_min:
        return "half"
    if total >= cfg.confluence_skip_min:
        return "skip"
    return "block"


def passes_short_tape_gate(
    breadth: Optional[dict],
    cfg: Optional[Settings] = None,
) -> tuple[bool, str]:
    """Require weak tape before shorts — avoids relief-bounce chop."""
    cfg = cfg or get_settings()
    pct_up5 = float((breadth or {}).get("pct_up5") or 0.0)
    median_24h = float((breadth or {}).get("median_24h") or 0.0)
    if pct_up5 > float(cfg.short_tape_max_breadth_pct):
        return False, f"breadth_{pct_up5:.1f}>{cfg.short_tape_max_breadth_pct:.0f}"
    if median_24h > float(cfg.short_tape_max_median_24h):
        return False, f"median_{median_24h:.2f}>{cfg.short_tape_max_median_24h:.2f}"
    return True, "ok"


def passes_short_live_gates(
    setup: dict,
    confluence: ConfluenceResult,
    regime: str,
    btc_score: float,
    cfg: Optional[Settings] = None,
    breadth: Optional[dict] = None,
) -> tuple[bool, str]:
    """Phase B: bear-only filtered shorts on confirmed weak tape."""
    cfg = cfg or get_settings()
    if regime != "bear":
        return False, "regime_not_bear"
    _tape_ok, _tape_reason = passes_short_tape_gate(breadth, cfg)
    if not _tape_ok:
        return False, f"tape_{_tape_reason}"
    if confluence.macro_veto:
        return False, "macro_not_bearish"
    if confluence.score < cfg.short_confluence_full_min:
        return False, f"confluence_{confluence.score:.0f}<{cfg.short_confluence_full_min:.0f}"
    post = float(setup.get("decision", {}).get("posterior", setup.get("confidence", 0)) or 0)
    if post < cfg.short_posterior_min:
        return False, f"posterior_{post:.2f}<{cfg.short_posterior_min:.2f}"
    if btc_score > cfg.short_btc_max_score:
        return False, f"btc_{btc_score:.2f}>{cfg.short_btc_max_score:.2f}"
    return True, "ok"


def _lower_highs(highs: np.ndarray, n: int = 6) -> bool:
    seg = highs[-n:]
    if len(seg) < 3:
        return False
    return bool(seg[-1] < seg[-2] < seg[-3])


def score_tf_4h_macro(
    candles: np.ndarray,
    direction: str,
    breadth: Optional[dict],
    cfg: Settings,
) -> tuple[float, bool, list[str]]:
    """4H EMA99 macro trend — returns (score, macro_veto, reasons)."""
    reasons: list[str] = []
    if len(candles) < 99:
        return 50.0, False, ["4h_insufficient_bars"]

    _, _, closes, _ = _ohlcv_arrays(candles)
    price = float(closes[-1])
    ema99 = _ema(closes, 99)
    if ema99 <= 0:
        return 50.0, False, ["4h_ema99_missing"]

    rally = bool(
        breadth
        and float(breadth.get("pct_up5") or 0) >= cfg.breadth_rally_pct_up5
        and float(breadth.get("median_24h") or 0) >= cfg.breadth_rally_median_24h
    )
    tol = cfg.ema99_rally_tolerance if rally else 0.98

    if direction == "long":
        if price < ema99 * tol:
            reasons.append(f"4h_below_ema99:{price:.6f}<{ema99 * tol:.6f}")
            return 15.0, True, reasons
        dist_pct = (price - ema99) / ema99 * 100.0
        score = _clamp(55.0 + dist_pct * 8.0)
        if rally and price < ema99 * 0.98:
            reasons.append("4h_rally_tolerance")
            score = _clamp(score, 45.0, 65.0)
        return score, False, reasons

    if price > ema99 * 1.02:
        reasons.append("4h_above_ema99_short_block")
        return 15.0, True, reasons
    return 70.0, False, reasons


def score_tf_1h_setup(candles: np.ndarray, direction: str) -> tuple[float, list[str]]:
    reasons: list[str] = []
    if len(candles) < 30:
        return 50.0, ["1h_insufficient_bars"]

    highs, lows, closes, volumes = _ohlcv_arrays(candles)
    price = float(closes[-1])
    vwap = _rolling_vwap(highs, lows, closes, volumes, 24)
    ema20 = _ema(closes, 20)
    vol_avg = float(np.mean(volumes[-20:])) if len(volumes) >= 20 else float(np.mean(volumes))
    vol_ratio = float(volumes[-1]) / vol_avg if vol_avg > 0 else 1.0

    score = 40.0
    if direction == "long":
        vwap_dist = (price - vwap) / vwap * 100.0 if vwap > 0 else 0.0
        if vwap_dist >= 0.3:
            score += min(25.0, vwap_dist * 8.0)
            reasons.append(f"1h_above_vwap:{vwap_dist:.2f}%")
        else:
            score -= 15.0
            reasons.append(f"1h_below_vwap:{vwap_dist:.2f}%")
        if price >= ema20:
            score += 15.0
        else:
            score -= 10.0
            reasons.append("1h_below_ema20")
        if vol_ratio >= 1.5:
            score += min(20.0, (vol_ratio - 1.0) * 15.0)
    else:
        vwap_dist = (vwap - price) / vwap * 100.0 if vwap > 0 else 0.0
        score += min(25.0, max(0.0, vwap_dist * 8.0))
        if price <= ema20:
            score += 15.0

    return _clamp(score), reasons


def score_tf_15m_structure(
    candles: np.ndarray, direction: str, reversal_mode: bool = False
) -> tuple[float, list[str]]:
    reasons: list[str] = []
    if len(candles) < 25:
        return 50.0, ["15m_insufficient_bars"]

    highs, lows, closes, _ = _ohlcv_arrays(candles)
    price = float(closes[-1])
    ema20 = _ema(closes, 20)
    hist = _compute_macd_hist(closes)

    score = 50.0
    if direction == "long":
        if _higher_lows(lows, 6):
            score += 20.0
            reasons.append("15m_higher_lows")
        if _lower_highs(highs, 6):
            score -= 10.0 if reversal_mode else 25.0
            reasons.append("15m_lower_highs")
        if price >= ema20:
            score += 15.0
        else:
            score -= 10.0
        if hist > 0:
            score += 10.0
        else:
            score -= 5.0 if reversal_mode else 15.0
            reasons.append("15m_macd_bear")
    else:
        if _lower_highs(highs, 6):
            score += 20.0
        if hist < 0:
            score += 10.0

    return _clamp(score), reasons


def score_tf_5m_momentum(
    candles: np.ndarray, direction: str, macro_bearish: bool
) -> tuple[float, list[str]]:
    reasons: list[str] = []
    if len(candles) < 12:
        return 50.0, ["5m_insufficient_bars"]

    highs, lows, closes, _ = _ohlcv_arrays(candles)
    price = float(closes[-1])
    green = sum(1 for i in range(-5, 0) if closes[i] > closes[i - 1])
    recent_high = float(np.max(highs[-12:]))
    pullback_pct = (recent_high - price) / recent_high * 100.0 if recent_high > 0 else 0.0

    score = 40.0 + green * 10.0
    if direction == "long":
        if green < 1:
            score -= 25.0
            reasons.append(f"5m_dump:{green}/5_green")
        if pullback_pct >= 5.0:
            score -= 30.0
            reasons.append(f"5m_pump_topped:{pullback_pct:.1f}%")
        elif pullback_pct >= 2.0 and macro_bearish:
            score -= 20.0
            reasons.append(f"5m_pullback_macro_bear:{pullback_pct:.1f}%")
        elif pullback_pct <= 2.5 and green >= 2:
            score += 10.0
            reasons.append("5m_healthy_pullback")

    return _clamp(score), reasons


def score_tf_1m_timing(
    candles: np.ndarray, direction: str, reversal_mode: bool = False
) -> tuple[float, list[str]]:
    reasons: list[str] = []
    if len(candles) < 5:
        return 50.0, ["1m_insufficient_bars"]

    _, _, closes, volumes = _ohlcv_arrays(candles)
    last3 = closes[-3:]
    red_streak = all(last3[i] < last3[i - 1] for i in range(1, len(last3)))
    green_streak = all(last3[i] > last3[i - 1] for i in range(1, len(last3)))

    score = 50.0
    if direction == "long":
        if red_streak:
            score -= 12.0 if reversal_mode else 30.0
            reasons.append("1m_red_streak")
        elif green_streak:
            score += 20.0
            reasons.append("1m_green_streak")
        vol_avg = float(np.mean(volumes[-10:])) if len(volumes) >= 10 else float(volumes[-1])
        if volumes[-1] > vol_avg * 1.3 and closes[-1] < closes[-2]:
            score -= 15.0
            reasons.append("1m_sell_volume_spike")

    return _clamp(score), reasons


def score_from_tf_data(
    tf_data: dict[str, np.ndarray],
    direction: str = "long",
    breadth: Optional[dict] = None,
    cfg: Optional[Settings] = None,
    regime: str = "sideways",
) -> ConfluenceResult:
    """Pure scoring from pre-fetched OHLCV arrays (testable without exchange)."""
    cfg = cfg or get_settings()
    reasons: list[str] = []
    tf_scores: dict[str, float] = {}
    reversal_mode = _is_bull_reversal(regime, breadth, cfg) and direction == "long"

    s4, macro_veto, r4 = score_tf_4h_macro(tf_data.get("4h", np.empty((0, 6))), direction, breadth, cfg)
    tf_scores["4h"] = s4
    reasons.extend(r4)

    macro_bearish = macro_veto or s4 < 40.0
    s1h, r1h = score_tf_1h_setup(tf_data.get("1h", np.empty((0, 6))), direction)
    s15, r15 = score_tf_15m_structure(
        tf_data.get("15m", np.empty((0, 6))), direction, reversal_mode=reversal_mode
    )
    s5, r5 = score_tf_5m_momentum(tf_data.get("5m", np.empty((0, 6))), direction, macro_bearish)
    s1, r1 = score_tf_1m_timing(
        tf_data.get("1m", np.empty((0, 6))), direction, reversal_mode=reversal_mode
    )
    tf_scores.update({"1h": s1h, "15m": s15, "5m": s5, "1m": s1})
    reasons.extend(r1h + r15 + r5 + r1)

    weights = BULL_REVERSAL_TF_WEIGHTS if reversal_mode else TF_WEIGHTS
    total = sum(tf_scores.get(tf, 50.0) * w for tf, w in weights.items())
    adx_1h = compute_adx_1h(tf_data)
    action = _resolve_action(total, direction, macro_veto, cfg, regime=regime, breadth=breadth)

    return ConfluenceResult(
        score=round(total, 1),
        action=action,
        macro_veto=macro_veto,
        tf_scores={k: round(v, 1) for k, v in tf_scores.items()},
        reasons=reasons[:12],
        adx_1h=round(adx_1h, 1),
    )


async def fetch_tf_data(exchange, symbol: str) -> dict[str, np.ndarray]:
    """Fetch 1m/5m/15m/1h/4h OHLCV for confluence scoring."""
    import asyncio

    limits = {"1m": 60, "5m": 60, "15m": 80, "1h": 100, "4h": 120}
    out: dict[str, np.ndarray] = {}

    async def _one(tf: str, limit: int) -> tuple[str, Optional[np.ndarray]]:
        try:
            raw = await exchange.fetch_ohlcv(symbol, tf, limit=limit)
            if raw and len(raw) >= 20:
                return tf, np.array(raw, dtype=float)
        except Exception as e:
            logger.debug(f"[Confluence] {symbol} {tf} fetch failed: {e}")
        return tf, None

    results = await asyncio.gather(*[_one(tf, lim) for tf, lim in limits.items()])
    for tf, arr in results:
        if arr is not None:
            out[tf] = arr
    return out


async def score_symbol_confluence(
    exchange,
    symbol: str,
    direction: str = "long",
    breadth: Optional[dict] = None,
    cfg: Optional[Settings] = None,
    regime: str = "sideways",
) -> ConfluenceResult:
    cfg = cfg or get_settings()
    tf_data = await fetch_tf_data(exchange, symbol)
    return score_from_tf_data(
        tf_data, direction=direction, breadth=breadth, cfg=cfg, regime=regime
    )


def effective_regime_for_breadth(
    regime: str,
    pct_up5_pct: float,
    cfg: Optional[Settings] = None,
) -> str:
    """Treat weak breadth as choppy for entry gates (v9.13)."""
    cfg = cfg or get_settings()
    if pct_up5_pct > 0 and pct_up5_pct < float(cfg.breadth_weak_treat_choppy_pct):
        return "choppy"
    return regime
