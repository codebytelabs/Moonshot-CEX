"""Binance Alpha session trader — web-session orders (retail autopilot path).

Official Alpha REST SDK is market-data only. Retail Alpha fills require a logged-in
web/app session (Cookie + CSRF). Liquidity-provider VIP APIs exist but need Spot VIP3
/ ~$3M monthly volume — not available for small books.

Session material (never commit):
  BINANCE_WEB_COOKIE=...
  BINANCE_CSRF=...
  or file: data/yolo/alpha_session.env
"""

from __future__ import annotations

import os
import re
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
from loguru import logger

from yolo.config import YoloConfig

ALPHA_BASE = "https://www.binance.com"
ORDER_PLACE = "/bapi/defi/v1/private/alpha-trade/order/place"
ORDER_HISTORY = "/bapi/defi/v1/private/alpha-trade/order/get-order-history"
OPEN_ORDERS = "/bapi/defi/v1/private/alpha-trade/order/get-open-order"
GET_BALANCE = "/bapi/defi/v1/private/alpha-trade/account/get-balance"
EXCHANGE_INFO = "/bapi/defi/v1/public/alpha-trade/get-exchange-info"
TICKER = "/bapi/defi/v1/public/alpha-trade/ticker"

SESSION_FILE = Path(__file__).resolve().parents[1] / "data" / "yolo" / "alpha_session.env"


def load_session_env(cfg: YoloConfig | None = None) -> dict[str, str]:
    """Merge cfg + process env + optional session file."""
    out = {
        "cookie": (getattr(cfg, "binance_web_cookie", "") if cfg else "") or os.getenv("BINANCE_WEB_COOKIE", ""),
        "csrf": (getattr(cfg, "binance_csrf", "") if cfg else "") or os.getenv("BINANCE_CSRF", ""),
    }
    path = Path(os.getenv("YOLO_ALPHA_SESSION_FILE", str(SESSION_FILE)))
    if path.is_file():
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k in ("BINANCE_WEB_COOKIE", "COOKIE") and v:
                out["cookie"] = v
            elif k in ("BINANCE_CSRF", "CSRF", "csrftoken") and v:
                out["csrf"] = v
    # derive csrf from cookie if present
    if not out["csrf"] and out["cookie"]:
        m = re.search(r"(?:^|;\s*)csrftoken=([^;]+)", out["cookie"])
        if m:
            out["csrf"] = m.group(1)
    return out


def session_armed(cfg: YoloConfig | None = None) -> bool:
    s = load_session_env(cfg)
    return bool(s.get("cookie") and len(s["cookie"]) > 40)


class AlphaSessionTrader:
    def __init__(self, cfg: YoloConfig | None = None) -> None:
        self.cfg = cfg or YoloConfig()
        self._session = load_session_env(self.cfg)

    def refresh_credentials(self) -> None:
        self._session = load_session_env(self.cfg)

    @property
    def cookie(self) -> str:
        return self._session.get("cookie") or ""

    @property
    def csrf(self) -> str:
        return self._session.get("csrf") or ""

    def _headers(self) -> dict[str, str]:
        h = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "Origin": ALPHA_BASE,
            "Referer": f"{ALPHA_BASE}/en/alpha",
            "Clienttype": "web",
            "clienttype": "web",
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Cookie": self.cookie,
            "bnc-uuid": str(uuid.uuid4()),
            "x-passthrough-token": "",
        }
        if self.csrf:
            h["csrftoken"] = self.csrf
            h["x-csrf-token"] = self.csrf
        return h

    def ping(self) -> dict[str, Any]:
        """Validate session — true if private balance endpoint accepts cookie."""
        if not self.cookie:
            return {"ok": False, "error": "no_cookie", "armed": False}
        try:
            r = httpx.get(
                f"{ALPHA_BASE}{GET_BALANCE}",
                headers=self._headers(),
                timeout=25,
            )
            data = _safe_json(r)
            ok = r.status_code == 200 and (
                data.get("success") is True or data.get("code") in ("000000", 0, "0")
            )
            # some builds return empty data but success
            if r.status_code == 200 and data.get("code") == "100001005":
                ok = False
            return {
                "ok": ok,
                "armed": ok,
                "http": r.status_code,
                "code": data.get("code"),
                "message": data.get("message") or data.get("messageDetail"),
                "has_csrf": bool(self.csrf),
                "cookie_len": len(self.cookie),
            }
        except Exception as e:
            return {"ok": False, "armed": False, "error": str(e)}

    def ticker_price(self, symbol: str) -> float:
        r = httpx.get(f"{ALPHA_BASE}{TICKER}", params={"symbol": symbol}, timeout=20)
        data = (_safe_json(r).get("data") or {})
        for k in ("lastPrice", "price", "close"):
            try:
                v = float(data.get(k) or 0)
                if v > 0:
                    return v
            except (TypeError, ValueError):
                continue
        return 0.0

    def market_buy_quote(self, symbol: str, quote_usd: float) -> dict[str, Any]:
        return self.place_order(symbol=symbol, side="BUY", quote_qty=quote_usd)

    def market_sell_base(self, symbol: str, quantity: float) -> dict[str, Any]:
        return self.place_order(symbol=symbol, side="SELL", quantity=quantity)

    def place_order(
        self,
        *,
        symbol: str,
        side: str,
        quote_qty: float | None = None,
        quantity: float | None = None,
    ) -> dict[str, Any]:
        """Place Alpha MARKET order via web session."""
        self.refresh_credentials()
        if not self.cookie:
            return {"ok": False, "error": "no_cookie", "usd": 0}

        side_u = side.upper()
        attempts: list[dict[str, Any]] = []

        # Binance Alpha UI has used slightly different field names over time.
        bodies: list[dict[str, Any]] = []
        base: dict[str, Any] = {
            "symbol": symbol,
            "side": side_u,
            "type": "MARKET",
            "orderType": "MARKET",
        }
        if side_u == "BUY" and quote_qty is not None:
            q = f"{float(quote_qty):.4f}"
            bodies.append({**base, "quoteOrderQty": q})
            bodies.append({**base, "quoteQty": q})
            bodies.append({**base, "paymentQuoteQty": q})
        if quantity is not None:
            qty = f"{float(quantity):.8f}".rstrip("0").rstrip(".")
            bodies.append({**base, "quantity": qty})
            bodies.append({**base, "baseQty": qty})
        if not bodies:
            return {"ok": False, "error": "missing_size", "usd": 0}

        last: dict[str, Any] = {}
        for body in bodies:
            try:
                r = httpx.post(
                    f"{ALPHA_BASE}{ORDER_PLACE}",
                    json=body,
                    headers=self._headers(),
                    timeout=35,
                )
                data = _safe_json(r)
                attempts.append({"body_keys": list(body.keys()), "http": r.status_code, "code": data.get("code")})
                ok = _order_ok(r.status_code, data)
                last = {
                    "ok": ok,
                    "http": r.status_code,
                    "data": data,
                    "request": {k: body[k] for k in body if k != "Cookie"},
                    "attempts": attempts,
                }
                if ok:
                    parsed = _parse_fill(data, side_u, quote_qty=quote_qty, quantity=quantity)
                    last.update(parsed)
                    logger.warning(
                        f"[yolo.alpha] FILL {side_u} {symbol} usd={last.get('usd')} qty={last.get('qty')} px={last.get('price')}"
                    )
                    return last
                # hard auth failure — stop trying body variants
                if data.get("code") in ("100001005", "100002001") or "log in" in str(data.get("message", "")).lower():
                    last["error"] = "session_expired_or_invalid"
                    logger.error(f"[yolo.alpha] session dead: {data}")
                    return last
            except Exception as e:
                last = {"ok": False, "error": str(e), "attempts": attempts}
                logger.error(f"[yolo.alpha] place_order error: {e}")
            time.sleep(0.15)

        last["ok"] = False
        last["error"] = last.get("error") or "alpha_order_rejected"
        logger.warning(f"[yolo.alpha] order failed {symbol}: {str(last.get('data') or last)[:240]}")
        return last


def _safe_json(r: httpx.Response) -> dict[str, Any]:
    try:
        d = r.json()
        return d if isinstance(d, dict) else {"raw": d}
    except Exception:
        return {"raw": (r.text or "")[:500]}


def _order_ok(status: int, data: dict[str, Any]) -> bool:
    if status != 200:
        return False
    if data.get("success") is True:
        return True
    code = data.get("code")
    if code in ("000000", 0, "0"):
        return True
    # nested
    inner = data.get("data")
    if isinstance(inner, dict) and (inner.get("orderId") or inner.get("orderID")):
        return True
    return False


def _parse_fill(
    data: dict[str, Any],
    side: str,
    *,
    quote_qty: float | None,
    quantity: float | None,
) -> dict[str, Any]:
    inner = data.get("data") if isinstance(data.get("data"), dict) else {}
    price = 0.0
    qty = 0.0
    usd = 0.0
    for k in ("avgPrice", "price", "executedPrice", "fillPrice"):
        try:
            price = float(inner.get(k) or 0)
            if price > 0:
                break
        except (TypeError, ValueError):
            pass
    for k in ("executedQty", "executedQuantity", "qty", "quantity", "baseQty"):
        try:
            qty = float(inner.get(k) or 0)
            if qty > 0:
                break
        except (TypeError, ValueError):
            pass
    for k in ("cummulativeQuoteQty", "cumQuote", "quoteQty", "executedQuoteQty"):
        try:
            usd = float(inner.get(k) or 0)
            if usd > 0:
                break
        except (TypeError, ValueError):
            pass
    if usd <= 0 and quote_qty and side == "BUY":
        usd = float(quote_qty)
    if qty <= 0 and quantity:
        qty = float(quantity)
    if price <= 0 and usd > 0 and qty > 0:
        price = usd / qty
    if qty <= 0 and price > 0 and usd > 0:
        qty = usd / price
    return {
        "price": price,
        "qty": qty,
        "usd": usd if usd > 0 else (float(quote_qty or 0) if side == "BUY" else 0.0),
        "order_id": inner.get("orderId") or inner.get("orderID") or inner.get("id"),
    }
