---
name: perp-funding-basis
category: crypto
triggers: ["funding rate", "basis", "carry", "funding", "perp premium"]
inputs: ["symbol", "exchange", "horizon"]
outputs: ["funding_regime", "annualized_apr", "carry_recommendation"]
required_tools: [moonshot_data, bash]
---

# Perpetual Funding & Basis Analysis

## When to use
- Any time the signal involves funding rates, carry, basis, or perpetual premium.
- Before entering a long when market sentiment might be over-leveraged long (high positive funding).
- Before entering a short when funding is deeply negative (crowded short).

## Method
1. Pull current 8h funding from `moonshot_data --funding {symbol}`.
2. Annualize: `apr = funding_8h * 3 * 365 * 100` → percent.
3. Classify regime:
   - `>50%` APR → extreme long bias, shorts carry positive yield → CAUTION for longs.
   - `20-50%` APR → elevated funding, longs pay cost → reduce long conviction slightly.
   - `-10% to 20%` APR → neutral → no funding adjustment.
   - `< -10%` APR → negative funding, shorts paying → CAUTION for shorts.
4. Compute basis: `(perp_price - spot_price) / spot_price * 100`.
   - Positive basis > 0.3% → contango, bullish but crowded.
   - Negative basis < -0.3% → backwardation, bearish.

## Output schema
```json
{
  "funding_regime": "extreme_long_bias|elevated|neutral|negative",
  "annualized_apr": 42.5,
  "basis_pct": 0.18,
  "carry_recommendation": "reduce_long|hold|reduce_short",
  "confidence_penalty": -0.1
}
```

## Failure modes
- Exchange API lag may show stale funding (refresh within 15 min).
- During funding resets (every 8h), rates may spike momentarily — wait 5 min after reset.

## Examples
- BTC funding 0.03% per 8h = 32.8% APR → elevated → reduce_long conviction by 0.05.
- ETH funding -0.01% per 8h = -10.9% APR → negative → reduce_short conviction by 0.05.
