"""Live Binance spot execution for YOLO (ccxt)."""

from __future__ import annotations

import asyncio
import os
from typing import Any

from loguru import logger

from yolo.ledger import OrderIntent


def _safe_close(ex) -> None:
    close = getattr(ex, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


class LiveSpotExecutor:
    """Buys/sells USDT spot pairs. Funds spot from futures USDT if needed."""

    def __init__(self) -> None:
        self.api_key = os.getenv("BINANCE_API_KEY", "")
        self.api_secret = os.getenv("BINANCE_API_SECRET", "")
        if not self.api_key or not self.api_secret:
            raise RuntimeError("BINANCE_API_KEY/SECRET required for live YOLO")
        self._markets: dict[str, Any] = {}
        self._symbols: set[str] = set()

    def _spot(self):
        import ccxt

        return ccxt.binance(
            {
                "apiKey": self.api_key,
                "secret": self.api_secret,
                "enableRateLimit": True,
                "options": {"defaultType": "spot", "adjustForTimeDifference": True},
            }
        )

    def _futures(self):
        import ccxt

        return ccxt.binanceusdm(
            {
                "apiKey": self.api_key,
                "secret": self.api_secret,
                "enableRateLimit": True,
                "options": {"adjustForTimeDifference": True},
            }
        )

    def refresh_markets(self) -> set[str]:
        ex = self._spot()
        try:
            markets = ex.load_markets()
            self._markets = markets
            self._symbols = {
                s
                for s, m in markets.items()
                if m.get("quote") == "USDT" and m.get("spot") and m.get("active", True)
            }
            logger.info(f"[yolo.live] binance spot USDT pairs={len(self._symbols)}")
            return self._symbols
        finally:
            _safe_close(ex)

    def has_pair(self, base_symbol: str) -> bool:
        if not self._symbols:
            self.refresh_markets()
        return f"{base_symbol.upper()}/USDT" in self._symbols

    def pair(self, base_symbol: str) -> str:
        return f"{base_symbol.upper()}/USDT"

    def spot_usdt_free(self) -> float:
        ex = self._spot()
        try:
            bal = ex.fetch_balance()
            return float((bal.get("USDT") or {}).get("free") or 0)
        finally:
            _safe_close(ex)

    def futures_usdt_free(self) -> float:
        ex = self._futures()
        try:
            bal = ex.fetch_balance()
            return float((bal.get("USDT") or {}).get("free") or 0)
        finally:
            _safe_close(ex)

    def ensure_spot_funding(self, target_usd: float | None = None, keep_futures: float = 2.0) -> dict[str, float]:
        """Move free futures USDT → spot so YOLO can buy. Never crash if transfer unauthorized."""
        spot = self.spot_usdt_free()
        fut = self.futures_usdt_free()
        move = max(0.0, fut - keep_futures)
        if target_usd is not None:
            need = max(0.0, target_usd - spot)
            move = min(move, need)
        # Already funded on spot — skip universal transfer (often blocked on API keys)
        if spot >= 20 and (target_usd is None or spot >= min(target_usd, spot)):
            if move < 5 or spot >= (target_usd or spot):
                return {
                    "spot_before": spot,
                    "futures_before": fut,
                    "moved": 0.0,
                    "spot_after": spot,
                    "futures_after": fut,
                    "skipped": "spot_already_funded",
                }
        moved = 0.0
        err = ""
        if move >= 5.0:
            ex = self._spot()
            try:
                ex.transfer("USDT", float(f"{move:.2f}"), "future", "spot")
                moved = move
                logger.warning(f"[yolo.live] transferred ${move:.2f} USDT future→spot")
            except Exception as e:  # noqa: BLE001
                err = str(e)[:180]
                logger.warning(f"[yolo.live] transfer skipped ({err}) — using spot USDT=${spot:.2f}")
            finally:
                _safe_close(ex)
        out = {
            "spot_before": spot,
            "futures_before": fut,
            "moved": moved,
            "spot_after": self.spot_usdt_free(),
            "futures_after": self.futures_usdt_free(),
        }
        if err:
            out["transfer_error"] = err
        return out

    def equity_snapshot(self) -> dict[str, float]:
        """USDT free + rough mark of non-stable spot balances (best-effort)."""
        ex = self._spot()
        try:
            if not self._markets:
                self._markets = ex.load_markets()
            bal = ex.fetch_balance()
            usdt = float((bal.get("USDT") or {}).get("free") or 0)
            invested = 0.0
            for asset, qty in (bal.get("total") or {}).items():
                q = float(qty or 0)
                if q <= 0 or asset in ("USDT", "USDC", "FDUSD", "BUSD", "DAI"):
                    continue
                sym = f"{asset}/USDT"
                if sym not in self._markets and sym not in (self._symbols or set()):
                    continue
                try:
                    t = ex.fetch_ticker(sym)
                    px = float(t.get("last") or 0)
                    invested += q * px
                except Exception:
                    continue
            return {"cash_usd": usdt, "invested_usd": invested, "equity_usd": usdt + invested}
        finally:
            _safe_close(ex)

    def market_buy_usd(self, base_symbol: str, usd: float) -> dict[str, Any]:
        sym = self.pair(base_symbol)
        if not self.has_pair(base_symbol):
            raise RuntimeError(f"not_listed:{sym}")
        if usd < 11:
            raise RuntimeError("below_min_notional")
        ex = self._spot()
        try:
            ticker = ex.fetch_ticker(sym)
            px = float(ticker.get("last") or 0)
            if px <= 0:
                raise RuntimeError("no_price")
            market = ex.market(sym)
            amount = usd / px
            amount = float(ex.amount_to_precision(sym, amount))
            # Binance often wants quoteOrderQty for market buys
            params = {"quoteOrderQty": float(f"{usd:.2f}")}
            logger.warning(f"[yolo.live] BUY {sym} ${usd:.2f} (~{amount})")
            order = ex.create_order(sym, "market", "buy", amount, None, params)
            filled = float(order.get("filled") or amount)
            cost = float(order.get("cost") or usd)
            avg = float(order.get("average") or px)
            return {
                "side": "buy",
                "symbol": base_symbol.upper(),
                "pair": sym,
                "usd": cost,
                "qty": filled,
                "price": avg,
                "order_id": order.get("id"),
                "raw_status": order.get("status"),
            }
        finally:
            _safe_close(ex)

    def market_sell_usd(self, base_symbol: str, usd: float, qty_hint: float | None = None) -> dict[str, Any]:
        sym = self.pair(base_symbol)
        ex = self._spot()
        try:
            bal = ex.fetch_balance()
            free = float((bal.get(base_symbol.upper()) or {}).get("free") or 0)
            ticker = ex.fetch_ticker(sym)
            px = float(ticker.get("last") or 0)
            if px <= 0 or free <= 0:
                raise RuntimeError("nothing_to_sell")
            want_qty = (usd / px) if usd > 0 else free
            if qty_hint and qty_hint > 0:
                want_qty = min(want_qty, qty_hint)
            qty = min(free, want_qty)
            qty = float(ex.amount_to_precision(sym, qty))
            if qty <= 0:
                raise RuntimeError("qty_dust")
            logger.warning(f"[yolo.live] SELL {sym} qty={qty}")
            order = ex.create_order(sym, "market", "sell", qty)
            filled = float(order.get("filled") or qty)
            cost = float(order.get("cost") or filled * px)
            avg = float(order.get("average") or px)
            return {
                "side": "sell",
                "symbol": base_symbol.upper(),
                "pair": sym,
                "usd": cost,
                "qty": filled,
                "price": avg,
                "order_id": order.get("id"),
                "raw_status": order.get("status"),
            }
        finally:
            _safe_close(ex)

    def execute_intents(self, orders: list[OrderIntent], holdings_qty: dict[str, float]) -> list[dict[str, Any]]:
        fills: list[dict[str, Any]] = []
        cfg = getattr(self, "cfg", None)
        alpha_client = getattr(self, "alpha_client", None)
        from yolo.alpha_session import AlphaSessionTrader, session_armed

        alpha_trader = AlphaSessionTrader(cfg) if cfg else None
        alpha_ready = bool(cfg and session_armed(cfg) and getattr(cfg, "alpha_only_live", False))

        for o in sorted(orders, key=lambda x: 0 if x.side == "sell" else 1):
            try:
                # Alpha-only (no Spot twin): session trader autopilot
                if o.venue == "alpha" and not o.spot_executable and not self.has_pair(o.symbol):
                    if alpha_ready and o.alpha_symbol and alpha_trader:
                        if o.side == "buy":
                            raw = alpha_trader.market_buy_quote(o.alpha_symbol, o.notional_usd)
                        else:
                            qty = holdings_qty.get(o.coin_id) or 0.0
                            if qty <= 0:
                                fills.append(
                                    {
                                        "side": o.side,
                                        "symbol": o.symbol,
                                        "usd": 0,
                                        "venue": "alpha",
                                        "error": "no_alpha_qty_to_sell",
                                        "action": o.action,
                                        "reason": o.reason,
                                        "alert": True,
                                    }
                                )
                                continue
                            raw = alpha_trader.market_sell_base(o.alpha_symbol, qty)
                        ok = bool(raw.get("ok"))
                        fills.append(
                            {
                                "side": o.side,
                                "symbol": o.symbol,
                                "coin_id": o.coin_id,
                                "usd": float(raw.get("usd") or 0) if ok else 0,
                                "qty": float(raw.get("qty") or 0) if ok else 0,
                                "price": float(raw.get("price") or 0) if ok else 0,
                                "venue": "alpha",
                                "alpha_symbol": o.alpha_symbol,
                                "raw": raw,
                                "action": o.action,
                                "reason": o.reason,
                                "error": None if ok else (raw.get("error") or "alpha_session_order_failed"),
                                "alert": not ok,
                            }
                        )
                    else:
                        fills.append(
                            {
                                "side": o.side,
                                "symbol": o.symbol,
                                "usd": 0,
                                "venue": "alpha",
                                "alpha_symbol": o.alpha_symbol,
                                "error": "alpha_session_required_paste_cookie",
                                "action": o.action,
                                "reason": o.reason,
                                "alert": True,
                            }
                        )
                    continue

                if o.side == "sell":
                    f = self.market_sell_usd(o.symbol, o.notional_usd, holdings_qty.get(o.coin_id))
                else:
                    f = self.market_buy_usd(o.symbol, o.notional_usd)
                f["action"] = o.action
                f["reason"] = o.reason
                f["venue"] = o.venue
                f["coin_id"] = o.coin_id
                fills.append(f)
            except Exception as e:
                logger.error(f"[yolo.live] order failed {o.side} {o.symbol}: {e}")
                fills.append(
                    {
                        "side": o.side,
                        "symbol": o.symbol,
                        "usd": 0,
                        "error": str(e),
                        "action": o.action,
                        "reason": o.reason,
                        "venue": o.venue,
                    }
                )
        return fills
