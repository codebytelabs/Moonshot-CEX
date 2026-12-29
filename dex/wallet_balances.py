"""On-chain EVM wallet balances (ETH/Base/Arb/Robinhood + stables)."""

from __future__ import annotations

import os
from typing import Any

from loguru import logger

from dex.config import DexConfig
from yolo.clients import HttpClient

# Stables (6 decimals)
USDC = {
    "ethereum": "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48",
    "base": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
    "arbitrum": "0xaf88d065e77c8cC2239327C5EDb3A432268e5831",
}
# Robinhood Chain canonical USDG
USDG_ROBINHOOD = "0x5fc5360D0400a0Fd4f2af552ADD042D716F1d168"


def _rpc(http: HttpClient, url: str, method: str, params: list) -> Any:
    payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    r = http._client.post(url, json=payload)
    r.raise_for_status()
    data = r.json()
    if "error" in data:
        raise RuntimeError(str(data["error"]))
    return data.get("result")


def _rpc_multi(http: HttpClient, urls: list[str], method: str, params: list) -> Any:
    last: Exception | None = None
    for url in urls:
        try:
            return _rpc(http, url, method, params)
        except Exception as e:
            last = e
            continue
    raise last or RuntimeError("rpc_failed")


def _eth_balance(http: HttpClient, rpcs: list[str], address: str) -> float:
    raw = _rpc_multi(http, rpcs, "eth_getBalance", [address, "latest"])
    return int(raw, 16) / 1e18


def _erc20_balance(http: HttpClient, rpcs: list[str], token: str, holder: str, decimals: int = 6) -> float:
    data = "0x70a08231" + holder.lower().replace("0x", "").zfill(64)
    raw = _rpc_multi(http, rpcs, "eth_call", [{"to": token, "data": data}, "latest"])
    if not raw or raw == "0x":
        return 0.0
    return int(raw, 16) / (10**decimals)


def _eth_price_usd(http: HttpClient) -> float:
    try:
        d = http.get_json("https://api.coinbase.com/v2/prices/ETH-USD/spot")
        return float((d.get("data") or {}).get("amount") or 0)
    except Exception:
        try:
            d = http.get_json(
                "https://api.coingecko.com/api/v3/simple/price",
                params={"ids": "ethereum", "vs_currencies": "usd"},
            )
            return float((d.get("ethereum") or {}).get("usd") or 0)
        except Exception as e:
            logger.warning(f"[dex.wallet] eth price: {e}")
            return 0.0


def fetch_wallet_balances(cfg: DexConfig, http: HttpClient | None = None) -> dict[str, Any]:
    """Real on-chain balances. Returns equity_usd + breakdown."""
    http = http or HttpClient(cfg.http_timeout)
    addr = (cfg.wallet_address or "").strip()
    out: dict[str, Any] = {
        "address": addr[:6] + "…" + addr[-4:] if len(addr) > 10 else addr,
        "equity_usd": 0.0,
        "chains": {},
        "eth_price": 0.0,
        "ok": False,
        "error": None,
    }
    if not addr or not addr.startswith("0x"):
        out["error"] = "no_evm_wallet_address"
        return out

    eth_px = _eth_price_usd(http)
    out["eth_price"] = eth_px
    total = 0.0

    rpcs = {
        "ethereum": [
            cfg.rpc_eth,
            "https://ethereum.publicnode.com",
            "https://rpc.ankr.com/eth",
            "https://1rpc.io/eth",
        ],
        "base": [
            cfg.rpc_base,
            "https://base.publicnode.com",
            "https://mainnet.base.org",
            "https://1rpc.io/base",
        ],
        "arbitrum": [
            os.getenv("DEX_RPC_ARB", "https://arb1.arbitrum.io/rpc"),
            "https://arbitrum.publicnode.com",
            "https://arb1.arbitrum.io/rpc",
        ],
        "robinhood": [
            os.getenv("DEX_RPC_ROBINHOOD", "https://rpc.mainnet.chain.robinhood.com"),
            "https://rpc.mainnet.chain.robinhood.com/",
        ],
    }

    for chain, rpc_list in rpcs.items():
        rpc_list = [u for u in rpc_list if u]
        try:
            native = _eth_balance(http, rpc_list, addr)
            native_usd = native * eth_px
            usdc = 0.0
            usdg = 0.0
            if chain in USDC:
                usdc = _erc20_balance(http, rpc_list, USDC[chain], addr, 6)
            if chain == "robinhood":
                usdg = _erc20_balance(http, rpc_list, USDG_ROBINHOOD, addr, 6)
            chain_usd = native_usd + usdc + usdg
            row: dict[str, Any] = {
                "native": round(native, 6),
                "native_usd": round(native_usd, 2),
                "usdc": round(usdc, 2),
                "usd": round(chain_usd, 2),
            }
            if chain == "robinhood":
                row["usdg"] = round(usdg, 2)
                row["chain_id"] = 4663
            out["chains"][chain] = row
            total += chain_usd
        except Exception as e:
            out["chains"][chain] = {"error": str(e)[:120], "usd": 0.0}
            logger.debug(f"[dex.wallet] {chain}: {e}")

    out["equity_usd"] = round(total, 2)
    out["ok"] = True
    return out
