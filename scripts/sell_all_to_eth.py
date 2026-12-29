"""One-off: sell all known Robinhood ERC20 bags to ETH. Does not arm the bot."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
except Exception:
    pass

from eth_account import Account
from eth_utils import to_checksum_address
from loguru import logger

from dex.clients_ds import DexScreener
from dex.config import DexConfig
from dex.store import DexStore
from dex.uniswap_exec import UniswapExecutor, _erc20_balance, _rpc, _token_decimals
from yolo.clients import HttpClient

# Known bags from live book (extend if needed)
BAGS = [
    ("CASHCAT", "0x020bfC650A365f8BB26819deAAbF3E21291018b4"),
    ("WEN", "0xA80eb66b3E0CF66ccB46f8b8C9e7ff5803eEb820"),
    ("JUGGERNAUT", "0xD7321801CAae694090694Ff55A9323139F043B88"),
]


def main() -> int:
    cfg = DexConfig()
    if not cfg.private_key or not cfg.wallet_address:
        logger.error("missing PVT_KEY_WALLET / EVM_WALLET_ADDRESS")
        return 1

    # Arm executor for this process only — do not touch systemd LIVE
    cfg.live_armed = True
    cfg.paper_mode = False
    cfg.slippage_bps = int(os.getenv("SELL_ALL_SLIP_BPS", "2500"))  # 25% exit room

    http = HttpClient(cfg.http_timeout)
    ds = DexScreener(cfg, http)
    ex = UniswapExecutor(cfg, http)
    acct = Account.from_key(cfg.private_key)
    rpc = os.getenv("DEX_RPC_ROBINHOOD", "https://rpc.mainnet.chain.robinhood.com")

    eth0 = int(_rpc(http, rpc, "eth_getBalance", [acct.address, "latest"]), 16) / 1e18
    logger.info(f"[sell_all] start ETH={eth0:.6f} slip_bps={cfg.slippage_bps}")

    results = []
    for sym, addr in BAGS:
        cs = to_checksum_address(addr)
        dec = _token_decimals(http, rpc, cs)
        raw = _erc20_balance(http, rpc, cs, acct.address)
        qty = raw / (10**dec)
        if qty <= 0:
            logger.info(f"[sell_all] skip {sym} zero bal")
            results.append({"symbol": sym, "ok": True, "skipped": "zero"})
            continue
        pair = ds.best_pair("robinhood", addr) or {}
        px = float(pair.get("priceUsd") or 0)
        pa = pair.get("pairAddress") or ""
        labels = list(pair.get("labels") or ["v3"])
        logger.info(f"[sell_all] SELL {sym} qty={qty:.4f} ~${qty * px:.2f} pair={pa[:16]}")
        res = ex.sell_token(
            chain="robinhood",
            token=addr,
            qty=qty,
            pair=pa,
            labels=labels,
            price_usd=px,
            decimals=dec,
        )
        results.append({"symbol": sym, "qty": qty, "usd_est": round(qty * px, 2), **res})
        logger.info(f"[sell_all] {sym} -> {json.dumps(res)[:200]}")

    eth1 = int(_rpc(http, rpc, "eth_getBalance", [acct.address, "latest"]), 16) / 1e18
    logger.info(f"[sell_all] done ETH {eth0:.6f} -> {eth1:.6f} (+{eth1 - eth0:.6f})")

    # Clear local book so desk doesn't show phantom bags
    db = Path(os.getenv("DEX_DB", str(ROOT / "data" / "dex" / "dex.db")))
    if db.exists():
        store = DexStore(db)
        store.save_holdings([])
        store.set_meta("flattened_to_eth", "1")
        logger.info(f"[sell_all] cleared holdings in {db}")

    print(json.dumps({"eth_before": eth0, "eth_after": eth1, "results": results}, indent=2))
    http.close()
    return 0 if all(r.get("ok") or r.get("skipped") for r in results) else 2


if __name__ == "__main__":
    raise SystemExit(main())
