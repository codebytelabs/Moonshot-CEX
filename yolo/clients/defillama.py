"""DeFiLlama lightweight TVL lookup."""

from __future__ import annotations

from typing import Any

from yolo.clients import HttpClient
from yolo.config import YoloConfig


class DefiLlamaClient:
    def __init__(self, cfg: YoloConfig, http: HttpClient | None = None) -> None:
        self.cfg = cfg
        self.http = http or HttpClient(cfg.http_timeout)
        self._protocols: list[dict[str, Any]] | None = None

    def protocols(self) -> list[dict[str, Any]]:
        if self._protocols is None:
            try:
                self._protocols = self.http.get_json(f"{self.cfg.defillama_base}/protocols") or []
            except Exception:
                self._protocols = []
        return self._protocols

    def find_tvl(self, name: str, symbol: str) -> float | None:
        needle = {name.lower(), symbol.lower()}
        for p in self.protocols():
            if (p.get("name") or "").lower() in needle or (p.get("symbol") or "").lower() in needle:
                tvl = p.get("tvl")
                if tvl is not None:
                    return float(tvl)
        return None
