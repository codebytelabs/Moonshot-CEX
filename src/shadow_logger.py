"""
Shadow Logger — Records signals that WOULD HAVE traded if real execution
was enabled, so we can analyze hypothetical performance with zero real-money
risk.

v8.8 use case: shadow-mode shorting. Strategy engine emits short signals in
bear regime, but `SHORTS_ENABLED=false` blocks real execution. Every blocked
signal is logged here with full entry context. After 14 days of accumulation
we run `scripts/analyze_shadow_shorts.py` to fetch OHLCV from the exchange
and compute the hypothetical PnL each signal would have realized.

Storage: append-only JSONL at `data/shadow_shorts.jsonl` (one signal per line).
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from loguru import logger

_SHADOW_DIR = Path(os.getenv("MOONSHOT_DATA_DIR", "data"))
_SHADOW_FILE = _SHADOW_DIR / "shadow_shorts.jsonl"
_VWAP_AUDIT_FILE = _SHADOW_DIR / "shadow_vwap_audit.jsonl"


def log_short_signal(
    symbol: str,
    setup: dict[str, Any],
    market_ctx: dict[str, Any] | None = None,
) -> None:
    """Append one shadow-short signal to the JSONL log.

    Args:
        symbol: e.g. "SOL/USDT:USDT"
        setup: the signal/setup dict (must include direction, entry, sl, tp1, tp2,
               setup_type, score, strategy or pipeline)
        market_ctx: optional context dict (regime, btc_score, btc_bullish, etc.)
    """
    try:
        _SHADOW_DIR.mkdir(parents=True, exist_ok=True)
        rec = {
            "ts": int(time.time()),
            "symbol": symbol,
            "direction": setup.get("direction", "short"),
            "setup_type": setup.get("setup_type", "unknown"),
            "strategy": setup.get("strategy", ""),
            "score": float(setup.get("score") or 0.0),
            "entry": float(setup.get("entry_price") or setup.get("entry") or 0.0),
            "stop_loss": float(setup.get("stop_loss") or 0.0),
            "take_profit_1": float(setup.get("take_profit_1") or setup.get("tp1") or 0.0),
            "take_profit_2": float(setup.get("take_profit_2") or setup.get("tp2") or 0.0),
            "max_hold_minutes": int(setup.get("max_hold_minutes") or 90),
            "regime": (market_ctx or {}).get("regime", "unknown"),
            "btc_score": float((market_ctx or {}).get("btc_score") or 0.0),
            "btc_bullish": bool((market_ctx or {}).get("btc_bullish", False)),
            "posterior": float(setup.get("posterior") or 0.0),
            "ta_score": float(setup.get("ta_score") or 0.0),
        }
        with _SHADOW_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        logger.info(
            f"[ShadowShort] LOGGED {symbol} entry={rec['entry']:.6g} "
            f"sl={rec['stop_loss']:.6g} tp1={rec['take_profit_1']:.6g} "
            f"regime={rec['regime']} btc={rec['btc_score']:.2f} "
            f"strat={rec['strategy']} score={rec['score']:.1f}"
        )
    except Exception as e:
        logger.warning(f"[ShadowShort] failed to log {symbol}: {e}")


def log_vwap_sl_audit(
    symbol: str,
    setup_type: str,
    entry_price: float,
    stop_loss: float,
    regime: str,
    ts: int | None = None,
    event: str = "entry",
    pnl_usd: float | None = None,
    close_reason: str | None = None,
    hold_hours: float | None = None,
) -> None:
    """Append one vwap_momentum_breakout audit record to the JSONL log.

    v9.0 SHADOW EXPERIMENT: Track SL width % vs actual outcome for every
    vwap_momentum_breakout trade. After 7 days we analyze whether trades
    with SL width > 2.0% are net positive or negative. This data will
    inform a potential v9.1 SL-cap rule.
    """
    if setup_type != "vwap_momentum_breakout":
        return
    try:
        _SHADOW_DIR.mkdir(parents=True, exist_ok=True)
        _sl_width_pct = 0.0
        if entry_price > 0 and stop_loss > 0:
            _sl_width_pct = abs(entry_price - stop_loss) / entry_price * 100.0
        rec = {
            "ts": ts or int(time.time()),
            "event": event,
            "symbol": symbol,
            "setup_type": setup_type,
            "entry_price": float(entry_price),
            "stop_loss": float(stop_loss),
            "sl_width_pct": round(_sl_width_pct, 3),
            "regime": regime,
            "pnl_usd": round(pnl_usd, 2) if pnl_usd is not None else None,
            "close_reason": close_reason,
            "hold_hours": round(hold_hours, 2) if hold_hours is not None else None,
        }
        with _VWAP_AUDIT_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        if event == "entry":
            logger.info(
                f"[ShadowVWAP] AUDIT {symbol} entry={entry_price:.6f} "
                f"sl={stop_loss:.6f} width={_sl_width_pct:.2f}% regime={regime}"
            )
    except Exception as e:
        logger.warning(f"[ShadowVWAP] failed to log {symbol}: {e}")
