"""Name / symbol hygiene — never promote obvious scam jokes to the desk."""

from __future__ import annotations

import re

from dex.models import DexCandidate

# Whole-token or substring red flags (case-insensitive)
_BLOCK_WORDS = {
    "scam",
    "honeypot",
    "rugpull",
    "rug",
    "fakecoin",
    "fake",
    "steal",
    "honeyp0t",
    "notacoin",
    "testtoken",
    "poop",
    "shitcoin",
}

# Symbols that burned us / are not tradeable rockets
_BLOCK_SYMBOLS = {
    "$1",
    "1",
    "weth",
    "eth",
    "usdc",
    "usdt",
    "usdg",
    "dai",
    "wbtc",
    "btc",
}

_BLOCK_RE = re.compile(
    r"\b(scam|honeypot|rug\s*pull|rugpull|fake\s*token|steal\s*your)\b",
    re.I,
)


def name_is_toxic(symbol: str, name: str) -> tuple[bool, str]:
    sym = (symbol or "").strip().lower()
    nam = (name or "").strip().lower()
    raw_sym = (symbol or "").strip()
    if raw_sym.startswith("$") or sym in _BLOCK_SYMBOLS:
        return True, f"blocked_symbol:{raw_sym or sym}"
    # pure numeric / punctuation junk
    if re.fullmatch(r"[\d$._-]+", raw_sym or ""):
        return True, f"junk_symbol:{raw_sym}"
    if sym in _BLOCK_WORDS or nam in _BLOCK_WORDS:
        return True, f"toxic_name:{sym or nam}"
    for w in _BLOCK_WORDS:
        if w == "rug":
            continue  # too short alone; covered by regex / rugpull
        if sym == w or nam == w:
            return True, f"toxic_name:{w}"
        # symbol exactly SCAM etc already handled; also "xxxscam"
        if sym.startswith(w) or sym.endswith(w):
            return True, f"toxic_symbol:{sym}"
    if _BLOCK_RE.search(f"{sym} {nam}"):
        return True, "toxic_phrase"
    # parody "Scam Altman" style
    if "scam" in nam or "scam" in sym:
        return True, "toxic_scam_substring"
    return False, ""


def reject_toxic(c: DexCandidate) -> tuple[bool, str]:
    bad, reason = name_is_toxic(c.symbol, c.name)
    return (not bad), reason
