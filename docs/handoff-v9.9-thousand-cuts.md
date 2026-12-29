# AFC Handoff — v9.9 "Thousand Cuts"

## Goal
Stop death-by-a-thousand-cuts on VM4 (equity $375→$266; 7d: 42 trades, 69% WR,
avg_win $0.77 vs avg_loss $1.36) by fixing exit machinery in `position_manager.py`
WITHOUT touching v9.8 entry funnel.

## P0 Fixes (implemented)

| ID | Fix | Env |
|----|-----|-----|
| P0-1 | Post-tier trail mult 0.15→0.50/0.30; ATR floor on tier1 | `TIER1_TRAIL_TIGHTEN_MULT=0.50` `TIER2_TRAIL_TIGHTEN_MULT=0.30` |
| P0-2 | Phase-2 trail gated until MFE ≥ trail_activate | `PHASE2_TRAIL_REQUIRE_ACTIVATE=true` |
| P0-3 | Fee estimate + `breakeven_stop` relabel + cooldown fix | (code only) |

**Do NOT change:** `TIER1_EXIT_PCT`, `TRAILING_STOP_*`, v9.8 breadth knobs.

## 72h success criteria
- avg_win/avg_loss ≥ 0.85 (baseline 0.57)
- trailing_stop* exits ≥ 20% of closes
- micro-wins ($0–0.35) < 20% of wins
- fee-inclusive net ≥ $0

## Rollback
```
TIER1_TRAIL_TIGHTEN_MULT=0.15
TIER2_TRAIL_TIGHTEN_MULT=0.15
PHASE2_TRAIL_REQUIRE_ACTIVATE=false
```

## Grep validation
- `PHASE2 TRAIL GATED` — trades held +0.5% to +1.5% without micro trail
- `TIER1 TRAIL` — post-tier1 dist 0.6–1.0% not 0.18–0.3%
- `BE RELABEL` / `FEE ESTIMATED`
