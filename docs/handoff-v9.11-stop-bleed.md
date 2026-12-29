# v9.11 — Stop the Bleed

## Problem
Live $375 → ~$250. 73% WR but avg loss $1.81 vs avg win $0.71. Choppy tape (breadth ~9–11%) kept admitting marginal longs. `stop_loss_exchange_closed` (−$62 / 65 trades) and orphan-sweep exits under-recorded PnL in `trades`.

## P0 — Entry gates
| Knob | Default | Effect |
|------|---------|--------|
| `CHOPPY_PAUSE_ENTRIES` | true | Block **all new longs** when regime=choppy AND breadth pct_up5 &lt; threshold |
| `CHOPPY_PAUSE_BREADTH_PCT` | 15 | Percent (15 = 15% of alts up 5%+). Log: `CHOPPY PAUSE` |
| `REGIME_MIN_TA_CHOPPY` | 72 | Min ta_score for legacy pipeline in choppy |
| `REGIME_MIN_TA_SIDEWAYS` | 68 | Min ta_score in sideways |
| `SYMBOL_COOLDOWN_STOP_MINUTES` | 45 | After stop_loss / exchange-closed stop |
| `SYMBOL_COOLDOWN_STOP_CHOPPY_MINUTES` | 90 | Same, in choppy |

Also enforced: `WATCHER_MIN_VOLUME_24H_USD` on every entry; 5m dump gate for strategy signals (`passed_5m_dump_gate`).

## P0 — PnL accounting
- Orphan sweep now calls `_execute_exit` → fill reconciliation → `_handle_position_exit` → `trades` insert with `exchange_mode=live`.
- BTC crash sweep exits now persist to `trades`.
- Audit: `python scripts/reconcile_wallet.py --days 35`

## P1 — Exit economics
| Knob | Default | Effect |
|------|---------|--------|
| `TIME_EXIT_EARLY_LOSS_PCT` | -1.0 | Exit losers at this PnL% after hold threshold |
| `TIME_EXIT_EARLY_LOSS_HOURS_CHOPPY` | 3.0 | Hours before early-loss exit in choppy |
| `TIME_EXIT_EARLY_LOSS_HOURS_SIDEWAYS` | 4.5 | Same in sideways |
| BigBrother choppy `trail_dist` | 1.3× (was 2.0×) | Tighter trail in chop |

## 48h validation
- `CHOPPY PAUSE` logs when breadth &lt; 15%
- Fewer KITE/OPEN/STRK-tier entries in choppy
- `stop_loss_exchange_closed` trades have non-zero `pnl_usd` in Mongo
- `reconcile_wallet.py` gap between Binance REALIZED_PNL and DB sum shrinks
- Re-entry on same symbol within 90m after stop in choppy → `skip_cooldown`

## Rollback
Set `CHOPPY_PAUSE_ENTRIES=false`, lower `REGIME_MIN_TA_*` to 0, restore `trail_dist` 2.0 in `bigbrother.py` REGIME_SCALE choppy.

## Deploy
```bash
py_compile backend/server.py src/config.py src/position_manager.py
pytest tests/test_v911_stop_bleed.py tests/test_risk_manager.py -q
# restart bot on VM3/VM4 after pulling
```
