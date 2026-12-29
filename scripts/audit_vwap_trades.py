#!/usr/bin/env python3
"""Parse shadow_vwap_audit.jsonl and emit quantitative trade-level statistics."""
from __future__ import annotations

import json
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

AUDIT_FILE = Path(__file__).resolve().parent.parent / "data" / "shadow_vwap_audit.jsonl"
GO_LIVE_EQUITY = 375.0


def load_records(path: Path) -> list[dict]:
    records: list[dict] = []
    if not path.exists():
        print(f"ERROR: {path} not found")
        return records
    with path.open(encoding="utf-8") as f:
        for i, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                rec["_line"] = i
                rec["dt"] = datetime.fromtimestamp(rec["ts"], tz=timezone.utc)
                records.append(rec)
            except json.JSONDecodeError as e:
                print(f"WARN: line {i} invalid JSON: {e}")
    return records


def pct(n: float, d: float) -> float:
    return (n / d * 100) if d else 0.0


def profit_factor(wins: list[float], losses: list[float]) -> float:
    loss_sum = abs(sum(losses))
    return sum(wins) / loss_sum if loss_sum else float("inf")


def implied_notional(pnl_usd: float, sl_width_pct: float) -> float | None:
    if sl_width_pct <= 0 or pnl_usd >= 0:
        return None
    return abs(pnl_usd) / (sl_width_pct / 100.0)


def drawdown_episodes(exits: list[dict]) -> dict:
    sorted_exits = sorted(exits, key=lambda r: r["ts"])
    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    dd_start_cum = 0.0
    worst_trade: dict | None = None
    episodes: list[dict] = []

    streak = 0
    streak_pnl = 0.0
    max_streak = 0
    streaks: list[dict] = []

    for r in sorted_exits:
        pnl = float(r.get("pnl_usd") or 0)
        cum += pnl
        if pnl < 0:
            streak += 1
            streak_pnl += pnl
        else:
            if streak >= 2:
                streaks.append({"len": streak, "pnl": streak_pnl})
            streak = 0
            streak_pnl = 0.0
        max_streak = max(max_streak, streak)

        if cum > peak:
            peak = cum
            dd_start_cum = cum
        dd = peak - cum
        if dd > max_dd:
            max_dd = dd
            worst_trade = r
            episodes.append(
                {
                    "peak": peak,
                    "trough": cum,
                    "drawdown": dd,
                    "trade": r,
                }
            )

    if streak >= 2:
        streaks.append({"len": streak, "pnl": streak_pnl})

    return {
        "final_pnl": cum,
        "peak_pnl": peak,
        "max_drawdown": max_dd,
        "worst_trade": worst_trade,
        "episodes": episodes,
        "max_losing_streak": max_streak,
        "losing_streaks": streaks,
    }


def main() -> int:
    records = load_records(AUDIT_FILE)
    entries = [r for r in records if r.get("event") == "entry"]
    exits = [r for r in records if r.get("event") == "exit"]

    print("=" * 72)
    print("MOONSHOT-CEX VWAP TRADE AUDIT")
    print(f"File: {AUDIT_FILE}")
    print(f"Go-live reference equity: ${GO_LIVE_EQUITY:.0f}")
    print(f"Records: {len(records)} total | {len(entries)} entries | {len(exits)} exits")
    if records:
        print(
            f"Window: {min(r['dt'] for r in records).strftime('%Y-%m-%d %H:%M UTC')}"
            f" → {max(r['dt'] for r in records).strftime('%Y-%m-%d %H:%M UTC')}"
        )
    print("=" * 72)

    if not exits:
        print("No exit records to analyze.")
        return 1

    pnls = [float(r["pnl_usd"]) for r in exits if r.get("pnl_usd") is not None]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    flats = [p for p in pnls if p == 0]

    print("\n## OVERALL EXIT STATISTICS")
    print(f"  Total PnL:        ${sum(pnls):+.2f}")
    print(f"  Win rate:         {pct(len(wins), len(wins)+len(losses)):.1f}% ({len(wins)}W / {len(losses)}L / {len(flats)} flat)")
    if wins:
        print(f"  Avg win:          ${statistics.mean(wins):+.2f} (median ${statistics.median(wins):+.2f})")
    if losses:
        print(f"  Avg loss:         ${statistics.mean(losses):+.2f} (median ${statistics.median(losses):+.2f})")
    print(f"  Profit factor:    {profit_factor(wins, losses):.3f}")
    print(f"  Best trade:       ${max(pnls):+.2f}")
    print(f"  Worst trade:      ${min(pnls):+.2f}")
    if wins and losses:
        print(f"  W/L $ ratio:      {abs(statistics.mean(wins)/statistics.mean(losses)):.3f}x (wins per $1 loss)")

    # Weekly
    by_week: dict[str, list[dict]] = defaultdict(list)
    for r in exits:
        by_week[r["dt"].strftime("%Y-W%U")].append(r)

    print("\n## BY WEEK")
    cum = 0.0
    for wk in sorted(by_week.keys()):
        rs = by_week[wk]
        wpnls = [float(r["pnl_usd"]) for r in rs if r.get("pnl_usd") is not None]
        w_wins = [p for p in wpnls if p > 0]
        w_loss = [p for p in wpnls if p < 0]
        week_sum = sum(wpnls)
        cum += week_sum
        print(
            f"  {wk}: n={len(rs):2d}  pnl=${week_sum:+7.2f}  cum=${cum:+7.2f}  "
            f"wr={pct(len(w_wins), len(w_wins)+len(w_loss)):.0f}%  "
            f"({len(w_wins)}W/{len(w_loss)}L)"
        )

    # By close reason
    by_reason: dict[str, list[float]] = defaultdict(list)
    for r in exits:
        by_reason[r.get("close_reason", "?")].append(float(r.get("pnl_usd") or 0))

    print("\n## BY CLOSE REASON")
    for reason, ps in sorted(by_reason.items(), key=lambda x: sum(x[1])):
        w = len([p for p in ps if p > 0])
        l = len([p for p in ps if p < 0])
        print(
            f"  {reason:30s} n={len(ps):2d}  sum=${sum(ps):+7.2f}  "
            f"avg=${sum(ps)/len(ps):+6.2f}  wr={pct(w, w+l):.0f}%"
        )

    # By regime
    by_regime: dict[str, list[float]] = defaultdict(list)
    for r in exits:
        by_regime[r.get("regime", "?")].append(float(r.get("pnl_usd") or 0))

    print("\n## BY REGIME")
    for regime, ps in sorted(by_regime.items(), key=lambda x: sum(x[1])):
        print(f"  {regime:10s} n={len(ps):2d}  sum=${sum(ps):+7.2f}  avg=${sum(ps)/len(ps):+6.2f}")

    # SL width buckets
    print("\n## SL WIDTH vs OUTCOME")
    buckets = {"zero_sl": [], "tight_0-1": [], "normal_1-3": [], "wide_3+": []}
    for r in exits:
        sl = float(r.get("sl_width_pct") or 0)
        pnl = float(r.get("pnl_usd") or 0)
        if sl == 0:
            buckets["zero_sl"].append(pnl)
        elif sl < 1:
            buckets["tight_0-1"].append(pnl)
        elif sl <= 3:
            buckets["normal_1-3"].append(pnl)
        else:
            buckets["wide_3+"].append(pnl)
    for name, ps in buckets.items():
        if ps:
            print(f"  {name:12s} n={len(ps)}  sum=${sum(ps):+7.2f}  avg=${sum(ps)/len(ps):+6.2f}")

    # Drawdown
    dd = drawdown_episodes(exits)
    print("\n## DRAWDOWN EPISODES")
    print(f"  Cumulative PnL curve: peak=${dd['peak_pnl']:+.2f} → final=${dd['final_pnl']:+.2f}")
    print(f"  Max drawdown:         ${dd['max_drawdown']:.2f}")
    if dd["worst_trade"]:
        wt = dd["worst_trade"]
        notional = implied_notional(float(wt.get("pnl_usd") or 0), float(wt.get("sl_width_pct") or 0))
        print(f"  Worst DD trade:       {wt['symbol']}")
        print(f"    PnL: ${float(wt['pnl_usd']):+.2f} | SL width: {wt.get('sl_width_pct')}% | reason: {wt.get('close_reason')}")
        print(f"    Hold: {wt.get('hold_hours')}h | regime: {wt.get('regime')} | {wt['dt'].strftime('%Y-%m-%d %H:%M UTC')}")
        if notional:
            print(f"    Implied notional: ${notional:,.0f} ({notional/GO_LIVE_EQUITY:.1f}x go-live equity)")

    print("\n## TRADE-BY-TRADE (exits chronological)")
    for r in sorted(exits, key=lambda x: x["ts"]):
        pnl = float(r.get("pnl_usd") or 0)
        notional = implied_notional(pnl, float(r.get("sl_width_pct") or 0))
        extra = f" implied_notional=${notional:,.0f}" if notional else ""
        print(
            f"  {r['dt'].strftime('%m-%d %H:%M')}  {r['symbol'][:24]:24s}  "
            f"${pnl:+7.2f}  sl={r.get('sl_width_pct',0):5.2f}%  "
            f"hold={r.get('hold_hours',0):5.1f}h  {r.get('close_reason','?'):28s}  "
            f"{r.get('regime','?')}{extra}"
        )

    if entries:
        print("\n## OPEN ENTRIES (no exit logged)")
        exit_syms = {r["symbol"] for r in exits}
        for r in entries:
            if r["symbol"] not in exit_syms:
                print(
                    f"  {r['dt'].strftime('%m-%d %H:%M')}  {r['symbol']}  "
                    f"entry={r.get('entry_price')}  sl={r.get('sl_width_pct')}%  regime={r.get('regime')}"
                )

    # Outlier concentration
    if losses:
        worst = min(losses)
        rest = sum(pnls) - worst
        print("\n## OUTLIER CONCENTRATION")
        print(f"  Single worst loss (${worst:.2f}) = {pct(abs(worst), abs(sum(losses))):.1f}% of all losses")
        print(f"  PnL without worst trade: ${rest:+.2f} (WR {pct(len([p for p in pnls if p>0 and p!=worst]), len([p for p in pnls if p!=worst or p>0])- (1 if worst in losses else 0)):.0f}%)")
        without = [p for p in pnls if p != worst]
        w2 = [p for p in without if p > 0]
        l2 = [p for p in without if p < 0]
        print(f"  Ex-outlier: n={len(without)} pnl=${sum(without):+.2f} wr={pct(len(w2), len(w2)+len(l2)):.0f}% pf={profit_factor(w2,l2):.2f}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
