from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from src.portfolio.intent import StrategyIntent


class ShadowIntentLogger:
    def __init__(self, log_dir: Path = Path("logs/shadow_intents")) -> None:
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)

    def _path_for_ts(self, ts: int) -> Path:
        day = time.strftime("%Y%m%d", time.gmtime(ts))
        return self.log_dir / f"{day}.jsonl"

    def _intent_to_dict(self, intent: StrategyIntent) -> dict[str, Any]:
        return {
            "strategy_id": intent.strategy_id,
            "engine_name": intent.engine_name,
            "intent_type": intent.intent_type.value,
            "expected_edge_bps": intent.expected_edge_bps,
            "expected_holding_minutes": intent.expected_holding_minutes,
            "confidence": intent.confidence,
            "risk_budget_pct": intent.risk_budget_pct,
            "regime_tags": list(intent.regime_tags),
            "reason": intent.reason,
            "metadata": dict(intent.metadata),
            "legs": [
                {
                    "symbol": leg.symbol,
                    "side": leg.side,
                    "target_notional_usd": leg.target_notional_usd,
                    "target_margin_usd": leg.target_margin_usd,
                    "leverage": leg.leverage,
                    "hedge_role": leg.hedge_role.value,
                    "max_slippage_bps": leg.max_slippage_bps,
                    "metadata": dict(leg.metadata),
                }
                for leg in intent.legs
            ],
        }

    def log(self, intent: StrategyIntent, regime: str, meta: dict[str, Any]) -> None:
        ts = int(time.time())
        payload = {
            "ts": ts,
            "engine": intent.engine_name,
            "regime": regime,
            "intent": self._intent_to_dict(intent),
            "meta": dict(meta),
        }
        path = self._path_for_ts(ts)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False) + "\n")

    def read_recent(self, hours: int = 24) -> list[dict[str, Any]]:
        now = int(time.time())
        cutoff = now - max(1, int(hours)) * 3600
        out: list[dict[str, Any]] = []

        for file_path in sorted(self.log_dir.glob("*.jsonl"), reverse=True):
            try:
                with file_path.open("r", encoding="utf-8") as f:
                    for line in f:
                        row = json.loads(line)
                        if int(row.get("ts", 0)) >= cutoff:
                            out.append(row)
            except Exception:
                continue

        out.sort(key=lambda item: int(item.get("ts", 0)), reverse=True)
        return out
