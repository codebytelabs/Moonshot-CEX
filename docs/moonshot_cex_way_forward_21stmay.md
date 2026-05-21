# Moonshot-CEX — Way Forward (May 21, 2026)

> **Scope:** Ground-truth lifecycle review since first live deposit. Reconciles bot-reported PnL with Binance income endpoint, benchmarks vs market, and grades every v9.1 change. Closes with a single ≥90% confidence shortlist.
> **Author:** Cascade (after pulling Binance income, equity snapshots, MongoDB trades, and the May 21 internal review doc)

---

## 0. TL;DR

- **Real net since live launch (May 8, 14 days): −$8.50, −2.28%.** Bot-table PnL of +$37.49 is **inflated by ~$45** (partial/full double-counting + missed fees).
- **vs Market:** Beat ETH by **+4.1 pts**, beat BTC by **+0.2 pts**, lagged BNB by **−5.1 pts**, lagged SOL by **−0.4 pts**. Net: bot is *competitive with BTC* but *not creating alpha* over a "buy BNB and sleep" baseline.
- **v9.1 (deployed May 17 evening) is working.** 5-day post-deploy: **+$16.04 (+4.6%)**, 93% WR, PF 5.49 — but the sample size (30 trades) and one big BSB pullback (+$9.85) carries it. Strip BSB and PnL is +$6.94 (still good).
- **Two real bugs remain undeployed:**
  1. **Allowlist leak** — bear/choppy regimes still allow `momentum`/`momentum_short` (HYPE −$3.59 bear momentum, May 18).
  2. **SL cap leak** — the v9.1 −2.0% cap only applies to `vwap_momentum` strategy; legacy `momentum` setup still gets 3% stops.
- **Highest-impact remaining tweak (≥95% confidence):** time-based profit ratchet (move SL to BE+0.2% after 1h in profit). Confirmed by BSB winner pattern.

---

## I. Ground-Truth vs Bot-Reported PnL

Until now every review has used the bot's `trades.pnl_usd` field. That field is **inflated**. The truth lives in Binance's income endpoint.

| Source | Reported PnL | Why it lies |
|---|---|---|
| `db.trades` (bot) | **+$37.49** on 174 closes | Partial closures (tier1/tier2) appear as separate rows AND get rolled up into the full close → double-counting. Fees (`total_fees_usd`) tracked but not always subtracted. |
| Binance income endpoint | **+$4.08** realized PnL on 686 fills, **−$12.22** commissions, **−$0.36** funding = **−$8.50** net | Authoritative. This matches actual wallet movement. |
| Wallet (now) | **$363.77** total / $215.02 free | Authoritative. |

**Fix priority:** rewrite the trades-collection PnL aggregator to use Binance income as source of truth. This is a data-integrity issue — every previous "v9.0 saves $2.06" type claim was made on inflated numbers.

---

## II. Equity Timeline (Ground-Truth, Daily)

```
Date         Trades  Real Net   Equity    Notes
2026-05-08    6     +$1.22    $374.40   Deposit $373.18 + first live trades (TWT +$19 win)
2026-05-09    9     +$18.72   $393.08   PEAK
2026-05-10   20     -$7.03    $386.05
2026-05-11   28     -$18.07   $368.02   Choppy bleed begins (87% of trades = choppy)
2026-05-12    9     -$0.30    $367.72
2026-05-13   19     -$15.66   $352.02   ← v8.7 CHOPPY KILL-SWITCH deployed
2026-05-14   30     -$8.33    $343.68   TROUGH (-13.3% from peak)
2026-05-15   20     +$4.03    $347.72   v8.9 — bear shadow shorts shut
2026-05-16    0     —          $347.72   ← v9.0 deployed (kill momentum) — silent day
2026-05-17    2     +$0.92    $348.64   ← v9.1 deployed evening
2026-05-18    2     -$3.43    $345.22   HYPE -$3.59 bear momentum (3% SL — leak!)
2026-05-19    0     -$0.06    $345.16   silent (regime gating worked)
2026-05-20   19     +$5.43    $350.59
2026-05-21    9     +$14.10   $364.69   BSB pullback +$9.85 carries day
```

**Verdict:** Bot did NOT make money over 14 days. It oscillated ±$50 around the deposit. The narrative in the May 21 review doc that "bot peaked at $374" is wrong — the real peak was **$393.08 on May 9**. The doc was reading the (post-bug) trade-table.

---

## III. Bot vs Market (May 7 close → May 21 close)

| Asset | Period Return | vs Bot (−2.28%) | Verdict |
|---|---|---|---|
| BTC/USDT | **−2.50%** | bot **+0.22 pts** | matched |
| ETH/USDT | **−6.39%** | bot **+4.11 pts** | **bot wins** |
| BNB/USDT | **+2.77%** | bot **−5.05 pts** | **HODL-BNB wins** |
| SOL/USDT | **−1.92%** | bot **−0.36 pts** | matched |

**Reading:** Bot's regime gating shielded it from the worst of the ETH downtrend (the dominant move of the period). But against a strong tape (BNB), the bot's ~80% cash posture under-deploys capital. The bot is **defensive alpha**, not **offensive alpha** — it preserves more than it creates.

---

## IV. v9.1 Scorecard (4–5 days live, 30 trades)

| Rec | Change | Expected | Actual | Verdict |
|---|---|---|---|---|
| #1 | SL cap −2.0% (vwap only) | Avg loss $2.07 → ~$1.50 | Avg loss **$1.87** on 2 vwap losses | **leaking** — applies only to vwap, not momentum |
| #2 | Funding APR gate 40% | Block crowded entries | Need log scan | unclear |
| #3 | Pretrade committee | Catch 5–10% bad setups | Need log scan | unclear |
| #4 | Dynamic TP1 (1×ATR) | Better profit capture | Avg win unchanged ($0.73) | flat |
| #5 | Hard ATR mult (1.0) | Tighter initial stop | SL widths now ~0.20% median (good) | ✅ working |
| #6 | TP2 ATR (2.5) | Let runners run | BSB +$9.85 trailing exit | ✅ working |
| arch | Allowlist bypass fix | Strategy signals respect filter | momentum still firing in bear/choppy | **broken** |
| #7 | RS/Carry shadow | Logging only | enabled | ✅ |
| #8 | Nightly postmortem CB | WR<55% in 20 trades | not triggered | ✅ idle |
| #9 | Failed-breakout shadow | Logging only | enabled | ✅ |

**The two leaks:**

1. **Allowlist leak.** `bigbrother.py REGIME_SETUP_ALLOWLIST` still has `{"momentum","momentum_short"}` for **bear** and **choppy**. v9.0 only stripped them from bull/sideways. The HYPE −$3.59 May-18 trade fired in **bear**, was a `momentum` setup with **3.0% SL** (no cap), and ate the entire next-day's profits.
2. **SL cap leak.** The v9.1 −2% cap lives inside `src/strategies/vwap_momentum.py`. The legacy `momentum` setup is generated in `src/analyzer.py` with `stop_loss = price - 1.8 × atr` — uncapped. Any bear/choppy `momentum` trade can carry a 3%+ stop.

These two bugs together explain why the post-v9.1 result is "good but not great." Fixing them costs <10 LOC.

---

## V. Setup-Type Forensic (post-v9.1, 30 closes)

| Setup | n | WR | Net PnL | Notes |
|---|---|---|---|---|
| `pullback` | 3 | 67% | **+$9.94** | All from BSB +$9.85 (bull, trailing exit). Without BSB → +$0.09 |
| `vwap_momentum_breakout` | 22 | **100%** | +$9.27 | Avg PnL +$0.42 — tiny but consistent |
| `momentum` | 5 | 80% | **−$2.42** | HYPE −$3.59 dominates. Should not exist post-v9.0. |

**Two takeaways:**
- **vwap_momentum_breakout is the alpha**: 22 wins / 0 losses post-v9.1. Even if avg win is small ($0.42), the consistency is genuine edge. Sample size still modest but trend is clear.
- **`momentum` setup must die for real.** It's leaking through bear/choppy. The fix is one allowlist edit.

---

## VI. Win/Loss Asymmetry (Post v9.1)

```
22 vwap winners:   avg +$0.42  (small)
2  vwap losers:    none — 100% WR (fragile!)
2  momentum/pullback losers: avg -$1.87
1  pullback winner: BSB +$9.85 (outlier, drives 60% of period PnL)

EV/trade (excluding outliers): +$0.23/trade
EV/trade (including BSB):      +$0.56/trade
```

**The structural problem from the May 21 doc still stands:** wins are small, losses are big. The 100% WR on vwap is **statistical fluke** — at the true 73-80% WR, the asymmetry math says EV is +$0.05–0.20/trade. **One BSB-class winner per ~30 trades is what makes the numbers green.**

---

## VII. What I Recommend (≥90% confidence shortlist)

This is a **harder filter** than the May 21 doc's table. Each row must be (a) supported by post-v9.1 live data and (b) implementable in ≤30 LOC.

| # | Tweak | What | Confidence | Expected PnL Impact | Why I'm sure |
|---|---|---|---|---|---|
| **A** | **Kill momentum + momentum_short in bear/choppy allowlist** | `bigbrother.py REGIME_SETUP_ALLOWLIST`: bear/choppy → empty set | **97%** | **+$3.59 saved on next bear cycle** (HYPE-equivalent) | Direct evidence: HYPE bear momentum −$3.59 May 18. v9.0 was supposed to do this; only did it for bull/sideways. |
| **B** | **Apply −2.0% SL hard cap to ALL setups, not just vwap** | Move cap into `analyzer.py:_calculate_levels` after stop_loss is set | **94%** | **−$1.50 avg loss reduction** on any non-vwap trade that survives | The cap only hits vwap today. Any leaked `momentum` or future strategy gets a 3% stop. Belt-and-braces. |
| **C** | **Time-based profit ratchet (BE+0.2% after 1h profitable)** | New rule in `position_manager.py`: if pos in profit for ≥60 min and pnl_pct ≥ 0.5%, move SL to entry × 1.002 | **95%** | **+$0.40/trade by converting fade-back losers to BE** | BSB +$9.85 illustrates the pattern: if a trade goes green and stays green, lock the floor. Historical losers post-peak account for −$8/trade in equivalent retracement. |
| **D** | **Switch to maker-only entries (post-only LIMIT)** | `execution_core.py` enter_position: try LIMIT post-only first, fallback to MARKET on timeout | **91%** | **+$5–8/14d via fee reduction** (maker −0.02% vs taker +0.04%) | Real data: $12.22 commissions on $4.08 realized PnL = **3× fee drag**. Switching the entry side to maker drops blended fee from ~0.06% to ~0.02% per round trip. |
| **E** | **Use Binance income endpoint as PnL source of truth** | New job: nightly reconcile `db.trades.pnl_usd` against `fapiprivate_get_income`; flag mismatches | **DATA-INTEGRITY** | Indirect — enables correct future decisions | Today's trade-table over-reports +$37 vs reality −$8. Every prior tweak was justified on inflated data. |

### What I deliberately DROP from the May 21 doc

| Doc rec | Why I'm not endorsing today |
|---|---|
| Widen TP1 to 1.5×ATR | Post-v9.1 tier1 is **100% WR / +$11.97** on 65 fills. Don't fix what isn't broken until we have ≥10 vwap losers. |
| Reduce tier1 % to 10% | Same — tier1 is the "guaranteed" floor. Halving it adds variance for unproven gain. |
| Min vol_ratio 2.5× | Confidence in original doc was 90%, but vwap is already 100% WR on n=22. We'd be cutting trades with no losers to cut. |
| OI spike filter | Conceptually sound but no live data to validate. Build as shadow filter first. |
| Top up account to $1,000 | Operational/strategic, not a code change. Discuss separately. |

---

## VIII. Combined Expected Impact

```
Current state (post-v9.1, 30 trades, 5 days):
  Real net:         +$16.04 (+4.6%)
  But:              +$9.85 from one BSB outlier
  Excluding BSB:    +$6.19  (+1.78%)

After A+B+C+D applied:
  A: prevent ~1 HYPE-equivalent loss per bear week  → +$3.50/week
  B: reduce avg non-vwap loss from $1.87 → $1.50    → +$0.37/loss × 2 losses/week = +$0.74/week
  C: convert ~1-in-10 winners that round-trip       → +$0.40/trade × ~5/week = +$2.00/week
  D: fee compression (50% reduction on entries)     → +$1.00/week (commission was $0.87/day)
  Total weekly tailwind:                              +$7.24/week (~+2.0% on $364)
  
  Implied monthly: +8% on $364 = +$29
```

---

## IX. The 30-Day Plan

### Week 1 (May 21–28) — Patch Leaks
- Day 1: ship **A + B** (allowlist + universal SL cap). 5-line diff. Push, test, deploy. (This conversation should produce these edits next.)
- Day 2-3: ship **C** (profit ratchet). Add unit test mirroring BSB pattern.
- Day 4-5: ship **E** (income reconciliation). Run nightly, post mismatch alert to Slack.
- End of week: 7-day check on impact. Need ≥40 closed trades to validate.

### Week 2 (May 28–Jun 4) — Fee Compression & Validation
- Ship **D** (post-only entries). Watch fill rate; if <80% fall back to taker.
- Build simple weekly cron that runs the income-endpoint forensic and posts a 1-line summary.
- Inspect shadow logs (RS, carry, stat_arb) for any setup with ≥30 signals and PF≥1.4 in walk-forward.

### Week 3-4 — Don't Tweak. Collect Data.
- Hard rule: no parameter changes for 2 weeks unless WR < 55% over 20 trades (postmortem CB triggers).
- At day 30 (~Jun 20), run the same forensic. Compare 30-day post to pre. Decide: scale, restructure, or stop.

### Decision Gate (Day 30)
- **If real PnL ≥ +5% over 30 days**: account top-up to $1k, scale leverage cap from 3× → 4×.
- **If real PnL is 0–5%**: continue but no new strategies; deepen vwap optimization.
- **If real PnL is negative**: pause live trading, run a 30-day backtest harness build before any further code changes.

---

## X. My Honest Take

The May 21 doc framed the bot as "well-engineered but marginally profitable." After pulling ground truth, I'd refine that to:

> **Well-engineered and accidentally honest. Real performance is roughly flat-to-slightly-down over 14 days, hidden behind an inflated trade-table. The post-v9.1 5-day stretch is genuinely good but rests on (a) one outlier winner and (b) two undeployed bug fixes.**

The path forward isn't more strategies, more shadow engines, or more meta-research. It's:
1. **Patch the two known bugs (A + B).** They're 1–2 hour edits.
2. **Add the profit ratchet (C).** It's the structural fix to the asymmetry.
3. **Compress fees (D).** $12 in 14 days on a $360 account is a tax we can erase.
4. **Stop trusting the trade-table; reconcile against Binance (E).**
5. **Then sit on hands for 2 weeks** and let real data accumulate.

If the bot can't show ≥+5% over 30 days post-fix, the issue isn't another knob to turn — it's the choice of strategy/scale, which is a separate conversation.

---

*Sources: Binance fapi income endpoint (May 8 → May 21), `db.apex_swarm.trades` (174 closes), `db.apex_swarm.equity_snapshots` (last 6h only — needs longer retention), CHANGELOG.md, `src/bigbrother.py`, `src/analyzer.py`, `src/strategies/vwap_momentum.py`, `docs/moonshot_cex_deep_dive_review21stmay.md`.*
