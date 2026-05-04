import os
import sys
import tempfile

import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.research.warehouse import Warehouse


def test_write_read_ohlcv_roundtrip():
    root = tempfile.mkdtemp()
    wh = Warehouse(root=root)
    symbol = "BTC/USDT:USDT"

    frame = pd.DataFrame(
        [
            {"ts": 1700000000, "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5, "volume": 100.0},
            {"ts": 1700003600, "open": 1.5, "high": 2.2, "low": 1.2, "close": 2.0, "volume": 120.0},
        ]
    )

    wh.write_ohlcv(symbol, frame)
    out = wh.read_ohlcv(symbol)

    assert out.shape[0] == 2
    assert out["ts"].tolist() == [1700000000, 1700003600]


def test_dedupe_on_rewrite():
    root = tempfile.mkdtemp()
    wh = Warehouse(root=root)
    symbol = "ETH/USDT:USDT"

    frame = pd.DataFrame(
        [
            {"ts": 1700000000, "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.05, "volume": 10.0},
        ]
    )

    wh.write_ohlcv(symbol, frame)
    wh.write_ohlcv(symbol, frame)
    out = wh.read_ohlcv(symbol)

    assert out.shape[0] == 1


def test_integrity_check_gap_detection():
    root = tempfile.mkdtemp()
    wh = Warehouse(root=root)
    symbol = "SOL/USDT:USDT"

    frame = pd.DataFrame(
        [
            {"ts": 1700000000, "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.0, "volume": 10.0},
            {"ts": 1700010800, "open": 1.0, "high": 1.2, "low": 0.8, "close": 1.1, "volume": 12.0},
        ]
    )
    wh.write_ohlcv(symbol, frame)

    check = wh.integrity_check(symbol, "ohlcv")
    assert check["gaps"] >= 1
    assert check["ok"] is False


def test_funding_roundtrip():
    root = tempfile.mkdtemp()
    wh = Warehouse(root=root)
    symbol = "BNB/USDT:USDT"

    frame = pd.DataFrame(
        [
            {"ts": 1700000000, "funding_rate": 0.0001},
            {"ts": 1700028800, "funding_rate": 0.0002},
        ]
    )

    wh.write_funding(symbol, frame)
    out = wh.read_funding(symbol)

    assert out.shape[0] == 2
    assert out["ts"].tolist() == [1700000000, 1700028800]


def test_integrity_check_clean():
    root = tempfile.mkdtemp()
    wh = Warehouse(root=root)
    symbol = "XRP/USDT:USDT"

    frame = pd.DataFrame(
        [
            {"ts": 1700000000, "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.0, "volume": 10.0},
            {"ts": 1700003600, "open": 1.0, "high": 1.2, "low": 0.8, "close": 1.1, "volume": 12.0},
            {"ts": 1700007200, "open": 1.1, "high": 1.3, "low": 1.0, "close": 1.2, "volume": 14.0},
        ]
    )
    wh.write_ohlcv(symbol, frame)

    check = wh.integrity_check(symbol, "ohlcv")
    assert check["gaps"] == 0
    assert check["duplicates"] == 0
    assert check["sorted"] is True
    assert check["ok"] is True
