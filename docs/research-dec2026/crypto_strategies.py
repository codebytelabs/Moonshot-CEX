#!/usr/bin/env python3
"""BTC strategy backtests + today's signal + funding-carry check.

pip install pandas numpy          (add ccxt for --funding)
python crypto_strategies.py            backtests and today's signal
python crypto_strategies.py --funding  carry check (needs exchange API access)

Signals use the day's close and are traded from the NEXT day. No leverage.
Research code, not financial advice. It places no orders.
"""
import sys
import numpy as np
import pandas as pd

CM = "https://raw.githubusercontent.com/coinmetrics/data/master/csv/btc.csv"
BS = ("https://raw.githubusercontent.com/ff137/bitstamp-btcusd-minute-data/main/"
      "data/updates/btcusd_bitstamp_1min_latest.csv")
FEE = 0.002          # cost per unit of turnover (fee + slippage)
VOL_TARGET = 0.25    # annualised, for the ensemble
LOOKBACKS = [5, 10, 20, 30, 60, 90, 150, 250, 360]


def load_btc():
    """Coin Metrics daily history, extended with Bitstamp daily closes."""
    a = pd.read_csv(CM, usecols=["time", "PriceUSD"]).dropna()
    a = pd.Series(a.PriceUSD.values, index=pd.to_datetime(a.time))
    m = pd.read_csv(BS, usecols=["timestamp", "close"])
    m.index = pd.to_datetime(m.timestamp, unit="s")
    b = m.close.resample("1D").last()
    # drop the last day if it is still in progress
    if m.index[-1].hour < 23:
        b = b.iloc[:-1]
    px = pd.concat([a, b[b.index > a.index[-1]]]).loc["2014-01-01":]
    gaps = len(pd.date_range(px.index[0], px.index[-1])) - len(px)
    if gaps or px.isna().any():
        print(f"WARNING: {gaps} missing days in price data")
    return px.ffill()


def sma200(px):
    return (px > px.rolling(200).mean()).astype(float)


def donchian_ensemble(px):
    """Nine breakout systems with trailing mid-channel stops, vol-targeted."""
    votes = []
    for n in LOOKBACKS:
        hi, lo = px.rolling(n).max(), px.rolling(n).min()
        mid = (hi + lo) / 2
        on, stop, out = False, np.nan, []
        for p, h, md in zip(px.values, hi.values, mid.values):
            if on:
                if p < stop:
                    on = False
                else:
                    stop = max(stop, md)
            elif p >= h:          # new n-day high (False while h is NaN)
                on, stop = True, md
            out.append(float(on))
        votes.append(pd.Series(out, index=px.index))
    signal = sum(votes) / len(votes)
    vol = px.pct_change().rolling(90).std() * np.sqrt(365)
    return signal * (VOL_TARGET / vol).clip(upper=1.0)


def hysteresis(target, band=0.05):
    """Only rebalance when the target moves by more than `band` (cuts fees)."""
    held, out = 0.0, []
    for t in target.fillna(0).values:
        if abs(t - held) > band or (t == 0 and held):
            held = t
        out.append(held)
    return pd.Series(out, index=target.index)


def run(px, weight, start, end=None, fee=FEE):
    w = weight.shift(1).fillna(0)
    turnover = w.diff().abs().fillna(w.abs())
    r = (w * px.pct_change() - turnover * fee).loc[start:end].fillna(0)
    eq = (1 + r).cumprod()
    years = len(r) / 365
    return {
        "CAGR%": 100 * (eq.iloc[-1] ** (1 / years) - 1),
        "maxDD%": 100 * (eq / eq.cummax().clip(lower=1) - 1).min(),
        "Sharpe": r.mean() / r.std() * np.sqrt(365) if r.std() else 0,
        "$10k->": 10000 * eq.iloc[-1],
    }


def dca(px, start, smart=False):
    """Weekly buys. smart=True: 2x below the 200-day average, 0.5x far above."""
    ratio = (px / px.rolling(200).mean()).shift(1)
    days = px.loc[start:].iloc[::7]
    m = pd.Series(1.0, index=days.index)
    if smart:
        x = ratio.loc[days.index]
        m[x < 1.0] = 2.0
        m[x > 1.5] = 0.5
    spent = 100 * m
    coins = (spent * (1 - FEE) / days).sum()
    return spent.sum(), coins * px.iloc[-1] / spent.sum()


def report():
    px = load_btc()
    weights = {
        "Buy and hold": pd.Series(1.0, index=px.index),
        "200-day filter": sma200(px),
        "Donchian ensemble": hysteresis(donchian_ensemble(px)),
    }
    last = px.index[-1]
    print(f"BTC close {last.date()}: ${px.iloc[-1]:,.0f}")
    for label, start, end in [("2015 to now", "2015-01-01", None),
                              ("2022 to now", "2022-01-01", None),
                              ("last 12 months", last - pd.Timedelta(days=364), None)]:
        print(f"\n== {label} (fee {FEE:.1%}, cash earns 0%) ==")
        t = pd.DataFrame({k: run(px, w, start, end) for k, w in weights.items()}).T
        print(t.round({"CAGR%": 1, "maxDD%": 1, "Sharpe": 2, "$10k->": 0}).to_string())
    print("\n== Weekly DCA: value per $1 put in ==")
    for start in ["2018-01-01", "2022-01-01", "2025-01-01"]:
        _, plain = dca(px, start)
        _, smart = dca(px, start, smart=True)
        print(f"from {start[:4]}: plain {plain:.2f}x   tilted {smart:.2f}x")
    print("\n== Today's signal ==")
    print(f"200-day average ${px.rolling(200).mean().iloc[-1]:,.0f} -> "
          f"{'LONG' if sma200(px).iloc[-1] else 'CASH'}")
    print(f"Ensemble target BTC weight: {weights['Donchian ensemble'].iloc[-1]:.0%}")


def funding():
    """Trailing funding on Bybit. NOT tested by the author (no API access)."""
    import ccxt
    ex = ccxt.bybit()
    for sym in ["BTC/USDT:USDT", "ETH/USDT:USDT"]:
        since = ex.milliseconds() - 30 * 86400 * 1000
        rows = ex.fetch_funding_rate_history(sym, since=since, limit=200)
        rates = [x["fundingRate"] for x in rows]
        days = (rows[-1]["timestamp"] - rows[0]["timestamp"]) / 86400000
        apr = sum(rates) / days * 365
        # capital = spot notional + equal margin, so return on capital is half
        print(f"{sym}: {apr:.1%} on position, {apr / 2:.1%} on capital -> "
              f"{'consider' if apr / 2 > 0.07 else 'skip'}")


if __name__ == "__main__":
    funding() if "--funding" in sys.argv else report()
