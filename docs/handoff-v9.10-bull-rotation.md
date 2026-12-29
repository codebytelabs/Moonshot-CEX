# v9.10 — Bull Capital Rotation

## Problem
Bull regime + 75% market green, but 136 `correlation_guard(2_alts_open)` rejects/24h while OG/SUPER ranked #1.

## P0 Fixes
| Knob | Default | Rollback |
|------|---------|----------|
| `CORRELATION_GUARD_MAX_ALTS_BULL` | 4 | 2 |
| `WATCHER_MIN_VOLUME_BULL_USD` | 5_000_000 | 2_000_000 |
| `RANK_ROTATION_MIN_SCORE` | 68 | 999 (disable) |
| `RANK_ROTATION_WEAK_VOL_USD` | 4_000_000 | — |

## 72h validation
- `correlation_guard` rejects ↓ materially
- `RANK ROTATION` logs when upgrading weak→strong
- trailing_stop* share of closes ↑
- fee-inclusive net PnL ↑
