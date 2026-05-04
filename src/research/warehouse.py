"""
Historical Data Warehouse for Moonshot-CEX

Stores OHLCV and funding data in Parquet format with integrity checks.
"""

import json
from pathlib import Path
from typing import List, Optional

import pandas as pd


def safe_symbol(symbol: str) -> str:
    """Convert ccxt symbol to safe filename: BTC/USDT:USDT -> BTC_USDT_USDT."""
    return symbol.replace("/", "_").replace(":", "_")


def _empty_frame(kind: str) -> pd.DataFrame:
    if kind == "ohlcv":
        return pd.DataFrame(columns=["ts", "open", "high", "low", "close", "volume"])
    return pd.DataFrame(columns=["ts", "funding_rate"])


class Warehouse:
    """Parquet-based warehouse for OHLCV and funding data."""

    def __init__(self, root: Path = Path("data/historical")):
        self.root = Path(root)
        self.ohlcv_dir = self.root / "ohlcv"
        self.funding_dir = self.root / "funding"
        self.meta_dir = self.root / "meta"
        
        self.ohlcv_dir.mkdir(parents=True, exist_ok=True)
        self.funding_dir.mkdir(parents=True, exist_ok=True)
        self.meta_dir.mkdir(parents=True, exist_ok=True)

    def _write_meta(self, symbol: str, kind: str, meta: dict) -> None:
        """Write metadata JSON file."""
        safe = safe_symbol(symbol)
        meta_path = self.meta_dir / f"{safe}_{kind}.json"
        with open(meta_path, "w") as f:
            json.dump(meta, f, indent=2)

    def _path_for(self, symbol: str, kind: str) -> Path:
        safe = safe_symbol(symbol)
        if kind == "ohlcv":
            return self.ohlcv_dir / f"{safe}.parquet"
        if kind == "funding":
            return self.funding_dir / f"{safe}.parquet"
        raise ValueError(f"Unknown kind: {kind}")

    def _read_kind(
        self,
        symbol: str,
        kind: str,
        start_ts: Optional[int] = None,
        end_ts: Optional[int] = None,
    ) -> pd.DataFrame:
        path = self._path_for(symbol, kind)
        if not path.exists():
            return _empty_frame(kind)
        df = pd.read_parquet(path)
        if start_ts is not None:
            df = df[df["ts"] >= int(start_ts)]
        if end_ts is not None:
            df = df[df["ts"] <= int(end_ts)]
        return df.sort_values("ts").reset_index(drop=True)

    def _write_kind(self, symbol: str, kind: str, df: pd.DataFrame, required: list[str]) -> None:
        path = self._path_for(symbol, kind)
        if not all(col in df.columns for col in required):
            raise ValueError(f"DataFrame missing required columns: {required}")

        incoming = df[required].copy()
        incoming["ts"] = incoming["ts"].astype(int)
        incoming = incoming.sort_values("ts").drop_duplicates(subset=["ts"], keep="last")

        if path.exists():
            existing = pd.read_parquet(path)
            out = pd.concat([existing, incoming], ignore_index=True)
            out = out.sort_values("ts").drop_duplicates(subset=["ts"], keep="last")
        else:
            out = incoming

        out.to_parquet(path, index=False)
        self._write_meta(
            symbol,
            kind,
            {
                "symbol": symbol,
                "kind": kind,
                "rows": int(len(out)),
                "first_ts": int(out["ts"].min()) if len(out) else None,
                "last_ts": int(out["ts"].max()) if len(out) else None,
            },
        )

    def _read_meta(self, symbol: str, kind: str) -> dict:
        """Read metadata JSON file."""
        safe = safe_symbol(symbol)
        meta_path = self.meta_dir / f"{safe}_{kind}.json"
        if meta_path.exists():
            with open(meta_path, "r") as f:
                return json.load(f)
        return {}

    def write_ohlcv(self, symbol: str, df: pd.DataFrame) -> None:
        """
        Write OHLCV data to parquet.
        
        Args:
            symbol: ccxt format symbol (e.g., BTC/USDT:USDT)
            df: DataFrame with columns [ts, open, high, low, close, volume]
                 ts is epoch seconds (int)
        """
        self._write_kind(symbol, "ohlcv", df, ["ts", "open", "high", "low", "close", "volume"])

    def write_funding(self, symbol: str, df: pd.DataFrame) -> None:
        """
        Write funding data to parquet.
        
        Args:
            symbol: ccxt format symbol (e.g., BTC/USDT:USDT)
            df: DataFrame with columns [ts, funding_rate]
                 ts is epoch seconds (int)
        """
        self._write_kind(symbol, "funding", df, ["ts", "funding_rate"])

    def read_ohlcv(
        self, symbol: str, start_ts: Optional[int] = None, end_ts: Optional[int] = None
    ) -> pd.DataFrame:
        """Read OHLCV data, optionally filtered by time range."""
        return self._read_kind(symbol, "ohlcv", start_ts=start_ts, end_ts=end_ts)

    def read_funding(
        self, symbol: str, start_ts: Optional[int] = None, end_ts: Optional[int] = None
    ) -> pd.DataFrame:
        """Read funding data, optionally filtered by time range."""
        return self._read_kind(symbol, "funding", start_ts=start_ts, end_ts=end_ts)

    def list_symbols(self, kind: str = "ohlcv") -> List[str]:
        """List all symbols available for a given data kind."""
        if kind not in {"ohlcv", "funding"}:
            raise ValueError(f"Unknown kind: {kind}")
        symbols: set[str] = set()
        for meta_file in self.meta_dir.glob(f"*_{kind}.json"):
            try:
                payload = json.loads(meta_file.read_text())
            except (json.JSONDecodeError, OSError):
                continue
            symbol = payload.get("symbol")
            if symbol:
                symbols.add(str(symbol))
        return sorted(symbols)

    def integrity_check(self, symbol: str, kind: str, gap_seconds: Optional[int] = None) -> dict:
        """
        Perform integrity check on data.
        
        Returns:
            dict with keys: rows, first_ts, last_ts, gaps, duplicates, sorted, ok
        """
        if kind not in {"ohlcv", "funding"}:
            raise ValueError(f"Unknown kind: {kind}")

        expected_gap = 3600 if kind == "ohlcv" else 8 * 3600
        effective_gap = expected_gap if gap_seconds is None else int(gap_seconds)
        if effective_gap <= 0:
            effective_gap = expected_gap
        df = self.read_ohlcv(symbol) if kind == "ohlcv" else self.read_funding(symbol)
        
        if df.empty:
            return {
                "symbol": symbol,
                "kind": kind,
                "rows": 0,
                "first_ts": None,
                "last_ts": None,
                "gaps": 0,
                "duplicates": 0,
                "sorted": True,
                "ok": False,
            }
        
        # Check sorted
        sorted_check = df["ts"].is_monotonic_increasing
        
        # Check duplicates
        duplicates = df["ts"].duplicated().sum()
        
        # Check gaps (ts diff > gap_seconds * 1.5)
        ts_diffs = df["ts"].diff()
        gaps = (ts_diffs > effective_gap * 1.5).sum()
        
        return {
            "symbol": symbol,
            "kind": kind,
            "rows": len(df),
            "first_ts": int(df["ts"].min()),
            "last_ts": int(df["ts"].max()),
            "gaps": int(gaps),
            "duplicates": int(duplicates),
            "sorted": bool(sorted_check),
            "ok": bool(sorted_check and duplicates == 0 and gaps == 0),
        }
