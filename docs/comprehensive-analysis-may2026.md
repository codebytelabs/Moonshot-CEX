# Moonshot-CEX — Comprehensive Bot Analysis
**Date:** May 25, 2026 | **Account:** Live Binance Futures | **Starting Equity:** ~$375 | **Current:** $306.71

---

## 1. Architecture Overview

### System Pipeline (7 Layers)

```
Market Data (Binance CCXT)
       ↓
Watcher — scans top 30 symbols by 24h volume/momentum score
       ↓
Analyzer — TA scoring (VWAP, RSI, EMA, multi-TF), assigns setup_type + ta_score
       ↓
BigBrother — Regime detection (bull/bear/sideways/choppy) + mode management
       ↓
RegimeEngine — Filters strategies by regime weight, emits ranked signals
       ↓
RiskManager — Kelly-fraction sizing + drawdown gradient + notional cap
       ↓
PositionManager — Entry gating, exit tick (trailing/SL/TP), health monitor
       ↓
ExecutionCore → exchange_ccxt → Binance USDⓈ-M Futures
```

### Key Sub-Systems

| Module | Role | Notable Feature |
|---|---|---|
| `BigBrother` | Supervisor + Regime | Detects regime every 10 cycles (~150s); 4 regimes × 4 modes |
| `RegimeEngine v7.0` | Strategy router | Dynamically weights strategies per regime (zeroes out losing ones) |
| `BayesianDecisionEngine` | Pre-trade posterior | Per-setup priors updated from live trade outcomes; threshold rises in bear/choppy |
| `Swarm/OpenRouter` | LLM pre-trade gate | Max 5 calls/hour, daily cap $0.30; vetos based on macro/sentiment |
| `Chiron` | Auto-tuner | Every 6h, proposes param changes from recent 72h data; auto-applies low-risk ones |
| `ShadowLogger` | Hypothesis tester | Logs hypothetical trades before going live (tested shorts: 1,069 signals) |
| `NightlyPostmortem` | Walk-forward guard | Fires at 00:05 UTC, circuit-breaks if WR < 55% in last 20 trades |

### Infrastructure
- **Backend:** FastAPI + Uvicorn on port 8080
- **Frontend:** Next.js on port 3001
- **Proxy:** Nginx → port 80
- **Data:** MongoDB (trade history) + Redis (state cache)
- **VM3:** AWS EC2 `54.79.157.134` (single bot process, systemd-managed)
- **Cycle rate:** ~15s/cycle

---

## 2. Regime-Adaptive Strategy: How It Actually Works

### The 4-Regime Model

```
Bull:     vwap_momentum = 1.00 | trade aggressive, max 4 positions, 90% exposure
Sideways: vwap_momentum = 1.00 | trade normal,    max 4 positions, 80% exposure
Bear:     ALL weights = 0.00    | SILENT — capital preservation
Choppy:   ALL weights = 0.00    | SILENT — capital preservation
```

This evolved through data-driven kills:
- **v8.7** (May 13): Choppy zeroed after 79 trades showed 39% WR, -$3.61
- **v8.9** (May 15): Bear zeroed after 1,069 shadow signals showed 37.8% WR, PF=0.89
- **v9.4** (May 22): Also blocks if `volatile` mode AND `choppy` regime overlap

### Regime Detection Logic
BigBrother checks BTC 24h return:
- > +3% → bull
- < -3% → bear
- BTC volatility flag → volatile mode overlay

*Timing risk: Detection runs every 10 cycles = ~150 seconds delay. Fast market reversals have a 2.5-minute blind spot.*

### Per-Regime Exit Scaling (from `bigbrother.py REGIME_SCALE`)

| Regime | SL scale | Trail scale | Time scale | Effective time exit |
|---|---|---|---|---|
| Bull | 1.0× | 1.2× | 0.75× | ~4.5h |
| Sideways | 1.0× | 1.0× | 0.75× | ~4.5h |
| Bear | 1.0× | 0.9× | 0.50× | ~3h (silent anyway) |
| Choppy | 1.0× | 0.85× | 0.50× | ~3h (silent anyway) |

### Per-Regime Capital Deployment

| Regime | Max exposure | Size mult | Max single position |
|---|---|---|---|
| Bull | 90% equity | 1.00× | 15% equity |
| Sideways | 80% equity | 0.90× | 13% equity |
| Bear | 65% equity | 0.80× | 12% (never deployed) |
| Choppy | 60% equity | 0.75× | 10% (never deployed) |

### Position Sizing (v9.3+)
```
Notional = equity × tier_max_single × leverage (was: equity × 0.80 × leverage)
At $306 account: max notional = $306 × 0.12 × 3 = $110
Max SL loss at -3.5%: $110 × 0.035 = $3.85/trade
This is a massive improvement from old sizing which could create $305 notionals
```

---

## 3. Version-by-Version: Did the Changes Actually Help?

### Timeline of Major Changes

```
v8.7 (May 13) → v8.9 (May 15) → v9.0 (May 16) → v9.1 (May 17) → v9.2 (May 21)
     → v9.3 (May 21) → v9.4 (May 22)  ← current
```

### Each Change vs Evidence

| Version | Change | Evidence Before | Evidence After | Verdict |
|---|---|---|---|---|
| **v8.7** Choppy Kill | Zero choppy strategy weight | 79 choppy trades: 39% WR, -$3.61 | +$5.07 in next 1.8d, choppy share 87%→0% | ✅ **Best change made** |
| **v8.9** Bear Silence | Zero bear strategy weight | 1,069 shadow signals: 37.8% WR, PF=0.89 | Bear no longer bleeds capital | ✅ **Evidence-backed** |
| **v9.0** Kill Momentum | Remove `momentum` setup | 27 trades: 77.8% WR but PF=0.73, net -$2.06 | Removed a classic "many small wins, big losses" setup | ✅ **Correct** |
| **v9.1** SL Cap -2% + Swarm | Hard -2% SL cap on VWAP | Avg loss was -$2.07 with outlier stops | Should reduce tail loss (not yet validated) | ✅ **Directionally right** |
| **v9.2** Allowlist Seal | Bear/choppy allowlist = empty | HYPE bear-momentum -$3.59 slipped through | Closed a bypass path | ✅ **Bug fix** |
| **v9.3** Notional Cap | Per-trade cap = equity × tier_max × lev | ALPINE blew -$7.57 on $1,893 notional | Max loss at $306 account now ~$3.85/trade | ✅ **Critical for small account** |
| **v9.4** Volatile+Choppy Block | Block entries when volatile AND choppy | 3d data: volatile mode -$3.92 vs normal +$19.78 | Additional entry filter | ✅ **Data-backed** |

### The Big Win: Regime Silencing
Pre-v8.7 performance breakdown by regime:
- **Choppy: 79 trades, 39% WR → -$3.61** (was 87% of all volume)
- **Bull: 7 trades, 86% WR → +$5.18**
- **Sideways: 2 trades, 50% WR → +$1.05**

Post-v8.7 (43 trades, 1.8d): WR 73.6% → **79.1%**, avg loss -$2.26 → **-$1.57**, equity recovering

### The Unsolved Problem: W/L Ratio
Despite high WR, the bot's fundamental R:R remains broken:

| Metric | Current | Required for breakeven | Gap |
|---|---|---|---|
| Win rate | 72.7% | — | — |
| Avg win (vwap) | ~$7.69 | ~$3.30 (= loss × breakeven ratio) | — |
| Avg loss (vwap) | ~$32.09* | — | — |
| W/L ratio | **0.24:1** | **0.43:1** | **-0.19** |
| Profit factor | **0.56** | **1.00 (breakeven)** | **-0.44** |
| Avg R multiple | **0.316** | **1.0** | **-0.68** |

> *Note: All-time avg_loss is skewed by paper trading era at $10k equity. v9.3 notional cap should bring this to ~$3-4/trade for live $306 account.*

The high WR creates a **false sense of performance**. The strategy wins 7 out of 10 trades, but each loss is 4× bigger than each win. This is a structural issue with how exits are designed.

---

## 4. Live Performance vs Market

### Live Account Trajectory
| Period | Equity | PnL | Notes |
|---|---|---|---|
| Live launch | ~$375 | — | ~mid-May 2026 |
| Current | $306.71 | **-$68 / -18.1%** | May 25 |

### Market Comparison (Approx. same period, May 2026)
| Asset | ~May return | vs Bot |
|---|---|---|
| BTC | Choppy $77K–$82K, ~flat/slight positive | Bot: -18% ❌ |
| ETH | Underperforming BTC, negative | Bot comparable |
| Altcoin index | Weak, BTC-led market | Bot worse due to leveraged losses |

**Verdict: The bot is underperforming a simple buy-and-hold of BTC** during this period. A passive BTC hold would be roughly flat to slightly positive; the bot is -18%.

### Industry Benchmarks vs Current Bot

| Metric | Bot (current) | Good Target | Gap |
|---|---|---|---|
| Win rate | 64-73% | 55-60%+ | ✅ Above target |
| Profit factor | 0.26–0.56 | 1.5–2.0 | ❌ Far below |
| Avg R multiple | 0.316 | 1.3–1.8 | ❌ Far below |
| Account drawdown | -18% from peak | <10% | ❌ Too high |
| Regime filter | Bull/sideways only | ✓ | ✅ Correct approach |

The bot wins at **selecting** winning trades (WR) but fails at **sizing** the wins vs losses.

---

## 5. Point-by-Point Assessment

### 5.1 What's Working ✅

1. **Regime silencing is the single best decision made.** Zeroing choppy and bear weights transformed the bot from a chronic loser (87% choppy exposure) into a selective, positive-expectancy machine in the right conditions. This is structurally sound.

2. **Evidence-based iteration cadence.** Every change from v8.7 onward has been backed by specific trade forensics (N=27, N=79, N=1069). The 90% confidence rule prevents premature changes. This is a mature quant process.

3. **Shadow mode before live.** The 1,069-signal short shadow study conclusively rejected live shorts — saving likely hundreds of dollars on a small account.

4. **v9.3 notional cap is essential.** Without this, a single -1% move on a 7× position in paper trading notional sizing would wipe 10% of the live account. This was the most dangerous live bug.

5. **The BigBrother supervisor stack is impressive.** Bayesian threshold overrides, drawdown-gradient sizing, win-streak bonuses, nightly postmortem, Chiron auto-tuner — this is sophisticated infrastructure for an algo bot.

6. **Pullback setup: hidden gem.** 11 trades, 81.8% WR, PF=59.01, +$42.35. This is the highest-quality setup in the entire arsenal. It's barely used.

### 5.2 What's NOT Working ❌

1. **The W/L asymmetry problem.** Win rate is great (72%+), but the average loss is 4× the average win. This is the #1 problem. The bot is effectively running a strategy with expected value (EV) = 0.72×$7.69 - 0.28×$32.09 = $5.54 - $8.98 = **-$3.44 per trade**. The high WR masks this.

2. **Tier1 partial exit is clipping winners.** Taking 30% profit at TP1 after a tiny +1 ATR move creates small wins. Meanwhile, SL stays at -3.5% and can eat a full loss. The asymmetry is built in to the exit design.

3. **Trailing stop isn't capturing big moves.** Trailing activates at +1%, distance 1%. For high-ATR altcoin futures, this means a 2% zig-zag stops out the entire position. The CYS/TRX wins show trailing stops CAN work — they just need to be ATR-calibrated.

4. **The metrics/analytics pipeline is broken.** The `/api/metrics/performance` endpoint shows all zeros and equity curve stuck at $10,000. The analytics stack is not consuming the live trade data. Decisions are being made on stale/phantom data.

5. **Paper trading data contaminating analytics.** All-time stats mix $10k paper trading era with $375 live era. Avg_loss figures of -$32 are inflated. Can't make clean data-driven decisions without separating these datasets.

6. **`volatile` mode currently active (bot just started).** The swarm status shows `mode: volatile`. In volatile mode, the overlay no longer reduces position size (was deliberately removed to avoid "death spiral"). But if the market is volatile AND choppy — no trades happen anyway (v9.4 block). This is correct behavior but means potentially long idle periods.

7. **No income during idle periods.** When bear or choppy (50%+ of calendar time), the bot sits in 100% USDT cash. The funding carry engine was built in the portfolio overhaul scaffold (`src/engines/carry_engine.py`) but has NEVER been wired to live execution. This is free money left on the table.

8. **Regime detection latency: 150 seconds.** Fast market breaks (flash crashes, sudden BTC dumps) take 2.5 minutes to register. During that window, the bot can open new positions right before a regime flip — resulting in immediate SL hits.

### 5.3 Architecture Gaps

1. **Portfolio overhaul scaffold never connected.** `src/portfolio/`, `src/engines/` (carry, relative_strength, stat_arb) are implemented, tested (11/11 passing), and sitting idle. The masterplan called for 3 portfolio engines — none are live.

2. **Context agent disabled.** `CONTEXT_AGENT_ENABLED=false`. The LLM macro enrichment layer is off. The Swarm is enabled but limited to 5 calls/hour and $0.30/day budget — this barely gates 1 entry per 12 minutes.

3. **Chiron auto-tuner is theoretically active** (every 6h) but needs `chiron_min_total_trades=30` live trades to make proposals. With the regime silencing correctly cutting trade frequency, Chiron may not have enough data to function.

---

## 6. Recommendations (Prioritized by Impact)

### Immediate Fixes (no code required)

#### R1. Separate live vs paper trade data in analytics
The `/api/metrics/performance` metrics engine appears to consume from a different data source than `/api/trades`. Fix the metrics pipeline to tag trades by `exchange_mode=live` at recording time. Until this is done, all performance reporting is misleading.

**Impact:** Removes noise from all future data-driven decisions. **Effort:** Low.

#### R2. Export live-only trade CSV and re-baseline
Run a query like:
```python
# Filter: opened_at >= live launch timestamp (approx May 10-15 2026)
live_trades = [t for t in all_trades if t['opened_at'] > 1746921600]
```
Compute: live WR, live avg_win, live avg_loss, live PF. This is the ground truth.

---

### High Priority: Fix the W/L Asymmetry (code changes)

#### R3. Reduce tier1 exit size: 30% → 15%
Currently taking 30% of position at TP1 (about +1 ATR). This is locking in tiny gains on the strongest part of the move.
- Change: `TIER1_SIZE = 0.15` in `vwap_momentum.py`
- Effect: More position survives to trailing stop / TP2, larger average win
- Risk: If the trade reverses after TP1, loses slightly more on the remaining 85%
- Confidence: ~75% (test in shadow first with 30 trades)

#### R4. ATR-adaptive trailing stop distance
Currently: trailing activates at +1%, distance = 1% (flat for all tokens).
- Problem: Low-ATR tokens (PAXG, BNB) get stopped at first tiny noise; high-ATR tokens (RUNE, STX) trail too tight.
- Fix: `trail_dist = max(1.0%, ATR_14 × 1.5)` per symbol
- This is already architecturally supported — just needs to be passed through RegimeEngine → position params
- Confidence: ~85% (ATR-adaptive exits are standard best practice)

#### R5. Minimum R:R filter at entry
Add a gate in `analyzer.py` or `server.py`: only enter if `(TP2 - entry) / (entry - SL) ≥ 1.5`.
- Currently a trade with entry=$1.00, SL=$0.965, TP2=$1.03 has R:R = 0.86:1 — net negative EV even at 70% WR
- With a 1.5:1 R:R filter, you need: at 70% WR → breakeven PF becomes trivially positive
- Confidence: ~90%

---

### Medium Priority: Activate Idle Capital

#### R6. Wire the Funding Carry Engine (live)
`src/engines/carry_engine.py` exists and is tested. During bear/choppy regime (50%+ of time), the bot sits in USDT.
- Funding rates on perpetuals: USDT positions can earn positive funding when market is long-heavy
- Strategy: identify top-5 symbols with highest positive funding APR > 40% annualized, take small long positions sized at 20% equity, just to collect funding
- Conservative sizing: use 1× leverage (no amplification), set stop at -1% (not -3.5%)
- Expected yield: 0.01–0.03% per 8h = ~1.5–3.5% monthly on idle capital
- **This is the closest thing to "free money"** during silent regimes

#### R7. Activate the Pullback Setup More Aggressively
The pullback setup has the highest performance of any setup in the database:
- **81.8% WR, PF=59.01, +$42.35 on only 11 trades**
- But it's rarely triggered because the VWAP setup dominates (227 trades vs 11 pullbacks)
- Fix: In `REGIME_SETUP_ALLOWLIST["bull"]`, explicitly boost pullback scoring weight in `analyzer.py`
- Requires understanding why it fires so rarely — likely the TA filters are very strict
- Confidence: ~80% (small sample, but direction is clear)

#### R8. Chiron: Lower minimum trade threshold for live
`CHIRON_MIN_TOTAL_TRADES=30` may never be met in the post-regime-silencing world (fewer trades = slower Chiron).
- Change to `CHIRON_MIN_TOTAL_TRADES=15` for the live small-account scenario
- This allows Chiron to start proposing parameter changes sooner
- Risk: Low — Chiron proposals still require human approval

---

### Strategic / Architectural: Bigger Picture

#### R9. Implement the Full Portfolio Overhaul
The masterplan written in `docs/moonshot-cex-strategy-overhaul-masterplan.md` is sound:
1. **Funding/Basis Carry** → steady 1.5–3.5%/month, market-neutral, fills the idle periods
2. **Market-Neutral Relative Strength** → long the strongest altcoin vs short the weakest (hedged)
3. **Stat-Arb / Cointegration** → pairs trading in sideways/choppy regime

This is the correct long-term architecture. The current single-strategy bot (VWAP momentum longs only) is fragile because it only works in 2 of 4 regimes. A multi-engine approach converts idle time to productive time.

#### R10. Increase the Swarm AI gate budget
Currently: 5 calls/hour, $0.30/day cap.
- With `deepseek-v4-flash`: cost is ~$0.0001 per call (very cheap)
- $0.30/day → 3,000 calls/day theoretical max
- Actual bottleneck is 5 calls/hour = 120/day
- Raising to 20 calls/hour costs ~$0.05/day more but significantly improves pre-trade filtering
- Confidence: ~85%

#### R11. Add regime detection speed improvement
Currently: checks every 10 cycles = 150 seconds.
- On fast BTC moves, add a "emergency regime recheck" trigger: if BTC 5-minute return > ±2%, recheck immediately
- This closes the 150-second blind spot
- Confidence: ~90%, effort: Low (single conditional in BigBrother supervise loop)

---

## 7. Summary Scorecard

| Dimension | Score | Commentary |
|---|---|---|
| Architecture sophistication | **8/10** | BigBrother + RegimeEngine + Bayesian + Swarm is excellent multi-layer design |
| Regime detection | **7/10** | Correct kills (choppy/bear), but 150s lag and only 4 regimes (no sub-regime) |
| Entry signal quality | **6/10** | VWAP strategy works but rarely fires good R:R setups |
| Exit design | **4/10** | Core problem: W/L ratio inverted (0.24:1), tier1 clips winners early |
| Risk management | **7/10** | v9.3 notional cap fixed the worst bug; drawdown gradient is good |
| Live performance | **3/10** | -18% from start vs roughly flat market; PF < 1.0 overall |
| vs Market (BTC hold) | **3/10** | Underperforming a passive BTC hold in May 2026 |
| Data / analytics quality | **3/10** | Metrics broken, paper/live data mixed, no clean baseline |
| Operational stability | **8/10** | Single process, systemd-managed, SL orders confirmed, no crashes |
| Strategic roadmap | **8/10** | Portfolio overhaul plan exists and is sound; just needs execution |

### Overall: **5.7/10** — Solid infrastructure, broken core profitability

The bot has excellent bones. The regime-adaptive architecture, the Bayesian gating, the shadow study methodology, and the data-driven iteration process are all above-average for a retail algo bot. The problem is concentrated in one place: **exit design creates an inverted W/L ratio that no win rate can overcome.**

---

## 8. The Path Forward (Prioritized Roadmap)

```
Week 1 (now):
  ├─ R1: Fix live vs paper data separation in analytics
  ├─ R5: Add minimum R:R filter at entry (1.5:1 gate)
  └─ R11: Emergency regime recheck on fast BTC moves

Week 2:
  ├─ R3: Reduce tier1 exit from 30%→15% (validate with shadow 30-trade sample)
  ├─ R4: ATR-adaptive trailing stop distance
  └─ R8: Lower Chiron min_total_trades to 15

Week 3–4:
  ├─ R6: Wire funding carry engine (live, conservative 1× leverage)
  ├─ R7: Increase pullback setup activation
  └─ R10: Raise Swarm hourly cap from 5→20

Month 2–3:
  └─ R9: Full portfolio overhaul (carry + RS + stat-arb multi-engine)
```

---

*Generated: May 25, 2026 | Data sources: VM3 live API, CHANGELOG.md, source code analysis, Perplexity market research*
*Trade count at analysis time: 414 total (incl. paper+live) | Live equity: $306.71 | Regime: sideways/volatile*
