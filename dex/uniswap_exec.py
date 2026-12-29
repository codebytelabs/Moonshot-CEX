"""Uniswap V3 (primary) + V2 fallback live execution via eth_account + JSON-RPC."""

from __future__ import annotations

import os
import time
from typing import Any

from eth_abi import decode, encode
from eth_account import Account
from eth_utils import keccak, to_checksum_address
from loguru import logger

from dex.chains import BLOCKED_SYMBOLS, get_chain
from dex.config import DexConfig
from yolo.clients import HttpClient

_SEL = {
    "fee": keccak(text="fee()")[:4],
    "slot0": keccak(text="slot0()")[:4],
    "exactInputSingle": keccak(
        text="exactInputSingle((address,address,uint24,address,uint256,uint256,uint160))"
    )[:4],
    "unwrapWETH9": keccak(text="unwrapWETH9(uint256,address)")[:4],
    "multicall": keccak(text="multicall(uint256,bytes[])")[:4],
    "getAmountsOut": keccak(text="getAmountsOut(uint256,address[])")[:4],
    "swapExactETHForSupportingFeeOnTransferTokens": keccak(
        text="swapExactETHForSupportingFeeOnTransferTokens(uint256,address[],address,uint256)"
    )[:4],
    "swapExactTokensForETHSupportingFeeOnTransferTokens": keccak(
        text="swapExactTokensForETHSupportingFeeOnTransferTokens(uint256,uint256,address[],address,uint256)"
    )[:4],
    "approve": keccak(text="approve(address,uint256)")[:4],
    "balanceOf": keccak(text="balanceOf(address)")[:4],
    "allowance": keccak(text="allowance(address,address)")[:4],
    "decimals": keccak(text="decimals()")[:4],
    "deposit": keccak(text="deposit()")[:4],
    "withdraw": keccak(text="withdraw(uint256)")[:4],
}

FEE_TIERS = (10000, 3000, 500, 100)


def _min_out_from_usd(usd: float, price_usd: float, decimals: int, slip_bps: int) -> int:
    """Hard floor from mark price — never 0."""
    if usd <= 0 or price_usd <= 0:
        return 1
    expected = (usd / price_usd) * (10 ** max(0, int(decimals)))
    return max(1, int(expected * (10_000 - max(0, slip_bps)) / 10_000))


class UniswapExecutor:
    def __init__(self, cfg: DexConfig, http: HttpClient | None = None) -> None:
        self.cfg = cfg
        self.http = http or HttpClient(cfg.http_timeout)

    def ready(self) -> bool:
        return bool(self.cfg.live_armed and self.cfg.private_key and not self.cfg.paper_mode)

    def buy_token(
        self,
        *,
        chain: str,
        token: str,
        usd: float,
        pair: str = "",
        symbol: str = "",
        labels: list | None = None,
        price_usd: float = 0.0,
        decimals: int = 18,
    ) -> dict[str, Any]:
        if not self.ready():
            return {"ok": False, "error": "not_armed", "paper": True}
        if (symbol or "").upper() in BLOCKED_SYMBOLS:
            return {"ok": False, "error": f"blocked_symbol_{symbol}"}
        meta = get_chain(chain)
        if not meta:
            return {"ok": False, "error": f"unsupported_chain_{chain}"}
        try:
            acct = Account.from_key(self.cfg.private_key)
            rpc = os.getenv(meta.rpc_env, meta.default_rpc)
            eth_px = _eth_price(self.http)
            if eth_px <= 0:
                return {"ok": False, "error": "eth_price_unavailable"}
            eth_in = usd / eth_px
            bal = _eth_balance(self.http, rpc, acct.address)
            if bal < eth_in + self.cfg.gas_reserve_eth:
                return {"ok": False, "error": "insufficient_eth", "bal": bal, "need": eth_in + self.cfg.gas_reserve_eth}

            wei_in = int(eth_in * 1e18)
            token_cs = to_checksum_address(token)
            prefer_v3 = True
            if labels:
                labs = [str(x).lower() for x in labels]
                if "v2" in labs and "v3" not in labs:
                    prefer_v3 = False

            min_out = _min_out_from_usd(usd, price_usd, decimals, self.cfg.slippage_bps)
            if prefer_v3:
                fee = _resolve_fee(self.http, rpc, pair, meta.weth, token_cs)
                res = self._buy_v3(rpc, acct, meta, token_cs, wei_in, fee, min_out)
                if res.get("ok"):
                    return res
                logger.warning(f"[dex.uniswap] V3 buy failed ({res.get('error')}), trying V2")

            return self._buy_v2(rpc, acct, meta, token_cs, wei_in)
        except Exception as e:
            logger.exception(f"[dex.uniswap] buy failed: {e}")
            return {"ok": False, "error": str(e)[:200]}

    def sell_token(
        self,
        *,
        chain: str,
        token: str,
        qty: float,
        pair: str = "",
        labels: list | None = None,
        price_usd: float = 0.0,
        decimals: int = 18,
    ) -> dict[str, Any]:
        if not self.ready():
            return {"ok": False, "error": "not_armed", "paper": True}
        meta = get_chain(chain)
        if not meta:
            return {"ok": False, "error": f"unsupported_chain_{chain}"}
        try:
            acct = Account.from_key(self.cfg.private_key)
            rpc = os.getenv(meta.rpc_env, meta.default_rpc)
            token_cs = to_checksum_address(token)
            decimals = _token_decimals(self.http, rpc, token_cs)
            amount_in = int(qty * (10**decimals))
            bal = _erc20_balance(self.http, rpc, token_cs, acct.address)
            amount_in = min(amount_in, bal)
            if amount_in <= 0:
                return {"ok": False, "error": "zero_token_balance"}

            prefer_v3 = True
            if labels:
                labs = [str(x).lower() for x in labels]
                if "v2" in labs and "v3" not in labs:
                    prefer_v3 = False

            eth_px = _eth_price(self.http)
            usd = qty * price_usd if price_usd > 0 else 0.0
            min_eth = 0
            if eth_px > 0 and usd > 0:
                min_eth = max(1, int((usd / eth_px) * 1e18 * (10_000 - self.cfg.slippage_bps) / 10_000))

            if prefer_v3:
                fee = _resolve_fee(self.http, rpc, pair, meta.weth, token_cs)
                res = self._sell_v3(rpc, acct, meta, token_cs, amount_in, fee, min_eth)
                if res.get("ok"):
                    return res
                logger.warning(f"[dex.uniswap] V3 sell failed ({res.get('error')}), trying V2")

            return self._sell_v2(rpc, acct, meta, token_cs, amount_in)
        except Exception as e:
            logger.exception(f"[dex.uniswap] sell failed: {e}")
            return {"ok": False, "error": str(e)[:200]}

    def _buy_v3(self, rpc, acct, meta, token_cs, wei_in, fee: int, amount_out_min: int = 1) -> dict[str, Any]:
        # exactInputSingle — never amountOutMinimum=0 (v2 lesson)
        min_out = max(1, int(amount_out_min or 1))
        params = (
            to_checksum_address(meta.weth),
            token_cs,
            int(fee),
            to_checksum_address(acct.address),
            int(wei_in),
            min_out,
            0,
        )
        data = _SEL["exactInputSingle"] + encode(
            ["(address,address,uint24,address,uint256,uint256,uint160)"],
            [params],
        )
        txh = _send_tx(self.http, rpc, acct, meta.chain_id, to=meta.router_v3, data=data, value=wei_in)
        ok, receipt = _wait_receipt(self.http, rpc, txh)
        if not ok:
            return {"ok": False, "error": "tx_reverted", "tx": txh, "router": "v3", "fee": fee}
        logger.info(f"[dex.uniswap] V3 BUY ok tx={txh} fee={fee} minOut={min_out}")
        return {"ok": True, "tx": txh, "router": "v3", "fee": fee, "eth_in_wei": wei_in, "min_out": min_out}

    def _sell_v3(self, rpc, acct, meta, token_cs, amount_in, fee: int, amount_out_min: int = 1) -> dict[str, Any]:
        router = to_checksum_address(meta.router_v3)
        _ensure_allowance(self.http, rpc, acct, meta.chain_id, token_cs, router, amount_in)
        min_out = max(1, int(amount_out_min or 1))
        params = (
            token_cs,
            to_checksum_address(meta.weth),
            int(fee),
            to_checksum_address(acct.address),
            int(amount_in),
            min_out,
            0,
        )
        swap = _SEL["exactInputSingle"] + encode(
            ["(address,address,uint24,address,uint256,uint256,uint160)"],
            [params],
        )
        weth_bal_before = _erc20_balance(self.http, rpc, meta.weth, acct.address)
        txh = _send_tx(self.http, rpc, acct, meta.chain_id, to=meta.router_v3, data=swap, value=0)
        ok, _ = _wait_receipt(self.http, rpc, txh)
        if not ok:
            return {"ok": False, "error": "tx_reverted", "tx": txh, "router": "v3"}
        weth_bal = _erc20_balance(self.http, rpc, meta.weth, acct.address)
        gained = max(0, weth_bal - weth_bal_before)
        if gained > 0:
            wdata = _SEL["withdraw"] + encode(["uint256"], [gained])
            tx2 = _send_tx(self.http, rpc, acct, meta.chain_id, to=meta.weth, data=wdata, value=0)
            _wait_receipt(self.http, rpc, tx2)
        logger.info(f"[dex.uniswap] V3 SELL ok tx={txh} minOut={min_out}")
        return {"ok": True, "tx": txh, "router": "v3", "fee": fee, "weth_out": gained, "min_out": min_out}

    def _buy_v2(self, rpc, acct, meta, token_cs, wei_in) -> dict[str, Any]:
        path = [to_checksum_address(meta.weth), token_cs]
        amounts = _get_amounts_out(self.http, rpc, meta.router_v2, wei_in, path)
        if not amounts:
            return {"ok": False, "error": "v2_no_route"}
        min_out = amounts[-1] * (10_000 - self.cfg.slippage_bps) // 10_000
        deadline = int(time.time()) + 180
        data = _SEL["swapExactETHForSupportingFeeOnTransferTokens"] + encode(
            ["uint256", "address[]", "address", "uint256"],
            [min_out, path, to_checksum_address(acct.address), deadline],
        )
        txh = _send_tx(self.http, rpc, acct, meta.chain_id, to=meta.router_v2, data=data, value=wei_in)
        ok, _ = _wait_receipt(self.http, rpc, txh)
        if not ok:
            return {"ok": False, "error": "tx_reverted", "tx": txh, "router": "v2"}
        return {"ok": True, "tx": txh, "router": "v2"}

    def _sell_v2(self, rpc, acct, meta, token_cs, amount_in) -> dict[str, Any]:
        router = to_checksum_address(meta.router_v2)
        _ensure_allowance(self.http, rpc, acct, meta.chain_id, token_cs, router, amount_in)
        path = [token_cs, to_checksum_address(meta.weth)]
        amounts = _get_amounts_out(self.http, rpc, meta.router_v2, amount_in, path)
        min_out = amounts[-1] * (10_000 - self.cfg.slippage_bps) // 10_000 if amounts else 0
        deadline = int(time.time()) + 180
        data = _SEL["swapExactTokensForETHSupportingFeeOnTransferTokens"] + encode(
            ["uint256", "uint256", "address[]", "address", "uint256"],
            [amount_in, min_out, path, to_checksum_address(acct.address), deadline],
        )
        txh = _send_tx(self.http, rpc, acct, meta.chain_id, to=meta.router_v2, data=data, value=0)
        ok, _ = _wait_receipt(self.http, rpc, txh)
        if not ok:
            return {"ok": False, "error": "tx_reverted", "tx": txh, "router": "v2"}
        return {"ok": True, "tx": txh, "router": "v2"}


def _resolve_fee(http: HttpClient, rpc: str, pair: str, weth: str, token: str) -> int:
    if pair:
        try:
            raw = _rpc(http, rpc, "eth_call", [{"to": to_checksum_address(pair), "data": "0x" + _SEL["fee"].hex()}, "latest"])
            if raw and raw != "0x":
                fee = int(raw, 16)
                if fee in FEE_TIERS or fee in (100, 500, 3000, 10000):
                    return fee
        except Exception:
            pass
    # probe factory-less: try call quoter-less by attempting common tiers via static estimate later
    return 10000  # RH memes often 1%


def _rpc(http: HttpClient, url: str, method: str, params: list) -> Any:
    r = http._client.post(url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    r.raise_for_status()
    data = r.json()
    if data.get("error"):
        raise RuntimeError(str(data["error"]))
    return data.get("result")


def _eth_price(http: HttpClient) -> float:
    try:
        d = http.get_json("https://api.coinbase.com/v2/prices/ETH-USD/spot")
        return float((d.get("data") or {}).get("amount") or 0)
    except Exception:
        return 0.0


def _eth_balance(http: HttpClient, rpc: str, addr: str) -> float:
    raw = _rpc(http, rpc, "eth_getBalance", [to_checksum_address(addr), "latest"])
    return int(raw, 16) / 1e18


def _erc20_balance(http: HttpClient, rpc: str, token: str, holder: str) -> int:
    data = _SEL["balanceOf"] + encode(["address"], [to_checksum_address(holder)])
    raw = _rpc(http, rpc, "eth_call", [{"to": to_checksum_address(token), "data": "0x" + data.hex()}, "latest"])
    return int(raw, 16) if raw and raw != "0x" else 0


def _token_decimals(http: HttpClient, rpc: str, token: str) -> int:
    try:
        raw = _rpc(http, rpc, "eth_call", [{"to": token, "data": "0x" + _SEL["decimals"].hex()}, "latest"])
        return int(raw, 16) if raw and raw != "0x" else 18
    except Exception:
        return 18


def _get_amounts_out(http: HttpClient, rpc: str, router: str, amount_in: int, path: list[str]) -> list[int]:
    data = _SEL["getAmountsOut"] + encode(["uint256", "address[]"], [amount_in, path])
    raw = _rpc(http, rpc, "eth_call", [{"to": to_checksum_address(router), "data": "0x" + data.hex()}, "latest"])
    if not raw or raw == "0x":
        return []
    (amounts,) = decode(["uint256[]"], bytes.fromhex(raw[2:]))
    return list(amounts)


def _ensure_allowance(http: HttpClient, rpc: str, acct, chain_id: int, token: str, spender: str, need: int) -> None:
    data = _SEL["allowance"] + encode(["address", "address"], [to_checksum_address(acct.address), to_checksum_address(spender)])
    raw = _rpc(http, rpc, "eth_call", [{"to": to_checksum_address(token), "data": "0x" + data.hex()}, "latest"])
    cur = int(raw, 16) if raw and raw != "0x" else 0
    if cur >= need:
        return
    adata = _SEL["approve"] + encode(["address", "uint256"], [to_checksum_address(spender), 2**256 - 1])
    txh = _send_tx(http, rpc, acct, chain_id, to=token, data=adata, value=0)
    _wait_receipt(http, rpc, txh)


def _send_tx(http: HttpClient, rpc: str, acct, chain_id: int, *, to: str, data: bytes, value: int) -> str:
    nonce = int(_rpc(http, rpc, "eth_getTransactionCount", [acct.address, "pending"]), 16)
    gas_price = int(int(_rpc(http, rpc, "eth_gasPrice", []), 16) * 1.2)
    tx = {
        "nonce": nonce,
        "to": to_checksum_address(to),
        "value": value,
        "gas": 600_000,
        "gasPrice": gas_price,
        "data": data if isinstance(data, bytes) else bytes.fromhex(str(data).replace("0x", "")),
        "chainId": chain_id,
    }
    try:
        est = _rpc(
            http,
            rpc,
            "eth_estimateGas",
            [{"from": acct.address, "to": tx["to"], "value": hex(value), "data": "0x" + tx["data"].hex()}],
        )
        tx["gas"] = int(int(est, 16) * 1.3)
    except Exception as e:
        logger.warning(f"[dex.uniswap] estimateGas failed: {e}")
    signed = acct.sign_transaction(tx)
    raw = getattr(signed, "raw_transaction", None) or signed.rawTransaction
    return _rpc(http, rpc, "eth_sendRawTransaction", ["0x" + raw.hex()])


def _wait_receipt(http: HttpClient, rpc: str, txh: str, timeout: float = 90.0) -> tuple[bool, dict | None]:
    t0 = time.time()
    while time.time() - t0 < timeout:
        rec = _rpc(http, rpc, "eth_getTransactionReceipt", [txh])
        if rec:
            ok = int(rec.get("status") or "0x0", 16) == 1
            return ok, rec
        time.sleep(1.5)
    return False, None
