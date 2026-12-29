"""Restart PnL backfill — reconcile closed_on_restart positions from Binance income."""

from __future__ import annotations

from typing import Any, Optional

from loguru import logger

CLOSE_REASON_RESTART_RECONCILED = "closed_on_restart_reconciled"


def _normalize_binance_symbol(symbol: str) -> str:
    """BTC/USDT:USDT -> BTCUSDT for Binance income row matching."""
    sym = (symbol or "").upper()
    if ":" in sym:
        sym = sym.split(":")[0]
    return sym.replace("/", "")


def _pos_attr(pos: Any, name: str, default: Any = None) -> Any:
    if isinstance(pos, dict):
        return pos.get(name, default)
    return getattr(pos, name, default)


def _resolve_fapi_client(exchange: Any) -> Any:
    return getattr(exchange, "exchange", exchange)


def _nonzero_realized_rows(symbol: str, income_rows: list[dict]) -> list[dict]:
    target = _normalize_binance_symbol(symbol)
    matched: list[dict] = []
    for row in income_rows or []:
        if row.get("incomeType") and row.get("incomeType") != "REALIZED_PNL":
            continue
        row_sym = _normalize_binance_symbol(str(row.get("symbol", "")))
        if row_sym != target:
            continue
        income_val = float(row.get("income", 0) or 0)
        if income_val == 0.0:
            continue
        matched.append(row)
    return matched


def _exit_price_from_pnl(pos: Any, pnl_usd: float) -> float:
    entry_price = float(_pos_attr(pos, "entry_price", 0) or 0)
    amount = float(_pos_attr(pos, "amount", 0) or 0)
    if entry_price <= 0 or amount <= 0:
        return entry_price
    side = str(_pos_attr(pos, "side", "long") or "long").lower()
    if side == "short":
        return entry_price - (pnl_usd / amount)
    return entry_price + (pnl_usd / amount)


def _pnl_pct_from_exit(pos: Any, exit_price: float) -> float:
    entry_price = float(_pos_attr(pos, "entry_price", 0) or 0)
    if entry_price <= 0:
        return 0.0
    side = str(_pos_attr(pos, "side", "long") or "long").lower()
    if side == "short":
        return (entry_price - exit_price) / entry_price * 100.0
    return (exit_price - entry_price) / entry_price * 100.0


def income_rows_to_exit_result(
    pos: Any,
    symbol: str,
    income_rows: list[dict],
) -> Optional[dict]:
    """If exactly 1 non-zero REALIZED_PNL row, build exit_result dict for _handle_position_exit.

    If 0 or 2+ non-zero rows, return None (never guess).
    """
    matched = _nonzero_realized_rows(symbol, income_rows)
    if len(matched) != 1:
        return None

    row = matched[0]
    pnl_usd = round(float(row.get("income", 0) or 0), 4)
    closed_at_ms = int(row.get("time", 0) or 0)
    closed_at = closed_at_ms // 1000 if closed_at_ms > 0 else None
    exit_price = round(_exit_price_from_pnl(pos, pnl_usd), 6)
    pnl_pct = round(_pnl_pct_from_exit(pos, exit_price), 4)

    opened_at = _pos_attr(pos, "opened_at")
    hold_time_hours = None
    if opened_at and closed_at:
        hold_time_hours = round((closed_at - int(opened_at)) / 3600.0, 4)

    return {
        "id": _pos_attr(pos, "id"),
        "symbol": symbol,
        "side": _pos_attr(pos, "side", "long"),
        "setup_type": _pos_attr(pos, "setup_type", "unknown"),
        "entry_price": float(_pos_attr(pos, "entry_price", 0) or 0),
        "exit_price": exit_price,
        "amount": float(_pos_attr(pos, "amount", 0) or 0),
        "amount_usd": float(_pos_attr(pos, "amount_usd", 0) or 0),
        "stop_loss": float(_pos_attr(pos, "stop_loss", 0) or 0),
        "pnl_usd": pnl_usd,
        "pnl_pct": pnl_pct,
        "close_reason": CLOSE_REASON_RESTART_RECONCILED,
        "closed_at": closed_at,
        "opened_at": opened_at,
        "hold_time_hours": hold_time_hours,
        "decision": _pos_attr(pos, "decision", {}) or {},
    }


async def fetch_restart_income_rows(
    exchange: Any,
    symbol: str,
    since_ms: Optional[int],
) -> list[dict]:
    """Call fapiPrivateGetIncome with incomeType REALIZED_PNL. Return [] on error."""
    client = _resolve_fapi_client(exchange)
    fetch = getattr(client, "fapiPrivateGetIncome", None)
    if fetch is None:
        logger.debug("[restart_pnl] exchange missing fapiPrivateGetIncome")
        return []

    params: dict[str, Any] = {
        "incomeType": "REALIZED_PNL",
        "symbol": _normalize_binance_symbol(symbol),
        "limit": 1000,
    }
    if since_ms is not None:
        params["startTime"] = int(since_ms)

    try:
        rows = await fetch(params)
        return list(rows or [])
    except Exception as exc:
        logger.debug(f"[restart_pnl] fapiPrivateGetIncome failed for {symbol}: {exc}")
        return []


async def try_backfill_restart_pnl(
    pos: Any,
    symbol: str,
    exchange: Any,
    *,
    enabled: bool,
) -> Optional[dict]:
    """Orchestrator: if not enabled return None; else fetch + income_rows_to_exit_result."""
    if not enabled:
        return None

    opened_at = _pos_attr(pos, "opened_at")
    since_ms = int(opened_at) * 1000 if opened_at else None
    income_rows = await fetch_restart_income_rows(exchange, symbol, since_ms)
    return income_rows_to_exit_result(pos, symbol, income_rows)
