"""GeckoTerminal free trending pools — real heat (visits + on-chain), no API key."""

from __future__ import annotations

from typing import Any

from yolo.clients import HttpClient

from dex.config import DexConfig

# GT network id → DexScreener chainId
GT_TO_DS = {
    "eth": "ethereum",
    "ethereum": "ethereum",
    "base": "base",
    "solana": "solana",
    "arbitrum": "arbitrum",
    "optimism": "optimism",
    "bsc": "bsc",
    "polygon_pos": "polygon",
    "avalanche": "avalanche",
    "robinhood": "robinhood",
}


class GeckoTerminal:
    def __init__(self, cfg: DexConfig, http: HttpClient | None = None) -> None:
        self.cfg = cfg
        self.http = http or HttpClient(cfg.http_timeout)
        self.base = "https://api.geckoterminal.com/api/v2"

    def trending_pools_global(self, page: int = 1) -> list[dict[str, Any]]:
        data = self.http.get_json(
            f"{self.base}/networks/trending_pools",
            params={"include": "base_token,quote_token,network,dex", "page": page},
            headers={"Accept": "application/json"},
        )
        return self._flatten(data)

    def trending_pools_network(self, network: str, page: int = 1) -> list[dict[str, Any]]:
        data = self.http.get_json(
            f"{self.base}/networks/{network}/trending_pools",
            params={"include": "base_token,quote_token,dex", "page": page},
            headers={"Accept": "application/json"},
        )
        return self._flatten(data, default_network=network)

    def _flatten(self, data: dict | None, default_network: str = "") -> list[dict[str, Any]]:
        if not data:
            return []
        included = {f"{x.get('type')}:{x.get('id')}": x for x in (data.get("included") or [])}
        out: list[dict[str, Any]] = []
        for row in data.get("data") or []:
            attr = row.get("attributes") or {}
            rel = row.get("relationships") or {}
            net_id = default_network
            net_rel = (rel.get("network") or {}).get("data") or {}
            if net_rel.get("id"):
                net_id = net_rel["id"]
            # pool id often "network_address"
            pool_id = row.get("id") or ""
            if not net_id and "_" in pool_id:
                net_id = pool_id.split("_", 1)[0]
            base_rel = (rel.get("base_token") or {}).get("data") or {}
            base_tok = included.get(f"token:{base_rel.get('id')}") or {}
            base_attr = base_tok.get("attributes") or {}
            addr = (base_attr.get("address") or "").strip()
            if not addr and "_" in (base_rel.get("id") or ""):
                # id like solana_So111...
                addr = (base_rel.get("id") or "").split("_", 1)[-1]
            ds_chain = GT_TO_DS.get(net_id or "", net_id or "")
            vol = attr.get("volume_usd") or {}
            if not isinstance(vol, dict):
                vol = {"h24": vol}
            pc = attr.get("price_change_percentage") or {}
            if not isinstance(pc, dict):
                pc = {}
            liq = attr.get("reserve_in_usd")
            out.append(
                {
                    "network": net_id,
                    "ds_chain": ds_chain,
                    "address": addr,
                    "symbol": (base_attr.get("symbol") or attr.get("name") or "?").split("/")[0].strip(),
                    "name": base_attr.get("name") or attr.get("name") or "?",
                    "pool_address": (attr.get("address") or "").strip(),
                    "market_cap": float(attr.get("market_cap_usd") or attr.get("fdv_usd") or 0 or 0),
                    "fdv": float(attr.get("fdv_usd") or 0 or 0),
                    "liquidity_usd": float(liq or 0 or 0),
                    "volume_h24": float(vol.get("h24") or 0 or 0),
                    "volume_h6": float(vol.get("h6") or 0 or 0),
                    "volume_h1": float(vol.get("h1") or 0 or 0),
                    "price_change_h6": float(pc.get("h6") or 0 or 0),
                    "price_change_h24": float(pc.get("h24") or 0 or 0),
                    "price_change_h1": float(pc.get("h1") or 0 or 0),
                    "price_usd": float(attr.get("base_token_price_usd") or 0 or 0),
                    "txns_h24": int(((attr.get("transactions") or {}).get("h24") or {}).get("buys") or 0)
                    + int(((attr.get("transactions") or {}).get("h24") or {}).get("sells") or 0),
                    "buys_h24": int(((attr.get("transactions") or {}).get("h24") or {}).get("buys") or 0),
                    "sells_h24": int(((attr.get("transactions") or {}).get("h24") or {}).get("sells") or 0),
                    "pool_created_at": attr.get("pool_created_at"),
                    "gt_url": f"https://www.geckoterminal.com/{net_id}/pools/{attr.get('address') or ''}",
                }
            )
        return [x for x in out if x.get("address")]
