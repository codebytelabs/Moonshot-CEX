"""Zero-API-key Binance public REST client and incremental parquet warehouse for Apex v10."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import aiohttp
import pandas as pd

from .config import CARRY_UNIVERSE_20
from .models import MarketQuote

logger = logging.getLogger(__name__)

SPOT_BASE_URL = "https://api.binance.com"
FUTURES_BASE_URL = "https://fapi.binance.com"

SPOT_KLINES_LIMIT = 1000
FUTURES_KLINES_LIMIT = 1500
FUNDING_LIMIT = 1000

KLINE_COLUMNS = ["open", "high", "low", "close", "volume", "quote_volume"]
FUNDING_COLUMNS = ["funding_rate"]

INTERVAL_MS: dict[str, int] = {
    "1m": 60_000,
    "3m": 180_000,
    "5m": 300_000,
    "15m": 900_000,
    "30m": 1_800_000,
    "1h": 3_600_000,
    "2h": 7_200_000,
    "4h": 14_400_000,
    "6h": 21_600_000,
    "8h": 28_800_000,
    "12h": 43_200_000,
    "1d": 86_400_000,
    "3d": 259_200_000,
    "1w": 604_800_000,
    "1M": 2_592_000_000,
}

_KLINE_RAW_COLUMNS = [
    "open_time",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "close_time",
    "quote_volume",
    "num_trades",
    "taker_buy_base",
    "taker_buy_quote",
    "ignore",
]


class BinanceAPIError(RuntimeError):
    """Raised when a Binance public REST request fails."""

    def __init__(self, status: int | None, message: str) -> None:
        super().__init__(message)
        self.status = status


def normalize_symbol(symbol: str) -> str:
    """Normalize ccxt/slash/colon symbols (e.g. BTC/USDT:USDT) to Binance format (BTCUSDT)."""
    clean = symbol.strip().upper().split(":", 1)[0].replace("/", "")
    if not clean:
        raise ValueError(f"Invalid empty symbol: {symbol!r}")
    return clean


def interval_to_ms(interval: str) -> int:
    """Return duration in milliseconds for a Binance kline interval."""
    key = interval.strip()
    if key in INTERVAL_MS:
        return INTERVAL_MS[key]
    lower = key.lower()
    if lower in INTERVAL_MS:
        return INTERVAL_MS[lower]
    raise ValueError(f"Unsupported Binance interval: {interval!r}")


def _empty_klines_frame() -> pd.DataFrame:
    idx = pd.DatetimeIndex([], tz="UTC", name="ts")
    return pd.DataFrame({col: pd.Series(dtype="float64") for col in KLINE_COLUMNS}, index=idx)


def _empty_funding_frame() -> pd.DataFrame:
    idx = pd.DatetimeIndex([], tz="UTC", name="ts")
    return pd.DataFrame({"funding_rate": pd.Series(dtype="float64")}, index=idx)


def _ms_to_iso(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).isoformat()


def _parse_retry_after(raw: str | None) -> float | None:
    if not raw:
        return None
    try:
        val = float(raw.strip())
    except ValueError:
        return None
    return val if val > 0 else None


class BinancePublicDataClient:
    """Async public-REST-only Binance client with bounded concurrency and 429 backoff."""

    def __init__(
        self,
        *,
        concurrency: int = 4,
        timeout_sec: float = 20.0,
        max_retries: int = 4,
        backoff_base_sec: float = 1.0,
        page_delay_sec: float = 0.05,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        self._sem = asyncio.Semaphore(max(1, int(concurrency)))
        self.timeout_sec = float(timeout_sec)
        self.max_retries = max(1, int(max_retries))
        self.backoff_base_sec = float(backoff_base_sec)
        self.page_delay_sec = float(page_delay_sec)
        self._external_session = session is not None
        self._session = session

    async def __aenter__(self) -> "BinancePublicDataClient":
        if self._session is None:
            timeout = aiohttp.ClientTimeout(total=self.timeout_sec)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()

    async def close(self) -> None:
        if self._session is not None and not self._external_session:
            await self._session.close()
            self._session = None

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None:
            timeout = aiohttp.ClientTimeout(total=self.timeout_sec)
            self._session = aiohttp.ClientSession(timeout=timeout)
            self._external_session = False
        return self._session

    async def _get_json(
        self,
        base_url: str,
        path: str,
        params: dict[str, Any] | None = None,
    ) -> Any:
        url = f"{base_url}{path}"
        session = self._get_session()
        last_error: Exception | None = None

        for attempt in range(self.max_retries):
            try:
                async with self._sem:
                    async with session.get(
                        url,
                        params=params,
                        timeout=self.timeout_sec,
                    ) as response:
                        if response.status == 429:
                            if attempt == self.max_retries - 1:
                                raise BinanceAPIError(
                                    429,
                                    f"Binance HTTP 429 rate limit persisted for {path} params={params}",
                                )
                            retry_after = _parse_retry_after(
                                response.headers.get("Retry-After")
                            )
                            delay = (
                                retry_after
                                if retry_after is not None
                                else self.backoff_base_sec * (2**attempt)
                            )
                            logger.warning(
                                "Binance HTTP 429 for %s (attempt %d/%d); backing off %.2fs",
                                path,
                                attempt + 1,
                                self.max_retries,
                                delay,
                            )
                            await asyncio.sleep(delay)
                            continue

                        if 400 <= response.status < 500:
                            body = await response.text()
                            raise BinanceAPIError(
                                response.status,
                                f"Binance HTTP {response.status} for {path} params={params}: {body[:200]}",
                            )

                        if response.status >= 500:
                            body = await response.text()
                            raise BinanceAPIError(
                                response.status,
                                f"Binance HTTP {response.status} for {path} params={params}: {body[:200]}",
                            )

                        return await response.json()

            except BinanceAPIError as exc:
                last_error = exc
                if exc.status is not None and 400 <= exc.status < 500 and exc.status != 429:
                    raise
                if attempt == self.max_retries - 1:
                    raise
                delay = self.backoff_base_sec * (2**attempt)
                logger.warning(
                    "Binance error for %s (attempt %d/%d): %s; retrying in %.2fs",
                    path,
                    attempt + 1,
                    self.max_retries,
                    exc,
                    delay,
                )
                await asyncio.sleep(delay)

            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                last_error = exc
                if attempt == self.max_retries - 1:
                    break
                delay = self.backoff_base_sec * (2**attempt)
                logger.warning(
                    "Transient network error for %s (attempt %d/%d): %s; retrying in %.2fs",
                    path,
                    attempt + 1,
                    self.max_retries,
                    exc,
                    delay,
                )
                await asyncio.sleep(delay)

        raise BinanceAPIError(
            None, f"Request failed for {path} params={params}: {last_error}"
        )

    async def fetch_klines(
        self,
        symbol: str,
        interval: str,
        start_ms: int,
        end_ms: int | None = None,
        market: str = "futures",
        *,
        closed_only: bool = True,
        now_ms: int | None = None,
    ) -> pd.DataFrame:
        """Fetch OHLCV + quote_volume klines as a UTC-indexed DataFrame."""
        mkt = market.strip().lower()
        if mkt not in {"futures", "spot"}:
            raise ValueError(f"Unsupported market {market!r}; expected 'futures' or 'spot'.")

        norm_symbol = normalize_symbol(symbol)
        norm_interval = interval.strip()
        if norm_interval != "1M":
            norm_interval = norm_interval.lower()
        step_ms = interval_to_ms(norm_interval)

        effective_now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
        effective_end_ms = effective_now_ms if end_ms is None else int(end_ms)
        cursor = int(start_ms)

        if mkt == "futures":
            base_url, path, limit = FUTURES_BASE_URL, "/fapi/v1/klines", FUTURES_KLINES_LIMIT
        else:
            base_url, path, limit = SPOT_BASE_URL, "/api/v3/klines", SPOT_KLINES_LIMIT

        rows: list[list[Any]] = []
        while cursor <= effective_end_ms:
            payload = await self._get_json(
                base_url,
                path,
                params={
                    "symbol": norm_symbol,
                    "interval": norm_interval,
                    "limit": limit,
                    "startTime": cursor,
                    "endTime": effective_end_ms,
                },
            )
            if not payload:
                break

            rows.extend(payload)
            last_open_time = int(payload[-1][0])
            next_cursor = last_open_time + step_ms
            if next_cursor <= cursor:
                break
            cursor = next_cursor

            if len(payload) < limit:
                break
            if self.page_delay_sec > 0:
                await asyncio.sleep(self.page_delay_sec)

        if not rows:
            return _empty_klines_frame()

        frame = pd.DataFrame(rows, columns=_KLINE_RAW_COLUMNS)
        frame["open_time"] = frame["open_time"].astype("int64")
        frame["close_time"] = frame["close_time"].astype("int64")

        if closed_only:
            frame = frame[frame["close_time"] <= effective_now_ms]
            if frame.empty:
                return _empty_klines_frame()

        out = frame[KLINE_COLUMNS].astype("float64").copy()
        out.index = pd.to_datetime(frame["open_time"], unit="ms", utc=True)
        out.index.name = "ts"
        out = out.sort_index()
        out = out[~out.index.duplicated(keep="last")]
        return out

    async def fetch_funding_history(
        self,
        symbol: str,
        start_ms: int,
        end_ms: int | None = None,
    ) -> pd.DataFrame:
        """Fetch 8h perpetual funding rate history as a UTC-indexed DataFrame."""
        norm_symbol = normalize_symbol(symbol)
        effective_end_ms = int(time.time() * 1000) if end_ms is None else int(end_ms)
        cursor = int(start_ms)
        rows: list[dict[str, Any]] = []

        while cursor <= effective_end_ms:
            payload = await self._get_json(
                FUTURES_BASE_URL,
                "/fapi/v1/fundingRate",
                params={
                    "symbol": norm_symbol,
                    "limit": FUNDING_LIMIT,
                    "startTime": cursor,
                    "endTime": effective_end_ms,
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

            if len(payload) < FUNDING_LIMIT:
                break
            if self.page_delay_sec > 0:
                await asyncio.sleep(self.page_delay_sec)

        if not rows:
            return _empty_funding_frame()

        frame = pd.DataFrame(rows)
        ts_ms = frame["fundingTime"].astype("int64")
        out = pd.DataFrame(
            {"funding_rate": frame["fundingRate"].astype("float64").to_numpy()},
            index=pd.to_datetime(ts_ms, unit="ms", utc=True),
        )
        out.index.name = "ts"
        out = out.sort_index()
        out = out[~out.index.duplicated(keep="last")]
        return out

    async def fetch_live_quotes(
        self,
        symbols: Sequence[str],
        *,
        now_ms: int | None = None,
    ) -> dict[str, MarketQuote]:
        """Fetch live Spot+Perp top-of-book, mark, funding, basis bps, and OI USD."""
        norm_symbols = [normalize_symbol(s) for s in symbols]
        if not norm_symbols:
            return {}

        snapshot_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
        snapshot_ts = _ms_to_iso(snapshot_ms)

        async def _safe_batch(base_url: str, path: str) -> dict[str, dict[str, Any]]:
            try:
                payload = await self._get_json(base_url, path)
            except Exception as exc:
                logger.warning("Failed fetching batch endpoint %s: %s", path, exc)
                return {}
            items = payload if isinstance(payload, list) else [payload]
            return {
                str(item["symbol"]).upper(): item
                for item in items
                if isinstance(item, dict) and item.get("symbol")
            }

        async def _safe_oi(sym: str) -> tuple[str, float]:
            try:
                payload = await self._get_json(
                    FUTURES_BASE_URL, "/fapi/v1/openInterest", params={"symbol": sym}
                )
                return sym, float(payload.get("openInterest") or 0.0)
            except Exception as exc:
                logger.warning("Failed fetching openInterest for %s: %s", sym, exc)
                return sym, 0.0

        spot_books, perp_books, premiums, oi_pairs = await asyncio.gather(
            _safe_batch(SPOT_BASE_URL, "/api/v3/ticker/bookTicker"),
            _safe_batch(FUTURES_BASE_URL, "/fapi/v1/ticker/bookTicker"),
            _safe_batch(FUTURES_BASE_URL, "/fapi/v1/premiumIndex"),
            asyncio.gather(*(_safe_oi(s) for s in norm_symbols)),
        )
        oi_map = dict(oi_pairs)

        quotes: dict[str, MarketQuote] = {}
        for sym in norm_symbols:
            spot = spot_books.get(sym)
            perp = perp_books.get(sym)
            prem = premiums.get(sym)
            if not spot or not perp or not prem:
                logger.warning(
                    "Incomplete live quote for %s (spot=%s, perp=%s, prem=%s); skipping",
                    sym,
                    bool(spot),
                    bool(perp),
                    bool(prem),
                )
                continue

            try:
                spot_bid = float(spot["bidPrice"])
                spot_ask = float(spot["askPrice"])
                perp_bid = float(perp["bidPrice"])
                perp_ask = float(perp["askPrice"])
                mark_price = float(prem["markPrice"])
                funding_rate_8h = float(prem.get("lastFundingRate") or 0.0)
                next_funding_ms = int(prem.get("nextFundingTime") or 0)
            except (KeyError, TypeError, ValueError) as exc:
                logger.warning("Malformed live quote payload for %s: %s", sym, exc)
                continue

            if spot_bid <= 0 or spot_ask <= 0 or perp_bid <= 0 or perp_ask <= 0:
                logger.warning("Non-positive quote prices for %s; skipping", sym)
                continue

            spot_mid = (spot_bid + spot_ask) / 2.0
            perp_mid = (perp_bid + perp_ask) / 2.0
            basis_bps = ((perp_mid - spot_mid) / spot_mid) * 10_000.0
            open_interest_usd = oi_map.get(sym, 0.0) * mark_price
            next_funding_ts = _ms_to_iso(next_funding_ms) if next_funding_ms > 0 else ""

            quotes[sym] = MarketQuote(
                symbol=sym,
                spot_bid=spot_bid,
                spot_ask=spot_ask,
                perp_bid=perp_bid,
                perp_ask=perp_ask,
                mark_price=mark_price,
                funding_rate_8h=funding_rate_8h,
                next_funding_ts=next_funding_ts,
                open_interest_usd=open_interest_usd,
                basis_bps=basis_bps,
                ts=snapshot_ts,
            )

        return quotes


class ApexWarehouse:
    """Incremental parquet warehouse for Apex v10 (isolated from legacy data/warehouse)."""

    def __init__(self, root: Path = Path("data/apex_warehouse")) -> None:
        self.root = Path(root)
        self.klines_dir = self.root / "klines"
        self.funding_dir = self.root / "funding"
        self.meta_dir = self.root / "meta"
        self.klines_dir.mkdir(parents=True, exist_ok=True)
        self.funding_dir.mkdir(parents=True, exist_ok=True)
        self.meta_dir.mkdir(parents=True, exist_ok=True)

    def _klines_subdir(self, interval: str, market: str = "futures") -> Path:
        mkt = market.strip().lower()
        iv = interval.strip() if interval.strip() == "1M" else interval.strip().lower()
        subdir = self.klines_dir / f"{mkt}_{iv}"
        subdir.mkdir(parents=True, exist_ok=True)
        return subdir

    def klines_path(self, symbol: str, interval: str, market: str = "futures") -> Path:
        return self._klines_subdir(interval, market) / f"{normalize_symbol(symbol)}.parquet"

    def funding_path(self, symbol: str) -> Path:
        return self.funding_dir / f"{normalize_symbol(symbol)}.parquet"

    @staticmethod
    def _ensure_utc_index(df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        if not isinstance(out.index, pd.DatetimeIndex):
            out.index = pd.to_datetime(out.index, utc=True)
        elif out.index.tz is None:
            out.index = out.index.tz_localize("UTC")
        else:
            out.index = out.index.tz_convert("UTC")
        out.index.name = "ts"
        return out

    def _merge_and_write(
        self, path: Path, incoming: pd.DataFrame, columns: list[str]
    ) -> pd.DataFrame:
        if not all(col in incoming.columns for col in columns):
            raise ValueError(f"DataFrame missing required columns: {columns}")

        clean = self._ensure_utc_index(incoming[columns]).astype("float64")
        clean = clean.sort_index()
        clean = clean[~clean.index.duplicated(keep="last")]

        if path.exists():
            existing = self._ensure_utc_index(pd.read_parquet(path))[columns].astype("float64")
            merged = pd.concat([existing, clean])
            merged = merged.sort_index()
            merged = merged[~merged.index.duplicated(keep="last")]
        else:
            merged = clean

        merged.to_parquet(path, index=True)
        return merged

    def read_klines(
        self, symbol: str, interval: str, market: str = "futures"
    ) -> pd.DataFrame:
        path = self.klines_path(symbol, interval, market)
        if not path.exists():
            return _empty_klines_frame()
        df = self._ensure_utc_index(pd.read_parquet(path))
        df = df[KLINE_COLUMNS].astype("float64").sort_index()
        return df[~df.index.duplicated(keep="last")]

    def write_klines(
        self,
        symbol: str,
        interval: str,
        df: pd.DataFrame,
        market: str = "futures",
    ) -> pd.DataFrame:
        path = self.klines_path(symbol, interval, market)
        return self._merge_and_write(path, df, KLINE_COLUMNS)

    def read_funding(self, symbol: str) -> pd.DataFrame:
        path = self.funding_path(symbol)
        if not path.exists():
            return _empty_funding_frame()
        df = self._ensure_utc_index(pd.read_parquet(path))
        df = df[FUNDING_COLUMNS].astype("float64").sort_index()
        return df[~df.index.duplicated(keep="last")]

    def write_funding(self, symbol: str, df: pd.DataFrame) -> pd.DataFrame:
        path = self.funding_path(symbol)
        return self._merge_and_write(path, df, FUNDING_COLUMNS)

    def last_timestamp_ms(
        self,
        symbol: str,
        kind: str = "klines",
        interval: str = "1d",
        market: str = "futures",
    ) -> int | None:
        if kind == "klines":
            df = self.read_klines(symbol, interval, market)
        elif kind == "funding":
            df = self.read_funding(symbol)
        else:
            raise ValueError(f"Unknown warehouse kind: {kind!r}")
        if df.empty:
            return None
        return int(df.index.max().timestamp() * 1000)

    def list_symbols(self, interval: str = "1d", market: str = "futures") -> list[str]:
        subdir = self._klines_subdir(interval, market)
        return sorted(p.stem.upper() for p in subdir.glob("*.parquet"))

    def is_fresh(
        self,
        max_age_hours: float = 26.0,
        *,
        symbols: Sequence[str] | None = None,
        interval: str = "1d",
        market: str = "futures",
        now_ms: int | None = None,
    ) -> bool:
        """Return True iff every target symbol has a kline within max_age_hours."""
        target = (
            [normalize_symbol(s) for s in symbols]
            if symbols is not None
            else self.list_symbols(interval=interval, market=market)
        )
        if not target:
            return False

        effective_now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
        cutoff_ms = effective_now_ms - int(float(max_age_hours) * 3_600_000)

        for sym in target:
            last_ms = self.last_timestamp_ms(
                sym, kind="klines", interval=interval, market=market
            )
            if last_ms is None or last_ms < cutoff_ms:
                return False
        return True

    async def refresh(
        self,
        client: BinancePublicDataClient,
        symbols: Sequence[str] = CARRY_UNIVERSE_20,
        *,
        days: int = 1825,
        incremental: bool = True,
        intervals: Sequence[str] = ("1d", "6h"),
        include_spot_1d: bool = True,
        include_funding: bool = True,
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        """Incrementally refresh klines + funding parquets without crashing on bad symbols."""
        effective_now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
        full_start_ms = effective_now_ms - int(days) * 86_400_000
        norm_symbols = [normalize_symbol(s) for s in symbols]

        async def _refresh_one(sym: str) -> dict[str, Any]:
            started = time.time()
            summary: dict[str, Any] = {
                "symbol": sym,
                "klines": {},
                "funding_rows": 0,
                "errors": [],
                "ok": True,
            }

            jobs: list[tuple[str, str]] = [("futures", iv) for iv in intervals]
            if include_spot_1d:
                jobs.append(("spot", "1d"))

            for market, iv in jobs:
                key = f"{market}_{iv}"
                try:
                    step_ms = interval_to_ms(iv)
                    last_ms = (
                        self.last_timestamp_ms(sym, "klines", iv, market)
                        if incremental
                        else None
                    )
                    start_ms = (
                        max(full_start_ms, last_ms - 2 * step_ms)
                        if last_ms is not None
                        else full_start_ms
                    )
                    df = await client.fetch_klines(
                        sym,
                        iv,
                        start_ms=start_ms,
                        end_ms=effective_now_ms,
                        market=market,
                        closed_only=True,
                        now_ms=effective_now_ms,
                    )
                    if not df.empty:
                        merged = self.write_klines(sym, iv, df, market=market)
                        summary["klines"][key] = {
                            "fetched": int(len(df)),
                            "total": int(len(merged)),
                        }
                    else:
                        summary["klines"][key] = {"fetched": 0}
                except Exception as exc:
                    msg = f"{key}: {exc}"
                    logger.warning("Warehouse refresh error for %s (%s)", sym, msg)
                    summary["errors"].append(msg)

            if include_funding:
                try:
                    last_ms = (
                        self.last_timestamp_ms(sym, "funding") if incremental else None
                    )
                    start_ms = (
                        max(full_start_ms, last_ms - 2 * INTERVAL_MS["8h"])
                        if last_ms is not None
                        else full_start_ms
                    )
                    fdf = await client.fetch_funding_history(
                        sym, start_ms=start_ms, end_ms=effective_now_ms
                    )
                    if not fdf.empty:
                        merged = self.write_funding(sym, fdf)
                        summary["funding_rows"] = int(len(merged))
                        summary["funding_fetched"] = int(len(fdf))
                except Exception as exc:
                    msg = f"funding: {exc}"
                    logger.warning("Warehouse refresh error for %s (%s)", sym, msg)
                    summary["errors"].append(msg)

            summary["ok"] = len(summary["errors"]) == 0
            summary["elapsed_sec"] = round(time.time() - started, 3)
            return summary

        results = await asyncio.gather(*(_refresh_one(sym) for sym in norm_symbols))

        report: dict[str, Any] = {
            "ts": _ms_to_iso(effective_now_ms),
            "days": int(days),
            "incremental": bool(incremental),
            "symbols": len(results),
            "ok": sum(1 for r in results if r["ok"]),
            "partial_or_failed": sum(1 for r in results if not r["ok"]),
            "results": results,
        }
        status_path = self.meta_dir / "refresh_status.json"
        status_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        return report


__all__ = [
    "ApexWarehouse",
    "BinanceAPIError",
    "BinancePublicDataClient",
    "FUNDING_COLUMNS",
    "FUTURES_BASE_URL",
    "INTERVAL_MS",
    "KLINE_COLUMNS",
    "SPOT_BASE_URL",
    "interval_to_ms",
    "normalize_symbol",
]
