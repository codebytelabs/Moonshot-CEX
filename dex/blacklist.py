"""Fail / cool-down blacklist — never retry a reverted route every cycle."""

from __future__ import annotations

import time
from typing import Any

from dex.store import DexStore


class FailBlacklist:
    def __init__(self, store: DexStore, ttl_sec: float = 6 * 3600) -> None:
        self.store = store
        self.ttl_sec = ttl_sec

    def _load(self) -> dict[str, float]:
        raw = self.store.get_meta("fail_blacklist_json", "{}") or "{}"
        try:
            import json

            d = json.loads(raw)
            return {str(k): float(v) for k, v in d.items()}
        except Exception:
            return {}

    def _save(self, d: dict[str, float]) -> None:
        import json

        now = time.time()
        pruned = {k: v for k, v in d.items() if v > now}
        self.store.set_meta("fail_blacklist_json", json.dumps(pruned))

    def blocked(self, coin_id: str) -> bool:
        d = self._load()
        exp = d.get(coin_id.lower())
        return bool(exp and exp > time.time())

    def ban(self, coin_id: str, *, reason: str = "tx_fail") -> None:
        d = self._load()
        d[coin_id.lower()] = time.time() + self.ttl_sec
        self._save(d)
        self.store.set_meta(f"fail_last:{coin_id.lower()}", reason[:80])

    def snapshot(self) -> dict[str, Any]:
        d = self._load()
        now = time.time()
        return {k: round(v - now) for k, v in d.items() if v > now}
