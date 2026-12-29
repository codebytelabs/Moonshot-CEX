"""MoonshotDEX knobs. Paper by default until DEX_LIVE=1 + wallet set."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "data" / "dex" / "dex.db"


def _f(name: str, default: float) -> float:
    return float(os.getenv(name, str(default)))


def _i(name: str, default: int) -> int:
    return int(os.getenv(name, str(default)))


@dataclass
class DexConfig:
    db_path: Path = field(default_factory=lambda: Path(os.getenv("DEX_DB", str(DEFAULT_DB))))
    equity_usd: float = field(default_factory=lambda: _f("DEX_EQUITY_USD", 220.0))
    paper_mode: bool = field(default_factory=lambda: os.getenv("DEX_PAPER", "1") != "0")
    live_armed: bool = field(default_factory=lambda: os.getenv("DEX_LIVE", "0") == "1")
    loop_hours: float = field(default_factory=lambda: _f("DEX_LOOP_HOURS", 1.0))
    http_timeout: float = 25.0

    # Discovery chains (Uniswap-friendly first; solana later via Jupiter)
    chains: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            c.strip()
            for c in os.getenv(
                "DEX_CHAINS", "base,ethereum,arbitrum,solana,robinhood"
            ).split(",")
            if c.strip()
        )
    )
    primary_chain: str = field(default_factory=lambda: os.getenv("DEX_PRIMARY_CHAIN", "base"))

    # Hard filters (structural)
    min_age_days: float = field(default_factory=lambda: _f("DEX_MIN_AGE_DAYS", 3.0))
    max_age_days: float = field(default_factory=lambda: _f("DEX_MAX_AGE_DAYS", 90.0))
    min_liquidity_usd: float = field(default_factory=lambda: _f("DEX_MIN_LIQ", 40_000.0))
    min_volume_24h: float = field(default_factory=lambda: _f("DEX_MIN_VOL", 100_000.0))
    min_txns_24h: int = field(default_factory=lambda: _i("DEX_MIN_TXNS", 150))
    min_mcap: float = field(default_factory=lambda: _f("DEX_MIN_MCAP", 400_000.0))
    max_mcap: float = field(default_factory=lambda: _f("DEX_MAX_MCAP", 25_000_000.0))
    # Quality / trend
    min_price_change_h6: float = field(default_factory=lambda: _f("DEX_MIN_H6", 1.0))
    min_price_change_h24: float = field(default_factory=lambda: _f("DEX_MIN_H24", 0.0))
    min_vol_mcap_pct: float = field(default_factory=lambda: _f("DEX_MIN_VOL_MCAP_PCT", 1.5))
    min_vol_h6_share: float = field(default_factory=lambda: _f("DEX_MIN_VOL_H6_SHARE", 0.08))
    require_socials: bool = field(default_factory=lambda: os.getenv("DEX_REQUIRE_SOCIALS", "1") != "0")
    include_boosts: bool = field(default_factory=lambda: os.getenv("DEX_INCLUDE_BOOSTS", "1") != "0")
    max_candidates: int = field(default_factory=lambda: _i("DEX_MAX_CANDIDATES", 50))
    desk_top_n: int = field(default_factory=lambda: _i("DEX_DESK_TOP", 30))
    # Hot discovery (mirrors DexScreener Trending board) — looser than tradeable band
    hot_min_age_days: float = field(default_factory=lambda: _f("DEX_HOT_MIN_AGE", 0.5))
    hot_min_mcap: float = field(default_factory=lambda: _f("DEX_HOT_MIN_MCAP", 50_000.0))
    hot_max_mcap: float = field(default_factory=lambda: _f("DEX_HOT_MAX_MCAP", 500_000_000.0))
    hot_min_vol: float = field(default_factory=lambda: _f("DEX_HOT_MIN_VOL", 50_000.0))
    hot_min_liq: float = field(default_factory=lambda: _f("DEX_HOT_MIN_LIQ", 15_000.0))
    hot_min_h6: float = field(default_factory=lambda: _f("DEX_HOT_MIN_H6", -30.0))
    # Paper auto-trades off by default — discovery first; set DEX_PAPER_TRADES=1 to sim buys
    paper_trades: bool = field(default_factory=lambda: os.getenv("DEX_PAPER_TRADES", "0") == "1")

    # Basket / risk (v2 defaults: fewer slots, no rotate until shadow green)
    max_positions: int = field(default_factory=lambda: _i("DEX_MAX_POS", 3))
    position_cap: float = field(default_factory=lambda: _f("DEX_POS_CAP", 0.18))
    cash_floor: float = field(default_factory=lambda: _f("DEX_CASH_FLOOR", 0.20))
    composite_min: float = field(default_factory=lambda: _f("DEX_COMPOSITE_MIN", 62.0))
    min_order_usd: float = field(default_factory=lambda: _f("DEX_MIN_ORDER", 8.0))
    max_order_usd: float = field(default_factory=lambda: _f("DEX_MAX_ORDER", 80.0))
    # Stops / targets — tighter cut after live bleed
    cut_loss_pct: float = field(default_factory=lambda: _f("DEX_CUT_LOSS", -0.18))
    tp1_pct: float = field(default_factory=lambda: _f("DEX_TP1", 0.35))
    tp1_sell_frac: float = field(default_factory=lambda: _f("DEX_TP1_FRAC", 0.30))
    tp2_pct: float = field(default_factory=lambda: _f("DEX_TP2", 0.80))
    tp2_sell_frac: float = field(default_factory=lambda: _f("DEX_TP2_FRAC", 0.30))
    trail_arm_pct: float = field(default_factory=lambda: _f("DEX_TRAIL_ARM", 0.50))
    trail_pct: float = field(default_factory=lambda: _f("DEX_TRAIL", 0.22))
    # Rotation: off by default in v2 until shadow proves edge
    rotate_enabled: bool = field(default_factory=lambda: os.getenv("DEX_ROTATE", "0") == "1")
    rotate_edge: float = field(default_factory=lambda: _f("DEX_ROTATE_EDGE", 8.0))
    rotate_max_pnl: float = field(default_factory=lambda: _f("DEX_ROTATE_MAX_PNL", 0.25))
    # Entry hygiene — skip already-extended pumps (late chase)
    max_entry_h24: float = field(default_factory=lambda: _f("DEX_MAX_ENTRY_H24", 80.0))
    # Robinhood structural live gate (no GoPlus yet)
    rh_live_enabled: bool = field(default_factory=lambda: os.getenv("DEX_RH_LIVE", "1") != "0")
    rh_min_liq: float = field(default_factory=lambda: _f("DEX_RH_MIN_LIQ", 80_000.0))
    rh_min_vol: float = field(default_factory=lambda: _f("DEX_RH_MIN_VOL", 400_000.0))
    rh_min_mcap: float = field(default_factory=lambda: _f("DEX_RH_MIN_MCAP", 1_000_000.0))
    # Gas reserve (native ETH left on chain for fees)
    gas_reserve_eth: float = field(default_factory=lambda: _f("DEX_GAS_RESERVE_ETH", 0.0004))
    slippage_bps: int = field(default_factory=lambda: _i("DEX_SLIPPAGE_BPS", 1000))  # 10%
    # Dual loop: fast risk (sec) + slow discovery (min)
    risk_seconds: float = field(default_factory=lambda: _f("DEX_RISK_SECONDS", 90.0))
    discovery_minutes: float = field(default_factory=lambda: _f("DEX_DISCOVERY_MINUTES", 15.0))
    # Legacy single-loop fallback (minutes) — unused when dual loop on
    risk_minutes: float = field(default_factory=lambda: _f("DEX_RISK_MINUTES", 15.0))
    # Shadow fill model (paper)
    shadow_fee_bps: int = field(default_factory=lambda: _i("DEX_SHADOW_FEE_BPS", 100))
    shadow_slip_bps: int = field(default_factory=lambda: _i("DEX_SHADOW_SLIP_BPS", 800))
    fail_blacklist_hours: float = field(default_factory=lambda: _f("DEX_FAIL_BL_HOURS", 6.0))
    # Daily max loss from day-open equity → pause new entries
    daily_max_loss_pct: float = field(default_factory=lambda: _f("DEX_DAILY_MAX_LOSS", 0.08))
    # Autonomous book: paper sim and/or live when armed
    autonomous: bool = field(
        default_factory=lambda: os.getenv("DEX_AUTONOMOUS", "0") != "0"
    )

    # APIs
    dexscreener_base: str = "https://api.dexscreener.com"
    goplus_base: str = "https://api.gopluslabs.io/api/v1"
    telegram_bot_token: str = field(default_factory=lambda: os.getenv("DEX_TELEGRAM_BOT_TOKEN", "") or os.getenv("YOLO_TELEGRAM_BOT_TOKEN", ""))
    telegram_chat_id: str = field(default_factory=lambda: os.getenv("DEX_TELEGRAM_CHAT_ID", "") or os.getenv("YOLO_TELEGRAM_CHAT_ID", ""))

    # Live wallet (never commit). Prefer PVT_KEY_WALLET / EVM_WALLET_ADDRESS.
    private_key: str = field(
        default_factory=lambda: os.getenv("PVT_KEY_WALLET", "") or os.getenv("DEX_PRIVATE_KEY", "")
    )
    wallet_address: str = field(default_factory=lambda: os.getenv("EVM_WALLET_ADDRESS", ""))
    rpc_base: str = field(
        default_factory=lambda: os.getenv("DEX_RPC_BASE", "https://mainnet.base.org")
    )
    rpc_eth: str = field(
        default_factory=lambda: os.getenv("DEX_RPC_ETH", "https://eth.llamarpc.com")
    )
