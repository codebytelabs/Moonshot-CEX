# v9.14 Handoff — Sideways Playbook + Shadow-Gated Shorts

## Phase A (live on deploy)

| Knob | Value | Effect |
|------|-------|--------|
| `CHOPPY_PAUSE_BREADTH_PCT` | 15 | Pause new longs when breadth &lt;15% |
| `SIDEWAYS_BB_MEAN_REV_RANK_MULT` | 1.5 | Boost mean-rev rank in sideways |
| `SIDEWAYS_VWAP_MIN_CONFLUENCE` | 80 | Sideways VWAP needs high confluence |
| `SIDEWAYS_VWAP_MAX_ADX` | 25 | Sideways VWAP blocked when trending |

## Phase B (shadow until replay passes)

| Knob | Value | Effect |
|------|-------|--------|
| `SHORTS_ENABLED` | true | Emit short signals into pipeline |
| `SHORTS_LIVE_ENABLED` | **false** | Shadow-only until promotion |
| `SHORT_CONFLUENCE_FULL_MIN` | 85 | Min short confluence for live |
| `SHORT_POSTERIOR_MIN` | 0.80 | Min posterior |
| `SHORT_BTC_MAX_SCORE` | 0.45 | BTC must be weak |
| `SHORT_SIZE_MULT` | 0.5 | Half size on live shorts |
| `SHORT_MAX_LEVERAGE` | 2 | Cap leverage on live shorts |

## Promotion gates

```bash
python scripts/replay_short_confluence.py --json-out data/short_replay_result.json
```

| Gate | Threshold |
|------|-----------|
| Filtered n | ≥50 |
| Win rate | ≥55% |
| Profit factor | ≥1.2 |

Filter: bear regime + posterior≥0.80 + btc≤0.45 + ta≥65 (+ confluence≥85 when logged).

## Log lines

- `[Swarm] … skipped: sideways VWAP needs confluence` — A3 gate
- `[Swarm] … skipped: sideways VWAP needs ADX` — A3 trending block
- `[ShadowShort] LOGGED` — Phase B shadow path
- `[Swarm] … SHORT LIVE approved` — Phase B live (only when `SHORTS_LIVE_ENABLED=true`)

## Rollback

```
SHORTS_LIVE_ENABLED=false
SIDEWAYS_VWAP_MIN_CONFLUENCE=0
SIDEWAYS_BB_MEAN_REV_RANK_MULT=1.0
```

Keep Phase A breadth pause and v9.13 confluence unless debugging.
