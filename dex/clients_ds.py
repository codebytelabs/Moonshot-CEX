"""DexScreener client — boosts, profiles, metas, token pairs."""

from __future__ import annotations

from typing import Any

from yolo.clients import HttpClient

from dex.config import DexConfig


class DexScreener:
    def __init__(self, cfg: DexConfig, http: HttpClient | None = None) -> None:
        self.cfg = cfg
        self.http = http or HttpClient(cfg.http_timeout)
        self.base = cfg.dexscreener_base.rstrip("/")

    def token_boosts_top(self) -> list[dict[str, Any]]:
        return self.http.get_json(f"{self.base}/token-boosts/top/v1") or []

    def token_boosts_latest(self) -> list[dict[str, Any]]:
        return self.http.get_json(f"{self.base}/token-boosts/latest/v1") or []

    def token_profiles_latest(self) -> list[dict[str, Any]]:
        return self.http.get_json(f"{self.base}/token-profiles/latest/v1") or []

    def metas_trending(self) -> list[dict[str, Any]]:
        return self.http.get_json(f"{self.base}/metas/trending/v1") or []

    def meta_pairs(self, slug: str) -> dict[str, Any]:
        return self.http.get_json(f"{self.base}/metas/meta/v1/{slug}") or {}

    def tokens(self, chain: str, address: str) -> list[dict[str, Any]]:
        data = self.http.get_json(f"{self.base}/tokens/v1/{chain}/{address}")
        if isinstance(data, list):
            return data
        return (data or {}).get("pairs") or []

    def search(self, query: str) -> list[dict[str, Any]]:
        data = self.http.get_json(f"{self.base}/latest/dex/search", params={"q": query})
        return (data or {}).get("pairs") or []

    def best_pair(self, chain: str, address: str) -> dict[str, Any] | None:
        pairs = self.tokens(chain, address)
        if not pairs:
            return None
        return max(pairs, key=lambda p: float((p.get("liquidity") or {}).get("usd") or 0))
