"""YOLO engine knobs. Env overrides; no secrets required for free-tier run."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "data" / "yolo" / "yolo.db"


def _f(name: str, default: float) -> float:
    return float(os.getenv(name, str(default)))


def _i(name: str, default: int) -> int:
    return int(os.getenv(name, str(default)))


@dataclass
class YoloConfig:
    db_path: Path = field(default_factory=lambda: Path(os.getenv("YOLO_DB", str(DEFAULT_DB))))
    equity_usd: float = field(default_factory=lambda: _f("YOLO_EQUITY_USD", 10_000.0))
    composite_threshold: float = field(default_factory=lambda: _f("YOLO_COMPOSITE_MIN", 55.0))
    max_candidates: int = field(default_factory=lambda: _i("YOLO_MAX_CANDIDATES", 40))
    # Rocket mode: starve bluechip ballast, feed high-ceiling Spot moonshots
    rocket_mode: bool = field(default_factory=lambda: os.getenv("YOLO_ROCKET", "1") != "0")
    core_pct: float = field(default_factory=lambda: _f("YOLO_CORE_PCT", 0.15))
    growth_pct: float = field(default_factory=lambda: _f("YOLO_GROWTH_PCT", 0.45))
    exploratory_pct: float = field(default_factory=lambda: _f("YOLO_EXPLOR_PCT", 0.40))
    category_cap: float = field(default_factory=lambda: _f("YOLO_CAT_CAP", 0.30))
    position_cap_non_core: float = field(default_factory=lambda: _f("YOLO_POS_CAP", 0.12))
    exploratory_cap: float = field(default_factory=lambda: _f("YOLO_EXPLOR_CAP", 0.08))
    # Moonshot floors (Spot rockets need buzz + room + tradeable depth)
    rocket_min_potential: float = field(default_factory=lambda: _f("YOLO_ROCKET_MIN_POT", 58.0))
    rocket_min_momentum: float = field(default_factory=lambda: _f("YOLO_ROCKET_MIN_MOM", 52.0))
    rocket_min_volume: float = field(default_factory=lambda: _f("YOLO_ROCKET_MIN_VOL", 1_500_000.0))
    rocket_btc_eth_ballast: float = field(default_factory=lambda: _f("YOLO_BALLAST", 0.05))
    holder_top10_max: float = 0.40
    http_timeout: float = 25.0
    coingecko_base: str = "https://api.coingecko.com/api/v3"
    goplus_base: str = "https://api.gopluslabs.io/api/v1"
    defillama_base: str = "https://api.llama.fi"
    dexscreener_base: str = "https://api.dexscreener.com/latest/dex"
    cryptopanic_token: str = field(default_factory=lambda: os.getenv("CRYPTOPANIC_TOKEN", ""))
    # LunarCrush removed — too expensive; free_heat uses DexScreener + CG + Fear&Greed
    telegram_bot_token: str = field(default_factory=lambda: os.getenv("YOLO_TELEGRAM_BOT_TOKEN", ""))
    telegram_chat_id: str = field(default_factory=lambda: os.getenv("YOLO_TELEGRAM_CHAT_ID", ""))
    paper_mode: bool = field(default_factory=lambda: os.getenv("YOLO_PAPER", "1") != "0")
    live_armed: bool = field(default_factory=lambda: os.getenv("YOLO_LIVE", "0") == "1")
    binance_only: bool = field(default_factory=lambda: os.getenv("YOLO_BINANCE_ONLY", "1") != "0")
    min_live_notional: float = field(default_factory=lambda: _f("YOLO_MIN_NOTIONAL", 12.0))
    live_min_mcap: float = field(default_factory=lambda: _f("YOLO_LIVE_MIN_MCAP", 80_000_000.0))
    alpha_enabled: bool = field(default_factory=lambda: os.getenv("YOLO_ALPHA", "1") != "0")
    # Alpha discovery for Research Desk only — never live fills unless explicitly armed
    alpha_trade: bool = field(default_factory=lambda: os.getenv("YOLO_ALPHA_TRADE", "0") == "1")
    alpha_min_volume: float = field(default_factory=lambda: _f("YOLO_ALPHA_MIN_VOL", 300_000.0))
    alpha_min_mcap: float = field(default_factory=lambda: _f("YOLO_ALPHA_MIN_MCAP", 8_000_000.0))
    alpha_max: int = field(default_factory=lambda: _i("YOLO_ALPHA_MAX", 30))
    alpha_only_live: bool = field(default_factory=lambda: os.getenv("YOLO_ALPHA_ONLY_LIVE", "0") == "1")
    binance_web_cookie: str = field(default_factory=lambda: os.getenv("BINANCE_WEB_COOKIE", ""))
    binance_csrf: str = field(default_factory=lambda: os.getenv("BINANCE_CSRF", ""))
    # Cap Alpha-only sleeve so Spot core isn't drained (only if alpha_trade=1)
    alpha_max_new_buys: int = field(default_factory=lambda: _i("YOLO_ALPHA_MAX_BUYS", 4))
    alpha_max_book_pct: float = field(default_factory=lambda: _f("YOLO_ALPHA_MAX_BOOK_PCT", 0.35))
    loop_hours: float = field(default_factory=lambda: _f("YOLO_LOOP_HOURS", 6.0))
    use_dex: bool = field(default_factory=lambda: os.getenv("YOLO_USE_DEX", "0") == "1")
    enrich_limit: int = field(default_factory=lambda: _i("YOLO_ENRICH_LIMIT", 15))
    # Categories we bias toward when CG returns category metadata
    preferred_categories: tuple[str, ...] = (
        "artificial-intelligence",
        "depin",
        "real-world-assets-rwa",
        "layer-1",
        "layer-2",
        "meme-token",
        "solana-meme-coins",
        "gaming",
        "decentralized-finance-defi",
    )

    def __post_init__(self) -> None:
        # Auto-arm Alpha fills when a web session cookie is present.
        try:
            from yolo.alpha_session import load_session_env, session_armed

            s = load_session_env(self)
            if s.get("cookie"):
                self.binance_web_cookie = s["cookie"]
            if s.get("csrf"):
                self.binance_csrf = s["csrf"]
            if session_armed(self) and os.getenv("YOLO_ALPHA_ONLY_LIVE", "") == "1" and self.alpha_trade:
                self.alpha_only_live = True
        except Exception:
            pass


# CoinGecko platform key → GoPlus chain_id
PLATFORM_TO_GOPLUS: dict[str, str] = {
    "ethereum": "1",
    "binance-smart-chain": "56",
    "bsc": "56",
    "base": "8453",
    "arbitrum-one": "42161",
    "arbitrum": "42161",
    "polygon-pos": "137",
    "polygon": "137",
    "optimistic-ethereum": "10",
    "optimism": "10",
    "avalanche": "43114",
    "fantom": "250",
    "tron": "tron",
    "solana": "solana",  # GoPlus solana path differs; handled in client
}
