from __future__ import annotations

import asyncio
import re
import time
from typing import Any

import aiohttp
import pandas as pd

from src.research.warehouse import Warehouse

BASE_URL = "https://fapi.binance.com"
KLINES_LIMIT = 1500
FUNDING_LIMIT = 1000


def _to_ccxt_symbol(exchange_symbol: str) -> str:
    return f"{exchange_symbol[:-4]}/USDT:USDT"


def _to_exchange_symbol(ccxt_symbol: str) -> str:
    base_quote = ccxt_symbol.split(":", 1)[0]
    base, quote = base_quote.split("/")
    return f"{base}{quote}"


async def _get_json(session: aiohttp.ClientSession, path: str, params: dict[str, Any]) -> Any:
    retries = 3
    delay_seconds = 2
    last_error: Exception | None = None

    for attempt in range(retries):
        try:
            async with session.get(f"{BASE_URL}{path}", params=params, timeout=30) as response:
                if response.status == 429:
                    if attempt == retries - 1:
                        raise RuntimeError("Binance rate limit exceeded after retries")
                    await asyncio.sleep(delay_seconds)
                    delay_seconds *= 2
                    continue
                response.raise_for_status()
                return await response.json()
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            last_error = exc
            if attempt == retries - 1:
                break
            await asyncio.sleep(delay_seconds)
            delay_seconds *= 2

    raise RuntimeError(f"Request failed for {path} with params={params}: {last_error}")


async def list_top_perps(
    session: aiohttp.ClientSession,
    top_n: int = 30,
    min_quote_vol_usd: float = 50_000_000,
) -> list[str]:
    payload = await _get_json(session, "/fapi/v1/ticker/24hr", params={})
    out: list[tuple[str, float]] = []
    allowed_symbol = re.compile(r"^[A-Z0-9]+USDT$")

    for item in payload:
        symbol = str(item.get("symbol") or "")
        if not symbol.endswith("USDT"):
            continue
        if not allowed_symbol.match(symbol):
            continue
        if any(token in symbol for token in ("_", "UP", "DOWN", "BULL", "BEAR")):
            continue
        quote_volume = float(item.get("quoteVolume") or 0.0)
        if quote_volume < min_quote_vol_usd:
            continue
        out.append((_to_ccxt_symbol(symbol), quote_volume))

    out.sort(key=lambda x: x[1], reverse=True)
    return [symbol for symbol, _ in out[:top_n]]


async def fetch_ohlcv_1h(
    session: aiohttp.ClientSession,
    symbol: str,
    start_ms: int,
    end_ms: int,
) -> pd.DataFrame:
    exchange_symbol = _to_exchange_symbol(symbol)
    cursor = int(start_ms)
    rows: list[list[Any]] = []

    while cursor < end_ms:
        payload = await _get_json(
            session,
            "/fapi/v1/klines",
            params={
                "symbol": exchange_symbol,
                "interval": "1h",
                "limit": KLINES_LIMIT,
                "startTime": cursor,
                "endTime": end_ms,
            },
        )

        if not payload:
            break

        rows.extend(payload)
        last_open_time = int(payload[-1][0])
        next_cursor = last_open_time + 3600_000
        if next_cursor <= cursor:
            break
        cursor = next_cursor
        await asyncio.sleep(0.15)

        if len(payload) < KLINES_LIMIT:
            break

    if not rows:
        return pd.DataFrame(columns=["ts", "open", "high", "low", "close", "volume"])

    frame = pd.DataFrame(rows, columns=[
        "open_time",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "close_time",
        "quote_asset_volume",
        "num_trades",
        "taker_buy_base",
        "taker_buy_quote",
        "ignore",
    ])

    frame = frame[["open_time", "open", "high", "low", "close", "volume"]].copy()
    frame.rename(columns={"open_time": "ts"}, inplace=True)
    frame["ts"] = (frame["ts"].astype("int64") // 1000).astype(int)
    for col in ["open", "high", "low", "close", "volume"]:
        frame[col] = frame[col].astype(float)
    frame = frame.sort_values("ts").drop_duplicates(subset=["ts"], keep="last")
    return frame.reset_index(drop=True)


async def fetch_funding_8h(
    session: aiohttp.ClientSession,
    symbol: str,
    start_ms: int,
    end_ms: int,
) -> pd.DataFrame:
    exchange_symbol = _to_exchange_symbol(symbol)
    cursor = int(start_ms)
    rows: list[dict[str, Any]] = []

    while cursor < end_ms:
        payload = await _get_json(
            session,
            "/fapi/v1/fundingRate",
            params={
                "symbol": exchange_symbol,
                "limit": FUNDING_LIMIT,
                "startTime": cursor,
                "endTime": end_ms,
            },
        )

        if not payload:
            break

        rows.extend(payload)
        last_ts = int(payload[-1]["fundingTime"])
        next_cursor = last_ts + 1
        if next_cursor <= cursor:
            break
        cursor = next_cursor
        await asyncio.sleep(0.15)

        if len(payload) < FUNDING_LIMIT:
            break

    if not rows:
        return pd.DataFrame(columns=["ts", "funding_rate"])

    frame = pd.DataFrame(rows)[["fundingTime", "fundingRate"]].copy()
    frame.rename(columns={"fundingTime": "ts", "fundingRate": "funding_rate"}, inplace=True)
    frame["ts"] = (frame["ts"].astype("int64") // 1000).astype(int)
    frame["funding_rate"] = frame["funding_rate"].astype(float)
    frame = frame.sort_values("ts").drop_duplicates(subset=["ts"], keep="last")
    return frame.reset_index(drop=True)


async def ingest_symbol(
    session: aiohttp.ClientSession,
    wh: Warehouse,
    symbol: str,
    start_ms: int,
    end_ms: int,
) -> dict[str, Any]:
    started = time.time()
    ohlcv = await fetch_ohlcv_1h(session, symbol, start_ms=start_ms, end_ms=end_ms)
    funding = await fetch_funding_8h(session, symbol, start_ms=start_ms, end_ms=end_ms)

    if not ohlcv.empty:
        wh.write_ohlcv(symbol, ohlcv)
    if not funding.empty:
        wh.write_funding(symbol, funding)

    return {
        "symbol": symbol,
        "ohlcv_rows": int(len(ohlcv)),
        "funding_rows": int(len(funding)),
        "elapsed_sec": round(time.time() - started, 3),
        "ok": True,
    }


async def ingest_top_n(
    wh: Warehouse,
    top_n: int = 30,
    days: int = 730,
    concurrency: int = 4,
) -> list[dict[str, Any]]:
    end_ms = int(time.time() * 1000)
    start_ms = end_ms - int(days) * 24 * 3600 * 1000
    sem = asyncio.Semaphore(max(1, int(concurrency)))

    async with aiohttp.ClientSession() as session:
        symbols = await list_top_perps(session, top_n=top_n)

        async def _task(sym: str) -> dict[str, Any]:
            async with sem:
                try:
                    return await ingest_symbol(session, wh, sym, start_ms=start_ms, end_ms=end_ms)
                except Exception as exc:
                    return {
                        "symbol": sym,
                        "ohlcv_rows": 0,
                        "funding_rows": 0,
                        "elapsed_sec": 0.0,
                        "ok": False,
                        "error": str(exc),
                    }

        return await asyncio.gather(*[_task(symbol) for symbol in symbols])
