# Where to find gems — CEX vs DEX (research brief)

**Date:** 2026-07-12  
**Context:** MoonShotCEX-YOLO live decision + venue choice for “next high-potential” tokens

---

## Executive summary

- **YOLO is not successfully live on your Binance account right now.** VM5 was armed (`YOLO_LIVE=1`) but the process **crashed** with Binance `AuthenticationError -1002` (API key not authorized for the spot request). No reliable live fills.
- **Hyperliquid is the wrong venue for gem discovery.** It is a **perps** DEX (leverage trading of already-known names), not a launchpad for early spot tokens. ([Hyperliquid vs Binance market role](https://yellow.com/news/hyperliquid-vs-binance-in-2026-growth-potential-and-market-share-outlook))
- **True pre-explosion gems** usually appear on **Solana DEX flow** (Pump.fun → Raydium → Jupiter) or **Uniswap on Base/ETH**, *before* Binance/Gate list them. That also has the **highest rug rate**.
- **Best split for your goals (quality + upside, not pure sniping):**
  1. **Execution book (this account / YOLO):** Binance **spot**, listed USDT pairs only, hard market-cap + security gate — grow the ~$222 account without trench roulette.
  2. **Discovery book (optional, separate hot wallet):** Phantom + Jupiter on Solana (and optionally Rabby + Uniswap on Base) with a **small** exploratory sleeve you can afford to lose.

“Fill the portfolio with 10x/100x gems and explode the account” and “no scammy coins / real potential / green on all angles” are in tension. The gate-first YOLO design serves the second; unconstrained DEX sniping serves the first and usually zeros the book.

---

## Venue comparison

| Venue | What it is | Good for | Bad for | Wallet / network |
|-------|------------|----------|---------|------------------|
| **Binance / Gate / CEX spot** | Custodial spot | Safe execution once listed; size; exits | Pre-listing “next 100x” | CEX account (you already have) |
| **Hyperliquid** | On-chain **perps** L1 | Levered narrative trades, hedging | Spot gem discovery, new memes | EVM wallet (if used at all) |
| **Uniswap** | AMM spot | ETH/Base quality + mid-early DeFi/AI/L2 | Ultra-new Solana memes | MetaMask/Rabby · ETH or **Base** |
| **Jupiter / Raydium** | Solana spot / aggregator | Early ecosystem + graduated memes | Anything still on Pump with no graduation | **Phantom** · Solana |
| **Pump.fun** | Launchpad | Noise / signal only | Capital allocation | Phantom · Solana (isolate wallet) |

Sources: [Coin Bureau Solana DEX / memecoin guides](https://coinbureau.com/guides/how-to-buy-solana-meme-coins), [Kraken “exchanges for new coins”](https://www.kraken.com/learn/best-crypto-exchange-for-new-coins), Hyperliquid role notes above.

---

## Binance Alpha — keep funds on Binance?

**Yes, this is the better first path than splitting into Base + Sol hot wallets.**

Live probe (2026-07-12): Alpha public token list returned **656** tokens. Chain mix was roughly **BSC-heavy**, plus Base, Solana, Sui, Ethereum, Arbitrum, etc. Exchange-info listed **~1400** `ALPHA_*USDT/USDC` markets. Official docs expose public Alpha market data (`token list`, `klines`, `depth`, `ticker`) at `www.binance.com/bapi/defi/...` — see [Binance Alpha Token List](https://developers.binance.com/docs/alpha/market-data/rest-api/token-list) and [Alpha intro](https://developers.binance.com/docs/alpha/introduction).

| Question | Answer |
|----------|--------|
| Does Alpha jump across networks? | **Curated multi-chain surface** — tokens *originating* from BSC/Base/Solana/… trade as Binance Alpha pairs. Not a DEX aggregator of *every* pool. |
| Stay on Binance, no private wallets? | **Yes** for Spot + Alpha. Balances stay custodial. |
| Same API key as current YOLO/ccxt spot? | **Market data: yes (public).** Trading: Alpha uses its own Alpha Trade API surface (`ALPHA_<id>USDT`), not classic `BTCUSDT` spot symbols. Needs a dedicated Alpha trade client — **not** assumed identical to today’s spot executor. |
| Miss rate vs Uniswap/Jupiter? | Still misses anything Binance never puts on Alpha. Catches a large *retail-relevant* early set without gas/wallets. |

**Recommendation:** don’t move the $220 to private wallets yet. Extend YOLO: **Binance Spot (listed) + Binance Alpha (early curated)** on the same account. Only add Phantom/Rabby later if you want permissionless trenches Alpha will never list.

Many trending / newly visible names on CoinGecko and CoinMarketCap list **Uniswap** (often on **Ethereum** or **Base**) as a primary market because that is where price discovery started. That does **not** mean Uniswap is the only gem venue — Solana names show **Jupiter/Raydium** the same way — but it *does* confirm:

**If your scanner is CG/CMC trending, you are mostly looking at DEX-born tokens, not Binance-first listings.**

By the time Binance / Gate / KuCoin list them, a large part of the “early” move is often already done. CEX = safer size + exit liquidity; DEX = earlier entry + higher rug rate.

**Hyperliquid** still does not replace Uniswap here: it is primarily a **perps** venue for assets that already have a market elsewhere.

CoinGecko-style narrative research already showed loud ≠ profitable. Pre-CEX Solana flow is where many real multi-baggers *and* almost all rugs are born. Industry practice for quality-biased traders:

- Use Pump.fun as **radar**, not a shopping cart.
- Prefer tokens that **graduated** to Raydium/Jupiter with locked LP, sane holders, real social (not bot), and preferably some product/dev signal.
- Size exploratory at **0–10%** of total capital; never the whole CEX stack.
- Buy on CEX when the name lists if you want size without contract risk.

That matches YOLO’s gate → score → basket mind — not “go crazy.”

---

## Recommended plan for *your* account (~$222 Binance)

### Path A — Make YOLO live on Binance spot (recommended next)

1. **Fix API key** in Binance → API Management:
   - Enable **Spot & Margin trading**
   - Restrict to VM5 IP `212.147.232.52`
   - Do **not** enable withdrawals
2. **Move USDT** from futures wallet → **spot** wallet (executor expects spot USDT).
3. Keep guards already on the service: `YOLO_BINANCE_ONLY=1`, `YOLO_LIVE_MIN_MCAP=50000000` (no micro-cap trenches), composite gate, GoPlus.
4. Expect **listed** high-momentum / narrative names — not unlisted 100x tickets. That is how this account grows without being farmed.
5. After auth works: restart `moonshot-yolo`, confirm `/api/yolo/status` shows `live_armed: true` and journal shows fills without `-1002`.

### Path B — Separate DEX gem sleeve (optional)

- Wallet: **Phantom** (Solana). Optional second: **Rabby/MetaMask** on **Base**.
- Execution: **Jupiter** (best route); Raydium for pool checks; Uniswap on Base for EVM.
- Funding: withdraw a **fixed** loss budget from Binance (e.g. $30–50), never the full stack.
- Do **not** put DEX private keys on VM5 for “autonomous 100x” until a hardened executor + hardware/signing policy exists. Manual or semi-auto first.

### Path C — Hyperliquid

- Skip for gem hunting. Only consider later for hedging / narrative perps with **low leverage**, after the spot book is healthy.

---

## Current system status (2026-07-12)

| Item | State |
|------|--------|
| Paper YOLO DB | Exists; sample holdings (BTC/BNB/DOGE/LIT/PI paper) |
| VM5 `moonshot-yolo` | Was set `YOLO_LIVE=1` / `YOLO_PAPER=0` |
| Live run | **Failed** — `ccxt` Binance `-1002` not authorized |
| Futures swarm | Paused; equity ≈ $222 |
| DEX live | **Not built / not armed** |

---

## Bottom line

- **DEX (Solana Jupiter + Phantom)** is better than Binance for *finding* early gems.  
- **Binance spot** is better for *this account exploding safely* from listed, gated names.  
- **Hyperliquid** is not the gem finder.  
- **Uniswap Base** is the EVM companion for quality mid-early names.  

Fix Binance spot API auth → Path A live. Keep Path B as a small manual sleeve if you still want trench upside without nuking the main book.
