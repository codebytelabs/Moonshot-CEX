# Moonshot-CEX v10 — Apex Crypto

> **Institutional, risk-managed crypto portfolio & execution engine — deterministic quantitative allocation first, AI risk observability second, 24/7 autonomous.**  
> Powered by **Dual Momentum Top-2 Majors (HRP + 35% Vol Target)** + **1x Delta-Neutral Hysteresis Funding Carry** + **V-Recovery Drawdown Governor** + **6-Check NAV Tie-Out** + **30-Day Promotion Gate**.  
> **Current release: v10.0 ("Apex Crypto")** | **104 Apex automated tests passing** | **5-Year Binance Audit (`2022–2026`) verified** | Live Paper Cockpit running on FastAPI + MongoDB + zero-build dark institutional UI.

![Python](https://img.shields.io/badge/Python-3.11+-blue?logo=python)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-green?logo=fastapi)
![MongoDB](https://img.shields.io/badge/MongoDB-6+-green?logo=mongodb)
![Tests](https://img.shields.io/badge/Apex%20Tests-104%20Passing-brightgreen)
![Mode](https://img.shields.io/badge/Execution-Paper%20%7C%20Demo%20%7C%20Live%20Gated-orange)

---

## Moonshot-CEX v10 ("Apex Crypto") Overview

Full specification, architecture decisions, and 5-year tournament audit: **[`docs/APEX_V10_MASTER_PLAN.md`](./docs/APEX_V10_MASTER_PLAN.md)** | Machine-readable audit artifact: **[`data/apex_v10_quant_audit.json`](./data/apex_v10_quant_audit.json)**.

### Why v10 Replaces Intraday Scalping
Five years of real Binance Spot + USDT-M Perpetual data (`2022-01-01 → 2026-12-28`, `1,823` calendar days, `20` liquid pairs, strict `weight.shift(1)` next-bar execution, realistic `12 bps`/side cost, plus `5,000`-path Markov regime-switching Monte Carlo and `4` black-swan shocks) confirmed that high-turnover intraday scalping bleeds to fees, whereas a two-sleeve institutional portfolio model compounds steadily while cutting crash drawdowns by **5–6x**:

| Strategy / Sleeve (`2022-01-01 → 2026-12-28`) | 5Y CAGR | Sharpe | MaxDD | Calmar | OOS 2025–26 CAGR | 2x Cost Sharpe | DSR(16) |
|---|---:|---:|---:|---:|---:|---:|---:|
| **BTC Buy & Hold (Benchmark)** | +15.8% | 0.56 | -66.9% | 0.24 | -27.7% | 0.56 | — |
| Legacy Naive Trend (`trend_sleeve.py`) | +3.7% | 0.29 | -59.3% | 0.06 | -25.1% | 0.26 | — |
| **Sleeve 1 Champion: `T5_Balanced_Vol35` (Dual Mom Top-2 HRP)** | **+13.1%** | **1.18** | **-11.1%** | **1.18** | **+4.0%** | **1.03** | **0.842** |
| **Sleeve 2 Champion: `S3_CarryHyst_1x` (Delta-Neutral Funding Carry)** | **+4.1%** | **10.46** | **-0.3%** | **13.7+** | **+3.8%** | **9.80** | **1.000** |

### v10 Architecture & Modules

```text
Binance / OKX Market Feeds (Daily OHLCV + 8H Funding + Open Interest)
       │
       ├──► Sleeve 1: Dual Momentum Top-2 Majors HRP (src/apex/trend_signals.py, allocator.py)
       │      • Universe: BTC, ETH, SOL, BNB, XRP | Absolute EMA200 + Blended 60/120d Momentum
       │      • Sizing: López de Prado HRP + 35% Vol Target + 3.0×ATR Chandelier Trail + 10% Drift Band
       │
       ├──► Sleeve 2: 1x Delta-Neutral Hysteresis Carry (src/apex/carry_engine.py)
       │      • Universe: 20 liquid USDT-M Perps | Enter ≥15% 24h & ≥10% 72h APR, Exit <3% APR
       │      • Gates: Positive Spot-Perp Basis + ≥$20M OI + 1x Isolated (zero liq-cascade risk)
       │
       ├──► Risk & Governance Core (src/apex/{rebalancer,reconciler,bayesian_tracker,promotion_gate}.py)
       │      • V-Recovery Drawdown Governor (-10% half, -15% quarter, -20% halt; recovers when BTC > EMA50)
       │      • 6-Check NAV Tie-Out (Cash + Positions + Unrealized + Funding − Fees == Equity)
       │      • Exponentially-Decayed Beta-Bernoulli Sleeve Tracker & 30-Day Live Promotion Gate
       │
       └──► Deterministic Scheduler, Sentinel & Cockpit
              • src/apex/{scheduler,sentinel}.py  — 15-min snapshots, 8H funding accrual, 00:05 UTC rebalance
              • backend/apex_server.py            — Lean FastAPI REST + WebSocket API (:8003)
              • frontend/apex/index.html          — Zero-build dark institutional cockpit (:8893)
```

### v10 Quick Start

```bash
# 1. Install lean runtime + test dependencies
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 2. Run the full Apex v10 test suite (104 tests)
pytest tests/apex/

# 3. Refresh local Binance OHLCV + funding warehouse & run 5Y quant audit
python scripts/refresh_apex_warehouse.py --days 400 --incremental
python scripts/run_apex_audit.py --days 1825

# 4. Launch Paper Trading API + Institutional Cockpit (live armed=false by default)
uvicorn backend.apex_server:app --host 127.0.0.1 --port 8003
```

### OKX Unified Trading Account & AI Builder Roadmap
Moonshot-CEX v10 is designed for clean multi-venue execution and direct integration with the **OKX Agent TradeKit & AI Builder Program**:
- **Native Demo Trading (`x-simulated-trading: 1`):** Drop-in OKX UTA broker adapter verifying live mainnet Spot + Perp Swap fills and Builder Code attribution (`tag` / `--aiBuilderCode` / `aiBuilderCode`) before live deployment.
- **OKX-Native Strategy Edge Amplifiers:** Automatic parking of risk-off idle USDT in OKX Simple Earn (`earn.savings`, adding ~`+1.6%/yr` CAGR in our 5Y audit) and UTA cross-collateral efficiency for 1x delta-neutral carry (`0.67x+` vs `0.50x` isolated).
- **Non-Custodial Agent Distribution:** Distributable `okx-trade-mcp` / `okx-trade-cli` Agent Skill + optional `oauth-user` multi-user web cockpit so users keep full custody of their own OKX accounts.

---

## Legacy v8 / v9 Multi-Agent Swarm Reference

> Below is the historical documentation for the v8/v9 intraday multi-agent trading swarm (`src/analyzer.py`, `backend/server.py`, `frontend/`), retained alongside the `dex/` and `yolo/` modules for reference.

# Moonshot-CEX (Legacy v9.0)

> **Self-evolving multi-agent crypto trading system with Lean Hybrid intelligence — math-first, LLM-augmented, 24/7 autonomous.**  
> Runs on Binance Futures, Gate.io, and KuCoin (paper / demo / live). Currently deployed on **VM3** (Sydney AWS).  
> **Historical version: v9.0** | Live since May 8, 2026 | 134 trades | **74% WR** | Equity **$347** | Legacy `momentum` setup removed (PF 0.73, net −$2.06 on 27 trades). Bot now runs `vwap_momentum_breakout` only in bull+sideways. Shadow audit logger tracks vwap SL widths for potential v9.1 cap rule. Choppy and bear remain silent (capital preservation).

---

## Table of Contents

1. [What It Does](#what-it-does)
2. [Lean Hybrid Intelligence](#lean-hybrid-intelligence)
3. [Architecture](#architecture)
4. [Key Systems](#key-systems)
5. [Quick Start](#quick-start)
6. [Configuration](#configuration)
7. [Trading Modes](#trading-modes)
8. [API Reference](#api-reference)
9. [Project Structure](#project-structure)
10. [Observability](#observability)
11. [Tests](#tests)
12. [Safety](#safety)
13. [Self-Evolving Workflow](#self-evolving-workflow)
14. [Deployment & Remote Control](#deployment--remote-control)
15. [Changelog](#changelog)
16. [Agent Roles](./docs/Agent-Roles.md)

---

## What It Does

Moonshot-CEX is a **production-grade autonomous trading swarm** that:

- Scans **548+ USDT perpetual futures pairs** every 30 seconds for emerging momentum
- Runs deep multi-timeframe TA (5m / 15m / 1h / 4h) on top candidates
- Filters entries through a **calibrated Bayesian probabilistic decision engine** with online prior updates
- Adds a **multi-agent LLM committee (Swarm)** that can veto trades or adjust conviction in real time
- Computes **dynamic leverage (3x–10x)** per trade based on signal confidence, regime, volume, win streak, and funding rate
- Sizes positions using **regime-dynamic, conviction-aware Half-Kelly** — 18% bull, 15% sideways, 10% bear, 8% choppy
- Manages full position lifecycle: **trailing stops, tiered partial exits (1.5R / 3R), pyramid adds, time-based exits**
- Detects market regime in real-time (bull / sideways / bear / choppy) and adapts **all parameters**: sizing, leverage, max positions, stop distances, exit timing
- **Self-tunes** — Bayesian priors update after every closed trade; QuantMutator tunes thresholds; Chiron promotes optimal parameters into a tracked artifact (`config/chiron_promotions.json`)
- **Self-learns** — Persistent FTS5 memory + skill library so the swarm gets sharper the longer it runs

### Supported Exchanges & Modes

| Exchange | Spot | Futures (USDT-M) | Demo/Testnet |
|----------|------|-------------------|--------------|
| **Binance** | ✅ | ✅ (primary) | ✅ |
| **Gate.io** | ✅ | ✅ | ✅ |
| **KuCoin** | ✅ | — | ✅ |

---

## Lean Hybrid Intelligence

> Full deep-dive: **[→ docs/Lean-Hybrid-Dynamics.md](./docs/Lean-Hybrid-Dynamics.md)**  
> Original masterplan: **[→ docs/masterplan_uplift.md](./docs/masterplan_uplift.md)**

Moonshot-CEX uses a **"Math First, LLM Second"** philosophy. Hard-math gates run first; LLM agents only get to vote on setups that already pass numerical filters. The Bayesian engine is the absolute authority — the Swarm can either **adjust posterior conviction** or issue a hard **veto**.

### The Pipeline

```
Watcher → Regime Engine → Bayesian Engine → SwarmEngine (DAG of agents)
                                 ↓                       ↓
                            posterior          SwarmAdvice (verdict, conviction, adjust)
                                 ↓                       ↓
                                 └──────── synthesis ──────────┘
                                              ↓
                                       Final Action
```

### Components

| Component | Path | Purpose |
|---|---|---|
| **SwarmEngine** | `src/swarm/engine.py` | Async DAG executor for multi-agent committees |
| **AgentLoop** | `src/agent/loop.py` | ReAct-style tool-calling LLM loop with cost caps |
| **Providers** | `src/agent/providers.py` | OpenRouter / OpenAI / Anthropic / Ollama / Stub backends |
| **Skills** | `src/skills/**/SKILL.md` | Domain-specific markdown rulebooks injected into agent prompts |
| **Persistent Memory** | `src/agent/persistent_memory.py` | Long-lived agent memory across runs |
| **Session Search** | `src/session/search.py` | SQLite **FTS5** full-text search across all session traces |
| **Trace Writer** | `src/agent/trace.py` | JSONL records of every agent run for audit + replay |
| **Presets** | `src/swarm/presets/*.yaml` | Declarative DAGs (e.g. `pretrade_committee`, `crypto_funding_desk`) |
| **Chiron Promotion** | `src/chiron.py` + `config/chiron_promotions.json` | Promotes consistently-good parameter overrides to tracked artifacts |
| **Research utils** | `src/research/{monte_carlo,walk_forward,bootstrap_ci}.py` | Stress-testing math used by nightly research swarm |

### Built-In Swarm Presets

| Preset | Trigger | Job |
|---|---|---|
| `pretrade_committee` | Bayesian posterior ≥ threshold | Bull/Bear/Risk Officer debate → verdict + adjust |
| `crypto_funding_desk` | High-funding setups | Funding/Liquidation/Flow analysis |
| `regime_oracle_v2` | Regime switch suspected | BTC + ETH analysts → macro regime label |
| `stat_arb_validator` | Stat-arb candidate | Cointegration + regime audit |
| `postmortem_review` | After every closed trade | Logs lessons into persistent memory |
| `nightly_research_run` | 02:00 UTC | Walk-forward + Monte Carlo + funding/liq scan |

### Dynamic Gear Shifting

The bot adapts on **two levels** simultaneously:

* **Systemic (math):** `RegimeEngine` outputs Bull/Sideways/Bear/Choppy → `RiskManager` and `PositionManager` apply `REGIME_SCALE` multipliers to stop distance, trailing distance, time-to-exit, and sizing.
* **Cognitive (LLM):** Agents receive the current regime in their prompt context. Their `SKILL.md` files instruct them to be skeptical of momentum in `Choppy`, generous with breakouts in `Bull`, etc. — producing context-aware verdicts that match the math gear.

---

## Architecture

```
┌──────────────────────────────────────────────────────────────────────┐
│                      MOONSHOT-CEX  v8.6                               │
│                                                                      │
│  ┌───────────────┐    ┌──────────────────────────────────────────┐   │
│  │  TinyOffice   │    │           FastAPI Backend                 │   │
│  │  (AI Chat)    │◄──►│           (server.py)                    │   │
│  └───────────────┘    │  ┌──────────────┐  ┌─────────────────┐   │   │
│                       │  │  SwarmLoop   │  │  REST + WS API  │   │   │
│  ┌───────────────┐    │  │  30s cycle   │  │  20+ endpoints  │   │   │
│  │  Dashboard    │◄──►│  └──────────────┘  └─────────────────┘   │   │
│  │  (Next.js)    │    │                                          │   │
│  └───────────────┘    │     AGENT PIPELINE (per cycle)           │   │
│                       │                                          │   │
│                       │  1. Watcher ──► 2. Analyzer ──► 3. Context│  │
│                       │       ↓                                   │   │
│                       │  4. Bayesian ──► 5. LeverageEngine        │   │
│                       │       ↓                                   │   │
│                       │  6. RiskManager ──► 7. ExecutionCore      │   │
│                       │       ↓                                   │   │
│                       │  8. PositionManager (tick all open)       │   │
│                       │       ↓                                   │   │
│                       │  9. BigBrother ──► 10. QuantMutator       │   │
│                       │       ↓                                   │   │
│                       │  11. Alerts ──► 12. WebSocket broadcast   │   │
│                       └──────────────────────────────────────────┘   │
│                                                                      │
│  ┌──────────┐  ┌──────────┐  ┌───────────────┐  ┌────────────┐     │
│  │ MongoDB  │  │  Redis   │  │ Binance CCXT  │  │ OpenRouter │     │
│  │ trades   │  │  cache   │  │ Futures API   │  │   LLM      │     │
│  └──────────┘  └──────────┘  └───────────────┘  └────────────┘     │
└──────────────────────────────────────────────────────────────────────┘
```

### Agent Roles

| Agent | File | Role |
|---|---|---|
| **WatcherAgent** | `src/watcher.py` | Scans 548+ pairs, ranks by 1h return + volume + momentum score |
| **AnalyzerAgent** | `src/analyzer.py` | Multi-TF TA (5m/15m/1h/4h) — RSI, MACD, EMA, ATR, OBV; momentum fast-track |
| **ContextAgent** | `src/context_agent.py` | LLM-powered sentiment, catalyst + risk enrichment via OpenRouter |
| **BayesianEngine** | `src/bayesian_engine.py` | Calibrated posterior probability → enter/skip/reject; online prior updates |
| **LeverageEngine** | `src/leverage_engine.py` | Dynamic leverage 3x–10x based on confidence, regime, volume, streak, funding |
| **ExecutionCore** | `src/execution_core.py` | CCXT order placement, market entries, limit-first exits, algo stop orders |
| **PositionManager** | `src/position_manager.py` | Full lifecycle: trailing stops, tiered exits, pyramid adds, time exits |
| **RiskManager** | `src/risk_manager.py` | Conviction-aware Kelly sizing, regime-dynamic caps, drawdown circuit breakers |
| **QuantMutator** | `src/quant_mutator.py` | Self-tunes Bayesian threshold + min TA score based on rolling win rate + PnL |
| **BigBrother** | `src/bigbrother.py` | Regime detector + supervisor — capital deployment, mode management, alerts |
| **Alerts** | `src/alerts.py` | Discord / Telegram trade notifications and regime change alerts |

---

## Key Systems

### Dynamic Leverage Engine

Every trade gets **individually computed leverage** (3x–10x) based on five weighted factors:

| Factor | Weight | What It Measures |
|--------|--------|------------------|
| **Signal Confidence** | 50% | Bayesian posterior × TA score (non-linear power curve) |
| **Market Regime** | 20% | Bull (1.0) → Sideways (0.55) → Bear (0.25) → Choppy (0.20) |
| **24h Volume** | 10% | Liquidity proxy — higher volume = safer to lever up |
| **Win Streak / Drawdown** | 10% | Hot hand → more; drawdown >5% → aggressively reduce |
| **Funding Rate** | 10% | Expensive funding against direction → reduce leverage |

Account tier safety caps prevent excessive leverage on smaller accounts (v8.5 conservative re-cap):
- **< $250**: max 2x | **< $1K**: max 3x | **< $5K**: max 4x | **≥ $5K**: max 5x

### Regime-Dynamic Position Sizing

BigBrother detects the market regime every cycle and adjusts **all capital parameters**:

| Regime | Max Per Position | Max Positions | Size Multiplier | Capital Deployed |
|--------|-----------------|---------------|-----------------|------------------|
| **Bull** | 15% of equity | 4 | 1.00× | 90% |
| **Sideways** | 13% of equity | 4 | 0.90× | 80% |
| **Bear** | 12% of equity | 2 | 0.80× | 65% |
| **Choppy** | 10% of equity | 1 | 0.75× | 60% |

Position sizing pipeline:
1. **Half-Kelly base** with conviction, liquidity, and TA multipliers
2. **Regime size multiplier** scales the base
3. **Margin cap** = equity × regime `max_single_pct` → notional = margin × leverage
4. **Cash guard** ensures margin doesn't exceed 92% of available balance

### Exit System

Simplified, battle-tested exit stack (priority order):

| Exit Type | Trigger | Action |
|-----------|---------|--------|
| **Stop Loss** | PnL ≤ −3.5% | Full close (market sell) |
| **Trailing Stop** | Activates at +1.0%, trails 1.0% below peak | Full close (market sell) |
| **Momentum Faded** | Peak ≥ 3%, gave back 60%+, PnL < 0.5% | Full close |
| **Time Exit (early loss)** | Hold > 1.5h AND PnL < −1% (bull/sideways) / 1h (choppy/bear) | Full close (losers only) |
| **Time Exit Max** | Hold > 6h (bull/sideways) / 4h (choppy/bear) | Full close (hard ceiling) |
| **Tier 1** | R-multiple ≥ 1.5 | Partial exit (30%) |
| **Tier 2** | R-multiple ≥ 3.0 | Partial exit (25%) |

All stop/trailing exits use **market sell** for guaranteed fills. Regime scaling adjusts distances (bull: wider, bear: tighter).

### Bayesian Decision Engine

Every candidate setup is scored through Bayes' theorem:

```
posterior = (prior × ta_likelihood × context_likelihood × volume_likelihood × rr_factor) / normalization
```

- **Priors** update online after each closed trade (win → prior increases, loss → decreases)
- **Thresholds** are regime-aware: normal=0.45, volatile=0.47, safety=0.58
- **QuantMutator** adjusts thresholds dynamically based on rolling performance (bounded 0.40–0.58)

---

## Quick Start

### Prerequisites

| Tool | Version |
|---|---|
| Python | 3.11+ |
| Node.js | 18+ |
| MongoDB | 6+ |
| Redis | 7+ |

### Setup

```bash
git clone https://github.com/codebytelabs/Moonshot-CEX.git
cd Moonshot-CEX

# Python backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# Dashboard
cd frontend && npm install && cd ..

# TinyOffice AI chat
cd tinyclaw/tinyoffice && npm install && cd ../..

# Configure
cp .env.example .env
# → Fill in: BINANCE_API_KEY, BINANCE_API_SECRET, OPENROUTER_API_KEY
```

### Run

```bash
./start_all.sh        # starts backend + frontend + TinyOffice
```

| Service | URL |
|---|---|
| Dashboard | http://localhost:3001 |
| TinyOffice | http://localhost:3000 |
| API Docs | http://localhost:8000/docs |
| Metrics | http://localhost:8000/metrics |

```bash
./stop_all.sh         # graceful shutdown (positions stay open)
./restart_all.sh      # stop + start
```

### Docker (alternative)

```bash
docker compose up -d
```

---

## Configuration

All parameters live in `.env`. Key sections below — see `.env.example` for all ~120 parameters with inline docs.

### Exchange
```env
EXCHANGE_NAME=binance          # binance | gateio | kucoin
EXCHANGE_MODE=demo             # paper | demo | live
BINANCE_API_KEY=...
BINANCE_API_SECRET=...
```

> ⚠️ Equity is always fetched live from the exchange at startup. The system refuses to trade until a valid equity value is confirmed from the futures wallet.

### Risk & Sizing
```env
MAX_POSITIONS=8                    # absolute ceiling (regime overrides lower)
MAX_PORTFOLIO_EXPOSURE_PCT=0.90    # 90% max deployed
MAX_SINGLE_EXPOSURE_PCT=0.20       # 20% absolute ceiling (regime caps: 8-18%)
MAX_RISK_PER_TRADE_PCT=0.08        # 8% risk per trade
MAX_DRAWDOWN_PCT=0.25              # 25% drawdown halt
DAILY_LOSS_LIMIT_PCT=0.05          # 5% daily loss limit
CONSECUTIVE_LOSS_THRESHOLD=5       # pause after 5 consecutive losses
```

### Exit Rules
```env
STOP_LOSS_PCT=-3.5                 # -3.5% hard stop
TRAILING_STOP_ACTIVATE_PCT=1.0     # trailing activates at +1%
TRAILING_STOP_DISTANCE_PCT=1.0     # trails 1% below peak
TAKE_PROFIT_TIER1_R=1.5            # exit 30% at 1.5R
TAKE_PROFIT_TIER2_R=3.0            # exit 25% at 3.0R
TIME_EXIT_HOURS=3.0                # close losers after 3h
SYMBOL_COOLDOWN_MINUTES=120        # 2h cooldown after closing a symbol
```

### Bayesian Thresholds
```env
BAYESIAN_THRESHOLD_NORMAL=0.45
BAYESIAN_THRESHOLD_VOLATILE=0.47
BAYESIAN_THRESHOLD_SAFETY=0.58
```

### LLM (Context Agent)
```env
OPENROUTER_API_KEY=...
OPENROUTER_MODEL=google/gemini-2.5-flash-lite-preview-09-2025
```

---

## Trading Modes

| Mode | Description |
|---|---|
| `paper` | Simulated fills — zero exchange interaction, zero risk |
| `demo` | Real orders on exchange testnet (Binance Futures testnet / Gate.io demo) |
| `live` | Full production trading with real capital |

**Always validate with `paper` → `demo` before going `live`.**

---

## API Reference

### Swarm Control

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/health` | Liveness check |
| `GET` | `/api/swarm/status` | Full swarm status + agent metrics |
| `POST` | `/api/swarm/start` | Start trading loop |
| `POST` | `/api/swarm/stop` | Graceful stop |
| `POST` | `/api/swarm/emergency-stop` | Close all positions + halt |

### Portfolio & Trades

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/portfolio` | Live equity, PnL, open positions with leverage + margin |
| `GET` | `/api/positions` | Open positions (exchange-sourced, includes unrealized PnL) |
| `GET` | `/api/trades` | FIFO-computed realized PnL history |
| `GET` | `/api/performance` | Rolling 7-day metrics (win rate, expectancy, Sharpe) |

### Agents & Feed

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/agents` | Per-agent health + metrics |
| `GET` | `/api/feed` | Recent decisions + signals feed |
| `GET` | `/api/regime` | Current detected regime + parameters |

### Settings

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/settings` | Current config snapshot |
| `PATCH` | `/api/settings` | Hot-update strategy params (no restart needed) |

### Real-Time

| Type | Endpoint | Description |
|---|---|---|
| `WebSocket` | `/ws` | Live swarm state push every cycle |

### Intelligence Layer (Lean Hybrid)

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/intelligence/status` | Swarm enabled flag, ready state, weight, presets, skills, last advice |
| `GET` | `/api/intelligence/skills` | List of all loaded skills (`SKILL.md` metadata) |
| `GET` | `/api/intelligence/memory` | Recent persistent memory entries |
| `GET` | `/api/intelligence/presets` | Available swarm preset DAGs |
| `GET` | `/api/intelligence/traces` | List of recent agent run traces (JSONL) |
| `POST` | `/api/intelligence/run` | Manually trigger a preset (`{"preset": "pretrade_committee", "context": {…}}`) |

**Frontend page:** `http://<host>/intelligence` — live status, skills browser, memory viewer, preset runner, trace inspector.

Interactive docs: **http://localhost:8000/docs**

---

## Project Structure

```
Moonshot-CEX/
├── src/                        # Core agent modules
│   ├── config.py               # Pydantic settings — all env vars
│   ├── exchange_ccxt.py        # CCXT async exchange connector (spot + futures)
│   ├── watcher.py              # Market scanner (548+ pairs)
│   ├── analyzer.py             # Multi-TF technical analysis + momentum fast-track
│   ├── context_agent.py        # LLM sentiment enrichment (OpenRouter)
│   ├── bayesian_engine.py      # Bayesian decision engine + SwarmAdvice integration
│   ├── leverage_engine.py      # Dynamic leverage computation (3x-10x)
│   ├── execution_core.py       # Order placement — market entries, limit-first exits
│   ├── position_manager.py     # Position lifecycle — trailing, tiers, pyramid, time
│   ├── risk_manager.py         # Kelly sizing + regime-dynamic caps + circuit breakers
│   ├── quant_mutator.py        # Adaptive threshold self-tuning
│   ├── bigbrother.py           # Regime detection + capital deployment supervisor
│   ├── chiron.py               # Coach + parameter-promotion layer
│   ├── strategy_manager.py     # Strategy routing and management
│   ├── performance_tracker.py  # Rolling performance metrics
│   ├── alerts.py               # Discord / Telegram notifications
│   ├── metrics.py              # Prometheus metric definitions
│   ├── redis_client.py         # Redis cache wrapper
│   ├── logger.py               # Loguru structured logging
│   │
│   ├── agent/                  # 🔵 Lean Hybrid: agent runtime
│   │   ├── loop.py             #   ReAct LLM loop with cost caps
│   │   ├── providers.py        #   OpenRouter / OpenAI / Anthropic / Ollama / Stub
│   │   ├── context.py          #   Token-budget context builder
│   │   ├── memory.py           #   In-memory workspace memory
│   │   ├── persistent_memory.py#   Long-lived memory store
│   │   ├── skills.py           #   SKILL.md loader / injector
│   │   ├── tools.py            #   Tool registry for ReAct
│   │   └── trace.py            #   JSONL trace writer
│   ├── swarm/                  # 🔵 Lean Hybrid: multi-agent DAG
│   │   ├── engine.py           #   Async DAG executor → SwarmAdvice
│   │   ├── advice.py           #   SwarmAdvice dataclass
│   │   ├── preset_loader.py    #   YAML preset loader
│   │   └── presets/*.yaml      #   pretrade_committee, crypto_funding_desk, …
│   ├── skills/                 # 🔵 Domain-specific markdown rulebooks
│   │   ├── crypto/{perp-funding-basis,liquidation-heatmap,…}
│   │   ├── risk/{regime-stress,correlation-stress}
│   │   └── strategy/{multi-factor,backtest-diagnose}
│   ├── tools/                  # 🔵 LLM-callable tools (load_skill, remember, search)
│   ├── session/                # 🔵 SQLite FTS5 session search
│   └── research/               # 🔵 Monte Carlo / Walk-Forward / Bootstrap CI
├── backend/
│   └── server.py               # FastAPI orchestrator — cycle loop + 30+ endpoints
├── frontend/                   # Next.js 15 dashboard (port 3001)
│   └── src/
│       ├── app/                # Pages: dashboard, positions, agents, settings, chat, intelligence
│       └── components/         # NavChart, PositionsPanel, RegimePanel, MobileNav, …
├── tinyclaw/                   # TinyOffice AI chat interface (port 3000)
├── scripts/                    # Utility scripts + remote-control: vm2.sh, vm3.sh
├── tests/                      # Pytest suite (incl. test_uplift.py for Lean Hybrid)
├── config/                     # Tracked artifacts incl. chiron_promotions.json
├── docs/                       # ARCHITECTURE, masterplan_uplift, Lean-Hybrid-Dynamics, …
├── docker-compose.yml
├── requirements.txt
├── .env.example
├── start_all.sh / stop_all.sh / restart_all.sh
├── README.md
└── CHANGELOG.md
```

---

## Observability

| Layer | Tool | Details |
|---|---|---|
| **Metrics** | Prometheus | http://localhost:8000/metrics |
| **API Docs** | OpenAPI/Swagger | http://localhost:8000/docs |
| **Logs** | Loguru → file | `logs/backend.log` — structured, rotated, with leverage + sizing traces |
| **Database** | MongoDB | `positions`, `trades`, `agent_events`, `equity_history` collections |
| **Cache** | Redis | OHLCV, ticker, context caches (5-min TTL, ~95% hit rate) |
| **Alerts** | Discord / Telegram | Trade open/close, regime changes, circuit breaker trips |
| **Dashboard** | Next.js | Live NAV chart, positions panel, agent status, regime indicator |

**Key Prometheus metrics:**  
`account_equity` · `active_positions` · `current_drawdown` · `win_rate` · `decisions_made_total{outcome}` · `signals_generated_total{agent}` · `cycle_duration_seconds`

**Key log traces (per trade):**
```
[LevEngine] lev=8x | conf=0.77 reg=0.55 vol=1.00 streak=0.50 fund=0.90 composite=0.735
[Sizing] CHR/USDT:USDT FINAL notional=$5969 margin=$853 (lev=7x cap=15% regime=sideways)
```

---

## Tests

```bash
# Run all tests
pytest tests/ -v

# With coverage
pytest tests/ --cov=src --cov-report=term-missing

# Futures-specific tests
pytest tests/test_futures_e2e.py tests/test_futures_integration.py -v
```

| Test File | Coverage |
|---|---|
| `tests/test_risk_manager.py` | Conviction sizing, Kelly, circuit breakers, regime caps |
| `tests/test_bayesian_engine.py` | Posterior calculation, prior updates, threshold gating |
| `tests/test_position_manager.py` | Stop loss, trailing, tier exits, time exits, pyramid |
| `tests/test_api.py` | FastAPI endpoint integration |
| `tests/test_futures_e2e.py` | End-to-end futures order flow |
| `tests/test_futures_integration.py` | Futures wallet, leverage, margin verification |
| `tests/test_stop_loss_order.py` | Algo stop order placement via Binance API |

---

## Safety

- **Never run live without paper → demo validation first**
- API keys: enable **Futures Trading** only — **disable withdrawals**
- All secrets in `.env` — never committed (`.gitignore` enforced)
- Emergency stop: dashboard button or `POST /api/swarm/emergency-stop`
- **Circuit breakers**: daily loss limit (5%), max drawdown (25%), consecutive loss pause (5 losses → 20 min)
- **Account tier safety**: leverage capped by equity size (< $2K → max 5x, < $10K → max 8x)
- Exchange equity fetched and verified before any trade is allowed
- Futures positions recovered from exchange on restart (no orphaned positions)
- Market sell for all stop-loss and trailing-stop exits (guaranteed fills)

---

## Self-Evolving Workflow

Moonshot-CEX gets sharper the longer it runs. Two parallel learning loops produce artifacts you can sync back to your local repo for review before promoting them to `main`.

### 1. Parameter Evolution (hard math)
- `BayesianDecisionEngine` updates online priors after every closed trade.
- `QuantMutator` adapts entry thresholds based on rolling win-rate / PnL.
- `Chiron` (nightly coach) proposes parameter overrides; consistently-good ones are **promoted** to `config/chiron_promotions.json` (a tracked file).
- Optional auto-commit/push to GitHub via `CHIRON_GIT_AUTO_COMMIT` / `CHIRON_GIT_AUTO_PUSH` (off by default \u2014 requires deploy key on the VM).

### 2. Cognitive Memory (soft logic)
- After every trade, `postmortem_review` swarm distills lessons.
- Lessons go into `data/sessions.db` (SQLite **FTS5**, not git-tracked).
- Future swarm runs query that memory before voting (e.g. "We got chopped on SUI yesterday \u2192 vote `proceed_reduced`").

### 3. Human-in-the-loop sync
Pull the bot's brain to your laptop any time:
```bash
./scripts/vm3.sh pull-brain
```
This `scp`s:
- `config/chiron_promotions.json` \u2192 local `config/`
- `data/sessions.db` \u2192 local `data/`

You then `git diff`, sanity-check, and decide whether to `git commit && git push` from your laptop. The VM never writes to your `main` branch unless you explicitly enable it.

---

## Deployment & Remote Control

Moonshot-CEX ships with two remote-control scripts:

| Script | Target |
|---|---|
| `scripts/vm2.sh` | UpCloud VM2 (legacy) |
| `scripts/vm3.sh` | AWS VM3 Sydney (current primary) |

### VM3 commands

```bash
./scripts/vm3.sh status          # Service status + equity + positions
./scripts/vm3.sh start | stop | restart
./scripts/vm3.sh logs            # Tail live bot logs
./scripts/vm3.sh errors          # Last 50 error lines
./scripts/vm3.sh deploy          # git pull + rebuild frontend + restart
./scripts/vm3.sh sync-env        # Push local .env \u2192 VM3 + restart
./scripts/vm3.sh pull-brain      # Pull learned parameters + memory \u2192 local
./scripts/vm3.sh tunnel          # Show current Cloudflare tunnel URL
./scripts/vm3.sh swarm-status    # Intelligence layer status
./scripts/vm3.sh swarm-run NAME  # Trigger a preset run
./scripts/vm3.sh setup-services  # (one-time) write systemd units
./scripts/vm3.sh setup-nginx     # (one-time) configure reverse proxy
./scripts/vm3.sh ssh             # Interactive SSH session
```

VM3 services (systemd, auto-restart on reboot):
- `moonshot-bot.service` \u2014 FastAPI backend on `:8080`
- `moonshot-frontend.service` \u2014 Next.js on `:3001`
- `moonshot-tunnel.service` \u2014 Cloudflare quick-tunnel
- `nginx` \u2014 reverse proxy on `:80` and `:8888`

---

## Changelog

> Full version history: **[→ CHANGELOG.md](./CHANGELOG.md)**

### v8.1 — May 2026 (Current) — Lean Hybrid Intelligence

- **SwarmEngine** (`src/swarm/engine.py`) async DAG executor with 6 built-in presets (`pretrade_committee`, `crypto_funding_desk`, `regime_oracle_v2`, `stat_arb_validator`, `postmortem_review`, `nightly_research_run`)
- **Bayesian + Swarm integration** (`src/bayesian_engine.py`): SwarmAdvice can adjust posterior or hard-veto trades
- **Skills system** (`src/skills/**/SKILL.md`): 9 domain skill files injected into agent prompts
- **Persistent memory + FTS5 session search** (`src/agent/persistent_memory.py`, `src/session/search.py`)
- **Research utilities** (`src/research/{monte_carlo,walk_forward,bootstrap_ci}.py`) used by nightly research swarm
- **Provider abstraction** (`src/agent/providers.py`): OpenRouter, OpenAI, Anthropic, Ollama, Stub
- **Intelligence API + frontend page** (`/api/intelligence/*`, `/intelligence`)
- **VM3 deployment** (`scripts/vm3.sh`): adapted from `vm2.sh` for Sydney AWS box; new `pull-brain` command syncs `chiron_promotions.json` + `sessions.db` back to local
- **Comprehensive test suite** (`tests/test_uplift.py`): config flags, providers, skills, swarm advice, Bayesian integration, session search, research utils

### v3.3 — April 2026 — Dynamic Leverage & Regime-Dynamic Sizing

- **Dynamic Leverage Engine** (`src/leverage_engine.py`): 3x–10x per-trade leverage based on signal confidence (50%), regime (20%), volume (10%), win streak (10%), funding rate (10%); non-linear power curve amplifies quality differences; account tier safety caps
- **Regime-dynamic position sizing**: BigBrother sets per-regime `max_single_pct` (bull=18%, sideways=15%, bear=10%, choppy=8%) and max positions (8/6/4/3); server.py uses regime caps instead of static config
- **Bayesian posterior as confidence input** to leverage engine (was static 0.65 fallback)
- **Per-trade sizing + leverage logs**: `[Sizing] FINAL notional=$ margin=$ (lev=Xx cap=X% regime=X)`
- Updated `.env` defaults: `MAX_POSITIONS=8`, `MAX_SINGLE_EXPOSURE_PCT=0.20` (absolute ceiling)

### v3.2 — March 2026 — Profitability Overhaul

- Root cause analysis of 10+ systematic bugs; all fixed
- Simplified exit system: removed 7 underperforming momentum exits; trailing stop lowered to +1% activate / 1% trail
- Time exit only kills losers (profitable positions hold until trailing stop or tier exit)
- Quant Mutator threshold floors raised to prevent over-trading
- Bear/choppy dual-side trading; 4h EMA50 trend gate; momentum fast-track in analyzer

### v3.1 — March 2026 — Capital Deployment Overhaul

- Kelly sizing floor fix; account tier detection per-computation; min order $50
- Exposure limits updated for regime-aware deployment

### v3.0 — March 2026 — Exchange-First Architecture

- Exchange-first data; FIFO realized PnL; conviction/liquidity/TA multipliers in sizing
- Correct Bayesian inference replaces heuristic normalization
- Next.js dashboard with NAV chart (Session/1H/6H/1D/7D)

### v2.0 — March 2026

- Exchange holdings protection (stop loss + trailing + time exit); limit-first exits; symbol cooldowns

### v1.0 — Initial Release

- Multi-agent swarm; paper/demo/live modes; Gate.io/Binance/KuCoin; Next.js dashboard; MongoDB + Redis
