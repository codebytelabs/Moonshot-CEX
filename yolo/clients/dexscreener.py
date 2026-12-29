"""DEXScreener pair liquidity lookup."""

from __future__ import annotations

from typing import Any

from yolo.clients import HttpClient
from yolo.config import YoloConfig


class DexScreenerClient:
    def __init__(self, cfg: YoloConfig, http: HttpClient | None = None) -> None:
        self.cfg = cfg
        self.http = http or HttpClient(cfg.http_timeout)

    def search(self, query: str) -> list[dict[str, Any]]:
        try:
            data = self.http.get_json(f"{self.cfg.dexscreener_base}/search", params={"q": query})
            return data.get("pairs") or []
        except Exception:
            return []

    def best_liquidity_usd(self, symbol: str) -> float:
        pairs = self.search(symbol)
        best = 0.0
        for p in pairs[:20]:
            liq = ((p.get("liquidity") or {}).get("usd")) or 0
            try:
                best = max(best, float(liq))
            except (TypeError, ValueError):
                continue
        return best
