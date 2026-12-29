#!/usr/bin/env python3
"""Comprehensive live performance audit — run on VM4 against apex_swarm MongoDB."""
from __future__ import annotations

from datetime import datetime, timezone
from collections import defaultdict

from pymongo import MongoClient
import pandas as pd

GO_LIVE_TS = datetime(2026, 5, 8, tzinfo=timezone.utc).timestamp()
STARTING_EQUITY = 375.0

VERSION_CUTOFFS = [
    ("Pre v8.7 (May 8–12)", GO_LIVE_TS, datetime(2026, 5, 13, tzinfo=timezone.utc).timestamp()),
    ("v8.7–v8.9 (May 13–21)", datetime(2026, 5, 13, tzinfo=timezone.utc).timestamp(), datetime(2026, 5, 22, tzinfo=timezone.utc).timestamp()),
    ("v9.4 era (May 22–24)", datetime(2026, 5, 22, tzinfo=timezone.utc).timestamp(), datetime(2026, 5, 25, tzinfo=timezone.utc).timestamp()),
    ("v9.5 + crash loop (May 25–31)", datetime(2026, 5, 25, tzinfo=timezone.utc).timestamp(), datetime(2026, 6, 1, tzinfo=timezone.utc).timestamp()),
    ("June 2026", datetime(2026, 6, 1, tzinfo=timezone.utc).timestamp(), datetime(2026, 6, 10, tzinfo=timezone.utc).timestamp()),
]


def profit_factor(series: pd.Series) -> float | str:
    wins = series[series > 0].sum()
    losses = abs(series[series <= 0].sum())
    if losses == 0:
        return "inf" if wins > 0 else 0.0
    return round(wins / losses, 2)


def trade_stats(label: str, sub: pd.DataFrame) -> None:
    if sub.empty or "pnl_usd" not in sub.columns:
        print(f"{label}: 0 trades")
        return
    sub = sub[sub["pnl_usd"].notna()]
    if sub.empty:
        print(f"{label}: no pnl_usd values")
        return
    n = len(sub)
    wins = int((sub["pnl_usd"] > 0).sum())
    pnl = sub["pnl_usd"].sum()
    aw = sub.loc[sub["pnl_usd"] > 0, "pnl_usd"].mean() if wins else 0.0
    al = sub.loc[sub["pnl_usd"] <= 0, "pnl_usd"].mean() if n - wins else 0.0
    print(f"\n=== {label} ===")
    print(f"Trades: {n}, WR: {wins/n*100:.1f}%, Total PnL: ${pnl:.2f}")
    print(f"Avg win: ${aw:.2f}, Avg loss: ${al:.2f}, PF: {profit_factor(sub['pnl_usd'])}")
    if "side" in sub.columns:
        for side, g in sub.groupby("side"):
            w = (g["pnl_usd"] > 0).mean() * 100
            print(f"  {side}: {len(g)} trades, WR {w:.1f}%, PnL ${g['pnl_usd'].sum():.2f}")
    if "close_reason" in sub.columns:
        by_exit = sub.groupby("close_reason")["pnl_usd"].agg(["count", "sum"]).sort_values("sum")
        print("Exit reasons (worst):")
        print(by_exit.head(6).to_string())
    if "setup_type" in sub.columns:
        by_setup = sub.groupby("setup_type")["pnl_usd"].agg(["count", "sum"]).sort_values("sum")
        print("Setup types:")
        print(by_setup.to_string())


def main() -> None:
    db = MongoClient("mongodb://localhost:27017")["apex_swarm"]
    print("=== VM4 LIVE PERFORMANCE AUDIT ===")
    print(f"As of: {datetime.now(tz=timezone.utc).isoformat()}")

    for col in ["trades", "positions", "equity_snapshots"]:
        print(f"  {col}: {db[col].count_documents({})}")

    trades = list(db.trades.find({}))
    df = pd.DataFrame(trades)
    closed = df[df["status"] == "closed"] if "status" in df.columns else df

    if "exchange_mode" in df.columns:
        print("\nexchange_mode counts:")
        print(df["exchange_mode"].value_counts().to_string())
        live = closed[closed["exchange_mode"] == "live"].copy()
        demo = closed[closed["exchange_mode"] == "demo"].copy()
    else:
        live = closed.copy()
        demo = pd.DataFrame()

    if "closed_at" in live.columns:
        live["closed_at"] = pd.to_numeric(live["closed_at"], errors="coerce")
        since_live = live[live["closed_at"] >= GO_LIVE_TS].copy()
    else:
        since_live = live.copy()

    trade_stats("ALL CLOSED (mixed)", closed)
    trade_stats("LIVE CLOSED", live)
    trade_stats("DEMO CLOSED", demo)
    trade_stats("LIVE SINCE GO-LIVE (May 8)", since_live)

    if not since_live.empty and "closed_at" in since_live.columns:
        s = since_live.dropna(subset=["closed_at", "pnl_usd"]).copy()
        s["week"] = pd.to_datetime(s["closed_at"], unit="s", utc=True).dt.to_period("W")
        weekly = s.groupby("week").agg(
            trades=("pnl_usd", "count"),
            pnl=("pnl_usd", "sum"),
            wins=("pnl_usd", lambda x: (x > 0).sum()),
        )
        weekly["wr"] = weekly["wins"] / weekly["trades"] * 100
        print("\n=== WEEKLY LIVE (since May 8) ===")
        print(weekly.to_string())

        print("\n=== PERIOD COMPARISON (live trades) ===")
        for name, start, end in VERSION_CUTOFFS:
            period = live[(live["closed_at"] >= start) & (live["closed_at"] < end)]
            if period.empty:
                continue
            w = (period["pnl_usd"] > 0).mean() * 100
            print(
                f"{name}: {len(period)} trades, WR {w:.1f}%, "
                f"PnL ${period['pnl_usd'].sum():.2f}, PF {profit_factor(period['pnl_usd'])}"
            )

        print("\n=== WORST 10 LIVE TRADES ===")
        for _, r in since_live.sort_values("pnl_usd").head(10).iterrows():
            ts = datetime.fromtimestamp(r["closed_at"], tz=timezone.utc).strftime("%Y-%m-%d")
            sym = str(r.get("symbol", "?"))[:22]
            print(f"  {ts} {sym:22s} ${r['pnl_usd']:+.2f} {r.get('close_reason', '?')}")

        print("\n=== BEST 5 LIVE TRADES ===")
        for _, r in since_live.sort_values("pnl_usd", ascending=False).head(5).iterrows():
            ts = datetime.fromtimestamp(r["closed_at"], tz=timezone.utc).strftime("%Y-%m-%d")
            sym = str(r.get("symbol", "?"))[:22]
            print(f"  {ts} {sym:22s} ${r['pnl_usd']:+.2f} {r.get('close_reason', '?')}")

    snaps = list(db.equity_snapshots.find({}).sort("t", 1))
    if snaps:
        sdf = pd.DataFrame(snaps)
        sdf["t"] = pd.to_numeric(sdf["t"], errors="coerce")
        sdf["v"] = pd.to_numeric(sdf["v"], errors="coerce")
        sdf = sdf.dropna(subset=["t", "v"]).sort_values("t")
        print(f"\n=== EQUITY SNAPSHOTS ({len(sdf)} points) ===")
        t0, v0 = sdf["t"].iloc[0], sdf["v"].iloc[0]
        t1, v1 = sdf["t"].iloc[-1], sdf["v"].iloc[-1]
        print(f"Full range: {datetime.fromtimestamp(t0, tz=timezone.utc)} ${v0:.2f}")
        print(f"         -> {datetime.fromtimestamp(t1, tz=timezone.utc)} ${v1:.2f}")
        print(f"Peak: ${sdf['v'].max():.2f}, Trough: ${sdf['v'].min():.2f}")
        rm = sdf["v"].cummax()
        dd = (sdf["v"] - rm) / rm * 100
        idx = dd.idxmin()
        print(f"Max drawdown: {dd.min():.1f}% at {datetime.fromtimestamp(sdf.loc[idx, 't'], tz=timezone.utc)}")
        live_snaps = sdf[sdf["t"] >= GO_LIVE_TS]
        if not live_snaps.empty:
            print(f"Since go-live: ${live_snaps['v'].iloc[0]:.2f} -> ${live_snaps['v'].iloc[-1]:.2f}")
        print(f"Implied return from ${STARTING_EQUITY:.0f} start: {(v1/STARTING_EQUITY - 1)*100:.1f}%")
        sdf["date"] = pd.to_datetime(sdf["t"], unit="s", utc=True).dt.date
        daily = sdf.groupby("date")["v"].last()
        daily_chg = daily.diff()
        print("\nWorst single-day equity drops:")
        for d, chg in daily_chg.nsmallest(5).items():
            if pd.notna(chg):
                print(f"  {d}: ${chg:.2f} (EOD ${daily[d]:.2f})")

    # Positions: closed_on_restart count (crash loop proxy)
    pos = list(db.positions.find({}))
    if pos:
        pdf = pd.DataFrame(pos)
        if "status" in pdf.columns:
            print("\n=== POSITIONS status ===")
            print(pdf["status"].value_counts().to_string())
            restart = pdf[pdf["status"] == "closed_on_restart"]
            if not restart.empty:
                print(f"closed_on_restart count: {len(restart)} (crash-loop proxy)")


if __name__ == "__main__":
    main()
