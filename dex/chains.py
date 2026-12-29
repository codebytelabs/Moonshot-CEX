"""Chain registry for live Uniswap swaps (V3 primary on Robinhood)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ChainExec:
    chain_id: int
    weth: str
    router_v2: str
    router_v3: str  # SwapRouter02
    rpc_env: str
    default_rpc: str
    native_symbol: str = "ETH"


CHAINS: dict[str, ChainExec] = {
    "robinhood": ChainExec(
        chain_id=4663,
        weth="0x0Bd7D308f8E1639FAb988df18A8011f41EAcAD73",
        router_v2="0x89e5DB8B5aA49aA85AC63f691524311AEB649eba",
        router_v3="0xCaf681a66D020601342297493863E78C959E5cb2",
        rpc_env="DEX_RPC_ROBINHOOD",
        default_rpc="https://rpc.mainnet.chain.robinhood.com",
    ),
    "base": ChainExec(
        chain_id=8453,
        weth="0x4200000000000000000000000000000000000006",
        router_v2="0x4752ba5Dbc23f44D87826276Bf6Fd6b1C372aD24",
        router_v3="0x2626664c2603336E57B271c5C0b26F421741e481",  # SwapRouter02 Base
        rpc_env="DEX_RPC_BASE",
        default_rpc="https://mainnet.base.org",
    ),
    "ethereum": ChainExec(
        chain_id=1,
        weth="0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2",
        router_v2="0x7a250d5630B4cF539739dF2C5dAcb4c659F2488D",
        router_v3="0x68b3465833fb72A710864C33b2b4D415f31d41D7",
        rpc_env="DEX_RPC_ETH",
        default_rpc="https://eth.llamarpc.com",
    ),
    "arbitrum": ChainExec(
        chain_id=42161,
        weth="0x82aF49447D8a07e3bd95BD0d56f35241523fBab1",
        router_v2="0x4752ba5Dbc23f44D87826276Bf6Fd6b1C372aD24",
        router_v3="0x68b3465833fb72A710864C33b2b4D415f31d41D7",
        rpc_env="DEX_RPC_ARB",
        default_rpc="https://arb1.arbitrum.io/rpc",
    ),
}

# Never buy these as "rockets"
BLOCKED_SYMBOLS = {"WETH", "ETH", "USDC", "USDT", "USDG", "DAI", "WBTC", "BTC", "SOL", "$1", "1"}


def get_chain(name: str) -> ChainExec | None:
    return CHAINS.get((name or "").lower())
