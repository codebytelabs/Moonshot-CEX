# v9.12 Handoff — Data-Driven Edge

**Deployed target:** VM4 (`moonshot-bot.service`)  
**Equity at ship:** ~$250  
**Regime at ship:** choppy (0 positions expected — gates are restrictive by design)

## What shipped

| Knob | Value | Effect |
|------|-------|--------|
| `POSTERIOR_VETO_ENABLED` | true | Block longs with posterior 0.70–0.89 |
| `POSTERIOR_VETO_LOW/HIGH` | 0.70 / 0.89 | Toxic band from 307-trade forensic |
| `CHOPPY_BLOCK_VWAP_LONG` | true | No vwap/momentum/breakout longs in choppy |
| `ALLOWLIST_EMPTY_BLOCKS` | true | Empty choppy allowlist = block all longs |
| `PULLBACK_RANK_MULT` | 1.5 | Pullback wins rank rotation |
| `BULL_TRAIL_SCALE` | 0.85 | Earlier trail in bull |
| VWAP `TRAIL_ACTIVATE_PCT` | 1.2 | Was 1.5 |

## Log lines to watch (48–72h)

- `[Swarm] … skipped: posterior veto band` — veto working
- `[Swarm] … skipped: choppy vwap/momentum long block` — choppy block working
- `CHOPPY PAUSE` — breadth pause (v9.11, still active)
- `[Swarm] … PASSED volatile+choppy gate` — rare half-size entries only

## Validation

```bash
./scripts/vm4.sh status
./scripts/vm4.sh logs   # grep posterior veto / choppy vwap
python scripts/reconcile_wallet.py   # on VM4 — DB vs wallet gap
python scripts/go_live_analysis.py   # refresh forensic JSON
```

## Expected behavior

- **Fewer entries** in choppy — by design. Prior versions bled on marginal mid-confidence VWAP longs.
- **Pullback / low-posterior** setups should rank higher when bull/sideways returns.
- **Trail exits** should dominate over stop_loss family if bull tape resumes.

## Rollback

Set on VM4 `.env` and restart bot:

```
POSTERIOR_VETO_ENABLED=false
CHOPPY_BLOCK_VWAP_LONG=false
ALLOWLIST_EMPTY_BLOCKS=false
```
