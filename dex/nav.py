"""Live NAV = on-chain ETH/stables + marked token holdings (wallet truth)."""

from __future__ import annotations

from typing import Any

from loguru import logger

from dex.clients_ds import DexScreener
from dex.config import DexConfig
from dex.models import Holding
from dex.wallet_balances import fetch_wallet_balances
from yolo.clients import HttpClient


def _rpc_token_balance(http: HttpClient, rpc: str, token: str, holder: str, decimals: int) -> float:
    data = "0x70a08231" + holder.lower().replace("0x", "").zfill(64)
    try:
        r = http._client.post(
            rpc,
            json={"jsonrpc": "2.0", "id": 1, "method": "eth_call", "params": [{"to": token, "data": data}, "latest"]},
        )
        r.raise_for_status()
        raw = (r.json() or {}).get("result")
        if not raw or raw == "0x":
            return 0.0
        return int(raw, 16) / (10**decimals)
    except Exception as e:
        logger.debug(f"[dex.nav] bal {token}: {e}")
        return 0.0


def _decimals(http: HttpClient, rpc: str, token: str) -> int:
    try:
        r = http._client.post(
            rpc,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "eth_call",
                "params": [{"to": token, "data": "0x313ce567"}, "latest"],
            },
        )
        raw = (r.json() or {}).get("result")
        return int(raw, 16) if raw and raw != "0x" else 18
    except Exception:
        return 18


def _rpc_for_chain(chain: str, cfg: DexConfig) -> str:
    import os

    from dex.chains import get_chain

    meta = get_chain(chain)
    if not meta:
        return ""
    return os.getenv(meta.rpc_env, meta.default_rpc)


def sync_holdings_marks(
    cfg: DexConfig,
    holdings: list[Holding],
    http: HttpClient,
    ds: DexScreener | None = None,
) -> list[Holding]:
    """Refresh qty from chain + mark from DexScreener."""
    ds = ds or DexScreener(cfg, http)
    holder = (cfg.wallet_address or "").strip()
    out: list[Holding] = []
    for h in holdings:
        rpc = _rpc_for_chain(h.chain, cfg)
        if rpc and holder and h.address:
            dec = _decimals(http, rpc, h.address)
            qty = _rpc_token_balance(http, rpc, h.address, holder, dec)
            if qty > 0:
                h.qty = qty
                if h.original_qty <= 0:
                    h.original_qty = qty
            # if qty==0 keep last qty briefly (pending) — still mark
        try:
            pair = ds.best_pair(h.chain, h.address)
            if pair:
                px = float(pair.get("priceUsd") or 0)
                if px > 0:
                    h.mark = px
                    if px > h.peak_price:
                        h.peak_price = px
                    if not h.pair_address:
                        h.pair_address = pair.get("pairAddress") or h.pair_address
                    labs = pair.get("labels")
                    if labs:
                        # stash for exits
                        pass
        except Exception as e:
            logger.debug(f"[dex.nav] mark {h.symbol}: {e}")
        out.append(h)
    return out


def build_live_nav(
    cfg: DexConfig,
    http: HttpClient | None = None,
    holdings: list[Holding] | None = None,
    *,
    sync: bool = True,
) -> dict[str, Any]:
    """
    Wallet-accurate NAV:
      cash = native ETH (+ stables) USD
      invested = sum(token qty * mark)
      equity = cash + invested
    """
    http = http or HttpClient(cfg.http_timeout)
    bal = fetch_wallet_balances(cfg, http)
    holdings = list(holdings or [])
    if sync and holdings:
        holdings = sync_holdings_marks(cfg, holdings, http)

    cash = float(bal.get("equity_usd") or 0)  # natives + stables only
    invested = sum(h.market_usd for h in holdings)
    equity = cash + invested

    # Per-chain total = native on chain + tokens on that chain
    chain_totals: dict[str, dict[str, float]] = {}
    for ch, row in (bal.get("chains") or {}).items():
        if not isinstance(row, dict):
            continue
        chain_totals[ch] = {
            "native_usd": float(row.get("usd") or 0),
            "tokens_usd": 0.0,
            "usd": float(row.get("usd") or 0),
        }
    for h in holdings:
        ch = h.chain or "?"
        slot = chain_totals.setdefault(ch, {"native_usd": 0.0, "tokens_usd": 0.0, "usd": 0.0})
        slot["tokens_usd"] += h.market_usd
        slot["usd"] = slot["native_usd"] + slot["tokens_usd"]

    # Enrich balances.chains for UI chips
    chains_ui = dict(bal.get("chains") or {})
    for ch, tot in chain_totals.items():
        row = dict(chains_ui.get(ch) or {})
        row["native_usd"] = round(tot["native_usd"], 2)
        row["tokens_usd"] = round(tot["tokens_usd"], 2)
        row["usd"] = round(tot["usd"], 2)  # FULL chain NAV (ETH+tokens)
        row["cash_usd"] = round(tot["native_usd"], 2)  # ETH-only alias
        chains_ui[ch] = row

    bal = dict(bal)
    bal["chains"] = chains_ui
    bal["equity_usd"] = round(equity, 2)  # full wallet NAV
    bal["cash_usd"] = round(cash, 2)
    bal["invested_usd"] = round(invested, 2)
    bal["tokens"] = [
        {
            "symbol": h.symbol,
            "chain": h.chain,
            "address": h.address,
            "qty": h.qty,
            "mark": h.mark,
            "usd": round(h.market_usd, 2),
            "pnl_pct": round(h.pnl_pct * 100, 2),
        }
        for h in holdings
    ]

    return {
        "balances": bal,
        "holdings": holdings,
        "cash_usd": round(cash, 2),
        "invested_usd": round(invested, 2),
        "equity_usd": round(equity, 2),
        "chain_totals": {k: {kk: round(vv, 2) for kk, vv in v.items()} for k, v in chain_totals.items()},
    }
