#!/usr/bin/env python3
"""validate_binance_live.py — Read-only audit of Binance prod API key.

Run this BEFORE switching the bot to live mode. It probes the same
endpoints the bot will use, with the live API key, and reports:

  - public ping (network reachable)
  - USDⓈ-M futures account (fapi.binance.com)  ← bot's target
  - Coin-M futures account (dapi.binance.com)  ← user said "Coin-M" — verify
  - Spot account (api.binance.com)             ← should ideally be empty / no perm
  - Server time skew                            ← skew > 1000ms = signing failures
  - Account permissions (canTrade, canWithdraw, ipRestrict)

Usage:
  BINANCE_API_KEY=xxx BINANCE_API_SECRET=yyy python3 validate_binance_live.py

Or, on VM3 with a populated .env:
  set -a && source /home/ubuntu/moonshot-cex/.env && set +a && \
      python3 /home/ubuntu/moonshot-cex/scripts/validate_binance_live.py

This script never PLACES orders. It only reads. Safe to run anytime.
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
from typing import Any

API_KEY = os.environ.get("BINANCE_API_KEY", "").strip()
API_SECRET = os.environ.get("BINANCE_API_SECRET", "").strip()


def _color(s: str, c: str) -> str:
    if not sys.stdout.isatty():
        return s
    codes = {"red": 31, "green": 32, "yellow": 33, "blue": 34, "bold": 1}
    return f"\033[{codes.get(c, 0)}m{s}\033[0m"


def ok(msg: str) -> None:
    print(f"  {_color('✓', 'green')} {msg}")


def warn(msg: str) -> None:
    print(f"  {_color('⚠', 'yellow')} {msg}")


def err(msg: str) -> None:
    print(f"  {_color('✗', 'red')} {msg}")


def _signed_get(base: str, path: str, params: dict | None = None, timeout: int = 10) -> tuple[int, Any]:
    """GET with HMAC-SHA256 signature."""
    p = dict(params or {})
    p["timestamp"] = int(time.time() * 1000)
    p.setdefault("recvWindow", 10_000)
    qs = urllib.parse.urlencode(p)
    sig = hmac.new(API_SECRET.encode(), qs.encode(), hashlib.sha256).hexdigest()
    url = f"{base}{path}?{qs}&signature={sig}"
    req = urllib.request.Request(url, headers={"X-MBX-APIKEY": API_KEY})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read().decode())
        except Exception:
            body = {"error": str(e)}
        return e.code, body
    except Exception as e:
        return 0, {"error": str(e)}


def _public_get(base: str, path: str, timeout: int = 5) -> tuple[int, Any]:
    try:
        with urllib.request.urlopen(f"{base}{path}", timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode())
    except Exception as e:
        return 0, {"error": str(e)}


def _hdr(title: str) -> None:
    print()
    print(_color(f"── {title} ──", "bold"))


def main() -> int:
    if not API_KEY or not API_SECRET:
        print(_color("ERROR: BINANCE_API_KEY and BINANCE_API_SECRET must be set", "red"))
        return 2

    print(_color("=" * 64, "bold"))
    print(_color(" Binance LIVE API Key Validation (read-only)", "bold"))
    print(_color("=" * 64, "bold"))
    print(f" key prefix: {API_KEY[:6]}…{API_KEY[-4:]}")

    fail = 0
    warn_count = 0

    # ── 1. Public ping ───────────────────────────────────────────────────────
    _hdr("1. Public connectivity")
    status, _ = _public_get("https://fapi.binance.com", "/fapi/v1/ping")
    if status == 200:
        ok("USDⓈ-M futures (fapi.binance.com) reachable")
    else:
        err(f"USDⓈ-M futures ping failed (status={status})")
        fail += 1

    # ── 2. Server time skew ──────────────────────────────────────────────────
    _hdr("2. Server time skew")
    status, body = _public_get("https://fapi.binance.com", "/fapi/v1/time")
    if status == 200:
        server_ms = int(body.get("serverTime", 0))
        local_ms = int(time.time() * 1000)
        skew_ms = abs(server_ms - local_ms)
        if skew_ms < 1000:
            ok(f"clock skew: {skew_ms} ms (signing will work)")
        elif skew_ms < 5000:
            warn(f"clock skew: {skew_ms} ms (works but borderline)")
            warn_count += 1
        else:
            err(f"clock skew: {skew_ms} ms — signing will fail; sync NTP")
            fail += 1
    else:
        err(f"could not fetch server time (status={status})")
        fail += 1

    # ── 3. USDⓈ-M Futures account ────────────────────────────────────────────
    _hdr("3. USDⓈ-M Futures account (fapi.binance.com)  ← BOT TARGETS THIS")
    status, body = _signed_get("https://fapi.binance.com", "/fapi/v2/account")
    if status == 200:
        ok(f"canTrade: {body.get('canTrade')}")
        ok(f"canDeposit: {body.get('canDeposit')}")
        ok(f"canWithdraw: {body.get('canWithdraw')}")
        if body.get("canWithdraw"):
            warn("canWithdraw=True — RISK. Disable withdrawal permission on the API key.")
            warn_count += 1
        wallet = float(body.get("totalWalletBalance", 0))
        avail = float(body.get("availableBalance", 0))
        unr = float(body.get("totalUnrealizedProfit", 0))
        print(f"    totalWalletBalance:    {wallet:.2f} USDT")
        print(f"    availableBalance:      {avail:.2f} USDT")
        print(f"    totalUnrealizedProfit: {unr:+.2f} USDT")
        if wallet > 0:
            ok(f"USDⓈ-M wallet has ${wallet:.2f} — bot can trade here")
        else:
            err("USDⓈ-M wallet is EMPTY — bot will not have funds to trade")
            fail += 1
        # Per-asset breakdown if any
        for asset in body.get("assets", []):
            bal = float(asset.get("walletBalance", 0))
            if bal > 0:
                print(
                    f"    [asset] {asset['asset']:>6}: walletBalance={bal:.4f} "
                    f"availableBalance={float(asset.get('availableBalance', 0)):.4f}"
                )
    elif status == 401 or status == 403:
        err(f"AUTH FAILED (status={status}): {body}")
        err("Either key/secret wrong, OR Futures permission not enabled on key")
        fail += 1
    elif status == 418 or "ip" in str(body).lower():
        err(f"IP RESTRICTION (status={status}): {body}")
        err("Add this machine's IP to the API key's whitelist on Binance")
        fail += 1
    else:
        err(f"USDⓈ-M account fetch failed (status={status}): {body}")
        fail += 1

    # ── 4. Coin-M Futures account ────────────────────────────────────────────
    _hdr("4. Coin-M Futures account (dapi.binance.com)  ← user mentioned this")
    status, body = _signed_get("https://dapi.binance.com", "/dapi/v1/account")
    if status == 200:
        coin_m_funds = False
        for asset in body.get("assets", []):
            bal = float(asset.get("walletBalance", 0))
            if bal > 0:
                coin_m_funds = True
                print(f"    [asset] {asset['asset']:>6}: walletBalance={bal:.6f}")
        if coin_m_funds:
            warn(
                "Coin-M wallet has funds — but the bot trades USDⓈ-M only. "
                "If your $350 is here, transfer it to USDⓈ-M Futures wallet."
            )
            warn_count += 1
        else:
            ok("no Coin-M balances (good — bot doesn't trade Coin-M)")
    else:
        warn(f"Coin-M check returned status={status} (often a perm restriction — not blocking)")

    # ── 5. Spot account ──────────────────────────────────────────────────────
    _hdr("5. Spot account (api.binance.com)  ← should ideally have NO perms")
    status, body = _signed_get("https://api.binance.com", "/api/v3/account")
    if status == 200:
        perms = body.get("permissions", [])
        print(f"    accountType: {body.get('accountType')}")
        print(f"    permissions: {perms}")
        if "SPOT" in perms:
            warn("SPOT permission ENABLED — bot doesn't need it; consider disabling on key")
            warn_count += 1
        spot_funds = False
        for b in body.get("balances", []):
            free = float(b.get("free", 0))
            locked = float(b.get("locked", 0))
            if free > 1e-4 or locked > 1e-4:
                spot_funds = True
                print(f"    [asset] {b['asset']:>6}: free={free} locked={locked}")
        if not spot_funds:
            ok("spot wallet empty (bot doesn't need spot)")
    elif status in (401, 403):
        ok("spot endpoints blocked — key has no spot permission (good)")
    else:
        warn(f"spot check returned status={status} (not blocking)")

    # ── Summary ──────────────────────────────────────────────────────────────
    print()
    print(_color("=" * 64, "bold"))
    if fail == 0 and warn_count == 0:
        print(_color(" RESULT: ✓ All checks passed — safe to proceed to live mode", "green"))
        print(_color("=" * 64, "bold"))
        return 0
    elif fail == 0:
        print(_color(f" RESULT: ⚠ {warn_count} warning(s) — review before proceeding", "yellow"))
        print(_color("=" * 64, "bold"))
        return 0
    else:
        print(_color(f" RESULT: ✗ {fail} blocker(s), {warn_count} warning(s) — DO NOT go live yet", "red"))
        print(_color("=" * 64, "bold"))
        return 1


if __name__ == "__main__":
    sys.exit(main())
