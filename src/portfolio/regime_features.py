from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from src.research.warehouse import Warehouse


@dataclass
class RegimeFeatures:
    ts: int
    btc_ret_24h: float
    btc_realized_vol_24h: float
    btc_realized_vol_7d: float
    eth_ret_24h: float
    eth_realized_vol_24h: float
    btc_eth_corr_30d: float
    cross_sectional_dispersion: float
    funding_skew_btc: float
    funding_skew_mean: float


def _annualized_vol_from_close(close: pd.Series, window_hours: int) -> float:
    if close is None or len(close) < max(window_hours, 2):
        return 0.0
    rets = np.log(close.astype(float)).diff().dropna()
    if len(rets) < window_hours:
        return 0.0
    sample = rets.tail(window_hours)
    return float(sample.std() * np.sqrt(24 * 365))


def _ret_window(close: pd.Series, bars: int) -> float:
    if close is None or len(close) < bars + 1:
        return 0.0
    tail = close.astype(float)
    prev = float(tail.iloc[-bars - 1])
    last = float(tail.iloc[-1])
    if prev <= 0:
        return 0.0
    return float((last / prev) - 1.0)


def compute_features(wh: Warehouse, as_of_ts: int) -> RegimeFeatures:
    btc = wh.read_ohlcv("BTC/USDT:USDT", end_ts=as_of_ts)
    eth = wh.read_ohlcv("ETH/USDT:USDT", end_ts=as_of_ts)

    btc_close = btc["close"].astype(float) if not btc.empty else pd.Series(dtype=float)
    eth_close = eth["close"].astype(float) if not eth.empty else pd.Series(dtype=float)

    btc_ret_24h = _ret_window(btc_close, 24)
    eth_ret_24h = _ret_window(eth_close, 24)

    btc_vol_24h = _annualized_vol_from_close(btc_close, 24)
    btc_vol_7d = _annualized_vol_from_close(btc_close, 24 * 7)
    eth_vol_24h = _annualized_vol_from_close(eth_close, 24)

    btc_daily = btc_close.pct_change(24).dropna().tail(30)
    eth_daily = eth_close.pct_change(24).dropna().tail(30)
    corr = 0.0
    if len(btc_daily) > 5 and len(eth_daily) > 5:
        aligned = pd.concat([btc_daily, eth_daily], axis=1).dropna()
        if len(aligned) > 5:
            corr = float(aligned.iloc[:, 0].corr(aligned.iloc[:, 1]))

    top_symbols = [s for s in wh.list_symbols("ohlcv") if s.endswith(":USDT")][:20]
    ret_24h_all = []
    for symbol in top_symbols:
        frame = wh.read_ohlcv(symbol, end_ts=as_of_ts)
        if len(frame) < 25:
            continue
        close = frame["close"].astype(float)
        ret_24h_all.append(_ret_window(close, 24))
    dispersion = float(np.std(ret_24h_all)) if ret_24h_all else 0.0

    btc_funding = wh.read_funding("BTC/USDT:USDT", end_ts=as_of_ts)
    funding_skew_btc = 0.0
    if not btc_funding.empty:
        funding_skew_btc = float(btc_funding["funding_rate"].astype(float).tail(3).mean())

    funding_means = []
    for symbol in wh.list_symbols("funding")[:20]:
        frame = wh.read_funding(symbol, end_ts=as_of_ts)
        if frame.empty:
            continue
        funding_means.append(float(frame["funding_rate"].astype(float).tail(3).mean()))
    funding_skew_mean = float(np.mean(funding_means)) if funding_means else 0.0

    return RegimeFeatures(
        ts=int(as_of_ts),
        btc_ret_24h=btc_ret_24h,
        btc_realized_vol_24h=btc_vol_24h,
        btc_realized_vol_7d=btc_vol_7d,
        eth_ret_24h=eth_ret_24h,
        eth_realized_vol_24h=eth_vol_24h,
        btc_eth_corr_30d=corr,
        cross_sectional_dispersion=dispersion,
        funding_skew_btc=funding_skew_btc,
        funding_skew_mean=funding_skew_mean,
    )
