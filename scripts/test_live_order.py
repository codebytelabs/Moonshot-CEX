#!/usr/bin/env python3
"""test_live_order.py — Place + cancel a tiny LIMIT order on live Binance Futures.

Uses the live API key (BINANCE_API_KEY / BINANCE_API_SECRET) to prove:
  1. HMAC signing works on mainnet
  2. Order placement succeeds
  3. Order cancellation succeeds

The order is placed far from the current mark price so it never fills.
This is a READ+WRITE test but uses minimal notional ($5-10) and cancels immediately.

Usage on VM3:
  set -a && source .env && set +a && python3 scripts/test_live_order.py
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import sys
import time
import urllib.parse
import urllib.request

API_KEY = os.environ.get("BINANCE_API_KEY", "").strip()
API_SECRET = os.environ.get("BINANCE_API_SECRET", "").strip()
BASE = "https://fapi.binance.com"
SYMBOL = "BTCUSDT"


def _signed_req(method: str, path: str, params: dict | None = None) -> tuple[int, Any]:
    p = dict(params or {})
    p["timestamp"] = int(time.time() * 1000)
    p.setdefault("recvWindow", 10_000)
    qs = urllib.parse.urlencode(p)
    sig = hmac.new(API_SECRET.encode(), qs.encode(), hashlib.sha256).hexdigest()
    url = f"{BASE}{path}?{qs}&signature={sig}"
    req = urllib.request.Request(url, headers={"X-MBX-APIKEY": API_KEY}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read().decode())
        except Exception:
            body = {"error": str(e)}
        return e.code, body
    except Exception as e:
        return 0, {"error": str(e)}


def main() -> int:
    if not API_KEY or not API_SECRET:
        print("ERROR: BINANCE_API_KEY and BINANCE_API_SECRET must be set")
        return 2

    print("=" * 60)
    print(" Binance LIVE — Signed Order Test (tiny + far from market)")
    print("=" * 60)

    # 1. Get current mark price
    print("\n[1/5] Fetching mark price...")
    status, body = _signed_req("GET", "/fapi/v1/premiumIndex", {"symbol": SYMBOL})
    if status != 200:
        print(f"  ✗ Failed to get mark price: {body}")
        return 1
    mark_price = float(body.get("markPrice", 0))
    print(f"  ✓ Mark price: {mark_price:,.2f} USDT")

    # 2. Build order far from market (15% away)
    side = "SELL"  # Sell limit above market
    price = round(mark_price * 1.15, 2)  # 15% above — very unlikely to fill
    qty = 0.001  # Minimum for BTCUSDT ≈ $60-70 notional, ~$14 margin at 5x
    print(f"\n[2/5] Order plan:")
    print(f"        symbol: {SYMBOL}")
    print(f"        side:   {side}")
    print(f"        qty:    {qty}")
    print(f"        price:  {price:,.2f} (15% above mark)")
    print(f"        margin: ~${qty * mark_price / 5:.2f} at 5x")

    # 3. Place limit order
    print("\n[3/5] Placing LIMIT order...")
    status, order = _signed_req(
        "POST",
        "/fapi/v1/order",
        {
            "symbol": SYMBOL,
            "side": side,
            "type": "LIMIT",
            "quantity": qty,
            "price": price,
            "timeInForce": "GTC",
        },
    )
    if status != 200:
        print(f"  ✗ Order failed (status={status}): {order}")
        return 1

    order_id = order.get("orderId")
    status_str = order.get("status")
    print(f"  ✓ Order placed: orderId={order_id}, status={status_str}")

    # 4. Verify order is open
    print("\n[4/5] Verifying order is open...")
    status, open_orders = _signed_req("GET", "/fapi/v1/openOrders")
    found = any(o.get("orderId") == order_id for o in (open_orders if isinstance(open_orders, list) else []))
    if not found:
        print(f"  ⚠ Order not found in open orders (may have filled or been rejected)")
    else:
        print(f"  ✓ Order confirmed open on exchange")

    # 5. Cancel the order
    print("\n[5/5] Cancelling order...")
    status, cancel_resp = _signed_req(
        "DELETE",
        "/fapi/v1/order",
        {"symbol": SYMBOL, "orderId": order_id},
    )
    if status != 200:
        print(f"  ✗ Cancel failed (status={status}): {cancel_resp}")
        print(f"  CRITICAL: Order {order_id} may still be open — cancel manually in Binance UI!")
        return 1
    print(f"  ✓ Order cancelled: {cancel_resp.get('status')}")

    print("\n" + "=" * 60)
    print(" RESULT: ✓ All signing + order + cancel operations work on LIVE mainnet")
    print("=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())
