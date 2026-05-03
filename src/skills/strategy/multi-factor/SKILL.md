---
name: multi-factor
category: strategy
triggers: ["multi-factor", "confluence", "factor model", "combined signal", "alpha stack"]
inputs: ["symbol", "ta_score", "setup_type", "regime", "funding_apr"]
outputs: ["composite_score", "factor_breakdown", "trade_recommendation"]
required_tools: [moonshot_data]
---

# Multi-Factor Signal Synthesis

## When to use
- After all individual skills have run; synthesize into a single composite verdict.
- When ta_score is borderline (55-65) and you need other factors to tip the decision.
- For any trade above $2,000 notional.

## Method
Combine factor scores (each in [-1, +1] scale, 0 = neutral):

| Factor | Weight | Source |
|--------|--------|--------|
| Technical (ta_score) | 40% | Analyzer output |
| Funding/Carry | 15% | perp-funding-basis skill |
| Regime | 20% | regime-stress skill |
| SMC confluence | 15% | smc skill |
| Correlation risk | 10% | correlation-stress skill |

Composite = weighted sum of all factors.

Thresholds:
- Composite > 0.25 → PROCEED.
- Composite -0.10 to 0.25 → PROCEED_REDUCED (70% size).
- Composite -0.25 to -0.10 → WAIT (skip this signal, monitor).
- Composite < -0.25 → VETO.

## Output schema
```json
{
  "composite_score": 0.18,
  "factor_breakdown": {
    "technical": 0.30,
    "funding": -0.05,
    "regime": 0.10,
    "smc": 0.15,
    "correlation": -0.08
  },
  "verdict": "proceed_reduced",
  "confidence_adjust": 0.18,
  "conviction": "medium"
}
```

## Failure modes
- If fewer than 3 factors are available, widen uncertainty band: all borderline decisions become WAIT.
- Never use composite score to override hard risk gates (max drawdown, daily loss limit).

## Examples
- ta_score=72, neutral funding, bull regime, valid OB, low correlation → composite 0.31 → PROCEED.
- ta_score=58, high funding, choppy regime, no SMC → composite -0.12 → WAIT.
