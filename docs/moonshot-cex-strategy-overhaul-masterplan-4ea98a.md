# Moonshot-CEX Strategy Overhaul Master Plan

**Plan ID:** `moonshot-cex-strategy-overhaul-masterplan-4ea98a`  
**Workspace:** `/Users/vishnuvardhanmedara/Moonshot-CEX`  
**Primary objective:** maximum profit growth, with hard survival constraints  
**Scope:** research + architecture + implementation plan only; no bot code changes in this document  
**Audience:** human devs, AI dev agents, quant/research agents, deployment agents

---

## 1. Executive Summary

Moonshot-CEX should stop trying to rescue the existing bot by making another small indicator or exit tweak. The system has already tried many variants of the same core idea: single-leg, mostly long-biased, altcoin momentum/trend/breakout trading with reactive risk controls. The changelog and current code show that this has repeatedly produced churn, drawdown, strategy pruning, and eventually a near-empty strategy set.

The next version should be rebuilt around **portfolio-level, multi-leg strategy engines** that can make money from structurally different edges:

1. **Funding/Basis Carry Engine**
   - Delta-neutral or beta-neutral carry from perpetual funding and spot-perp/perp-perp dislocations.
   - Best stabilizer and capital-efficiency base layer.

2. **Market-Neutral Relative Strength Engine**
   - Long strongest liquid assets and hedge/short weakest or hedge with BTC/ETH perps.
   - Replaces failed long-only alt momentum with beta-controlled growth.

3. **Cointegration / Statistical Arbitrage Engine**
   - Trade mean-reverting spreads between liquid, related crypto assets.
   - Gives the bot a choppy/sideways regime engine without naïve Bollinger dip buying.

**Do not make market making a near-term strategy.** It is institutionally real, but Moonshot lacks the required L2/tick replay, maker-order simulation, latency engineering, inventory models, and multi-venue infrastructure. It belongs in a later research track, not the next production overhaul.

**Do not make ML a standalone strategy.** Use ML only as a filter, scorer, or regime classifier after the three core engines are backtested. Standalone ML classifiers will likely overfit the same noisy altcoin features that already failed.

---

## 2. Current System Diagnosis

### 2.1 What the existing system is good at

Moonshot already has valuable infrastructure:

- **Exchange integration:** spot and futures connectors, market orders, reduce-only futures exits, leverage fallback, stop-loss algo orders.
- **Risk controls:** drawdown gating, daily loss circuit breakers, per-setup circuit breakers, position sizing, symbol cooldowns, churn guard, exchange duplicate guard.
- **Telemetry:** MongoDB trade history, dashboard state, setup stats, Chiron/BigBrother/QuantMutator supervision concepts.
- **Execution lessons:** many historical exchange failure modes have been patched, including max-quantity errors, futures notional-vs-margin bugs, stale position reconciliation, exchange-side stop handling, and reduce-only ghost-close loops.

This is a useful base. The problem is not that the system has no engineering. The problem is that the **alpha architecture is too narrow and too reactive**.

### 2.2 What the existing strategy stack has become

From the reviewed code and changelog:

- `RegimeEngine` now effectively routes mostly to `vwap_momentum`; many regime strategy weights are zero.
- `StrategyManager` still instantiates scalper, breakout, and mean-reversion modules, but scalper and mean reversion have been disabled due to 0% win-rate history.
- `backend/server.py` has v8-style filtering that allows only historically positive setup families such as `vwap_momentum`, `consolidation_breakout`, and `breakout_orb` from older pipelines.
- Bear regime currently pauses new entries.
- Short entries are globally disabled in `backend/server.py`, and the legacy analyzer also blocks `direction == "short"`.
- The live system is therefore mostly a pruned, long-biased momentum/breakout bot with strong risk gates.

This is safer than earlier versions but not enough for the stated goal of a fully autonomous, consistently profitable growth bot.

### 2.3 Repeated historical failure modes

The system history shows repeated causes of loss:

- **Altcoin beta drag:** long-only alts bleed in bear/choppy regimes even when local TA looks strong.
- **Strategy overlap:** EMA trend, BB squeeze, VWAP breakout, ORB, and legacy momentum often express similar directional beta.
- **Churn:** repeated entries on the same symbols and short cooldowns caused death-by-fees and repeated small losses.
- **Exit instability:** early thesis invalidation, rotated exits, no-traction exits, time exits, and emergency exits have each created periods of bad expectancy.
- **Incorrect risk accounting:** prior bugs treated futures notional as margin, used spot balances for futures equity, and misreported PnL in some close paths.
- **Performance-feedback loops:** using recent win-rate or realized bot behavior to classify regime can create self-reinforcing bad states.
- **No true hedge:** “risk management” has mostly meant entering less or exiting faster, not neutralizing market exposure.
- **Insufficient research gate:** strategies were repeatedly deployed and then pruned from live losses instead of being killed in robust backtests.

The next architecture must solve these structurally.

---

## 3. Strategy Selection Framework

### 3.1 Optimization target

The user selected **maximum profit growth**. This means:

- Capital should be deployed aggressively when edge is proven and regime is favorable.
- The bot should compound winners and allocate more to engines with live positive expectancy.
- Drawdown can be higher than a conservative fund mandate.

But maximum growth does **not** mean unchecked leverage. A bot that dies cannot compound. Every strategy must have:

- Hard liquidation protection.
- Portfolio-level exposure limits.
- Backtest and paper-trading gates.
- Engine-level kill switches.
- Clear failure-mode detection.

### 3.2 External research synthesis

External research and quant practice point to these strategy families as more robust than retail indicator stacking:

- Funding/basis carry.
- Statistical arbitrage and pair spreads.
- Relative strength / cross-sectional momentum with hedging.
- Market making with inventory control.
- ML multi-factor prediction.

For Moonshot specifically:

- **Market making is not near-term suitable** because it requires L2/tick data, maker queue modeling, latency-sensitive order placement, adverse-selection modeling, and often multi-venue infrastructure.
- **ML is not a primary edge yet** because Moonshot does not have a clean research warehouse, labeled datasets, feature drift monitoring, and robust out-of-sample validation.
- **Naïve time-series momentum is already over-tested** in this system. A directional trend sleeve may remain only as a small part of the relative-strength engine.

Therefore, the top 3 production candidates are:

1. Funding/Basis Carry.
2. Market-Neutral Relative Strength.
3. Cointegration / Statistical Arbitrage.

---

## 4. Top 3 Strategy Specifications

## Strategy 1 — Funding / Basis Carry Engine

### 4.1 Hypothesis

Perpetual futures funding and spot-perp basis imbalances create persistent cash-flow opportunities. When longs pay shorts via positive funding, a bot can short the perp and hedge delta using spot or another correlated instrument. When funding is negative, the bot can selectively take the other side if a hedge is available or skip if the hedge cannot be built safely.

This is structurally different from predicting short-term candles. The edge comes from market demand for leverage and inventory imbalance.

### 4.2 Why this fits Moonshot

Moonshot already has:

- `FuturesExchangeConnector.fetch_funding_rates`.
- Spot and futures connector concepts.
- Futures long/short execution primitives.
- Margin-aware sizing improvements.
- Exchange-side stop safety nets.

But today, funding is only used as a **gate** to block bad directional trades. It should become a full alpha engine.

### 4.3 Variants

#### Variant A — Spot-perp cash-and-carry

- If funding is strongly positive:
  - Long spot asset.
  - Short equal notional perpetual.
  - Collect funding from long perp participants.
- If funding is strongly negative:
  - Long perp and short spot would be ideal, but spot shorting is not generally available in the current architecture.
  - Skip unless margin/borrow support is explicitly added and validated.

#### Variant B — Perp-perp beta-neutral carry basket

- Short high positive funding perps.
- Long low/negative funding perps in the same beta bucket or sector.
- Target near-zero BTC beta and near-zero dollar delta.
- This is easier to implement on Binance futures only, but it has more basis and correlation risk than true spot-perp carry.

#### Variant C — Carry + trend overlay

- Only short high-funding perps if:
  - Asset is not in a powerful upside squeeze.
  - BTC regime is not strong bull risk-on.
  - Open interest and funding are not accelerating in a way that predicts continued squeeze.
- This avoids blindly shorting the strongest meme/alt squeezes.

### 4.4 Regime behavior

- **Bull:** high opportunity but high squeeze risk. Require stronger hedges and lower leverage.
- **Sideways:** best regime; carry can dominate.
- **Bear:** short positive funding can work, but liquidity and liquidation cascades must be monitored.
- **Choppy/high-vol:** reduce leverage; avoid fresh entries around extreme volatility spikes.

### 4.5 Required data

Minimum:

- Funding rate per symbol.
- Mark price, index price, last price.
- Spot price for hedge leg.
- Futures account balances and margin mode.
- Trading fees and funding payment history.
- 1m/5m OHLCV for hedge drift.

Better:

- Predicted funding rate.
- Open interest.
- Long/short ratio.
- Order book depth and spread.
- Multi-venue funding comparison.

### 4.6 Entry rules

Initial conservative rule set:

- Universe: BTC, ETH, SOL, BNB, XRP, DOGE, ADA, AVAX, LINK, LTC, BCH, and other highly liquid Binance USDT perps only.
- Minimum 24h quote volume: `$100M` for unhedged perp-perp variant; `$30M` for spot-perp variant.
- Minimum expected net funding APR after costs: `>= 20% annualized` for spot-perp; `>= 35% annualized` for perp-perp basket.
- Minimum next funding capture window: `>= 2 funding intervals` unless spread z-score is extreme.
- Spread/slippage cost must be less than `20%` of expected funding over planned hold.
- Do not enter within `30 minutes` of funding timestamp if spread is unstable and liquidity is thin.

### 4.7 Exit rules

Exit if any occurs:

- Funding falls below net threshold for `2` consecutive checks.
- Funding flips against the position.
- Basis spread moves against hedge beyond `2.5σ` or configured max loss.
- Hedge ratio drift exceeds threshold and rebalance fails.
- Engine drawdown limit reached.
- Exchange or stop-loss safety fails.
- Position cannot be reconciled against exchange state.

### 4.8 Risk controls

- Use isolated margin.
- Target leverage: `1x–2x` initially; max `3x` only after proof.
- Per-trade margin risk: `0.25%–0.75%` equity for spot-perp; `0.50%–1.00%` for perp-perp basket.
- Max carry sleeve margin: `40%` of equity initially, scalable to `60%` after live proof.
- Max single symbol carry margin: `10%–15%` of equity.
- Rebalance when delta drift exceeds `5%` of leg notional.
- Hard unwind if one leg fails to open.

### 4.9 Validation standards

Backtest requirements:

- At least `3` years if data exists, otherwise all available data plus a clear data limitation note.
- Include every funding payment, taker/maker fees, spread, slippage, and rebalancing cost.
- Stress test sudden `5%`, `10%`, and `20%` price gaps.
- Test funding flips and mark/index dislocations.
- Walk-forward by quarter.

Minimum pass gates:

- Positive net expectancy after `2x` normal cost assumptions.
- Max historical drawdown below `15%` for carry sleeve alone.
- No single symbol contributes more than `25%` of backtest PnL.
- Strategy remains profitable in at least `60%` of quarters.

---

## Strategy 2 — Market-Neutral Relative Strength Engine

### 4.10 Hypothesis

In crypto, momentum and relative strength can persist, but long-only alt momentum is exposed to BTC beta and regime crashes. A better expression is to rank the liquid universe, buy strength, hedge market beta, and optionally short weakness when validated.

This transforms the current “find pumping alt and long it” approach into a portfolio strategy.

### 4.11 Why this fits Moonshot

Moonshot already knows how to:

- Scan large USDT universes.
- Score momentum and volume.
- Use dynamic leverage.
- Use BTC momentum as a sizing input.
- Execute futures longs and shorts.

But the current system disables shorts and evaluates trades as isolated single-symbol bets. This engine should bypass the old legacy analyzer and operate at portfolio level.

### 4.12 Core design

Every rebalance interval:

1. Build a liquid futures universe.
2. Compute cross-sectional ranks.
3. Select top assets for long basket.
4. Select bottom assets for short basket or use BTC/ETH hedge if shorts are disabled in early phase.
5. Scale net exposure by regime.
6. Volatility-target each leg.
7. Monitor basket PnL and factor exposure.

### 4.13 Candidate ranking features

Use simple, robust features first:

- 1h, 4h, 24h, 3d, and 7d returns.
- Realized volatility.
- Volume acceleration.
- Distance from 4h/1d moving averages.
- Funding rate penalty for crowded longs.
- Open-interest change if available.
- BTC beta estimate.
- Spread/liquidity penalty.
- Choppiness / ADX filter.

Do not use news or LLM context as a primary entry input until the deterministic version is profitable.

### 4.14 Portfolio construction

Initial models:

#### Model A — Hedged long momentum

- Long top `3–5` ranked assets.
- Short BTC or ETH perp as a beta hedge.
- Net long exposure allowed in bull regime.

#### Model B — Dollar-neutral relative strength

- Long top `N` assets.
- Short bottom `N` assets.
- Equal volatility-adjusted risk per leg.

#### Model C — Sector-neutral basket

- Group assets by sector proxy: majors, L1s, DeFi, memes, exchange tokens, AI, gaming.
- Long strongest within sector, short weakest within sector.
- This reduces random sector rotation risk.

### 4.15 Regime behavior

- **Bull:** allow positive net long beta; top ranks get aggressive allocation.
- **Sideways:** dollar-neutral or low net exposure; focus on dispersion.
- **Bear:** net short or BTC/ETH-hedged; avoid long-only alts.
- **Choppy:** low gross exposure; only trade if cross-sectional dispersion is high and spreads are tight.

### 4.16 Entry rules

Initial rule set:

- Universe: only symbols with high liquidity, stable market availability, and clean futures support.
- Exclude symbols with:
  - extreme spread,
  - low volume,
  - recent repeated exchange errors,
  - active symbol cooldown,
  - extreme funding against intended side,
  - very recent parabolic move without consolidation.
- Rebalance cadence: start at `4h`, not every 30 seconds.
- Hold period: `6h–72h` depending on regime.
- Enter only when rank spread between long basket and short/hedge basket is above a threshold.

### 4.17 Exit rules

Exit or rebalance when:

- Asset falls out of top/bottom rank bucket.
- Basket drawdown exceeds sleeve risk limit.
- Individual leg hits volatility stop.
- BTC regime shock triggers exposure cut.
- Funding cost invalidates expected edge.
- Liquidity drops below threshold.

Avoid micro exits based on 5m noise. Manage this as a basket.

### 4.18 Risk controls

- Target basket volatility rather than fixed notional per leg.
- Max single leg margin: `8%–12%` equity initially.
- Max basket gross notional: depends on regime and proof stage.
- Max net BTC beta:
  - Bull: `+0.50` allowed.
  - Sideways: `±0.20`.
  - Bear: `0` to `-0.40`.
  - Choppy: `±0.10`.
- Per-leg stop is secondary; basket stop is primary.
- If one side fails to execute, immediately unwind the other side.

### 4.19 Validation standards

Backtest requirements:

- At least `2–3` years of 1h+ data.
- Include delisted/unavailable symbols where possible to reduce survivorship bias.
- Include fees, slippage, funding, and rebalance turnover.
- Compare against:
  - long-only top momentum,
  - BTC buy-and-hold,
  - current Moonshot v8 logic if possible,
  - equal-weight liquid perp universe.

Minimum pass gates:

- Out-of-sample Sharpe above `1.0` after costs.
- Calmar above `1.2`.
- Positive expectancy in bull and sideways regimes.
- Bear regime should be no worse than flat after hedging.
- Turnover must not consume more than `35%` of gross alpha.

---

## Strategy 3 — Cointegration / Statistical Arbitrage Engine

### 4.20 Hypothesis

Some crypto pairs move together because they share economic drivers, investor base, liquidity flows, or sector exposure. Temporary deviations in the spread can mean revert. Trading the spread hedges out market beta and avoids many failures of naïve BB mean reversion.

This is not “buy lower Bollinger Band.” It is “trade a statistically validated residual spread between related instruments.”

### 4.21 Why this fits Moonshot

Moonshot needs a strategy for sideways/choppy markets. Previous mean-reversion failed because it faded single-asset moves without robust hedge context. Pair trading is a cleaner way to express mean reversion.

Current infrastructure can fetch OHLCV and execute futures longs/shorts. It needs multi-leg position support and pair-level accounting.

### 4.22 Candidate pairs

Start with liquid, economically related pairs:

- BTC / ETH.
- ETH / SOL.
- SOL / AVAX.
- LTC / BCH.
- DOGE / SHIB only if liquidity and spread are acceptable.
- L1 basket pairs.
- Exchange-token pairs if available and liquid.

Do not use random high-correlation pairs without an economic relationship.

### 4.23 Model

For each pair:

1. Estimate hedge ratio using rolling regression.
2. Compute spread residual.
3. Test residual stationarity.
4. Estimate half-life of mean reversion.
5. Trade only if half-life and stationarity are stable.

Entry:

- Long spread when z-score below `-2`.
- Short spread when z-score above `+2`.

Exit:

- Exit near z-score `0` or `±0.5`.
- Stop at z-score `3` or time stop based on half-life.
- Kill pair if stationarity breaks.

### 4.24 Regime behavior

- **Bull:** lower allocation; strong trends can break spreads.
- **Sideways:** primary regime.
- **Bear:** works only for highly liquid majors and hedged pairs.
- **Choppy:** can work if volatility is not caused by structural news or liquidation cascades.

### 4.25 Required data

Minimum:

- 15m and 1h OHLCV.
- Funding rate per leg.
- Fees and slippage model.
- Tradability and minimum order metadata.

Better:

- Mark/index price.
- Order book spread and depth.
- Open interest.
- News/event exclusion calendar.

### 4.26 Risk controls

- Do not trade pairs with unstable hedge ratio.
- Do not trade pairs whose rolling correlation drops below threshold.
- Do not trade if funding on both legs creates negative carry above expected spread edge.
- Max pair gross margin: `8%–15%` equity initially.
- Max stat-arb sleeve margin: `25%–35%` initially.
- Stop on residual, not on individual leg unless liquidation risk appears.
- Hard unwind both legs if one leg cannot be adjusted.

### 4.27 Validation standards

Backtest requirements:

- Rolling walk-forward, never full-sample hedge ratios.
- Parameter sensitivity across z-score thresholds `1.5–2.5`.
- Half-life filters tested across ranges.
- Include funding and fees.
- Include stress periods where correlations break.

Minimum pass gates:

- At least `100` historical spread trades across the pair portfolio.
- Positive performance across multiple pairs, not one pair only.
- Max drawdown below `12%` for stat-arb sleeve.
- No pair contributes more than `30%` of total PnL.
- Strategy survives `1.5x–2x` cost assumptions.

---

## 5. Strategies to Defer or Reject

### 5.1 Market making — defer

Institutionally real, but not suitable for the current bot.

Do not implement until Moonshot has:

- L2/tick data warehouse.
- Queue-position and fill-probability simulation.
- Maker/taker fee and rebate-aware execution.
- Inventory skew model.
- Fast cancel/replace infrastructure.
- Adverse-selection detection.
- Multi-venue routing or clear reason to stay single-venue.

Without this, market making becomes slow scalping with adverse selection.

### 5.2 Standalone ML classifier — reject for now

ML should not be the primary strategy until deterministic strategies have clean datasets and baselines.

Allowed uses later:

- Regime classifier.
- Trade filter.
- Feature weighting.
- Funding flip probability model.
- Spread-break probability model.

Not allowed initially:

- “Model says buy” standalone entries.
- LLM-generated trade decisions.
- Continual self-mutation without holdout validation.

### 5.3 Another EMA/BB/scalping/breakout variant — reject

These have already been tried in enough forms. If used at all, they should be small sub-features inside the relative-strength engine, not independent production strategies.

---

## 6. Required Architecture Changes

## 6.1 Add a Portfolio Strategy Layer

The current pipeline produces single-symbol setups and then opens single positions. The new engines need to emit **portfolio intents**.

Add a new abstraction:

- `StrategyIntent`
  - `strategy_id`
  - `engine_name`
  - `intent_type`: `single_leg`, `multi_leg`, `basket`, `rebalance`, `unwind`
  - `legs[]`
  - `expected_edge_bps`
  - `expected_holding_minutes`
  - `confidence`
  - `risk_budget_pct`
  - `regime_tags`
  - `reason`

- `LegIntent`
  - `symbol`
  - `side`: `long` or `short`
  - `target_notional_usd`
  - `target_margin_usd`
  - `leverage`
  - `hedge_role`: `alpha`, `hedge`, `carry`, `spread_leg`
  - `max_slippage_bps`

The portfolio layer should sit before `PositionManager.open_position` and decide whether the whole intent can be safely executed.

## 6.2 Add Multi-Leg Position Management

Current `Position` is single-leg. Add:

- `PortfolioPosition`
  - `id`
  - `strategy_id`
  - `engine_name`
  - `status`
  - `legs[]`
  - `opened_at`
  - `target_hedge_ratios`
  - `current_beta`
  - `realized_pnl_usd`
  - `unrealized_pnl_usd`
  - `funding_pnl_usd`
  - `fees_usd`
  - `close_reason`

- `PositionLeg`
  - `symbol`
  - `side`
  - `entry_price`
  - `amount`
  - `notional_usd`
  - `margin_usd`
  - `leverage`
  - `exchange_order_ids`
  - `exchange_sl_order_id`

Acceptance rule:

- A multi-leg position is not considered open until every required leg is confirmed.
- If any leg fails, all filled legs must be immediately unwound.

## 6.3 Add Portfolio-Level Risk Manager

The existing `RiskManager` handles single-position sizing and portfolio gates. Keep it, but add a higher-level layer:

- Gross notional exposure.
- Net notional exposure.
- Margin usage.
- BTC beta exposure.
- Per-engine margin budgets.
- Per-symbol total exposure across engines.
- Correlation-adjusted exposure.
- Funding liability forecast.
- Liquidation distance per leg.
- Portfolio VaR or expected shortfall approximation.

New risk gates:

- Max total margin utilization.
- Max gross notional by regime.
- Max net beta by regime.
- Max single asset exposure across all strategies.
- Max engine drawdown.
- Max funding liability per 8h window.
- Max number of simultaneous multi-leg positions.

## 6.4 Add Research and Backtest Warehouse

Do not continue the pattern of deploying, losing, patching, and pruning.

Add a research data layer that stores:

- OHLCV by symbol/timeframe.
- Funding rates and funding timestamps.
- Mark/index prices.
- Fees and slippage estimates.
- Open interest if available.
- Spreads/order book snapshots if available.
- Trade fills.
- Strategy decisions, including rejected decisions.
- Regime snapshots.

Add backtest modules for:

- Funding carry.
- Relative strength baskets.
- Pair spreads.

Backtests must use only data available at the time of decision.

## 6.5 Add Regime Oracle v2

Avoid performance-feedback regime loops. Regime should be based on exogenous market state:

- BTC/ETH trend.
- Realized volatility.
- Cross-sectional dispersion.
- Market breadth.
- Funding skew.
- Correlation concentration.
- Liquidity/spread stress.

Output:

- `risk_on_bull`
- `controlled_uptrend`
- `sideways_carry`
- `high_dispersion_rotation`
- `bear_deleveraging`
- `liquidation_stress`
- `dead_chop`

Map these richer states back to simple dashboard labels if needed.

---

## 7. Target Allocation Model

Initial growth-oriented allocation after backtest approval:

| Regime | Carry | Relative Strength | Stat Arb | Cash / No Trade |
|---|---:|---:|---:|---:|
| Bull / risk-on | 25% | 55% | 15% | 5% |
| Controlled uptrend | 30% | 45% | 20% | 5% |
| Sideways | 45% | 20% | 30% | 5% |
| Bear | 45% | 20% net-short/hedged | 25% | 10% |
| Choppy | 35% | 10% | 20% | 35% |
| Liquidation stress | 0% new | 0% new | 0% new | 100% |

These are **risk budgets**, not raw notional. Actual notional depends on leverage and volatility.

Scaling policy:

- Start each approved engine at `25%` of target allocation.
- Move to `50%` after paper/live shadow passes.
- Move to `100%` only after live micro-capital passes without operational errors.
- Add growth leverage only after the engine shows stable live expectancy.

---

## 8. Implementation Phases

## Phase 0 — Freeze and Baseline

Goal: stop uncontrolled strategy churn.

Tasks:

1. Freeze existing strategy tweaks except critical execution/risk bugs.
2. Export current `.env`, config, and active strategy weights.
3. Pull last `300–1000` trades from MongoDB.
4. Produce baseline metrics by:
   - setup type,
   - regime,
   - symbol,
   - exit reason,
   - leverage,
   - funding rate,
   - hold time,
   - BTC momentum score.
5. Confirm current live runner and VM state before any future deploy.

Acceptance:

- Baseline report exists.
- Current system can be compared against new engines.
- No new strategy code is deployed during baseline extraction.

## Phase 1 — Research Harness

Goal: make backtesting mandatory.

Tasks:

1. Build historical data downloader for OHLCV and funding rates.
2. Store data in reproducible local format.
3. Add deterministic backtest runner.
4. Add cost model:
   - taker fees,
   - maker fees if used,
   - slippage,
   - spread,
   - funding payments,
   - failed/retried orders.
5. Add walk-forward runner.
6. Add report generator.

Acceptance:

- Backtests can be rerun from raw cached data.
- Every strategy report includes in-sample, out-of-sample, walk-forward, regime split, and stress-cost results.
- No strategy can be promoted without a report.

## Phase 2 — Portfolio Foundation

Goal: support multi-leg strategies safely.

Tasks:

1. Add `StrategyIntent` and `LegIntent` schemas.
2. Add multi-leg execution coordinator.
3. Add portfolio-level ledger.
4. Add portfolio risk manager.
5. Add atomic-ish entry logic:
   - pre-check all legs,
   - execute legs,
   - verify fills,
   - place stops if needed,
   - unwind if incomplete.
6. Add multi-leg DB persistence.
7. Add reconciliation for multi-leg positions.

Acceptance:

- Unit tests cover partial leg failure and unwind.
- Integration tests cover long+short basket entry in paper mode.
- Dashboard/API can show portfolio positions and legs.
- Existing single-leg positions still work.

## Phase 3 — Implement Strategy Engines

### 3A. Carry Engine

Tasks:

1. Add funding scanner.
2. Add spot-perp and perp-perp opportunity scoring.
3. Add hedge ratio computation.
4. Add funding PnL accounting.
5. Add carry-specific exits.
6. Add engine-level kill switch.

Acceptance:

- Backtest passes minimum standards.
- Paper mode shows correct funding accrual simulation or actual funding accounting.
- If one leg fails, all legs unwind.

### 3B. Relative Strength Engine

Tasks:

1. Add universe builder.
2. Add cross-sectional rank model.
3. Add hedge model.
4. Add rebalance scheduler.
5. Add basket-level exits.
6. Add turnover limiter.

Acceptance:

- Backtest beats BTC and current baseline after costs.
- Basket exposure stays within beta and gross limits.
- Rebalance does not churn every cycle.

### 3C. Stat-Arb Engine

Tasks:

1. Add pair universe and economic relationship tags.
2. Add rolling hedge ratio estimation.
3. Add stationarity tests.
4. Add z-score entry/exit.
5. Add pair kill switch for broken cointegration.

Acceptance:

- Backtest passes pair portfolio requirements.
- Trades are spread-accounted, not leg-accounted only.
- Pair stops trigger on residual behavior.

## Phase 4 — Allocator and Regime Integration

Goal: combine engines without overlap blow-ups.

Tasks:

1. Build `PortfolioAllocator`.
2. Convert regime state into engine budgets.
3. Allocate risk by engine expectancy and regime fit.
4. Add engine cooldowns.
5. Add capital ramping rules.
6. Add global “liquidation stress” no-new-entry mode.

Acceptance:

- Engines cannot exceed their budget.
- Engines cannot accidentally double-expose the same symbol beyond limits.
- Allocator logs every budget decision.

## Phase 5 — Paper Trading Gates

Goal: prove operational behavior before live capital.

Paper requirements:

- At least `30` calendar days, or shorter only if each engine has sufficient trades/funding events.
- Carry: at least `30` funding windows observed.
- Relative strength: at least `50` basket rebalances/signals.
- Stat arb: at least `50` pair signals or all available signals with documented insufficiency.
- Zero unreconciled positions.
- Zero failed unwinds.
- Dashboard and DB PnL match exchange/accounting.

Promotion gates:

- No critical execution bug.
- No engine violates risk budget.
- No single symbol dominates PnL.
- Paper results are directionally consistent with backtest.

## Phase 6 — Live Rollout

Rollout ladder:

1. Live micro-capital: `5%` of intended risk.
2. Live small: `15%`.
3. Live half: `50%`.
4. Live full: `100%`.
5. Growth leverage: only after full-size stability.

Each ladder step requires:

- Minimum runtime.
- Minimum trades/events.
- No critical reconciliation errors.
- Drawdown within expected envelope.
- Human approval before increasing capital.

---

## 9. Validation and Backtesting Rules

Use the “break it before deploying it” standard.

For every engine:

- Define hypothesis in one sentence.
- Define exact rules before testing.
- Include realistic fees and slippage.
- Test `1.5x` and `2x` cost assumptions.
- Use walk-forward validation.
- Run parameter sensitivity.
- Report by regime.
- Report by symbol and pair.
- Include max drawdown and tail loss.
- Include liquidation-distance stress.
- Include exchange failure assumptions.

Reject strategies that:

- Work only on one exact parameter value.
- Work only in one short date window.
- Make most PnL from one symbol.
- Fail after `2x` costs.
- Require perfect fills.
- Require unimplemented L2/tick infrastructure.
- Cannot explain why the edge should persist.

---

## 10. Specific Codebase Integration Notes

### 10.1 `backend/server.py`

Current `_run_cycle` merges:

- legacy watcher/analyzer/Bayesian pipeline,
- old `StrategyManager`,
- `RegimeEngine`.

Add a new portfolio strategy pipeline before single-leg entry logic:

- `_portfolio_strategy_pipeline()` emits `StrategyIntent` objects.
- `PortfolioAllocator` approves/rejects intents.
- `MultiLegExecutionCoordinator` executes approved intents.

Do not force multi-leg engines through `approved` single-symbol setup dicts.

Important blockers to address:

- The global short disable gate must not apply to hedged portfolio engines.
- Bear-regime blanket pause must not block market-neutral carry/stat-arb if validated.
- Legacy analyzer’s short block should remain for legacy directional entries, but not for portfolio engines.

### 10.2 `src/position_manager.py`

Keep existing single-position manager for legacy and emergency compatibility.

Add either:

- a new `PortfolioPositionManager`, or
- a compatible extension that manages multi-leg positions separately.

Do not overload the existing `Position` class until the multi-leg lifecycle is stable.

### 10.3 `src/risk_manager.py`

Keep current sizing functions for single-leg positions.

Add `PortfolioRiskManager` for:

- gross exposure,
- net exposure,
- beta exposure,
- per-engine budgets,
- hedge drift,
- funding liability,
- correlated symbol limits.

### 10.4 `src/exchange_ccxt.py` and `src/execution_core.py`

Existing long/short futures functions are useful.

Need additions:

- batch preflight checks,
- per-leg slippage checks,
- mark/index price access,
- funding payment retrieval if available,
- better order/fill grouping by portfolio position ID.

### 10.5 `src/strategies/*`

Do not place new engines beside old strategies if that forces them into the old single-signal interface.

Suggested structure:

- `src/portfolio/intent.py`
- `src/portfolio/portfolio_position.py`
- `src/portfolio/portfolio_risk.py`
- `src/portfolio/allocator.py`
- `src/portfolio/multi_leg_execution.py`
- `src/engines/carry_engine.py`
- `src/engines/relative_strength_engine.py`
- `src/engines/stat_arb_engine.py`
- `src/research/backtests/`

---

## 11. Testing Requirements

### Unit tests

Required coverage:

- Funding APR calculation.
- Hedge ratio calculation.
- Z-score and stationarity checks.
- Relative-strength ranking.
- Portfolio budget allocation.
- Multi-leg fill success.
- Multi-leg partial failure and unwind.
- Funding PnL accounting.
- Gross/net/beta exposure calculations.
- Engine kill switches.

### Integration tests

Required scenarios:

- Carry intent opens spot + perp legs.
- Perp-perp carry opens long + short legs.
- Relative-strength basket opens multiple legs and rebalances.
- Stat-arb pair opens and closes on residual mean reversion.
- One leg rejected by exchange causes full unwind.
- Exchange-side stop triggers and DB reconciles correctly.
- Restart recovery restores all portfolio positions and legs.

### Backtest tests

Required checks:

- No look-ahead data usage.
- Costs are applied.
- Walk-forward splits are respected.
- Parameter sweeps produce full reports.
- Strategy report fails closed if data is insufficient.

---

## 12. Operational Guardrails

The bot must have these hard stop states:

- Exchange balance mismatch.
- Position ledger mismatch.
- Failed unwind.
- Missing hedge leg.
- Funding API unavailable for carry positions.
- Mark/index price unavailable for futures risk.
- Liquidation distance below minimum threshold.
- Daily loss circuit breaker.
- Engine-level drawdown breach.
- Portfolio beta breach.

In these states:

- Block new entries.
- Continue managing exits.
- Alert immediately.
- Do not rely on Chiron/LLM to decide safety-critical actions.

---

## 13. Chiron / AI Agent Role

AI agents should not invent live trades.

Allowed AI roles:

- Summarize performance reports.
- Detect anomalies in logs.
- Suggest research hypotheses.
- Propose parameter ranges for backtests.
- Generate code under tests.
- Explain why a gate rejected a trade.

Not allowed:

- Override risk gates.
- Promote strategies without backtest artifacts.
- Auto-raise leverage after short lucky streaks.
- Add new packages without approval.
- Create live strategy changes directly on VM without test and deployment workflow.

---

## 14. Development Ticket Breakdown

### Ticket 1 — Baseline Trade Audit

Deliverables:

- Script to export trade stats by setup/regime/symbol/exit/leverage.
- Markdown report comparing current v8 behavior to historical versions.
- Data dictionary for existing MongoDB fields.

Acceptance:

- Report identifies top profit/loss contributors.
- Report can be regenerated.

### Ticket 2 — Research Data Store

Deliverables:

- Historical OHLCV downloader.
- Funding-rate downloader.
- Mark/index price support if available.
- Local cached dataset format.

Acceptance:

- Reproducible data snapshots.
- Missing-data report.

### Ticket 3 — Backtest Framework

Deliverables:

- Generic event-driven backtest engine for multi-leg strategies.
- Cost model.
- Walk-forward runner.
- Report generator.

Acceptance:

- Backtests can run without live exchange keys.
- Strategy reports include pass/fail gates.

### Ticket 4 — Portfolio Position Model

Deliverables:

- `StrategyIntent`, `LegIntent`, `PortfolioPosition`, `PositionLeg`.
- DB schema/migration or compatible collections.
- Serialization and recovery tests.

Acceptance:

- Multi-leg state survives restart.

### Ticket 5 — Multi-Leg Execution Coordinator

Deliverables:

- Preflight checks.
- Sequenced execution.
- Fill verification.
- Failure unwind.
- Reconciliation hooks.

Acceptance:

- Partial leg failure test passes.
- No orphan hedge leg remains after simulated failure.

### Ticket 6 — Portfolio Risk Manager

Deliverables:

- Gross/net exposure.
- Margin utilization.
- Engine budget gates.
- Beta exposure estimate.
- Funding liability forecast.

Acceptance:

- Risk manager blocks budget breaches.
- Risk decisions are logged with reasons.

### Ticket 7 — Carry Engine

Deliverables:

- Opportunity scanner.
- Spot-perp and perp-perp variants.
- Funding PnL accounting.
- Backtest report.
- Paper-trading integration.

Acceptance:

- Backtest passes gates before paper.
- Paper position funding accounting reconciles.

### Ticket 8 — Relative Strength Engine

Deliverables:

- Universe/ranking model.
- Basket constructor.
- Hedge model.
- Rebalance logic.
- Backtest report.

Acceptance:

- Beats baseline after costs in OOS tests.

### Ticket 9 — Stat-Arb Engine

Deliverables:

- Pair selector.
- Rolling hedge ratio.
- Spread z-score model.
- Pair lifecycle manager.
- Backtest report.

Acceptance:

- Pair portfolio passes stationarity and OOS gates.

### Ticket 10 — Allocator + Regime Oracle v2

Deliverables:

- Regime state features.
- Engine budget allocator.
- Allocation dashboard fields.

Acceptance:

- No engine can exceed its risk budget.
- Regime transitions change budgets without forced churn.

### Ticket 11 — Paper Gate and Deployment Workflow

Deliverables:

- Paper mode scripts.
- Promotion checklist.
- Live rollout ladder.
- VM deployment runbook update.

Acceptance:

- A strategy cannot be marked live-ready without artifacts.

---

## 15. Final Recommended Build Order

Build in this order:

1. **Research harness and baseline audit.**
2. **Portfolio/multi-leg foundation.**
3. **Carry engine.**
4. **Relative-strength engine.**
5. **Stat-arb engine.**
6. **Allocator and regime oracle.**
7. **Paper trading.**
8. **Micro-live.**
9. **Scale only after proof.**

Do not start by coding all three strategy engines into the current single-leg pipeline. That will recreate the same architecture problem with new names.

---

## 16. Definition of Done

The overhaul is complete only when:

- There is a reproducible backtest framework.
- Each of the top 3 engines has a backtest report.
- Multi-leg execution is implemented and tested.
- Portfolio-level risk limits are enforced.
- Paper trading passes operational gates.
- Live rollout starts at micro-risk.
- The old long-only momentum stack is no longer the primary driver of account equity.
- Devs can answer: “What edge is this engine harvesting, and why should it persist?” for every live strategy.

---

## 17. Bottom Line

Moonshot should evolve from a signal-chasing bot into a **portfolio trading system**.

The highest-confidence path is:

1. Use **funding/basis carry** as the robust cash-flow engine.
2. Use **market-neutral relative strength** as the aggressive growth engine.
3. Use **cointegration/stat-arb** as the sideways/choppy engine.

Everything else should be a support layer, research track, or explicitly deferred.

There is no honest plan that can guarantee consistent profitability, but this plan stops repeating the same failed single-leg alt-momentum experiment and moves the bot toward strategy families that are structurally more robust, regime-aware, and suitable for autonomous operation.
