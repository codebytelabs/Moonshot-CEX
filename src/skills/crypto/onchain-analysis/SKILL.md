---
name: onchain-analysis
category: crypto
triggers: ["on-chain", "onchain", "whale", "exchange balance", "netflow", "large transfer"]
inputs: ["symbol", "lookback_hours"]
outputs: ["netflow_direction", "whale_activity", "exchange_balance_trend"]
required_tools: [bash]
---

# On-Chain Analysis

## When to use
- For BTC and ETH positions > $5,000 notional.
- When unusual price action doesn't match technical signals.
- Before entering a trend-follow trade with > 24h expected hold.

## Method
1. Proxy on-chain data using available free signals:
   - Exchange balance trend: rising exchange balances → potential sell pressure.
   - Large whale transfers (> 1,000 BTC or > 10,000 ETH) indicate accumulation/distribution.
2. For alts: use proxy of token unlock schedules (if known) and team wallet activity.
3. Sentiment proxy: social volume spike + price decline = distribution. Social volume spike + price rise = FOMO.
4. Classify netflow:
   - Exchange inflow (coins moving to exchange) → sell pressure.
   - Exchange outflow (coins leaving exchange) → accumulation, bullish.

## Output schema
```json
{
  "netflow_direction": "inflow|outflow|neutral",
  "whale_activity": "accumulating|distributing|quiet",
  "exchange_balance_trend": "rising|falling|flat",
  "confidence_adjust": 0.0,
  "notes": "Proxy analysis — no direct on-chain access"
}
```

## Failure modes
- This skill uses proxies, not actual on-chain data. Treat as supplementary signal only.
- For altcoins, on-chain data is largely unavailable without paid APIs.

## Examples
- ETH exchange balance down 2% in 7d → outflow → mild bullish signal → +0.05.
- BTC 50k moved to Binance within 1h → exchange inflow → caution → -0.05.
