---
name: backtest-diagnose
category: tool
triggers: ["backtest", "diagnose strategy", "why is strategy losing", "strategy analysis", "parameter tuning"]
inputs: ["strategy_name", "lookback_days", "min_trades"]
outputs: ["win_rate", "avg_rr", "best_regime", "worst_regime", "param_suggestions"]
required_tools: [moonshot_data, read_file, bash]
---

# Backtest Diagnosis

## When to use
- When Chiron identifies a strategy with WR < 40% over last 72 hours.
- When proposing parameter changes (SL, TP, trailing stop).
- After a major regime change to audit strategy performance.

## Method
1. Fetch closed trades for strategy from `moonshot_data --closed_trades --strategy {strategy_name} --days {lookback_days}`.
2. Compute per-setup metrics:
   - Win rate by setup_type.
   - Average R:R by setup_type.
   - Performance by regime (bull/bear/choppy/sideways).
   - Performance by time of day (UTC hours 0-23).
3. Identify worst performing slice:
   - Any regime with WR < 35% AND >= 5 trades → flag as "underperforming".
   - Any time-of-day window with consistently negative PnL → flag.
4. Parameter sensitivity:
   - If avg_loss > avg_win * 2.5 → SL too wide, suggest tighten by 20%.
   - If trailing_stop never triggers → trail_activate threshold too high.
   - If avg_hold < 30min with negative PnL → noise trades, suggest min_ta_score increase.

## Output schema
```json
{
  "total_trades": 45,
  "win_rate": 0.42,
  "avg_rr": 1.1,
  "best_regime": "bull",
  "worst_regime": "choppy",
  "param_suggestions": [
    {"param": "stop_loss_pct", "current": -3.5, "suggested": -2.8, "reason": "avg_loss 2.8x avg_win"},
    {"param": "min_ta_score", "current": 55, "suggested": 62, "reason": "sub-60 setups WR=28%"}
  ],
  "disable_regimes": ["choppy"]
}
```

## Failure modes
- Fewer than 10 trades → insufficient data, output with LOW confidence.
- Parameter suggestions are heuristic; always validate with paper trading before live apply.

## Examples
- ema_trend strategy: 40 trades, WR=38%, avg_loss=-$31, avg_win=$22 → SL too wide → suggest -2.8%.
- vwap_momentum in choppy: 8 trades, 25% WR → disable in choppy regime.
