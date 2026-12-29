"""Security gate — GoPlus honeypot/tax/LP (TokenSniffer-class via free GoPlus)."""

from __future__ import annotations

from dex.config import DexConfig
from dex.models import DexCandidate, GateResult
from yolo.clients.goplus import GoPlusClient
from yolo.config import PLATFORM_TO_GOPLUS


def evaluate_gate(c: DexCandidate, goplus: GoPlusClient, cfg: DexConfig) -> GateResult:
    result = GateResult(passed=True)
    result.checks["liquidity_usd"] = c.liquidity_usd
    result.checks["age_days"] = c.age_days

    # Soft structural checks already in filters; gate focuses on contract risk
    if c.chain == "robinhood":
        result.checks["goplus"] = "robinhood_structural"
        result.reasons.append("robinhood_unverified_goplus")
        if c.market_cap < cfg.rh_min_mcap:
            return result.fail("robinhood_microcap_unverified")
        if c.liquidity_usd < cfg.rh_min_liq:
            return result.fail("robinhood_struct_liq")
        if c.volume_24h < cfg.rh_min_vol:
            return result.fail("robinhood_struct_vol")
        if not (c.has_twitter or c.has_telegram or c.has_website):
            return result.fail("robinhood_struct_social")
        # Passed structural RH gate — tradeable when DEX_RH_LIVE=1
        result.checks["rh_structural_ok"] = True
        return result

    if c.chain not in PLATFORM_TO_GOPLUS:
        if c.market_cap < 5_000_000:
            return result.fail(f"unsupported_chain_{c.chain}")
        result.checks["goplus"] = "unsupported_chain_skipped"
        result.reasons.append("unsupported_chain_skipped")
        return result

    sec = goplus.token_security(c.chain, c.address)
    if sec is None:
        if c.market_cap < 3_000_000:
            return result.fail("goplus_unavailable")
        result.checks["goplus"] = "unavailable_skipped"
        result.reasons.append("goplus_unavailable_skipped")
        return result

    result.checks["goplus"] = sec

    def flag(key: str) -> bool:
        return str(sec.get(key)) in ("1", "true", "True")

    if flag("is_honeypot") or flag("honeypot_with_same_creator"):
        return result.fail("honeypot")
    if flag("is_blacklisted") or flag("is_in_dex_blacklist"):
        return result.fail("blacklist")

    buy_tax = _tax(sec.get("buy_tax"))
    sell_tax = _tax(sec.get("sell_tax"))
    if buy_tax is not None and buy_tax > 10:
        return result.fail(f"buy_tax_{buy_tax}")
    if sell_tax is not None and sell_tax > 10:
        return result.fail(f"sell_tax_{sell_tax}")

    if flag("is_mintable") and c.market_cap < 10_000_000:
        result.reasons.append("mintable_warn")
        # hard fail only if also owner can change balance
        if flag("can_take_back_ownership") or flag("owner_change_balance"):
            return result.fail("mint_and_owner_risk")

    if flag("is_open_source") is False or str(sec.get("is_open_source")) in ("0", "false", "False"):
        # many memes unverified — warn only under $2M
        if c.market_cap < 2_000_000:
            result.reasons.append("not_verified_warn")

    # Holder concentration when provided
    try:
        holders = sec.get("holder_count")
        result.checks["holder_count"] = holders
    except Exception:
        pass

    return result


def _tax(v) -> float | None:
    if v is None or v == "":
        return None
    try:
        return float(v) * (100 if float(v) <= 1 else 1)
    except (TypeError, ValueError):
        return None


def safety_score(gate: GateResult) -> float:
    """0–100 soft score from gate checks (for ranking, after hard pass)."""
    if not gate.passed:
        # Still rankable on desk if soft-fail reasons; honeypot/blacklist stay 0
        hard = {"honeypot", "blacklist"}
        if any(any(h in r for h in hard) for r in gate.reasons):
            return 0.0
        return 18.0
    score = 75.0
    sec = gate.checks.get("goplus")
    if not isinstance(sec, dict):
        # Robinhood / unsupported — structural liq proxy until chain security wired
        liq = float(gate.checks.get("liquidity_usd") or 0)
        base = 48.0
        if "robinhood" in " ".join(gate.reasons):
            base = 42.0
            if liq >= 500_000:
                base += 18
            elif liq >= 100_000:
                base += 10
            elif liq >= 40_000:
                base += 4
            else:
                base -= 8
        return max(25.0, min(70.0, base))
    # cleaner → higher
    if str(sec.get("is_honeypot")) in ("0", "false", "False", None, ""):
        score += 5
    buy = _tax(sec.get("buy_tax")) or 0
    sell = _tax(sec.get("sell_tax")) or 0
    score -= min(20, (buy + sell) * 1.5)
    if str(sec.get("is_mintable")) in ("1", "true", "True"):
        score -= 10
    if "mintable_warn" in gate.reasons:
        score -= 5
    if "not_verified_warn" in gate.reasons:
        score -= 5
    return max(20.0, min(100.0, score))
