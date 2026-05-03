---
name: regime-stress
category: risk
triggers: ["regime", "market regime", "bear market", "choppy", "volatile regime", "regime stress"]
inputs: ["current_regime", "recent_performance"]
outputs: ["regime_risk_score", "recommended_exposure_pct", "strategy_adjustments"]
required_tools: [moonshot_data]
---

# Regime Stress Analysis

## When to use
- At the start of any trade cycle when BigBrother reports regime = bear or choppy.
- When win rate has dropped below 40% in the last 10 trades.
- Before sizing a position larger than 10% of equity.

## Method
1. Fetch current regime from `moonshot_data --regime`.
2. Fetch last 10 closed trades win rate from `moonshot_data --recent_trades --limit 10`.
3. Compute regime risk score (0=safe, 1=extreme):
   - bull: 0.1
   - sideways: 0.25
   - bear: 0.60
   - choppy: 0.75
4. Adjust for recent performance:
   - WR < 30% last 10 trades: +0.20 to risk score.
   - WR > 55% last 10 trades: -0.10 to risk score.
5. Map risk score to exposure recommendation:
   - < 0.3: full exposure (per regime capital config).
   - 0.3-0.5: reduce 20%.
   - 0.5-0.7: reduce 40%.
   - > 0.7: reduce 60% or pause new entries.

## Output schema
```json
{
  "regime": "choppy",
  "regime_risk_score": 0.75,
  "recent_wr": 0.35,
  "recommended_exposure_pct": 0.25,
  "strategy_adjustments": ["tighten_sl", "reduce_position_count", "higher_ta_threshold"],
  "risk_gates_triggered": ["poor_recent_performance"],
  "confidence_adjust": -0.15
}
```

## Failure modes
- Regime detection lags by up to 30 minutes (BTC EMA-based).
- Regime changes happen fast in news-driven markets — always confirm with price action.

## Examples
- Choppy regime + WR 30% last 10 → risk_score 0.95 → reduce 60%, tighten all SLs.
- Bull regime + WR 60% → risk_score 0.0 → full exposure, standard sizing.
