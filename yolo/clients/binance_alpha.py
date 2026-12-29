"""Binance Alpha market data (+ optional session trade)."""

from __future__ import annotations

from typing import Any

import httpx
from loguru import logger

from yolo.clients import HttpClient
from yolo.config import YoloConfig
from yolo.models import Candidate

ALPHA_BASE = "https://www.binance.com"
TOKEN_LIST = "/bapi/defi/v1/public/wallet-direct/buw/wallet/cex/alpha/all/token/list"
EXCHANGE_INFO = "/bapi/defi/v1/public/alpha-trade/get-exchange-info"
TICKER = "/bapi/defi/v1/public/alpha-trade/ticker"
ORDER_PLACE = "/bapi/defi/v1/private/alpha-trade/order/place"


class BinanceAlphaClient:
    def __init__(self, cfg: YoloConfig, http: HttpClient | None = None) -> None:
        self.cfg = cfg
        self.http = http or HttpClient(cfg.http_timeout)
        self._symbols: set[str] = set()
        self._by_alpha_id: dict[str, dict[str, Any]] = {}

    def refresh_markets(self) -> set[str]:
        data = self.http.get_json(f"{ALPHA_BASE}{EXCHANGE_INFO}") or {}
        symbols = ((data.get("data") or {}).get("symbols") or [])
        self._symbols = {s.get("symbol") for s in symbols if s.get("symbol")}
        logger.info(f"[yolo.alpha] markets={len(self._symbols)}")
        return self._symbols

    def token_list(self) -> list[dict[str, Any]]:
        data = self.http.get_json(f"{ALPHA_BASE}{TOKEN_LIST}") or {}
        rows = data.get("data") or []
        self._by_alpha_id = {str(r.get("alphaId")): r for r in rows if r.get("alphaId")}
        return rows

    def trade_symbol(self, alpha_id: str) -> str | None:
        if not self._symbols:
            self.refresh_markets()
        aid = str(alpha_id)
        for q in ("USDT", "USDC"):
            if aid.startswith("ALPHA_"):
                sym = f"{aid}{q}"
            else:
                sym = f"ALPHA_{aid}{q}"
            if sym in self._symbols:
                return sym
        return None

    def ticker(self, symbol: str) -> dict[str, Any]:
        data = self.http.get_json(f"{ALPHA_BASE}{TICKER}", params={"symbol": symbol}) or {}
        return data.get("data") or {}

    def candidates(
        self,
        *,
        min_volume: float = 200_000,
        min_mcap: float = 5_000_000,
        max_n: int = 40,
    ) -> list[Candidate]:
        rows = self.token_list()
        if not self._symbols:
            self.refresh_markets()
        out: list[Candidate] = []
        ranked = sorted(rows, key=lambda r: float(r.get("volume24h") or 0), reverse=True)
        for r in ranked:
            if r.get("offline"):
                continue
            vol = float(r.get("volume24h") or 0)
            mcap = float(r.get("marketCap") or 0)
            if vol < min_volume:
                continue
            if mcap and mcap < min_mcap:
                continue
            alpha_id = str(r.get("alphaId") or "")
            trade_sym = self.trade_symbol(alpha_id) if alpha_id else None
            if not trade_sym and not (r.get("cexCoinName") or "").strip():
                # still include high-vol discovery even if mapping miss
                if vol < min_volume * 3:
                    continue
            symbol = (r.get("symbol") or "").upper()
            cex = (r.get("cexCoinName") or "").strip().upper()
            chain = r.get("chainName") or "unknown"
            price = float(r.get("price") or 0)
            chg = float(r.get("percentChange24h") or 0)
            coin_id = f"alpha:{(alpha_id or symbol).lower()}"
            platforms = {}
            addr = r.get("contractAddress") or ""
            chain_l = chain.lower()
            if addr:
                if chain_l == "bsc":
                    platforms["binance-smart-chain"] = addr
                elif chain_l == "base":
                    platforms["base"] = addr
                elif chain_l == "ethereum":
                    platforms["ethereum"] = addr
                elif chain_l == "solana":
                    platforms["solana"] = addr
            out.append(
                Candidate(
                    coin_id=coin_id,
                    symbol=cex or symbol,
                    name=r.get("name") or symbol,
                    category=f"alpha-{chain_l}",
                    market_cap=mcap,
                    volume_24h=vol,
                    price=price,
                    price_change_24h=chg,
                    platforms=platforms,
                    source="binance_alpha",
                    extra={
                        "venue": "alpha",
                        "alpha_id": alpha_id,
                        "alpha_symbol": trade_sym,
                        "cex_coin": cex,
                        "chain": chain,
                        "can_transfer": r.get("canTransfer"),
                        "liquidity": float(r.get("liquidity") or 0),
                        "holders": r.get("holders"),
                        "contract": addr,
                        "spot_executable": bool(cex),
                        "alpha_only": not bool(cex),
                    },
                )
            )
            if len(out) >= max_n:
                break
        logger.info(f"[yolo.alpha] candidates={len(out)}")
        return out

    def place_order_session(
        self,
        *,
        symbol: str,
        side: str,
        quote_qty: float | None = None,
        quantity: float | None = None,
        cookie: str,
        csrf: str = "",
    ) -> dict[str, Any]:
        """Delegate to AlphaSessionTrader (cookie-based retail Alpha fills)."""
        from yolo.alpha_session import AlphaSessionTrader

        # Temporarily inject credentials for this call
        os_cookie = cookie
        trader = AlphaSessionTrader(self.cfg)
        trader._session = {"cookie": os_cookie, "csrf": csrf or trader.csrf}
        return trader.place_order(symbol=symbol, side=side, quote_qty=quote_qty, quantity=quantity)
