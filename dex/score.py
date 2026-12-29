"""Multi-pillar rocket score — alpha = volume + traders + txns + social + rugcheck."""

from __future__ import annotations

import math

from dex.gate import safety_score
from dex.models import DexCandidate, GateResult, RankedGem, ScoreBreakdown


def score_candidate(c: DexCandidate, gate: GateResult) -> ScoreBreakdown:
    s = ScoreBreakdown()
    s.momentum = _momentum(c)
    s.liquidity = _liquidity(c)
    s.room = _room(c)
    s.social = _social(c)
    s.narrative = _narrative(c)
    s.safety = safety_score(gate)
    flow = _flow(c)
    activity = _activity(c)
    s.details = {
        "age_days": c.age_days,
        "boosts": c.boosts,
        "meta": c.meta,
        "buys_24h": c.buys_24h,
        "sells_24h": c.sells_24h,
        "traders_24h": c.traders_24h,
        "flow": round(flow, 1),
        "activity": round(activity, 1),
        "vol_mcap_pct": round(100 * c.volume_24h / c.market_cap, 2) if c.market_cap else 0,
        "quality": c.extra.get("quality"),
        "source": c.source,
        "alpha": round(alpha_heat(c, s), 2),
    }
    # Alpha book: flow + activity dominate; safety floors composite
    s.potential = (
        flow * 0.28
        + activity * 0.22
        + s.momentum * 0.14
        + s.social * 0.14
        + s.liquidity * 0.12
        + s.room * 0.05
        + s.narrative * 0.05
    )
    s.composite = s.potential * 0.72 + s.safety * 0.28
    return s


def alpha_heat(c: DexCandidate, s: ScoreBreakdown) -> float:
    """Desk sort key: real heat, not paid ⚡ boost spam."""
    vol = math.log10(max(1.0, c.volume_24h))
    txn = math.log10(max(1.0, float(c.txns_24h)))
    traders = math.log10(max(1.0, float(c.traders_24h or c.buys_24h or 1)))
    social = s.social / 100.0
    safety = s.safety / 100.0
    h6 = max(0.0, min(c.price_change_h6, 200.0)) / 200.0
    # Tiny paid-boost bump only — never dominates $27M volume names
    boost = min(0.35, math.log10(max(1.0, float(c.boosts or 0) + 1)) * 0.12)
    return vol * 3.2 + txn * 2.0 + traders * 2.0 + social * 9.0 + safety * 11.0 + h6 * 2.5 + boost


def desk_rank_key(r: RankedGem) -> tuple:
    c, s = r.candidate, r.score
    gate_mult = 1.0 if r.gate.passed else 0.35
    # Hard rug / blacklist stay at bottom
    reasons = " ".join(r.gate.reasons)
    if any(x in reasons for x in ("honeypot", "blacklist")):
        gate_mult = 0.05
    heat = alpha_heat(c, s) * gate_mult
    return (heat, s.composite, c.volume_24h, c.txns_24h)


def _flow(c: DexCandidate) -> float:
    """Volume + turnover — CASHCAT-class $10M+ vol should crush micro boost farms."""
    base = 18.0
    v = c.volume_24h
    if v >= 10_000_000:
        base += 55
    elif v >= 3_000_000:
        base += 42
    elif v >= 1_000_000:
        base += 30
    elif v >= 400_000:
        base += 20
    elif v >= 150_000:
        base += 12
    elif v >= 50_000:
        base += 5
    else:
        base -= 10
    if c.market_cap > 0:
        turn = 100.0 * v / c.market_cap
        if turn >= 20:
            base += 18
        elif turn >= 8:
            base += 12
        elif turn >= 3:
            base += 7
        elif turn < 0.5 and c.market_cap > 20_000_000:
            base -= 12
    if v > 0 and c.volume_h6 / v >= 0.12:
        base += 8
    return _clamp(base, 0, 100)


def _activity(c: DexCandidate) -> float:
    """Txns + traders (buy-side proxy) + buy pressure."""
    base = 20.0
    tx = c.txns_24h
    if tx >= 8000:
        base += 40
    elif tx >= 3000:
        base += 30
    elif tx >= 1000:
        base += 20
    elif tx >= 400:
        base += 12
    elif tx >= 150:
        base += 6
    else:
        base -= 8
    traders = c.traders_24h or c.buys_24h
    if traders >= 4000:
        base += 20
    elif traders >= 1500:
        base += 14
    elif traders >= 500:
        base += 8
    elif traders >= 150:
        base += 4
    if c.buys_24h > c.sells_24h * 1.15:
        base += 10
    elif c.buys_24h and c.buys_24h < c.sells_24h * 0.85:
        base -= 10
    return _clamp(base, 0, 100)


def _momentum(c: DexCandidate) -> float:
    base = 35.0
    base += _clamp(c.price_change_h6, -20, 80) * 0.40
    base += _clamp(c.price_change_h24, -40, 120) * 0.18
    base += _clamp(c.price_change_h1, -15, 40) * 0.12
    # Cap extreme pump (already ran) — still show, but don't crown
    if c.price_change_h24 > 500:
        base -= 15
    elif c.price_change_h24 > 200:
        base -= 6
    return _clamp(base, 0, 100)


def _liquidity(c: DexCandidate) -> float:
    liq = c.liquidity_usd
    vol = c.volume_24h
    base = 25.0
    if liq >= 500_000:
        base += 22
    elif liq >= 150_000:
        base += 14
    elif liq >= 75_000:
        base += 8
    elif liq >= 40_000:
        base += 4
    if liq > 0:
        vl = vol / liq
        if 0.8 <= vl <= 15:
            base += 14
        elif vl > 25:
            base -= 12
    return _clamp(base, 0, 100)


def _room(c: DexCandidate) -> float:
    m = c.market_cap
    if m <= 0:
        return 35.0
    # High-vol leaders still get room credit via flow; keep mcap band soft
    if 800_000 <= m <= 15_000_000:
        base = 88.0
    elif 400_000 <= m < 800_000:
        base = 78.0
    elif 15_000_000 < m <= 50_000_000:
        base = 55.0
    elif 50_000_000 < m <= 250_000_000:
        # Mega-meme with real flow (CASHCAT) — not dead room
        base = 42.0 if c.volume_24h >= 5_000_000 else 28.0
    else:
        base = 22.0
    if c.price_change_h24 > 150:
        base -= 12
    return _clamp(base, 0, 100)


def _social(c: DexCandidate) -> float:
    base = 18.0
    if c.has_twitter:
        base += 24
    if c.has_telegram:
        base += 18
    if c.has_website:
        base += 12
    base += min(18, c.social_count * 4)
    # Paid boost = weak social signal only
    base += min(5, math.log10(max(1, c.boosts + 1)) * 2)
    return _clamp(base, 0, 100)


def _narrative(c: DexCandidate) -> float:
    base = 35.0
    if c.meta:
        base += 18
        hot = ("ai", "cat", "dog", "meme", "animal", "tiktok", "brainrot", "world cup")
        ml = c.meta.lower()
        if any(h in ml for h in hot):
            base += 12
    if c.source == "meta":
        base += 10
    elif c.source == "coingecko_trending":
        base += 14
        rank = c.extra.get("cg_trending_rank")
        if rank is not None:
            base += max(0, 10 - int(rank))
    elif c.source == "geckoterminal_trending":
        base += 12
    elif c.source.startswith("boost"):
        base += 2  # discoverable, not narrative alpha
    if 3 <= c.age_days <= 45:
        base += 10
    elif c.age_days > 120:
        base -= 12
    return _clamp(base, 0, 100)


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))
