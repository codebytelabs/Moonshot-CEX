---
name: smc
category: crypto
triggers: ["order block", "fair value gap", "fvg", "liquidity grab", "smart money", "smc", "breaker block", "choch", "bos"]
inputs: ["symbol", "timeframe", "direction"]
outputs: ["key_levels", "bias", "entry_zone", "invalidation"]
required_tools: [moonshot_data, bash]
---

# Smart Money Concepts (SMC) Analysis

## When to use
- For any momentum or breakout entry to identify optimal entry zones and invalidation.
- When ta_score is >= 65 and you want to refine entry within the setup.
- For identifying high-probability reversal zones.

## Method
1. **Break of Structure (BOS):** A candle close above/below the last significant swing high/low.
   - BOS in direction of trade → confirms trend; increases conviction.
2. **Change of Character (CHoCH):** First opposing BOS after a trend — signals potential reversal.
   - CHoCH against trade direction → reduce conviction or wait.
3. **Order Block (OB):** Last opposing candle before an impulsive move.
   - Price returning to OB in trend direction → high-probability entry zone.
4. **Fair Value Gap (FVG):** 3-candle pattern where middle candle has no overlap with surrounding candles.
   - Price filling FVG in trend direction → normal; continuing without fill → gap magnet.
5. **Liquidity Grab:** Price sweeps a previous high/low then rejects → institutional order flow.

## Output schema
```json
{
  "bias": "bullish|bearish|neutral",
  "key_levels": [{"type": "OB", "price": 63200, "direction": "demand"}],
  "entry_zone": {"low": 62800, "high": 63200},
  "invalidation": 61500,
  "confidence_adjust": 0.10,
  "notes": "Demand OB at 63200, last BOS bullish"
}
```

## Failure modes
- SMC works best on liquid, high-volume assets. Avoid on < $10M daily volume.
- On 5m charts, noise overwhelms structure — use 15m or 1h for key levels.
- Requires OHLCV candle data from moonshot_data.

## Examples
- BTC: Bullish BOS on 1h + demand OB at 63,200 → entry_zone 62,800-63,200 → +0.10 confidence.
- ETH: CHoCH on 15m after long entry → invalidation at recent swing low → reassess.
