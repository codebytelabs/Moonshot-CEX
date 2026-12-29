# Moonshot-CEX v10 ("Apex Crypto") — Master Upgrade Plan, 5-Year Quant Audit & Parallel Burst Handoff Spec

**Date:** 2026-12-29  
**Target Repo:** `Moonshot-CEX`  
**Reference Sibling Repos Audited:** `MoonshotX` (Pulse v2.3.2 "Apex OpenDrive" + Forex Gotobi) and `MoonshotX-HedgeFund` (v2.6 "Apex Sentinel")  
**Strategy Research Input:** `docs/research-dec2026/crypto_strategies_that_actually_work_2025_2026_research.md` & `crypto_strategies.py` *(note: `crypto_strategies_claude.md` is 0 bytes)*  
**Audit Dataset:** **5 Full Years (`2022-01-01 -> 2026-12-28`, `1,823` calendar days)** of real Binance Spot/Perp `1D` + `6H` OHLCV and `8H` funding rates across **20 liquid USDT-M pairs**, with warmup from `2021-05-01`  
**Strict Walk-Forward Split:** **IS = `2022-01-01 -> 2024-12-31`** (2022 `-64.2%` crash + 2023–2024 bull) | **OOS = `2025-01-01 -> 2026-12-28`** (2025 `-6.3%` chop + 2026 `-44.3%` bear)  
**PMO Verdict:** **SHIP Moonshot-CEX v10 (`T5_Balanced_Vol35` default: Dual Momentum Top-2 Majors HRP + Hysteresis Delta-Neutral Funding Carry; `T5_Shield_Vol25` / `T5_Growth_Vol50` profiles; optional `T8` Donchian+DualMom hybrid) via 3-Wave Parallel Burst Execution (Gemini Helium High) and launch Paper Trading on VM7 (`:8003` API / `:8893` Cockpit / `moonshot_cex_apex` DB).**

---

## 1. Ground-Truth Comparative Audit Across All 3 Repos

### 1.1 Moonshot-CEX Current State (What Exists & Why It Bled)
Auditing `Moonshot-CEX` (`361` files, `5,491` Graphify nodes, `7,709` edges, branch `cursor/exit-economics-vm4-ops` with 70+ dirty/untracked files from `v9.8`–`v9.28` + `path-forward`) uncovered **7 structural root causes**:

1. **Intraday Scalping Math Was Structurally Unprofitable:** Live forensics (`data/go_live_analysis.json`, `307` live trades, `docs/handoff-path-forward-2026-07-28.md`) measured `~0.233%/day` (`~85%/yr`) commission burn, `73%` WR with `-$1.81` avg loss vs `+$0.71` avg win (`t ≈ 0.46` expectancy), and one orphan-position ghost close (`DEGEN -$2,249`). Matches 2025–2026 community audits (400k-strategy 1m perp study: `0.00%` gross edge; 100-rule Binance audit: all 41 RSI/MACD/BB mean-rev rules failed net of fees).
2. **Current Replacement (`src/portfolio/trend_sleeve.py`) Is Too Naive:** Equal-weight 50-day simple return sign across 5 coins (`BTC, ETH, SOL, ADA, DOGE`), weekly rebalance, no EMA200 regime filter, no volatility targeting, no trailing stops, no HRP, no drawdown governor. Our 5-year Binance backtest proved it suffers **`-59.3%` MaxDD (`-57.6%` in 2022), `0.29` Sharpe, `0.06` Calmar** — barely better than raw BTC HODL (`-66.9%` MaxDD).
3. **Stale Warehouse:** `data/warehouse/ohlcv/*.parquet` stopped on **`2026-05-05`** (7+ months stale) and holds only 5 symbols with zero funding history populated.
4. **Toy Funding Carry Stub (`src/engines/live_carry_engine.py`):** Ignores `open_interest_usd` (`0.0`), ignores spot-vs-perp basis, uses single-point `lastFundingRate` instead of 24h/72h rolling averages, lacks hysteresis exit, has no maker-limit execution, and does not pair real spot+perp legs or accrue 8h funding.
5. **Broken Statistical Validation (`src/research/`):** `monte_carlo.py` uses **IID trade resampling** (destroys volatility clustering); `walk_forward.py` splits static PnL lists instead of bar-level OOS simulations; exact Bailey & López de Prado Deflated Sharpe Ratio (`DSR`) is missing.
6. **Outdated Bayesian & Reconciliation Stack:** `src/bayesian_engine.py` uses flat `alpha=0.05` EMA without Beta-Bernoulli exponential decay or MongoDB persistence. `backend/server.py` (6,399 lines) tightly couples 12 intraday agents + Redis + Next.js.
7. **Broken Test Baseline Today:** `pytest` fails at collection on two immediate bugs:
   - `src/bigbrother.py:186` → `NameError: name 'Any' is not defined`
   - root `test_db.py:2` → opens hardcoded `/home/ubuntu/moonshot-cex/data/bot.db` on import
   - Plus 23 failures / 7 errors across legacy live-connectivity/v9.x drift tests (`285` passing).

### 1.2 Winning Mechanisms Harvested From `MoonshotX` & `MoonshotX-HedgeFund`
Following the **Ponytail Ladder** (reuse proven institutional patterns, zero reinvention):

| Mechanism | Proven Source Repo | Proven Impact | How Moonshot-CEX v10 Adapts It |
|---|---|---|---|
| **Ledoit-Wolf Shrinkage + Exact López de Prado HRP** | `MoonshotX-HedgeFund/backend/fund/allocator.py` | **+3.6%/yr CAGR, +0.22 Sharpe, +4.5%/yr OOS CAGR** in our CEX V3 ablation (`S1` vs `NoHRP`) | Monthly Ledoit-Wolf + HRP (`365`-day crypto annualization) over Core-5 liquid majors (`BTC, ETH, SOL, BNB, XRP`); USDT & Carry excluded from variance tree |
| **3-Horizon Fast Volatility + V-Recovery Drawdown Governor** | `MoonshotX-HedgeFund v2.5` (`allocator.py`, `regime.py`) | Cut HedgeFund MaxDD `-19.3% -> -13.0%`; cut CEX BiDir MaxDD `-33.0% -> -24.0%` | `max(vol_90d, vol_30d, 0.85 * vol_7d)`; 2-step crypto DD governor (`-9%` → `0.70x` L1, `-15%` → `0.40x` L2); V-Recovery release when `BTC > 20-SMA & ret_20d > +5% & vol_14d < 75%` |
| **Hysteresis Drift-Band Rebalancer** | `MoonshotX-HedgeFund` (`rebalancer.py`) + `crypto_strategies.py` | Cuts turnover 3–5× while keeping tracking tight | `6%` drift hysteresis band (`abs(target - held) > 0.06` or full exit to `0`); sell-overweight first, then buy-underweight; `$15` min dust floor |
| **Ground-Truth NAV Tie-Out & Fill Reconciler** | `HedgeFund/nav_tieout.py` + `Pulse/fill_reconciler.py` | Eliminates silent DB-vs-broker PnL divergence (`break_count == 0`) | Reconciles `cash + spot_mv + perp_margin + perp_upnl + funding_accrued - fees == reported_nav` within `$0.05` (kills DEGEN `-$2,249` ghost-PnL class bugs forever) |
| **Deterministic Cadence Scheduler + Watermark Hydration** | `HedgeFund/scheduler.py` | Zero spam polling; restarts never skip scheduled cycles | UTC-anchored `ApexScheduler`: Daily `00:05 UTC` Trend rebalance, `00:02/08:02/16:02 UTC` 8H Carry settlement & idle-cash sweep, `15m` Risk Sentinel, Weekly `Sun 01:00 UTC` audit |
| **Circular Block Bootstrap MC + Exact BLdP DSR** | `Pulse v2.3` (`stats.py`, `monte_carlo.py`, `bootstrap_ci.py`) | Honest OOS overfitting & tail-DD measurement (`2,000` paths) | `7`-day circular block bootstrap MC (`365`-day horizon) + exact `deflated_sharpe_bldp()` (`365`-day annualization) + `data/apex_v10_quant_audit.json` served via `/api/apex/audit` |
| **Beta-Bernoulli Exponential-Decay Tracker** | `Pulse v2.3` (`bayesian_engine.py`) | Regime/sleeve calibration without blocking mechanical rules | Tracks sleeve hit-rate & realized R (`_DECAY=0.985`, Mongo-persisted) for diagnostics & 30-day promotion gates |
| **Lean Single-Process FastAPI + Static Cockpit** | `MoonshotX-Forex` (`:8004`/`:8894`) | `~120 MB` RAM, zero Redis, zero Node process, safe WS broadcast | Clean `src/apex/` + `backend/apex_server.py` (`:8003`) + static `frontend/apex/index.html` (`:8893` via Nginx) + shared `moonshot-mongo` (`moonshot_cex_apex` DB) |

---

## 2. Empirical 5-Year Binance Quant Audit & Single-Variable Ablations (`2022-01-01 -> 2026-12-28`)

All tests enforce **strict next-bar execution** (`weight.shift(1)`), **realistic costs** (`12 bps`/side = `24 bps` RT spot; `10 bps`/side = `20 bps` RT perp; `12 bps` RT maker carry), **2× cost stress** (`48 bps` RT spot, `40 bps` RT perp, `24 bps` RT carry), **real historical 8H Binance funding**, **2,000-path 7-day circular block bootstrap MC**, and **Bailey & López de Prado `DSR(M=12)`**. Full data persisted at [apex_v10_quant_audit.json](../data/apex_v10_quant_audit.json).

### 2.1 Single-Variable Ablations & Rejected Ideas

| Variant | Mechanism Tested | 5Y CAGR | 5Y Sharpe | IS 22–24 Shp | OOS 25–26 Shp | OOS 25–26 CAGR | 5Y MaxDD | Calmar | Ann TO% | Verdict |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `BM_BTC_HODL` | Buy & Hold BTC Spot | `+1.2%` | `0.28` | `0.70` | `-0.48` | `-27.7%` | `-66.9%` | `0.02` | `0%` | **BENCHMARK** |
| `V0_Current_TrendCore` | Current `trend_sleeve.py` (50d sign, eq-wt 5 coins) | `+3.6%` | `0.29` | `0.38` | `+0.12` | `-1.7%` | `-59.3%` | `0.06` | `~180%` | **REPLACED** |
| `S1_NoHRP` | Multi-lookback Donchian Ensemble **without** HRP | `+5.7%` | `0.51` | `1.03` | `-0.32` | `-4.3%` | `-15.1%` | `0.38` | `165%` | **REJECT (HRP adds +3.6%/yr)** |
| **`S1A_Don20_10_EMA200_HRP`** | **Donchian 20/10 + EMA200 + 8% Trail + Monthly LW-HRP** | **`+7.1%`** | **`0.77`** | **`1.26`** | `-0.07` | `-1.0%` | **`-13.3%`** | **`0.54`** | `565%` | **KEEP (50% Core)** |
| **`S1B_DonEns_Fast6_HRP`** | **6-Lookback Donchian `[10,20,40,80,120,200]` + LW-HRP** | **`+9.5%`** | **`0.76`** | **`1.18`** | `+0.01` | `-0.5%` | **`-13.4%`** | **`0.70`** | `300%` | **KEEP (50% Core)** |
| **`S1_Blended_Trend_HRP`** | **50/50 Blend `S1A + S1B` + 3H Vol + V-Recovery DD Gov** | **`+8.3%`** | **`0.76`** | **`1.11`** | **`+0.17`** | **`+1.3%`** | **`-13.2%`** | **`0.63`** | `401%` | **CORE SLEEVE 1** |
| `S2_Adaptive6H_V2` | 6H AdaptiveTrend 70/30 (`arXiv:2602.11708`, 20 coins) | `+3.9%` (`+0.4%` @2x) | `0.41` (`0.10` @2x) | `0.51` | `+0.25` (`-0.10` @2x) | `+2.2%` (`-1.7%` @2x) | `-17.0%` | `0.23` | **`3,418%`** | **SHADOW ONLY (2x cost kills it)** |
| `S2_CrisisBearShort_1D` | 1D Regime-Gated Bear Shorts (`BTC < EMA200`) | `-0.7%` | `-0.15` | `-0.09` | `-0.22` | `-1.3%` | `-9.8%` | `-0.08` | `72%` | **REJECT (short-squeeze bleed)** |
| **`S3_CarryHyst_1x_12bps`** | **Hysteresis Delta-Neutral Funding Carry (1x, 20 perps)** | **`+3.0%`** | **`10.46`** | **`13.26`** | **`+6.18`** | **`+0.9%`** | **`-0.3%`** | **`11.29`** | `1,221%` | **CORE SLEEVE 2 (DSR=1.000)** |
| **`S3_CarryHyst_1x_24bps`** | **Hysteresis Carry @ 2× Cost Stress (`24 bps` RT)** | **`+2.2%`** | **`6.97`** | **`10.10`** | **`+0.78`** | **`+0.2%`** | **`-0.8%`** | **`2.68`** | `1,221%` | **PASSES 2× STRESS (DSR=1.000)** |

### 2.2 Expanded 8-Strategy Tournament + 5,000-Path Markov Regime-Switching MC & Adversarial Stress

Running an 8-candidate head-to-head tournament (every candidate paired with Monthly LW-HRP + 3H Fast Vol + V-Recovery DD Governor + Idle-Cash Hysteresis Carry) uncovered a **strictly dominant, simpler champion (`T5_DualMomentum_Top2_HRP`)** that beat Donchian-only (`T1`) on every single risk-adjusted and OOS metric:

| Candidate (+Idle Carry 1x) | 5Y CAGR | 5Y Sharpe | IS 22–24 Shp | OOS 25–26 Shp | OOS 25–26 CAGR | 2× Cost Shp | 5Y MaxDD | Calmar | DSR(16) | Bear-Markov 5K DD95 | Verdict |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| **`T5_DualMomentum_Top2_HRP` (`Vol30`)** | **`+10.9%`** | **`1.16`** | `1.47` | **`+0.54`** | **`+3.6%`** | **`1.01`** | **`-9.8%`** | **`1.12`** | **`0.832`** | **`-10.4%`** | **CHAMPION (SLEEVE 1 DEFAULT)** |
| **`T8_Donchian_plus_DualMom` (`Vol30`)** | **`+11.1%`** | **`1.14`** | **`1.58`** | `+0.33` | `+2.5%` | **`1.04`** | **`-9.6%`** | **`1.16`** | `0.779` | `-12.6%` | **OPTIONAL HYBRID MODE** |
| `T1_BlendedDonchian_HRP` | `+10.5%` | `0.93` | `1.37` | `+0.22` | `+1.8%` | `0.83` | `-13.0%` | `0.81` | `0.610` | `-16.2%` | Superseded by `T5`/`T8` |
| `T3_Carver_EWMAC_CTA_HRP` | `+10.6%` | `0.87` | `1.27` | `+0.18` | `+1.4%` | `0.79` | `-11.4%` | `0.92` | `0.560` | `-17.6%` | Rejected |
| `T6_SuperEns_Don_EWMAC_Kelt` | `+10.9%` | `0.89` | `1.30` | `+0.09` | `+0.4%` | `0.82` | `-12.7%` | `0.86` | `0.573` | `-17.9%` | Rejected |
| `T4_Keltner_ATR_EMA200_HRP` | `+14.1%` | `0.91` | `1.37` | `-0.07` | `-1.5%` | `0.85` | `-16.1%` | `0.88` | `0.594` | `-21.2%` | Rejected (OOS negative) |
| `T2_Moskowitz_TSMOM_HRP` | `+9.3%` | `0.87` | `1.40` | `-0.15` | `-1.8%` | `0.78` | `-13.0%` | `0.72` | `0.556` | `-16.4%` | Rejected (OOS negative) |

#### Selected `T5` Pareto Frontier Profiles & ±20% Parameter Stability

| Profile | 5Y CAGR | 5Y Sharpe | IS Shp | OOS 25–26 Shp | OOS 25–26 CAGR | 2× Cost Shp | 5Y MaxDD | Calmar | DSR(16) | Bear-Markov 5K DD95 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `BM_BTC_HODL` | `+1.2%` | `0.28` | `0.70` | `-0.48` | `-27.7%` | — | `-66.9%` | `0.02` | `0.149` | `-67.2%` |
| **`T5_Shield` (`Vol25`)** | **`+10.5%`** | **`1.20`** | **`1.53`** | `+0.46` | `+2.5%` | **`1.05`** | **`-9.5%`** | `1.11` | **`0.852`** | **`-9.9%`** |
| **`T5_Balanced` (SELECTED DEFAULT `Vol35`)** | **`+13.1%`** | **`1.18`** | **`1.50`** | **`+0.52`** | **`+4.0%`** | **`1.03`** | **`-11.1%`** | **`1.18`** | **`0.842`** | **`-12.4%`** |
| **`T5_Growth` (`Vol50`)** | **`+15.5%`** | `1.08` | `1.27` | **`+0.73`** | **`+8.5%`** | `0.95` | `-16.3%` | `0.95` | `0.747` | `-17.9%` |
| `T5_Stab_Minus20pct` (`lb=48/96`) | `+9.0%` | `1.00` | `1.38` | `+0.29` | `+2.0%` | `0.75` | `-9.2%` | `0.98` | `0.667` | `-12.7%` |
| `T5_Stab_Plus20pct` (`lb=72/144`) | `+10.8%` | `0.99` | `1.35` | `+0.24` | `+1.6%` | `0.87` | `-10.6%` | `1.02` | `0.691` | `-13.8%` |

#### Adversarial Black-Swan Stress Suite (`T5` Champion vs `BTC HODL`)
1. **FTX/LUNA `-45%` 48h Flash Crash (injected at peak bull exposure):** Portfolio hit **`-4.52%`** with 15-min Sentinel CB (`-14.52%` even without CB) vs BTC `-45.0%`.
2. **24-Month Double-Bear (`2022` + `2026` glued back-to-back):** Champion total return **`-5.99%` (`-9.02%` MaxDD)** vs BTC **`-79.99%`**.
3. **Sudden `-30%` APR Negative-Funding Cascade (7 days):** Carry sleeve hit **`-0.037%`** with `-0.02%` emergency single-epoch cut (`-0.092%` without).
4. **5× Spread / Liquidity Freeze (`120 bps` RT spot):** Still **`+7.62%` 5Y CAGR, `0.837` Sharpe, `-11.64%` MaxDD**.

### 2.3 Year-by-Year Breakdown (`T5` Champion vs `T8` vs `BTC HODL`)

| Strategy | 2022 (`BTC -64.2%`) | 2023 (`BTC +155.9%`) | 2024 (`BTC +120.6%`) | 2025 (`BTC -6.3%`) | 2026 (`BTC -44.3%`) |
|---|---:|---:|---:|---:|---:|
| `BM_BTC_HODL` | `-64.2% (-1.28)` | `+155.9% (+2.35)` | `+120.6% (+1.75)` | `-6.3% (+0.05)` | `-44.3% (-0.93)` |
| **`T5_DualMomentum_Top2_HRP`** | **`-3.2% (-0.72)`** | **`+35.2% (+2.10)`** | **`+19.6% (+1.89)`** | **`+10.5% (+1.25)`** | **`-3.0% (-0.54)`** |
| **`T8_Donchian_plus_DualMom`** | **`-2.4% (-0.64)`** | `+20.8% (+1.66)` | **`+36.8% (+2.46)`** | `+8.9% (+0.88)` | `-3.6% (-0.58)` |

> **Strict Guardrails — DO NOT BUILD (Empirically Disproven):**
> 1. **NO** legacy 5m/15m intraday scalping, VWAP breakout, RSI/MACD/BB mean-reversion, or RS chase entries allocating capital.
> 2. **NO** live capital in 6H AdaptiveTrend (`3,418%` annual turnover collapses under 2× cost stress — keep strictly `shadow_only=True` research telemetry).
> 3. **NO** directional shorts (`S2_CrisisBearShort_1D` lost `-0.7%/yr`, Sharpe `-0.15` via bear-market short squeezes; going flat + Delta-Neutral Carry dominates on every risk-adjusted metric with zero liquidation risk).
> 4. **NO** Sortino conviction-tilting on Core Trend (`gamma=0.45` degraded Sharpe and increased turnover in V2 ablation — keep pure Monthly Ledoit-Wolf HRP).
> 5. **NO** Next.js runtime, Redis container, or edits to VM7 sibling services (`:8001`/`:8889`, `:8002`/`:8890`, `:8004`/`:8894`).

---

## 3. Target System Architecture — Moonshot-CEX v10 ("Apex Crypto")

### 3.1 Architecture Diagram

```
                        Binance Public REST (Zero-Key Paper) / Authenticated CCXT (Live)
                        [api.binance.com/api/v3]  +  [fapi.binance.com/fapi/v1]
                                                    │
                                                    ▼
                                    ┌───────────────────────────────┐
                                    │   src/apex/market_data.py     │
                                    │ 1D/6H OHLCV + 8H Funding +    │
                                    │ Live Spot/Perp Basis & Spread │
                                    └───────────────┬───────────────┘
                                                    │
                 ┌──────────────────────────────────┼──────────────────────────────────┐
                 ▼                                  ▼                                  ▼
   ┌───────────────────────────┐    ┌───────────────────────────────┐    ┌──────────────────────────┐
   │ Sleeve 1: DualMom HRP     │    │ Sleeve 2: Idle-Cash Carry     │    │ Shadow Research (0% Cap) │
   │ • Top-2 of 5 Majors (Spot)│    │ • Delta-Neutral Spot+Perp 1x  │    │ • Adaptive 6H 70/30      │
   │ • 0.5*60d + 0.5*120d > 0  │    │ • 24h & 72h >= 9.5% APR Entry │    │ • Forward-Marked Shadow  │
   │ • Price > EMA200 Gate     │    │ • 72h < 0.5% Hysteresis Exit  │    │   Audit & BLdP DSR Gate  │
   │ • Monthly LW-HRP + 3H Vol │    │ • Emergency < -0.02% 8h Cut   │    └──────────────────────────┘
   │ • V-Recovery DD Governor  │    │ • +12% APR Rotation Buffer    │
   └─────────────┬─────────────┘    └───────────────┬───────────────┘
                 │   w_trend (0..100%)              │   idle = 1 - sum(w_trend)
                 └─────────────────┬────────────────┘
                                   ▼
                 ┌──────────────────────────────────────────────────┐
                 │  src/apex/rebalancer.py + src/apex/broker.py     │
                 │  • 6% Hysteresis Drift Band, $15 Dust Floor      │
                 │  • Sell-First -> Buy-Second Atomic Sequencing    │
                 │  • PaperExchangeBroker (Spread+Fees+8h Funding)  │
                 │  • BinanceLiveBroker (Double-Locked OFF Default) │
                 └─────────────────────────┬────────────────────────┘
                                           │
                 ┌─────────────────────────┼─────────────────────────┐
                 ▼                         ▼                         ▼
   ┌──────────────────────────┐ ┌──────────────────────┐ ┌───────────────────────────┐
   │  src/apex/reconciler.py  │ │ src/apex/sentinel.py │ │  src/apex/scheduler.py    │
   │  • Ground-Truth NAV      │ │ • 15m Flash-Crash CB │ │  • Daily 00:05 UTC Trend  │
   │    Tie-Out (< $0.05)     │ │ • Perp Margin Guard  │ │  • 8H Carry & Settlement  │
   │  • Beta-Decay Tracker    │ │ • Neg-Funding Cut    │ │  • Weekly Audit & Tie-Out │
   │  • 30d Promotion Gate    │ │ • Mongo Watermarks   │ │  • $0/day LLM Core        │
   └─────────────┬────────────┘ └──────────┬───────────┘ └─────────────┬─────────────┘
                 └─────────────────────────┼───────────────────────────┘
                                           ▼
                 ┌──────────────────────────────────────────────────────┐
                 │ backend/apex_server.py (FastAPI 127.0.0.1:8003)      │
                 │ MongoDB: moonshot_cex_apex (shared moonshot-mongo)   │
                 │ Nginx :8893 -> frontend/apex/index.html + /api + /ws │
                 │ Footprint: ~120 MB RAM, 0 Redis, 0 Node              │
                 └──────────────────────────────────────────────────────┘
```

### 3.2 Key Architectural Decisions (ADRs)
- **ADR-001 (Clean Isolation of `src/apex/` + `backend/apex_server.py`):** Legacy 6,399-line `backend/server.py` intraday stack stays frozen/archived (no destructive rewrites). All v10 Apex Crypto logic lives cleanly under `src/apex/` + `backend/apex_server.py` + `frontend/apex/index.html`, reusing `src/research/{warehouse,cost_model,promotion_gates}.py` and `src/exchange_ccxt.py`.
- **ADR-002 (Spot Longs + Delta-Neutral Carry Only; Zero Directional Shorts):** Long directional exposure executes on **Spot** (`0` funding drag — avoids paying bull-market funding!). Idle USDT automatically sweeps into **1× Isolated Spot-Long / Perp-Short Funding Carry** (`0.50×` capital efficiency, zero liquidation risk, `Sharpe 10.46`, `DSR 1.000`).
- **ADR-003 (Zero-Key Paper Trading on VM7):** `PaperExchangeBroker` consumes live public Binance Spot + USD-M Futures market data (`klines`, `ticker/bookTicker`, `premiumIndex`, `fundingRate`, `openInterest`) with zero API credentials required, simulating exact bid/ask spread crossings, `2 bps` maker / `5 bps` taker fees, realistic `5 bps` slippage, and exact `00:00/08:00/16:00 UTC` funding cashflows.
- **ADR-004 (Double-Locked Live Arming & 30-Day Promotion Gate):** Live orders require **both** `APEX_EXECUTION_MODE=live` **and** `APEX_LIVE_ARMED=true` plus passing `PaperPromotionGate` (`>= 30` calendar days paper runtime, `>= 30` funding settlement epochs, `0` NAV tie-out breaks, `0` failed unwinds, realized DD within MC `DD95`).
- **ADR-005 (VM7 Resource & Port Isolation):** VM7 (`$VM7_HOST`) has `5.3 GiB` RAM (`1.5 GiB` available) and `15 GiB` free disk. Dedicated slot: `/opt/moonshot-cex`, systemd `moonshot-cex-apex.service` (`uvicorn --workers 1` on `127.0.0.1:8003`), Nginx on `0.0.0.0:8893`, MongoDB DB `moonshot_cex_apex` inside shared `moonshot-mongo` (`127.0.0.1:27017`). Sibling ports `:8001`/`:8889` (Pulse), `:8002`/`:8890` (HedgeFund), `:8004`/`:8894` (Forex) are strictly untouched.

---

## 4. Parallel Burst Execution Matrix — 3 Waves, 10 Tracer-Bullet Tickets (Gemini Helium High)

Every burst ticket is a complete, independently verifiable vertical slice sized for one fresh **Gemini Helium High** context window. **No two agents in the same wave ever touch the same file.** Individual ticket specs live under `.scratch/apex-v10/issues/01-*.md` through `10-*.md`.

| Wave | Ticket | Burst Agent Role | Exclusive Owned Files | Blocked By | Verification Gate |
|---|---|---|---|---|---|
| **Wave 0** | `01` | **Foundation & Repo Hygiene** | `pytest.ini`, `src/bigbrother.py`, `src/apex/__init__.py`, `src/apex/config.py`, `src/apex/models.py`, `tests/apex/test_apex_config.py` | None | `pytest -q tests/apex/test_apex_config.py tests/test_bigbrother.py` green |
| **Wave 1** | `02` | **Binance Public Data & Warehouse Feed** | `src/apex/market_data.py`, `scripts/refresh_apex_warehouse.py`, `tests/apex/test_market_data.py` | `01` | Offline mocked + live smoke fetch of 1D/6H/8H funding + bookTicker spread |
| **Wave 1** | `03` | **Sleeve 1 Blended Trend + Monthly LW-HRP + DD Gov** | `src/apex/trend_signals.py`, `src/apex/allocator.py`, `tests/apex/test_trend_and_allocator.py` | `01` | Zero-lookahead tests, LW-HRP PSD check, 3H fast vol & V-Recovery release tests |
| **Wave 1** | `04` | **Sleeve 2 Hysteresis Delta-Neutral Funding Carry** | `src/apex/carry_engine.py`, `tests/apex/test_carry_engine.py` | `01` | Entry/exit hysteresis, emergency cut, +12% swap buffer, 8h accrual, margin guard |
| **Wave 1** | `05` | **Research Validation Engine (MC, BLdP DSR, Walk-Forward)** | `src/apex/stats.py`, `src/apex/backtest_engine.py`, `scripts/run_apex_audit.py`, `tests/apex/test_research_stats.py` | `01` | Exact BLdP DSR bounds, 7d block MC reproducibility, 2x cost stress & shadow 6H |
| **Wave 2A** | `06` | **Paper/Live Broker Adapter & Hysteresis Rebalancer** | `src/apex/broker.py`, `src/apex/rebalancer.py`, `tests/apex/test_broker_and_rebalancer.py` | `02, 03, 04` | 6% drift band, sell-first sequencing, spread/fee accounting, live double-lock test |
| **Wave 2A** | `07` | **NAV Tie-Out Reconciler, Beta Tracker & Promotion Gate** | `src/apex/reconciler.py`, `src/apex/bayesian_tracker.py`, `src/apex/promotion_gate.py`, `tests/apex/test_reconciler_and_gates.py` | `01` | `break_count == 0` within `$0.05`, exponential decay persistence, 30d gate rules |
| **Wave 2B** | `08` | **Deterministic UTC Scheduler & 15m Risk Sentinel** | `src/apex/scheduler.py`, `src/apex/sentinel.py`, `tests/apex/test_scheduler_and_sentinel.py` | `02, 03, 04, 06, 07` | Restart watermark idempotency, flash-crash CB, margin-health auto-rebalance |
| **Wave 3** | `09` | **Lean FastAPI Server (`:8003`) & Static Cockpit (`:8893`)** | `backend/apex_server.py`, `frontend/apex/index.html`, `tests/apex/test_apex_api.py` | `05, 08` | All 11 API routes HTTP 200, WS dead-client cleanup, cockpit renders live JSON |
| **Wave 3** | `10` | **VM7 Paper Deploy, Nginx `:8893` & DR Backup Ops** | `scripts/vm7_cex.sh`, `deploy/moonshot-cex-apex.service`, `deploy/nginx-moonshot-cex-apex.conf`, `deploy/.env.apex.example`, `tests/apex/test_deploy_config.py` | `09` | VM7 service active, RAM < 200 MB, `nav-tieout` 0 breaks, sibling ports untouched |

---

## 5. PMO Verification Gate & VM7 Paper Launch Runbook

### 5.1 Pre-Deploy Local Gate (Mandatory)
```bash
cd Moonshot-CEX
.venv/bin/python -m pytest -q tests/apex/ tests/test_bigbrother.py tests/test_path_forward_shadow.py tests/test_path_forward_trend.py
.venv/bin/python scripts/run_apex_audit.py --offline-cache data/apex_v10_quant_audit.json --verify
```

### 5.2 Safe VM7 Paper Launch Sequence (Zero Collision With Pulse / HedgeFund / Forex)
1. **Verify VM7 Headroom & Free Ports First:** Confirm `:8003` and `:8893` unbound, `available RAM >= 800 MiB`, and sibling services `:8001`/`:8002`/`:8004` healthy.
2. **Provision `/opt/moonshot-cex` & Isolated Python Venv:** Run `./scripts/vm7_cex.sh deploy` (rsyncs code cleanly with `--exclude` for `.env`, `data/`, `logs/`, `.git`, `frontend/node_modules`; creates `/opt/moonshot-cex/.venv` using Python 3.14; writes `/opt/moonshot-cex/.env` with `APEX_EXECUTION_MODE=paper`, `APEX_LIVE_ARMED=false`, `APEX_PROFILE=balanced`, `APEX_STARTING_EQUITY_USD=10000`, `MONGO_URL=mongodb://127.0.0.1:27017`, `APEX_DB_NAME=moonshot_cex_apex`).
3. **Install Systemd + Nginx Site:** Enable `moonshot-cex-apex.service` (`127.0.0.1:8003`, `MemoryMax=512M` cgroup guard so CEX can NEVER starve Pulse/HedgeFund!) and symlink `nginx-moonshot-cex-apex.conf` (`:8893`) → `nginx -t && systemctl reload nginx`.
4. **Initial Warehouse Warmup & Bootstrap Cycle:** Run `./scripts/vm7_cex.sh smoke` — pulls 20-coin `1D`/`6H`/`8H` funding history, runs dry-run rebalance preview, runs initial paper bootstrap cycle, asserts `GET /api/apex/nav-tieout` returns `passed: true, break_count: 0`, and checks `systemctl is-active moonshotx-pulse-backend moonshotx-hedgefund-api moonshotx-forex moonshot-cex-apex`.
5. **DR Backup Integration & Post-Ship Hygiene:**
   - Add `moonshot_cex_apex` dump block to `/opt/moonshotx/scripts/vm7_dr_backup.sh` *(also diagnose why `moonshotx-dr-diff.service` & `moonshotx-dr-full.service` showed `failed` during recon — inspect via `journalctl -u moonshotx-dr-full -n 40` before touching)*.
   - Run `graphify update .` in the repository root.

### 5.3 30-Day Paper-to-Live Promotion Criteria
Paper bot runs hands-off on VM7 for **30 calendar days** (`$10,000` simulated equity). Live capital (`APEX_LIVE_ARMED=true`) is unlocked **only** when `GET /api/apex/promotion-gate` reports `passed: true`:
- `calendar_days >= 30` and `carry_settlement_epochs >= 30`
- `nav_tieout_breaks == 0` (`|reported_nav - ledger_nav| <= $0.05`)
- `failed_unwinds == 0` and `critical_errors == 0`
- Realized max drawdown stays inside Monte Carlo `DD95` envelope (`-16.4%` for `balanced`, `-11.5%` for `shield`)
- Paper equity curve correlation / directional consistency vs offline backtest `>= 0.70`
- Explicit human approval + staged capital ramp (`micro $500 -> small $2k -> half -> full`).
