"""Security gate — hard fail before scoring."""

from __future__ import annotations

from yolo.clients.goplus import GoPlusClient
from yolo.config import YoloConfig
from yolo.models import Candidate, GateResult

# Large-cap / no-contract assets we treat as gate-pass (BTC, ETH, majors)
BLUECHIP_IDS = {
    "bitcoin",
    "ethereum",
    "binancecoin",
    "solana",
    "ripple",
    "cardano",
    "dogecoin",
    "tron",
    "avalanche-2",
    "chainlink",
    "polkadot",
    "litecoin",
    "bitcoin-cash",
    "stellar",
    "monero",
    "cosmos",
    "near",
    "sui",
    "aptos",
    "toncoin",
}


def evaluate_gate(candidate: Candidate, goplus: GoPlusClient, cfg: YoloConfig) -> GateResult:
    result = GateResult(passed=True)

    if candidate.coin_id in BLUECHIP_IDS:
        result.checks["bluechip"] = True
        return result

    if candidate.market_cap and candidate.market_cap >= 5_000_000_000:
        result.checks["mega_cap"] = True
        return result

    # Binance Alpha: curated desk — liquidity/volume gate, optional GoPlus on contract
    if candidate.source == "binance_alpha" or candidate.extra.get("venue") == "alpha":
        liq = float(candidate.extra.get("liquidity") or 0)
        if candidate.volume_24h < cfg.alpha_min_volume:
            return result.fail("alpha_volume_low")
        if candidate.market_cap and candidate.market_cap < cfg.alpha_min_mcap:
            return result.fail("alpha_mcap_low")
        if liq and liq < 50_000:
            return result.fail("alpha_liquidity_thin")
        result.checks["binance_alpha"] = True
        contract = candidate.primary_contract()
        if contract and candidate.market_cap < 100_000_000:
            platform, address = contract
            sec = goplus.token_security(platform, address)
            if sec:
                result.checks["goplus"] = sec
                if str(sec.get("is_honeypot")) in ("1", "true", "True"):
                    return result.fail("honeypot")
        return result

    contract = candidate.primary_contract()
    if not contract:
        # No contract + not bluechip: soft-fail unless mid+ cap with real volume
        if candidate.market_cap >= 50_000_000 and candidate.volume_24h >= 1_000_000:
            result.checks["no_contract_midcap"] = True
            result.reasons.append("no_contract_but_midcap_volume_ok")
            return result
        return result.fail("no_contract_and_not_established")

    platform, address = contract
    result.checks["platform"] = platform
    result.checks["address"] = address

    sec = goplus.token_security(platform, address)
    if sec is None:
        # API miss: fail-closed for tiny caps, fail-open for larger
        if candidate.market_cap < 20_000_000:
            return result.fail("goplus_unavailable_small_cap")
        result.checks["goplus"] = "unavailable_skipped"
        result.reasons.append("goplus_unavailable_skipped_midcap")
        return result

    result.checks["goplus"] = sec

    def flag(key: str) -> bool:
        v = sec.get(key)
        return str(v) in ("1", "true", "True")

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
    if flag("is_mintable") and not flag("owner_change_balance") and sec.get("owner_address"):
        # mintable with active owner — high risk for small caps
        if candidate.market_cap < 100_000_000:
            return result.fail("mintable_with_owner")

    holders = sec.get("holders") or sec.get("holder_count")
    try:
        if holders is not None and int(holders) < 50 and candidate.market_cap < 10_000_000:
            return result.fail("too_few_holders")
    except (TypeError, ValueError):
        pass

    # Top holder concentration if present
    top = sec.get("holder_concentration") or sec.get("top_10_holder_rate")
    try:
        if top is not None and float(top) > cfg.holder_top10_max:
            return result.fail(f"holder_concentration_{top}")
    except (TypeError, ValueError):
        pass

    return result


def _tax(v) -> float | None:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None
