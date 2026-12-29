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
Path-forward (2026-07-28): records can close with exit_* / pnl_* / mfe/mae and
`signal_id` linking entry→exit. Prefer `close_shadow_record` + warehouse
forward-mark so promotion gates see real outcomes (not filtered_n=0).
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Iterable

from loguru import logger

_SHADOW_DIR = Path(os.getenv("MOONSHOT_DATA_DIR", "data"))
_SHADOW_FILE = _SHADOW_DIR / "shadow_shorts.jsonl"
_VWAP_AUDIT_FILE = _SHADOW_DIR / "shadow_vwap_audit.jsonl"
_CONFLUENCE_FILE = _SHADOW_DIR / "shadow_confluence.jsonl"
_CLOSED_FILE = _SHADOW_DIR / "shadow_closed.jsonl"

# Outcome fields — never use for cohort filters in promotion (entry-time only).
OUTCOME_FIELDS = frozenset({
    "exit_ts", "exit_price", "exit_reason", "pnl_pct", "pnl_usd", "mfe_pct", "mae_pct", "closed",
})


def make_signal_id(symbol: str, ts: int, entry: float, setup_type: str = "") -> str:
    raw = f"{symbol}|{ts}|{entry:.8g}|{setup_type}"
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def _shadow_path(path: Path | None = None) -> Path:
    return Path(path) if path else _SHADOW_FILE


def log_short_signal(
    symbol: str,
    setup: dict[str, Any],
    market_ctx: dict[str, Any] | None = None,
) -> str | None:
    """Append one shadow-short signal to the JSONL log. Returns signal_id."""
    try:
        _SHADOW_DIR.mkdir(parents=True, exist_ok=True)
        ts = int(time.time())
        entry = float(setup.get("entry_price") or setup.get("entry") or 0.0)
        setup_type = setup.get("setup_type", "unknown")
        signal_id = str(setup.get("signal_id") or make_signal_id(symbol, ts, entry, str(setup_type)))
        rec = {
            "signal_id": signal_id,
            "ts": ts,
            "symbol": symbol,
            "direction": setup.get("direction", "short"),
            "setup_type": setup_type,
            "strategy": setup.get("strategy", ""),
            "score": float(setup.get("score") or 0.0),
            "entry": entry,
            "stop_loss": float(setup.get("stop_loss") or 0.0),
            "take_profit_1": float(setup.get("take_profit_1") or setup.get("tp1") or 0.0),
            "take_profit_2": float(setup.get("take_profit_2") or setup.get("tp2") or 0.0),
            "max_hold_minutes": int(setup.get("max_hold_minutes") or 90),
            "regime": (market_ctx or {}).get("regime", "unknown"),
            "btc_score": float((market_ctx or {}).get("btc_score") or 0.0),
            "btc_bullish": bool((market_ctx or {}).get("btc_bullish", False)),
            "posterior": float(
                setup.get("decision", {}).get("posterior", setup.get("posterior", 0.0)) or 0.0
            ),
            "ta_score": float(setup.get("ta_score") or 0.0),
            "confluence_score": float(
                (setup.get("confluence") or {}).get("score")
                or setup.get("entry_confidence")
                or 0.0
            ),
            "gate_ok": bool((market_ctx or {}).get("gate_ok", False)),
            "gate_reason": str((market_ctx or {}).get("gate_reason", "")),
            "shorts_live": bool((market_ctx or {}).get("shorts_live", False)),
            "closed": False,
            "exit_ts": None,
            "exit_price": None,
            "exit_reason": None,
            "pnl_pct": None,
            "pnl_usd": None,
            "mfe_pct": None,
            "mae_pct": None,
        }
        with _SHADOW_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        logger.info(
            f"[ShadowShort] LOGGED {symbol} id={signal_id} entry={rec['entry']:.6g} "
            f"sl={rec['stop_loss']:.6g} tp1={rec['take_profit_1']:.6g} "
            f"regime={rec['regime']} btc={rec['btc_score']:.2f} "
            f"strat={rec['strategy']} score={rec['score']:.1f}"
        )
        return signal_id
    except Exception as e:
        logger.warning(f"[ShadowShort] failed to log {symbol}: {e}")
        return None


def load_shadow_records(path: Path | None = None) -> list[dict[str, Any]]:
    p = _shadow_path(path)
    if not p.exists():
        return []
    out: list[dict[str, Any]] = []
    with p.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def _write_shadow_records(records: list[dict[str, Any]], path: Path | None = None) -> None:
    p = _shadow_path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec) + "\n")


def close_shadow_record(
    signal_id: str,
    *,
    exit_ts: int,
    exit_price: float,
    exit_reason: str,
    pnl_pct: float,
    pnl_usd: float = 0.0,
    mfe_pct: float = 0.0,
    mae_pct: float = 0.0,
    path: Path | None = None,
) -> dict[str, Any] | None:
    """Close an open shadow record by signal_id. Rewrites JSONL in place."""
    records = load_shadow_records(path)
    updated: dict[str, Any] | None = None
    for rec in records:
        if str(rec.get("signal_id") or "") != signal_id:
            continue
        if rec.get("closed"):
            return rec
        rec.update({
            "closed": True,
            "exit_ts": int(exit_ts),
            "exit_price": float(exit_price),
            "exit_reason": str(exit_reason),
            "pnl_pct": float(pnl_pct),
            "pnl_usd": float(pnl_usd),
            "mfe_pct": float(mfe_pct),
            "mae_pct": float(mae_pct),
        })
        updated = rec
        break
    if updated is None:
        return None
    _write_shadow_records(records, path)
    _SHADOW_DIR.mkdir(parents=True, exist_ok=True)
    with _CLOSED_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(updated) + "\n")
    return updated


def _symbol_to_warehouse_stem(symbol: str) -> str:
    """BTC/USDT:USDT or BTC/USDT → BTC_USDT."""
    base = symbol.split(":")[0].replace("/", "_")
    parts = base.split("_")
    if len(parts) >= 2:
        return f"{parts[0]}_{parts[1]}"
    return base


def load_warehouse_ohlcv(
    symbol: str,
    warehouse_dir: Path | None = None,
    timeframe: str = "1h",
) -> list[tuple[int, float, float, float, float]]:
    """Load (ts, open, high, low, close) from data/warehouse/ohlcv/{STEM}_{tf}.parquet."""
    root = Path(warehouse_dir or (_SHADOW_DIR / "warehouse" / "ohlcv"))
    stem = _symbol_to_warehouse_stem(symbol)
    path = root / f"{stem}_{timeframe}.parquet"
    if not path.exists():
        return []
    try:
        import pandas as pd
        df = pd.read_parquet(path)
    except Exception as e:
        logger.warning(f"[ShadowClose] parquet read failed {path}: {e}")
        return []
    if df.empty or "ts" not in df.columns:
        return []
    rows: list[tuple[int, float, float, float, float]] = []
    for r in df.itertuples(index=False):
        rows.append((
            int(getattr(r, "ts")),
            float(getattr(r, "open")),
            float(getattr(r, "high")),
            float(getattr(r, "low")),
            float(getattr(r, "close")),
        ))
    return rows


def _simulate_forward(
    rec: dict[str, Any],
    candles: Iterable[tuple[int, float, float, float, float]],
) -> dict[str, Any] | None:
    """Walk OHLCV from entry to SL/TP/time-exit; compute MFE/MAE and PnL."""
    entry = float(rec.get("entry") or 0.0)
    if entry <= 0:
        return None
    direction = str(rec.get("direction") or "short").lower()
    sl = float(rec.get("stop_loss") or 0.0)
    tp1 = float(rec.get("take_profit_1") or 0.0)
    max_hold = int(rec.get("max_hold_minutes") or 90)
    entry_ts = int(rec.get("ts") or 0)
    end_ts = entry_ts + max_hold * 60

    mfe = 0.0
    mae = 0.0
    last_ts = entry_ts
    last_close = entry
    signed = -1.0 if direction == "short" else 1.0

    for ts, _o, h, lo, c in candles:
        if ts < entry_ts:
            continue
        if ts > end_ts:
            break
        last_ts, last_close = ts, c
        high_pnl = signed * (h - entry) / entry * 100.0
        low_pnl = signed * (lo - entry) / entry * 100.0
        mfe = max(mfe, high_pnl, low_pnl)
        mae = min(mae, high_pnl, low_pnl)

        if direction == "short":
            if sl > 0 and h >= sl:
                pnl = (entry - sl) / entry * 100.0
                return {
                    "exit_ts": ts, "exit_price": sl, "exit_reason": "stop_loss",
                    "pnl_pct": pnl, "mfe_pct": mfe, "mae_pct": mae,
                }
            if tp1 > 0 and lo <= tp1:
                pnl = (entry - tp1) / entry * 100.0
                return {
                    "exit_ts": ts, "exit_price": tp1, "exit_reason": "tp1_hit",
                    "pnl_pct": pnl, "mfe_pct": mfe, "mae_pct": mae,
                }
        else:
            if sl > 0 and lo <= sl:
                pnl = (sl - entry) / entry * 100.0
                return {
                    "exit_ts": ts, "exit_price": sl, "exit_reason": "stop_loss",
                    "pnl_pct": pnl, "mfe_pct": mfe, "mae_pct": mae,
                }
            if tp1 > 0 and h >= tp1:
                pnl = (tp1 - entry) / entry * 100.0
                return {
                    "exit_ts": ts, "exit_price": tp1, "exit_reason": "tp1_hit",
                    "pnl_pct": pnl, "mfe_pct": mfe, "mae_pct": mae,
                }

    if last_close == entry and last_ts == entry_ts:
        return None
    pnl = signed * (last_close - entry) / entry * 100.0
    return {
        "exit_ts": min(last_ts, end_ts),
        "exit_price": last_close,
        "exit_reason": "time_exit",
        "pnl_pct": pnl,
        "mfe_pct": mfe,
        "mae_pct": mae,
    }


def forward_mark_open_shadows(
    path: Path | None = None,
    warehouse_dir: Path | None = None,
    notional_usd: float = 100.0,
    timeframe: str = "1h",
) -> dict[str, int]:
    """Close open shadow records using warehouse OHLCV (replay path)."""
    records = load_shadow_records(path)
    closed_n = 0
    skipped_n = 0
    no_data_n = 0
    for rec in records:
        if rec.get("closed"):
            skipped_n += 1
            continue
        sid = str(rec.get("signal_id") or "")
        if not sid:
            # Backfill id for legacy rows
            sid = make_signal_id(
                str(rec.get("symbol", "")),
                int(rec.get("ts") or 0),
                float(rec.get("entry") or 0.0),
                str(rec.get("setup_type") or ""),
            )
            rec["signal_id"] = sid
        candles = load_warehouse_ohlcv(str(rec.get("symbol", "")), warehouse_dir, timeframe)
        if not candles:
            no_data_n += 1
            continue
        outcome = _simulate_forward(rec, candles)
        if not outcome:
            no_data_n += 1
            continue
        pnl_pct = float(outcome["pnl_pct"])
        rec.update({
            "closed": True,
            "exit_ts": int(outcome["exit_ts"]),
            "exit_price": float(outcome["exit_price"]),
            "exit_reason": str(outcome["exit_reason"]),
            "pnl_pct": pnl_pct,
            "pnl_usd": round(notional_usd * pnl_pct / 100.0, 4),
            "mfe_pct": float(outcome["mfe_pct"]),
            "mae_pct": float(outcome["mae_pct"]),
        })
        closed_n += 1
        with _CLOSED_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
    _write_shadow_records(records, path)
    logger.info(
        f"[ShadowClose] forward_mark closed={closed_n} skipped={skipped_n} no_data={no_data_n}"
    )
    return {"closed": closed_n, "skipped": skipped_n, "no_data": no_data_n}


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


def log_confluence_decision(
    symbol: str,
    setup: dict[str, Any],
    confluence: dict[str, Any],
    market_ctx: dict[str, Any] | None = None,
    enforced: bool = False,
) -> None:
    """Append multi-TF confluence decision for shadow validation (v9.13)."""
    try:
        _SHADOW_DIR.mkdir(parents=True, exist_ok=True)
        rec = {
            "ts": int(time.time()),
            "symbol": symbol,
            "strategy": setup.get("strategy", ""),
            "setup_type": setup.get("setup_type", ""),
            "ta_score": float(setup.get("ta_score") or 0.0),
            "posterior": float(
                setup.get("decision", {}).get("posterior", setup.get("confidence", 0.0)) or 0.0
            ),
            "confluence_score": float(confluence.get("score") or 0.0),
            "action": confluence.get("action", ""),
            "macro_veto": bool(confluence.get("macro_veto")),
            "tf_scores": confluence.get("tf_scores", {}),
            "reasons": confluence.get("reasons", []),
            "enforced": enforced,
            "regime": (market_ctx or {}).get("regime", "unknown"),
            "effective_regime": (market_ctx or {}).get("effective_regime", ""),
            "pct_up5": float((market_ctx or {}).get("pct_up5") or 0.0),
        }
        with _CONFLUENCE_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        logger.info(
            f"[Confluence] {symbol} score={rec['confluence_score']:.1f} "
            f"action={rec['action']} enforced={enforced} "
            f"4h={rec['tf_scores'].get('4h')} 5m={rec['tf_scores'].get('5m')}"
        )
    except Exception as e:
        logger.warning(f"[Confluence] shadow log failed {symbol}: {e}")
