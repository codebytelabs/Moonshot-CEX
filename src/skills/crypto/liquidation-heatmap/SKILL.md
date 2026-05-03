---
name: liquidation-heatmap
category: crypto
triggers: ["liquidation", "liq level", "stop hunt", "cascade", "open interest"]
inputs: ["symbol", "current_price", "direction"]
outputs: ["nearest_liq_level", "liq_density", "risk_assessment"]
required_tools: [moonshot_data, bash]
---

# Liquidation Heatmap Analysis

## When to use
- Before entering any directional trade to check if price is near a liquidation cascade zone.
- When open interest is unusually high relative to recent average.
- When assessing stop-hunt risk for a breakout entry.

## Method
1. Fetch OI (open interest) from `moonshot_data --oi {symbol}`.
2. Estimate key liquidation levels using leverage bands:
   - 10x longs liquidate at entry * 0.90 (9% below)
   - 5x longs liquidate at entry * 0.81 (19% below)
   - 10x shorts liquidate at entry * 1.10 (10% above)
3. Classify proximity:
   - Price within 2% of a large liquidation cluster → HIGH risk (stop hunt likely).
   - Price 2-5% from cluster → MEDIUM risk.
   - Price > 5% from nearest cluster → LOW risk.
4. Check OI trend: if OI rising > 15% in 1h → new leverage entering (momentum confirmation OR top formation).

## Output schema
```json
{
  "nearest_liq_level": 62500,
  "liq_distance_pct": 1.8,
  "liq_density": "high|medium|low",
  "oi_trend": "rising|falling|flat",
  "risk_assessment": "stop_hunt_risk|safe|unclear",
  "confidence_adjust": -0.15
}
```

## Failure modes
- OI data may not be available for illiquid tokens (< $50M daily volume).
- Liquidation levels are estimates — actual exchange liquidation prices depend on isolated vs cross margin.

## Examples
- BTC at $65,000 with large 10x long cluster at $63,500 (2.3% below) → medium risk, consider tighter SL.
- ETH at $3,200 with 10x short cluster at $3,350 (4.7% above) → medium risk for shorts.
