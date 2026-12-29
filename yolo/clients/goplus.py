"""GoPlus token security gate client."""

from __future__ import annotations

from typing import Any

from yolo.clients import HttpClient
from yolo.config import PLATFORM_TO_GOPLUS, YoloConfig


class GoPlusClient:
    def __init__(self, cfg: YoloConfig, http: HttpClient | None = None) -> None:
        self.cfg = cfg
        self.http = http or HttpClient(cfg.http_timeout)

    def token_security(self, platform: str, address: str) -> dict[str, Any] | None:
        chain = PLATFORM_TO_GOPLUS.get(platform)
        if not chain:
            return None
        if chain == "solana":
            # GoPlus Solana endpoint
            url = f"{self.cfg.goplus_base}/solana/token_security"
            try:
                data = self.http.get_json(url, params={"contract_addresses": address.lower()})
            except Exception:
                return None
        else:
            url = f"{self.cfg.goplus_base}/token_security/{chain}"
            try:
                data = self.http.get_json(url, params={"contract_addresses": address.lower()})
            except Exception:
                return None
        result = (data or {}).get("result") or {}
        # result keyed by address (case may vary)
        if address.lower() in result:
            return result[address.lower()]
        if address in result:
            return result[address]
        if len(result) == 1:
            return next(iter(result.values()))
        return result or None
