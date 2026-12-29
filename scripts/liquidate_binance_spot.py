#!/usr/bin/env python3
"""Force-sell all Binance Spot bases → USDT. Keep tiny BNB for fees."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import ccxt


def load_env(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip("\"'")
    return env


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    env = load_env(root / ".env")
    os.environ["BINANCE_API_KEY"] = env["BINANCE_API_KEY"]
    os.environ["BINANCE_API_SECRET"] = env["BINANCE_API_SECRET"]

    ex = ccxt.binance(
        {
            "apiKey": env["BINANCE_API_KEY"],
            "secret": env["BINANCE_API_SECRET"],
            "enableRateLimit": True,
            "options": {"defaultType": "spot", "adjustForTimeDifference": True},
        }
    )
    markets = ex.load_markets()
    bal = ex.fetch_balance()
    total = bal.get("total") or {}

    print("=== BEFORE ===")
    for a, q in sorted(total.items(), key=lambda x: -float(x[1] or 0)):
        if float(q or 0) > 0:
            print(f"  {a}: {q}")

    stables = {"USDT", "USDC", "BUSD", "FDUSD", "TUSD", "DAI", "EUR", "USD"}
    fills: list[dict] = []
    errors: list[dict] = []

    for asset, qty in sorted(total.items()):
        qty = float(qty or 0)
        if qty <= 0 or asset in stables:
            continue
        if asset == "BNB":
            if qty < 0.002:
                print(f"KEEP dust BNB {qty}")
                continue
            qty = qty - 0.001

        sym = f"{asset}/USDT"
        if sym not in markets or not markets[sym].get("active", True):
            errors.append({"asset": asset, "error": "no_usdt_pair", "qty": qty})
            continue
        try:
            qty = float(ex.amount_to_precision(sym, qty))
            if qty <= 0:
                continue
            ticker = ex.fetch_ticker(sym)
            px = float(ticker.get("last") or 0)
            if px * qty < 5:
                print(f"SKIP dust {asset} ~${px * qty:.2f}")
                continue
            order = ex.create_order(sym, "market", "sell", qty)
            fills.append(
                {
                    "symbol": sym,
                    "qty": qty,
                    "id": order.get("id"),
                    "status": order.get("status"),
                    "cost": order.get("cost"),
                }
            )
            print(f"SOLD {sym} qty={qty} cost={order.get('cost')}")
            time.sleep(0.25)
        except Exception as e:
            errors.append({"asset": asset, "qty": qty, "error": str(e)})
            print(f"ERR {asset}: {e}")

    bal2 = ex.fetch_balance()
    usdt = float((bal2.get("USDT") or {}).get("free") or 0)
    print("=== AFTER ===")
    for a, q in sorted((bal2.get("total") or {}).items(), key=lambda x: -float(x[1] or 0)):
        if float(q or 0) > 0:
            print(f"  {a}: {q}")
    print(f"USDT_FREE={usdt:.2f}")

    out = root / "data" / "yolo" / "liquidate_binance.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"fills": fills, "errors": errors, "usdt_free": usdt}, indent=2))
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
