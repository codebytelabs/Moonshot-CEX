"""Shared HTTP helpers."""

from __future__ import annotations

import time
from typing import Any

import httpx


class HttpClient:
    def __init__(self, timeout: float = 25.0) -> None:
        self.timeout = timeout
        self._client = httpx.Client(timeout=timeout, headers={"User-Agent": "MoonShotCEX-YOLO/0.1"})

    def get_json(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        retries: int = 3,
        headers: dict[str, str] | None = None,
    ) -> Any:
        last: Exception | None = None
        for i in range(retries):
            try:
                r = self._client.get(url, params=params, headers=headers)
                if r.status_code == 429:
                    time.sleep(1.5 * (i + 1))
                    continue
                r.raise_for_status()
                return r.json()
            except Exception as e:  # noqa: BLE001 — surface to callers as None/raise
                last = e
                time.sleep(0.4 * (i + 1))
        if last:
            raise last
        return None

    def close(self) -> None:
        self._client.close()
