---
name: stablecoin-flow
category: crypto
triggers: ["stablecoin", "usdt flow", "usdc", "tether", "crypto inflow", "capital rotation"]
inputs: ["lookback_hours"]
outputs: ["flow_direction", "flow_intensity", "market_implication"]
required_tools: [bash]
---

# Stablecoin Flow Analysis

## When to use
- Before any large directional trade to assess macro capital flows.
- When deciding between risk-on vs risk-off regime.
- When BTC dominance is changing rapidly.

## Method
1. Proxy stablecoin flow via BTC dominance trend (no direct on-chain access):
   - BTC.D rising + market cap flat → capital rotating from alts to BTC (risk-off).
   - BTC.D falling + market cap rising → capital flowing into alts (risk-on).
   - Total market cap rising + BTC.D flat → fresh stablecoin inflow (bullish).
2. Check USDT/USDC total market cap trend (use bash to fetch CoinGecko global).
3. Classify:
   - Inflow (>2% 24h increase) → bullish.
   - Outflow (<-2% 24h) → bearish.
   - Neutral → no adjustment.

## Output schema
```json
{
  "flow_direction": "inflow|outflow|neutral",
  "flow_intensity": "strong|moderate|weak",
  "btc_dominance_trend": "rising|falling|flat",
  "market_implication": "risk_on|risk_off|neutral",
  "confidence_adjust": 0.05
}
```

## Failure modes
- BTC.D is a noisy proxy; use only for multi-hour trend, not intraday.
- CoinGecko API has rate limits (50 req/min free tier).

## Examples
- BTC.D down 0.5% + total mcap up 2% in 24h → fresh inflow, risk_on, +0.05 confidence.
- BTC.D up 1.2% + total mcap flat → capital rotation, risk_off, -0.05 confidence for alts.
