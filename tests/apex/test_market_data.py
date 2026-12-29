"""Offline mocked unit tests for Apex v10 Binance public market data & warehouse."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from unittest.mock import AsyncMock, patch

import aiohttp
import pandas as pd
import pytest

from scripts.refresh_apex_warehouse import parse_symbols
from src.apex.config import CARRY_UNIVERSE_20
from src.apex.market_data import (
    FUTURES_BASE_URL,
    KLINE_COLUMNS,
    SPOT_BASE_URL,
    ApexWarehouse,
    BinancePublicDataClient,
)
from src.apex.models import MarketQuote


@dataclass
class FakeResponse:
    status: int
    payload: Any = None
    headers: dict[str, str] | None = None
    text_body: str = ""

    def __post_init__(self) -> None:
        if self.headers is None:
            self.headers = {}

    async def json(self) -> Any:
        return self.payload

    async def text(self) -> str:
        return self.text_body

    async def __aenter__(self) -> "FakeResponse":
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None


class FakeSession:
    """Minimal aiohttp.ClientSession stand-in with call recording."""

    def __init__(self, handler: Callable[[str, dict[str, Any]], Any]) -> None:
        self.handler = handler
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def get(self, url: str, params: dict[str, Any] | None = None, timeout: Any = None) -> FakeResponse:
        call_params = dict(params or {})
        self.calls.append((url, call_params))
        result = self.handler(url, call_params)
        if isinstance(result, Exception):
            raise result
        return result

    async def close(self) -> None:
        return None


def _make_kline_row(open_ms: int, close_ms: int, close_price: float = 100.0) -> list[Any]:
    return [
        open_ms,
        f"{close_price - 1.0:.2f}",
        f"{close_price + 2.0:.2f}",
        f"{close_price - 2.0:.2f}",
        f"{close_price:.2f}",
        "123.45",
        close_ms,
        "12345.67",
        42,
        "60.0",
        "6000.0",
        "0",
    ]


def test_fetch_klines_closed_only_drops_incomplete_bar() -> None:
    day_ms = 86_400_000
    t0 = 1_700_000_000_000
    rows = [
        _make_kline_row(t0, t0 + day_ms - 1, 100.0),
        _make_kline_row(t0 + day_ms, t0 + 2 * day_ms - 1, 105.0),
        _make_kline_row(t0 + 2 * day_ms, t0 + 3 * day_ms - 1, 999.0),  # in-progress
    ]
    now_ms = t0 + 2 * day_ms + 1_000

    session = FakeSession(lambda url, params: FakeResponse(200, rows))
    client = BinancePublicDataClient(session=session, page_delay_sec=0.0)

    closed_df = asyncio.run(
        client.fetch_klines("BTCUSDT", "1d", t0, now_ms, market="futures", closed_only=True, now_ms=now_ms)
    )
    all_df = asyncio.run(
        client.fetch_klines("BTCUSDT", "1d", t0, now_ms, market="futures", closed_only=False, now_ms=now_ms)
    )

    assert list(closed_df.columns) == KLINE_COLUMNS
    assert isinstance(closed_df.index, pd.DatetimeIndex)
    assert str(closed_df.index.tz) == "UTC"
    assert len(closed_df) == 2
    assert closed_df["close"].tolist() == [100.0, 105.0]
    assert len(all_df) == 3
    assert all_df["close"].iloc[-1] == 999.0


def test_fetch_klines_spot_and_futures_urls_plus_dedupe() -> None:
    t0 = 1_700_000_000_000
    day_ms = 86_400_000
    rows = [
        _make_kline_row(t0, t0 + day_ms - 1, 10.0),
        _make_kline_row(t0, t0 + day_ms - 1, 11.0),  # duplicate open_time -> keep last
    ]
    now_ms = t0 + 2 * day_ms

    session = FakeSession(lambda url, params: FakeResponse(200, rows))
    client = BinancePublicDataClient(session=session, page_delay_sec=0.0)

    spot_df = asyncio.run(
        client.fetch_klines("BTC/USDT:USDT", "1d", t0, now_ms, market="spot", now_ms=now_ms)
    )
    assert len(spot_df) == 1
    assert spot_df["close"].iloc[0] == 11.0
    assert session.calls[0][0] == f"{SPOT_BASE_URL}/api/v3/klines"
    assert session.calls[0][1]["symbol"] == "BTCUSDT"


def test_fetch_funding_history_utc_sorted_deduped() -> None:
    t0 = 1_700_000_000_000
    h8 = 8 * 3_600_000
    payload = [
        {"symbol": "BTCUSDT", "fundingTime": t0 + h8, "fundingRate": "0.00020000"},
        {"symbol": "BTCUSDT", "fundingTime": t0, "fundingRate": "0.00010000"},
        {"symbol": "BTCUSDT", "fundingTime": t0 + h8, "fundingRate": "0.00025000"},
    ]
    session = FakeSession(lambda url, params: FakeResponse(200, payload))
    client = BinancePublicDataClient(session=session, page_delay_sec=0.0)

    df = asyncio.run(client.fetch_funding_history("BTCUSDT", t0, t0 + 2 * h8))
    assert list(df.columns) == ["funding_rate"]
    assert isinstance(df.index, pd.DatetimeIndex)
    assert str(df.index.tz) == "UTC"
    assert df.index.is_monotonic_increasing
    assert len(df) == 2
    assert df["funding_rate"].tolist() == [0.0001, 0.00025]
    assert session.calls[0][0] == f"{FUTURES_BASE_URL}/fapi/v1/fundingRate"


def test_fetch_live_quotes_exact_basis_and_fields() -> None:
    now_ms = 1_700_000_000_000
    next_funding_ms = now_ms + 3_600_000

    def handler(url: str, params: dict[str, Any]) -> FakeResponse:
        if url == f"{SPOT_BASE_URL}/api/v3/ticker/bookTicker":
            return FakeResponse(200, [{"symbol": "BTCUSDT", "bidPrice": "99990.0", "askPrice": "100010.0"}])
        if url == f"{FUTURES_BASE_URL}/fapi/v1/ticker/bookTicker":
            return FakeResponse(200, [{"symbol": "BTCUSDT", "bidPrice": "100090.0", "askPrice": "100110.0"}])
        if url == f"{FUTURES_BASE_URL}/fapi/v1/premiumIndex":
            return FakeResponse(
                200,
                [
                    {
                        "symbol": "BTCUSDT",
                        "markPrice": "100100.0",
                        "lastFundingRate": "0.0003",
                        "nextFundingTime": next_funding_ms,
                    }
                ],
            )
        if url == f"{FUTURES_BASE_URL}/fapi/v1/openInterest":
            return FakeResponse(200, {"symbol": "BTCUSDT", "openInterest": "5000.0"})
        return FakeResponse(404, text_body="not found")

    session = FakeSession(handler)
    client = BinancePublicDataClient(session=session)
    quotes = asyncio.run(client.fetch_live_quotes(["BTCUSDT"], now_ms=now_ms))

    assert "BTCUSDT" in quotes
    q = quotes["BTCUSDT"]
    assert isinstance(q, MarketQuote)
    assert q.spot_bid == 99_990.0
    assert q.spot_ask == 100_010.0
    assert q.perp_bid == 100_090.0
    assert q.perp_ask == 100_110.0
    assert q.mark_price == 100_100.0
    assert q.funding_rate_8h == pytest.approx(0.0003)
    assert q.open_interest_usd == pytest.approx(5000.0 * 100_100.0)
    # spot_mid=100000, perp_mid=100100 -> basis = (100 / 100000) * 10_000 = 10.0 bps
    assert q.basis_bps == pytest.approx(10.0)
    assert q.next_funding_ts.endswith("+00:00")


def test_http_429_triggers_exponential_backoff_and_recovers() -> None:
    attempts = 0
    t0 = 1_700_000_000_000
    day_ms = 86_400_000

    def handler(url: str, params: dict[str, Any]) -> FakeResponse:
        nonlocal attempts
        attempts += 1
        if attempts <= 2:
            return FakeResponse(429, text_body="too many requests")
        return FakeResponse(200, [_make_kline_row(t0, t0 + day_ms - 1, 50.0)])

    session = FakeSession(handler)
    client = BinancePublicDataClient(
        session=session, max_retries=4, backoff_base_sec=0.5, page_delay_sec=0.0
    )

    with patch("src.apex.market_data.asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
        df = asyncio.run(
            client.fetch_klines("ETHUSDT", "1d", t0, t0 + 2 * day_ms, now_ms=t0 + 2 * day_ms)
        )

    assert attempts == 3
    assert len(df) == 1
    assert [c.args[0] for c in mock_sleep.await_args_list] == [0.5, 1.0]


def test_fetch_live_quotes_survives_transient_failures() -> None:
    now_ms = 1_700_000_000_000

    def handler(url: str, params: dict[str, Any]) -> FakeResponse:
        if url == f"{SPOT_BASE_URL}/api/v3/ticker/bookTicker":
            return FakeResponse(
                200,
                [
                    {"symbol": "BTCUSDT", "bidPrice": "100.0", "askPrice": "100.0"},
                    {"symbol": "ETHUSDT", "bidPrice": "200.0", "askPrice": "200.0"},
                ],
            )
        if url == f"{FUTURES_BASE_URL}/fapi/v1/ticker/bookTicker":
            return FakeResponse(
                200,
                [
                    {"symbol": "BTCUSDT", "bidPrice": "100.1", "askPrice": "100.1"},
                    {"symbol": "ETHUSDT", "bidPrice": "200.2", "askPrice": "200.2"},
                ],
            )
        if url == f"{FUTURES_BASE_URL}/fapi/v1/premiumIndex":
            return FakeResponse(
                200,
                [
                    {"symbol": "BTCUSDT", "markPrice": "100.1", "lastFundingRate": "0.0001", "nextFundingTime": now_ms},
                    {"symbol": "ETHUSDT", "markPrice": "200.2", "lastFundingRate": "0.0002", "nextFundingTime": now_ms},
                ],
            )
        if url == f"{FUTURES_BASE_URL}/fapi/v1/openInterest":
            if params["symbol"] == "ETHUSDT":
                raise aiohttp.ClientConnectionError("boom")
            return FakeResponse(200, {"symbol": "BTCUSDT", "openInterest": "10.0"})
        return FakeResponse(404)

    session = FakeSession(handler)
    client = BinancePublicDataClient(session=session, max_retries=1, backoff_base_sec=0.0)
    quotes = asyncio.run(client.fetch_live_quotes(["BTCUSDT", "ETHUSDT"], now_ms=now_ms))

    assert set(quotes) == {"BTCUSDT", "ETHUSDT"}
    assert quotes["BTCUSDT"].open_interest_usd == pytest.approx(1001.0)
    assert quotes["ETHUSDT"].open_interest_usd == 0.0

    # Total outage on batch endpoint returns empty dict instead of crashing.
    def failing_handler(url: str, params: dict[str, Any]) -> FakeResponse:
        raise aiohttp.ClientConnectionError("network down")

    down_client = BinancePublicDataClient(
        session=FakeSession(failing_handler), max_retries=1, backoff_base_sec=0.0
    )
    assert asyncio.run(down_client.fetch_live_quotes(["BTCUSDT"], now_ms=now_ms)) == {}


def test_warehouse_incremental_refresh_no_dupes_and_survives_400(tmp_path: Path) -> None:
    day_ms = 86_400_000
    t0 = 1_700_000_000_000
    phase = 1
    second_phase_starts: list[int] = []

    def handler(url: str, params: dict[str, Any]) -> FakeResponse:
        sym = params.get("symbol")
        if sym == "BADUSDT":
            return FakeResponse(400, text_body='{"code":-1121,"msg":"Invalid symbol."}')
        if url.endswith("/klines"):
            if phase == 2 and sym == "BTCUSDT" and params.get("interval") == "1d" and url.startswith(FUTURES_BASE_URL):
                second_phase_starts.append(int(params["startTime"]))
            base_rows = [
                _make_kline_row(t0, t0 + day_ms - 1, 100.0),
                _make_kline_row(t0 + day_ms, t0 + 2 * day_ms - 1, 101.0),
            ]
            if phase == 2:
                base_rows.append(_make_kline_row(t0 + 2 * day_ms, t0 + 3 * day_ms - 1, 102.0))
            return FakeResponse(200, base_rows)
        if url.endswith("/fundingRate"):
            rows = [{"symbol": sym, "fundingTime": t0, "fundingRate": "0.0001"}]
            if phase == 2:
                rows.append({"symbol": sym, "fundingTime": t0 + day_ms, "fundingRate": "0.0002"})
            return FakeResponse(200, rows)
        return FakeResponse(404)

    session = FakeSession(handler)
    client = BinancePublicDataClient(session=session, page_delay_sec=0.0)
    wh = ApexWarehouse(tmp_path / "apex_wh")

    r1 = asyncio.run(
        wh.refresh(
            client,
            symbols=["BTCUSDT", "BADUSDT"],
            days=10,
            incremental=True,
            intervals=("1d",),
            include_spot_1d=False,
            include_funding=True,
            now_ms=t0 + 2 * day_ms + 1_000,
        )
    )
    assert r1["ok"] == 1
    assert r1["partial_or_failed"] == 1
    assert len(wh.read_klines("BTCUSDT", "1d", "futures")) == 2
    assert len(wh.read_funding("BTCUSDT")) == 1

    phase = 2
    r2 = asyncio.run(
        wh.refresh(
            client,
            symbols=["BTCUSDT", "BADUSDT"],
            days=10,
            incremental=True,
            intervals=("1d",),
            include_spot_1d=False,
            include_funding=True,
            now_ms=t0 + 3 * day_ms + 1_000,
        )
    )
    assert r2["ok"] == 1
    assert second_phase_starts == [t0 - day_ms]
    btc = wh.read_klines("BTCUSDT", "1d", "futures")
    assert len(btc) == 3
    assert btc.index.is_unique
    assert btc.index.is_monotonic_increasing
    assert btc["close"].tolist() == [100.0, 101.0, 102.0]
    assert len(wh.read_funding("BTCUSDT")) == 2


def test_warehouse_is_fresh(tmp_path: Path) -> None:
    wh = ApexWarehouse(tmp_path / "wh")
    assert not wh.is_fresh(max_age_hours=26.0)

    now_ms = 1_700_000_000_000
    ts_fresh = pd.to_datetime([now_ms - 20 * 3_600_000], unit="ms", utc=True)
    df = pd.DataFrame(
        {c: [1.0] for c in KLINE_COLUMNS},
        index=ts_fresh,
    )
    wh.write_klines("BTCUSDT", "1d", df, market="futures")

    assert wh.is_fresh(max_age_hours=26.0, now_ms=now_ms)
    assert not wh.is_fresh(max_age_hours=10.0, now_ms=now_ms)
    assert not wh.is_fresh(max_age_hours=26.0, symbols=["BTCUSDT", "ETHUSDT"], now_ms=now_ms)


def test_refresh_script_parse_symbols() -> None:
    assert parse_symbols(None) == list(CARRY_UNIVERSE_20)
    assert parse_symbols(["BTCUSDT,ethusdt", "SOL/USDT:USDT"]) == [
        "BTCUSDT",
        "ETHUSDT",
        "SOLUSDT",
    ]
