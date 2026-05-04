import os
import sys
import tempfile

import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.portfolio.regime_features import RegimeFeatures, compute_features
from src.portfolio.regime_oracle import MarketState, RegimeOracleV2
from src.research.warehouse import Warehouse


def test_classify_bull_scenario():
    oracle = RegimeOracleV2()
    label = oracle.classify_v2(
        RegimeFeatures(
            ts=1,
            btc_ret_24h=0.04,
            btc_realized_vol_24h=0.45,
            btc_realized_vol_7d=0.5,
            eth_ret_24h=0.03,
            eth_realized_vol_24h=0.4,
            btc_eth_corr_30d=0.85,
            cross_sectional_dispersion=0.05,
            funding_skew_btc=0.0,
            funding_skew_mean=0.0,
        )
    )
    assert label == "risk_on_bull"


def test_classify_liquidation_stress_on_high_vol():
    oracle = RegimeOracleV2()
    label = oracle.classify_v2(
        RegimeFeatures(
            ts=1,
            btc_ret_24h=-0.01,
            btc_realized_vol_24h=1.3,  # above updated threshold of 1.2
            btc_realized_vol_7d=0.9,
            eth_ret_24h=-0.01,
            eth_realized_vol_24h=1.0,
            btc_eth_corr_30d=0.8,
            cross_sectional_dispersion=0.1,
            funding_skew_btc=0.0,
            funding_skew_mean=0.0,
        )
    )
    assert label == "liquidation_stress"


def test_classify_sideways_carry_with_widened_threshold():
    oracle = RegimeOracleV2()
    label = oracle.classify_v2(
        RegimeFeatures(
            ts=1,
            btc_ret_24h=0.015,  # was blocked at old <0.01 threshold; now inside 2%
            btc_realized_vol_24h=0.35,
            btc_realized_vol_7d=0.30,
            eth_ret_24h=0.01,
            eth_realized_vol_24h=0.30,
            btc_eth_corr_30d=0.80,
            cross_sectional_dispersion=0.03,
            funding_skew_btc=0.00005,
            funding_skew_mean=0.00005,
        )
    )
    assert label == "sideways_carry"


def test_dead_chop_on_low_vol_low_dispersion():
    oracle = RegimeOracleV2()
    label = oracle.classify_v2(
        RegimeFeatures(
            ts=1,
            btc_ret_24h=0.0,
            btc_realized_vol_24h=0.2,
            btc_realized_vol_7d=0.2,
            eth_ret_24h=0.0,
            eth_realized_vol_24h=0.2,
            btc_eth_corr_30d=0.8,
            cross_sectional_dispersion=0.01,
            funding_skew_btc=0.0,
            funding_skew_mean=0.0,
        )
    )
    assert label == "sideways_carry" or label == "dead_chop"


def test_features_computed_from_synthetic_warehouse():
    root = tempfile.mkdtemp()
    wh = Warehouse(root=root)
    ts0 = 1700000000

    btc_rows = []
    eth_rows = []
    for i in range(200):
        ts = ts0 + i * 3600
        btc_rows.append({"ts": ts, "open": 100 + i, "high": 101 + i, "low": 99 + i, "close": 100 + i, "volume": 1000})
        eth_rows.append({"ts": ts, "open": 50 + i * 0.5, "high": 51 + i * 0.5, "low": 49 + i * 0.5, "close": 50 + i * 0.5, "volume": 1000})

    wh.write_ohlcv("BTC/USDT:USDT", pd.DataFrame(btc_rows))
    wh.write_ohlcv("ETH/USDT:USDT", pd.DataFrame(eth_rows))
    wh.write_funding("BTC/USDT:USDT", pd.DataFrame([{"ts": ts0 + i * 8 * 3600, "funding_rate": 0.0001} for i in range(30)]))
    wh.write_funding("ETH/USDT:USDT", pd.DataFrame([{"ts": ts0 + i * 8 * 3600, "funding_rate": 0.0001} for i in range(30)]))

    features = compute_features(wh, as_of_ts=ts0 + 199 * 3600)
    assert isinstance(features.btc_ret_24h, float)
    assert isinstance(features.btc_realized_vol_24h, float)


def test_classify_v1_unchanged():
    oracle = RegimeOracleV2()
    state = MarketState(
        btc_trend_pct=5.0,
        eth_trend_pct=4.0,
        realized_vol_pct=2.0,
        cross_sectional_dispersion_pct=3.0,
        breadth_pct=0.7,
        funding_skew=0.0,
        correlation_concentration=0.5,
        liquidity_stress=0.2,
    )
    assert oracle.classify_v1(state) == "risk_on_bull"
