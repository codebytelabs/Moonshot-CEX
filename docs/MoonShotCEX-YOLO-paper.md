# MoonShotCEX-YOLO  
### Finding real momentum before the crowd — without the rugs

**System dossier · Architecture v1 · Personal research use**  
**Stack:** Postgres / Timescale · Python · Free-tier APIs  
**Pivot from:** Moonshot-CEX (Binance futures execution bot)

---

## 0 — Verdict (read this first)

Sunsetting the futures sniper and pivoting to a **category-aware discovery + ranking + diversified basket engine** is the right move.

Moonshot-CEX proved something useful and painful: high win-rate short-horizon entries with bad payoff asymmetry still bleed. YOLO is a different game. You stop asking “can I scalp the next 1h candle?” and start asking “which names in rotating narratives pass a hard security gate, show multi-source momentum that isn’t wash, and belong in a sized basket?”

The HTML brief (`signal-engine-crypto-intelligence.html`) is already ~90% of the architecture. This paper renames it, sharpens the ask, and turns it into a build recipe you can execute.

---

## 01 — The Ask (summarized cleanly)

Build an ongoing **research and portfolio construction system** that:

1. Watches **trending categories** (meme, AI, RWA, DePIN, whatever is rotating).
2. Pulls signal from **X, Reddit, CoinGecko, CoinMarketCap, CoinTelegraph / news**, plus on-chain and trench feeds.
3. Screens out **scams / rugs / honeypots** before anything is scored.
4. Scores survivors on **genuine social momentum + on-chain health + narrative tailwind + fundamentals**.
5. Tracks **smart-money / wallet-flow / trench activity** as public on-chain signal (not “insider info”).
6. **Ranks and risk-grades** candidates.
7. Assembles a **diversified basket** with best-practice caps and tiers.

**Explicit non-goals:** not a launch sniper; not “first buyer on Pump.fun.” Prefer **stability + green on all angles + momentum with highest probability of becoming big** — early enough to matter, late enough that the project looks real.

**Constraint you set:** personal use — optimize for edge and engineering quality, not productization / compliance theater.

---

## 02 — Problem Statement

**Popularity ≠ profitability.** CoinGecko-style narrative research makes this brutal: in 2025, meme and AI were among the loudest narratives and still posted deeply negative average returns, while quieter narratives (e.g. RWA, L1 in that dataset) converted attention into returns. Social buzz is a leading indicator of *attention*, not of *durability*. Attention-led sectors round-trip hard.

**Scam base rate is extreme.** Of tens of millions of tokens ever listed on GeckoTerminal-class feeds, a huge fraction already stopped trading. In trenches (fresh launchpads / new pairs), failure is the default. Any momentum scanner without a **hard security gate first** is an automated way to lose faster.

**The real problem:** separate *signal* (broad-based, multi-source momentum + healthy fundamentals + clean contract/liquidity) from *noise* (bot volume, coordinated hype, hollow social spikes) — **before** size is assigned, not after.

Moonshot-CEX’s secondary problem (for contrast): execution-layer bots optimize fill and exit micro-structure. YOLO optimizes **selection quality and portfolio shape**. Different bottleneck.

---

## 03 — Solution: The YOLO Engine (six stages)

Every candidate passes the same pipeline. **Nothing is scored for momentum until it survives the security gate.** That ordering is the product.

| Stage | Name | Job |
|-------|------|-----|
| 01 | **Ingest** | Pull trending / category / new-pair / news / social feeds hourly |
| 02 | **Security Gate** | Contract, LP, holder, honeypot, clone checks — hard fail = exclude |
| 03 | **Score** | Five weighted pillars → composite 0–100 |
| 04 | **Rank** | Within category + across universe |
| 05 | **Basket** | Tiered allocation, category/position caps, correlation awareness |
| 06 | **Monitor** | Re-score on cadence; alert on score decay or fresh security flags |

**North-star selection rule:** highest probability of *becoming big while already looking real* — not earliest, not loudest.

```
composite = (momentum × 0.25)
          + (onchain × 0.20)
          + (narrative × 0.20)
          + (fundamentals × 0.20)
          + (liquidity_depth × 0.15)

gate_pass required before this formula runs at all
```

Suggested entry threshold: composite ≥ 65 (tune after backtest).

---

## 04 — OSS & API Building Blocks (recipe by stage)

Almost the entire stack is free-tier or OSS. The one paid line item that usually punches above weight is **LunarCrush** (or Santiment) for social aggregation. Nansen-grade wallet labeling has workable substitutes via **Dune + Arkham free explorer**.

### Stage 01 — Market & category ingest

| Tool | Role | Cost |
|------|------|------|
| **CoinGecko API** | Trending coins/categories, market data, narrative rotation | Free tier |
| **CoinMarketCap API** | Cross-check — avoid single-provider blind spots | Free tier |
| **DEX Screener / GeckoTerminal API** | DEX pairs, new-pair “trenches,” liquidity, volume, age | Free |
| **Pump.fun public API** | Solana launchpad discovery only — **never a buy signal alone** | Free |
| **CryptoPanic API** | News aggregation (incl. CoinTelegraph-class feeds) + sentiment tags | Free tier |

### Stage 03 inputs — Social & narrative

| Tool | Role | Cost |
|------|------|------|
| **LunarCrush API** (+ MCP) | Galaxy Score, AltRank, social dominance across X/Reddit/YouTube/TikTok | Free + paid |
| **PRAW** | Raw Reddit volume/sentiment if you want unaggregated feeds | OSS / free |
| **Santiment** | Social + on-chain second opinion | Free + paid |
| **Your existing skills** | `crypto-market-rank`, `trading-signal`, X/Reddit MCPs | Already installed |

### Stage 03 inputs — On-chain & “smart money” (public wallet flow)

| Tool | Role | Cost |
|------|------|------|
| **DeFiLlama API** | TVL, fees, revenue, stablecoin flows — “is anyone using this?” | Free, open |
| **Dune Analytics** | Custom SQL; fork whale / holder / DEX-flow dashboards | Free tier + API |
| **Arkham Intelligence** | Entity labels on wallets (funds, exchanges, known whales) | Free explorer |
| **Etherscan / Solscan / BscScan APIs** | Fallback holders + txs per chain | Free tier |

### Stage 02 — Security gate (non-negotiable)

| Tool | Role | Cost |
|------|------|------|
| **GoPlus Security API** (+ `goplus-mcp`) | Honeypot, mint, owner, blacklist, tax, LP — structured JSON | Free / permissionless |
| **Honeypot.is** | Buy/sell simulation — must be sellable | Free |
| **TokenSniffer** | Clone-of-known-scam templates | Free + API |
| **RugCheck.xyz** | Solana-specific (GoPlus/Honeypot skew EVM) | Free |

### Glue (your infrastructure)

| Tool | Role | Cost |
|------|------|------|
| **Postgres / TimescaleDB** | Every score, re-scan, alert — time-series native | OSS |
| **Python + APScheduler / cron** (or n8n) | Hourly ingest → gate → score loop | OSS |
| **Telegram Bot API** | Gate-pass, threshold cross, security re-fail alerts | Free |
| **Reuse from Moonshot-CEX** | Risk caps, sizing helpers, FastAPI dashboard patterns, shadow logging | Already built |

Optional later: `ccxt` for CEX fills only *after* basket proposal — YOLO’s brain stays research/portfolio; execution is a thin optional shell.

---

## 05 — Scoring Framework (five pillars + one gate)

### Gate (binary, before any scoring)

Hard fail if any of:

- Honeypot / unsellable (GoPlus or Honeypot.is)
- Unrenounced mint with no credible lock
- Top-10 non-contract wallets hold > ~35% supply
- Contract unverified / hostile proxy without disclosure
- TokenSniffer / RugCheck critical flags
- Deployer history of abandoned rugs (Dune/Arkham)

Preferred pass criteria: LP locked ≥ 6 months or burned; verified source; renounced or multisig-controlled.

### Pillars (0–100 each, then weighted)

| Pillar | Pts | What “good” looks like |
|--------|-----|------------------------|
| **Momentum** | 25 | Sustained AltRank / Galaxy delta 7d, social volume acceleration — not a 1-day spike |
| **On-chain health** | 20 | TVL trend, holder growth, volume/liquidity sanity, net labeled-wallet inflow 7–30d |
| **Narrative tailwind** | 20 | Category in rotation *and* historically converts attention → returns (not just noise) |
| **Fundamentals** | 20 | Audit, team posture, GitHub shipping signal, unlock schedule risk |
| **Liquidity depth** | 15 | Can you enter/exit without eating the book? |

Design bias: **durable multi-source strength beats a single loud spike** — directly countering “meme/AI loud but unprofitable.”

### Operational “not a scam” checklist

Sellable · no hidden mint/owner traps · no blacklist/cooldown traps · LP actually locked (verify tx) · holder concentration · verified source · sane volume-to-holder · no astroturf influencer pile-on · clean deployer history · not a known scam clone.

---

## 06 — Portfolio Construction (stability with upside)

You asked for diversified basket best practices, not a sniper’s single ticket.

### Starting allocation template

| Tier | Weight | What goes here |
|------|--------|----------------|
| **Core** | ~50% | BTC/ETH + top composite large-caps across 2+ durable narratives |
| **Growth** | ~35% | Mid-caps with composite ≥ 65 across 3–5 distinct categories |
| **Exploratory** | ~15% | Highest-scoring small/fresh passes, **≤3% each** so one fail is a rounding error |

### Rules that matter

- **Category cap:** no single narrative > ~25% of basket (narratives rotate hard).
- **Position cap:** no single non-core asset > ~5–8% even at max score.
- **Correlation:** most alts = BTC/ETH beta; diversify by *narrative*, not ticker count.
- **Rebalance:** re-score weekly minimum; exit on composite decay below entry threshold or fresh gate fail.
- **Size ∝ conviction:** within a tier, soft score-proportional sizing above threshold.

---

## 07 — Build Plan (six weeks to useful)

| Phase | When | Deliverable |
|-------|------|-------------|
| **01 Ingest + Gate** | W1–2 | CoinGecko/DEXScreener → Postgres; GoPlus + Honeypot + TokenSniffer as pure pass/fail. Already useful manually. |
| **02 Scoring** | W3–4 | LunarCrush + DeFiLlama + Dune; five-pillar composite; **timestamp every score** for later backtest. |
| **03 Basket + Alerts** | W5 | Auto-propose tiered basket; Telegram on gate-pass / threshold / security re-fail. |
| **04 Backtest & Tune** | W6+ | Replay: would framework have flagged winners early and gated rugs? Tune weights. Paper trade before size. |

**Sunset path for Moonshot-CEX:** park VM5 futures bot (or hard-stop entries); keep Mongo/logs as forensic archive; new repo or `yolo/` package for the intelligence engine. Do not bolt YOLO onto the live futures loop — different risk surface.

---

## 08 — The Pitch

**A. Right problem.** Selection quality and portfolio shape beat another futures micro-edge pack after the bot already showed “safe but still red.”

**B. Your lane.** Ingest → filter → score → rank → time-series store is backend/DBA work with a crypto skin. You already built pieces of this muscle in Moonshot-CEX (gates, confluence, risk caps, dashboards).

**C. Almost free.** GoPlus, DeFiLlama, DEXScreener, CoinGecko basic, Dune free tier cover gate + on-chain. LunarCrush is the main paid lever worth considering.

**D. Honest edge definition.** Not “predict the next 100x.” Raise odds of avoiding obvious rugs and catching **broad-based multi-source momentum** before it’s fully priced — then size like an adult.

**E. Personal YOLO.** You can move fast: scrape more aggressively, wire Telegram trenches, ignore product compliance. Still treat exploratory capital as burnable — the gate reduces known failure modes; it does not create certainty.

---

## 09 — Reality Check

This system improves **process quality**. A token can clear every gate and still go to zero. Composite scores filter *known* risk patterns; they are not a forecast. Even “durable” narratives have brutal years. Size exploratory like money you can lose; paper-run the framework before it touches core capital.

---

## 10 — Suggested naming & next commit of work

| Name | Role |
|------|------|
| **MoonShotCEX-YOLO** | Product / system name |
| **SIGNAL** (internal) | Pipeline codename from the HTML dossier |
| **Repo** | New `MoonShotCEX-YOLO` or monorepo folder `yolo/` |

**Shipped (v0.2):** Full PM mind on paper — StrongBuy/Buy/Hold/Sell/StrongSell, cut-loss, rotate-for-conviction, SQLite ledger, `/yolo` UI, `/api/yolo/*`, VM5 `moonshot-yolo.service` looping every 6h. **Live exchange fills not armed** (`YOLO_LIVE=0`). Futures swarm stopped on deploy; API kept for dashboard.

---

*MoonShotCEX-YOLO · OSS Crypto Intelligence & Portfolio Engine · Architecture Paper v1*
