---
name: correlation-stress
category: risk
triggers: ["correlation", "portfolio stress", "correlated positions", "drawdown cluster", "diversification"]
inputs: ["open_positions", "candidate_symbol"]
outputs: ["portfolio_correlation", "stress_scenario", "size_recommendation"]
required_tools: [moonshot_data, bash]
---

# Correlation & Portfolio Stress Analysis

## When to use
- Before adding any new position when 2+ positions are already open.
- When current positions are all in the same sector (e.g., all DeFi, all L1s).
- When considering a new entry in a volatile regime (choppy/bear).

## Method
1. Fetch current open positions from `moonshot_data --positions`.
2. Group by sector (L1, L2, DeFi, Meme, AI, etc.):
   - If >50% of notional in one sector + candidate in same sector → HIGH correlation risk.
3. BTC beta proxy: alts typically have 0.6-0.9 BTC beta in trending regimes.
   - If portfolio is >80% correlated assets and BTC drops 5% → expect 3-4.5% drawdown.
4. Stress scenario: assume worst-case correlated drop (BTC -10% within 4 hours):
   - Compute estimated portfolio PnL impact using position sizes and BTC beta.
5. Recommend position sizing reduction if:
   - Correlation-adjusted portfolio VaR > max_drawdown_pct (from config).

## Output schema
```json
{
  "portfolio_correlation": 0.78,
  "sector_concentration": {"L1": 0.65, "DeFi": 0.35},
  "stress_pnl_5pct_btc_drop": -320.50,
  "stress_pnl_10pct_btc_drop": -641.00,
  "size_recommendation": "reduce_by_30pct|full_size|skip",
  "risk_gates_triggered": ["high_sector_concentration"],
  "confidence_adjust": -0.10
}
```

## Failure modes
- Sector classification is heuristic; novel tokens may be miscategorized.
- BTC beta is unstable in choppy regimes — treat stress estimate as a floor, not an exact value.

## Examples
- 3 L1 positions open + candidate is another L1 → sector concentration 100% → reduce_by_30pct.
- 1 BTC + 1 ETH + candidate SOL → reasonable diversification → full_size, no penalty.
