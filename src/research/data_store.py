from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, Optional

import pandas as pd


@dataclass
class ResearchDataStore:
    root: Path = Path("data/research")

    def __post_init__(self) -> None:
        self.root = Path(self.root)

    def path_for(self, dataset: str, symbol: str, timeframe: str = "") -> Path:
        safe_symbol = symbol.replace("/", "_").replace(":", "_")
        parts = [self.root, dataset]
        if timeframe:
            parts.append(timeframe)
        return Path(*parts) / f"{safe_symbol}.pkl"

    def write_frame(self, dataset: str, symbol: str, frame: pd.DataFrame, timeframe: str = "") -> Path:
        path = self.path_for(dataset, symbol, timeframe)
        path.parent.mkdir(parents=True, exist_ok=True)
        frame.to_pickle(path)
        return path

    def read_frame(self, dataset: str, symbol: str, timeframe: str = "") -> pd.DataFrame:
        path = self.path_for(dataset, symbol, timeframe)
        if not path.exists():
            raise FileNotFoundError(path)
        return pd.read_pickle(path)

    def has_frame(self, dataset: str, symbol: str, timeframe: str = "") -> bool:
        return self.path_for(dataset, symbol, timeframe).exists()

    def missing_report(self, dataset: str, symbols: Iterable[str], timeframe: str = "") -> Dict[str, bool]:
        return {symbol: not self.has_frame(dataset, symbol, timeframe) for symbol in symbols}

    async def download_ohlcv(self, exchange, symbol: str, timeframe: str, since: Optional[int] = None, limit: int = 1000) -> pd.DataFrame:
        rows = await exchange.fetch_ohlcv(symbol, timeframe=timeframe, since=since, limit=limit)
        frame = pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"])
        frame["timestamp"] = pd.to_datetime(frame["timestamp"], unit="ms", utc=True)
        return frame.set_index("timestamp").sort_index()

    async def download_funding_rates(self, exchange, symbols: Iterable[str]) -> pd.DataFrame:
        rates = await exchange.fetch_funding_rates(list(symbols))
        frame = pd.DataFrame.from_dict(rates, orient="index")
        frame.index.name = "symbol"
        return frame
