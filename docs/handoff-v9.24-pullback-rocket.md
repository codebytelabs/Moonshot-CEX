# v9.24 Handoff — Pullback Rocket (Accounting Fix + Merge-Priority Fix)

Target: `s5mcf-builder` (Composer 2.5 Fast)
Baseline: v9.23 (Jun 28, 2026 — pullback-only live, bad families shadow-only, sizing fix)
Constraint: **conservative, not reckless.** Bug fixes + feature-flagged guards only. No leverage/sizing/shorts changes.

---

## 0. State of the account (Jul 2, 2026)

| Metric | Value |
|---|---|
| Go-live equity | ~$375 |
| Current equity | ~$229 |
| Wallet drawdown | **-38.9%** |
| DB live closed PnL (424 trades) | **-$3.18** |
| `closed_on_restart` positions | **280** |
| Best week (Jun 1–7) | +$16.10, PF 2.16 |
| Worst week (Jun 8–14) | -$13.52, WR 50% |
| Post-v9.23 (Jun 28 → Jul 2) | $228.79 → $229.05 (+$0.26) |

**Setup PnL (live):**

| Setup | Trades | PnL |
|---|---|---|
| `pullback` | 10 | **+$29.25** |
| `vwap_momentum_breakout` | 311 | **-$20.44** |
| `momentum` | 52 | -$6.35 |
| `rs_continuation` | 23 | -$3.60 |

**Headline:** ~$146 wallet loss vs ~$3 DB PnL = accounting broken. v9.23 stops new bleed but two bugs still starve pullback and hide real PnL.

---

## P0 changes (ship this release)

### P0-1 — Merge priority steals pullback slot from VWAP (confidence 90%)

**Root cause:** `backend/server.py:1553-1601` merges regime_engine first. VWAP hardcodes `setup_type="vwap_momentum_breakout"` (`src/strategies/vwap_momentum.py:218`). Analyzer FAST-TRACK can classify same symbol as `pullback`. Regime claims slot first → legacy pullback dropped → surviving setup is VWAP → correctly shadow-blocked by v9.23 playbook. Result: FAST-TRACK "approved" log but zero live entry.

**Fix:**
1. Create `src/signal_merge.py` with `merge_pipeline_setups()` — extract merge loop, testable.
2. When `live_bad_family_shadow_only` + blocked setup + same symbol has allowed (`pullback`/`ema_ribbon_pullback`) candidate this cycle → defer blocked signal, let allowed win slot.
3. Wire into `server.py`, replace lines 1553-1601.
4. New knob: `LIVE_PLAYBOOK_MERGE_GUARD_ENABLED=true` (default on).

**Guardrails:** Never increases trade count. Only prevents blocked family from stealing slot when better alternative exists. Rollback: env flip.

### P0-2 — `closed_on_restart` never writes trades (confidence 85%)

**Root cause:** `server.py:4027-4050` marks `closed_on_restart` without calling `_handle_position_exit()`. Real exchange PnL invisible to DB. 280 positions = major gap contributor.

**Phase A (do first, no code):**
```bash
python scripts/reconcile_wallet.py --days 60
python scripts/vm4_reconcile.py
```
Record gap split: closed_on_restart vs fees/funding vs unexplained.

**Phase B (ship if Phase A confirms):**
1. Add `_backfill_restart_pnl()` — query Binance `REALIZED_PNL` for symbol/window.
2. If exactly 1 match → route through `_handle_position_exit()`.
3. If 0 or 2+ matches → fall back to current behavior (never guess).
4. New knob: `RESTART_PNL_BACKFILL_ENABLED=true`.

---

## P1 (after P0 stable ≥72h)

- P1-1: `tests/test_v924_pullback_rocket.py` (7 tests — see Tests)
- P1-2: `LIVE_ALLOWED_LEGACY_SLOTS` — raise only if telemetry shows continued starvation
- P1-3: `scripts/backfill_closed_on_restart_pnl.py` — one-shot historical backfill (dry-run first)
- P1-4: Daily `reconcile_wallet.py` cron
- P1-5: Repo hygiene — move scratch scripts, verify `vm3.env` in `.gitignore`

## P2 (backlog)

- Pause VWAP signal generation entirely if shadow data confirms continued negative edge
- Re-evaluate mean-rev / rs_continuation for promotion after more shadow data

## Out of scope

- `SHORTS_LIVE_ENABLED` stays false
- No widening `LIVE_ALLOWED_SETUP_TYPES`
- No leverage/sizing cap changes

---

## Config knobs (new)

| Env | Default | Effect |
|---|---|---|
| `LIVE_PLAYBOOK_MERGE_GUARD_ENABLED` | `true` | P0-1 merge guard |
| `RESTART_PNL_BACKFILL_ENABLED` | `true` | P0-2 restart PnL backfill |
| `LIVE_ALLOWED_LEGACY_SLOTS` | `2` | P1 only, no-op default |

---

## Tests

New: `tests/test_v924_pullback_rocket.py`
1. `test_merge_defers_blocked_regime_signal_when_allowed_legacy_alt_exists`
2. `test_merge_keeps_blocked_regime_signal_when_no_allowed_alt`
3. `test_merge_noop_when_live_gate_disabled`
4. `test_merge_respects_legacy_slot_cap`
5. `test_restart_pnl_backfill_returns_none_on_ambiguous_income`
6. `test_restart_pnl_backfill_returns_exit_result_on_single_match`
7. `test_restart_pnl_backfill_disabled_by_flag`

Run: `pytest tests/test_v924_pullback_rocket.py tests/test_v923_live_playbook.py -v`

---

## Deploy (VM4)

1. Phase A: run reconcile scripts, record gap
2. Ship P0-1 + P0-2, both flags default true
3. Full pytest green
4. rsync to VM4, patch `.env`, restart `moonshot-bot.service`
5. Monitor 72h — grep `merge_deferred_for_allowed_alt`, `restart-PnL backfilled`, `bad_family_shadow_only`
6. Re-run reconcile at 72h — new-window gap should be near fees/funding only

## Success metrics (72h)

- `merge_deferred_for_allowed_alt` fires ≥1 (proves bug was real)
- At least 1 `closed_on_restart_reconciled` trade on next restart
- Wallet-vs-DB gap for new window within fees tolerance
- Pullback trade count does not decrease
- No new Recovery exceptions

## Rollback

- Recovery exceptions → `RESTART_PNL_BACKFILL_ENABLED=false`
- Unexpected live volume increase → `LIVE_PLAYBOOK_MERGE_GUARD_ENABLED=false`
- Backfill PnL mismatch vs Binance UI → `RESTART_PNL_BACKFILL_ENABLED=false`

---

## Files touched

| Action | Path |
|---|---|
| create | `src/signal_merge.py` |
| modify | `backend/server.py` |
| modify | `src/config.py` |
| create | `tests/test_v924_pullback_rocket.py` |
| modify | `tests/test_v923_live_playbook.py` |
| create | `docs/handoff-v9.24-pullback-rocket.md` |
