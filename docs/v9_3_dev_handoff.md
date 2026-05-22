# v9.3 Dev Handoff — Stop-Loss Asymmetry Fixes

**Created:** 2026-05-21  
**Branch target:** `main` (deploy after review)  
**VM:** 85.9.198.137 — restart bot service after deploy

---

## Status Summary

| Fix | Label | Status | File |
|-----|-------|--------|------|
| Hard dollar risk cap per trade | **C1** | ❌ TODO | `src/risk_manager.py` |
| Raise early-loss exit threshold | **C2** | ❌ TODO | `src/position_manager.py` |
| Time-based profit ratchet after 1h | **C3** | ✅ Already live (v9.2, lines 943–962) | `src/position_manager.py` |
| Choppy max_positions → 1 | **C4** | ✅ Already live (line 145) | `src/bigbrother.py` |

**Only C1 and C2 require code changes.**

---

## Root Cause Recap (why C1/C2 matter)

```
183 live trades (May 8–21):
  Bot gross PnL:    +$37.20
  Binance actual:   -$11.00   ← fees/slippage eat everything
  Avg win:          $0.85 (mostly tiny tier1 partial exits: $0.20)
  Avg loss:        -$1.97
  Biggest loss:    -$7.57 (ALPINE, $1,893 notional on $363 account)
  "8 wins wiped":   ALPINE alone wipes 38 tier1 wins ($7.57 ÷ $0.197)
```

The asymmetry has two independent causes:
1. **C1 cause**: `max_notional = equity × 0.80 × leverage` is a portfolio ceiling
   used as a per-position cap. On a $363 account × 7x it allows **$2,032 per trade**.
   ALPINE ($1,893) and AT ($1,996) both hit this cap → -$7.57/-$4.79 from <1% moves.
2. **C2 cause**: `_early_loss_threshold = -0.3%` exits trades at normal crypto noise
   (0.3–0.8% ATR is single-candle movement). 12 trades killed at -0.3% with **0% WR** —
   all were cut before they could recover.

---

## C1 — Hard Dollar Risk Cap Per Trade

### File
`src/risk_manager.py`

### The Bug

```@/Users/vishnuvardhanmedara/Moonshot-CEX/src/risk_manager.py:576-591
        max_notional = (
            current_equity * 0.80 * leverage
        )  # deploy up to 80% equity as margin across positions
        notional = min(notional, max_notional)
        notional = min(notional, 50_000.0)  # absolute hard cap for futures notional
        # v8.0: $150 MARGIN floor (was $50 notional). Tiny positions produced
        # trailing wins averaging $0.30 — not worth the fee drag. Only lift
        # to $150 if the per-position equity-percentage cap headroom allows it.
        _min_margin = (
            150.0 if current_equity * self.max_single_exposure_pct >= 150.0 else 50.0
        )
        notional = max(notional, _min_margin * leverage)
        # Re-apply ALL ceilings after floor lift (order matters: the floor can
        # raise notional above any of the caps when equity is small).
        notional = min(notional, max_notional, 50_000.0)
```

**Problem 1 — `0.80 × leverage` cap:**  
Intended as portfolio ceiling (80% of equity across ALL positions), but applied
per-trade. At $363 equity × 7x leverage → $2,032 single-position cap. ALPINE hit
$1,893 and AT hit $1,996 — both near the ceiling. At -0.40% price move:
$1,893 × 0.004 = **$7.57 loss = 2.1% equity from a single pip move**.

**Problem 2 — `_min_margin = 150.0` floor:**  
`max_single_exposure_pct = 0.08` (constructor default). At equity > $1,875:
`equity × 0.08 >= $150` → floor = $150 margin → **$1,050 notional minimum**.
At 2% SL: $1,050 × 0.02 = **$21 per stop = 5.8% equity**. Not acceptable for
a small account that built up to $1,875 from $363.

### The Fix

Replace the entire block (lines 576–591) with:

```python
        # v9.3 C1: Per-position notional cap tied to tier_max_single (not 0.80 portfolio pct).
        # Old 0.80 × leverage cap was a PORTFOLIO ceiling misapplied per-position.
        # $363 × 0.80 × 7 = $2,032 allowed per single trade → ALPINE lost -$7.57 on
        # -0.40% from $1,893 notional. Fix: cap = equity × tier_max_single × leverage.
        # Small tier (tier_max_single=0.12): $363 × 0.12 × 7 = $305 max notional.
        # At 2% SL: $305 × 0.02 = $6.10 = 1.68% equity per trade. Sustainable.
        max_notional = current_equity * self._tier_max_single * leverage
        notional = min(notional, max_notional)
        notional = min(notional, 50_000.0)  # absolute hard cap unchanged
        # v9.3 C1: Adaptive margin floor — scales with account size.
        # Old flat $150 floor created $1,050+ notional minimums for accounts ≥$1,875.
        # At 2% SL: $1,050 × 2% = $21 = 5.8% equity risk per trade — too large.
        # New: min($30, equity × 5%). At $363: min($30, $18.15) = $18.15 margin
        # → $127 notional → 2% SL → $2.54 max loss = 0.7% equity per trade.
        _min_margin = min(30.0, current_equity * 0.05)
        notional = max(notional, _min_margin * leverage)
        # Re-apply ALL ceilings after floor lift
        notional = min(notional, max_notional, 50_000.0)
```

### Exact Diff

```
OLD line 577-579:
    max_notional = (
        current_equity * 0.80 * leverage
    )  # deploy up to 80% equity as margin across positions

NEW:
    # v9.3 C1: Per-position notional cap tied to tier_max_single (not 0.80 portfolio pct).
    # ... (see comment above)
    max_notional = current_equity * self._tier_max_single * leverage

OLD lines 585-587:
    _min_margin = (
        150.0 if current_equity * self.max_single_exposure_pct >= 150.0 else 50.0
    )

NEW:
    _min_margin = min(30.0, current_equity * 0.05)
```

### Impact Modelling

| Account | Old max notional | New max notional | Old max loss @2% | New max loss @2% |
|---------|-----------------|-----------------|-----------------|-----------------|
| $363 (now) | $2,032 | **$305** | $40.64 | **$6.10** |
| $1,000 | $5,600 | **$840** | $112 | **$16.80** |
| $5,000 | $28,000 | **$4,200** | $560 | **$84** |

**Backfire risk**: Winning positions (CHZ +$15.78, TWT +$19.25) were on large
notionals. With C1, those same winners would produce ~$3–5 instead of $15–19.
**This is acceptable** — the goal is consistent survival, not occasional home-run
on an oversized trade. The trailing stop still captures full percentage moves,
just on smaller notional.

### Verification After Deploy

1. Check logs for: `[Risk] FUTURES size: notional=` — confirm notional < $400 on
   current $363 account.
2. Confirm no `notional=$1,800+` entries in next 24h.
3. Watch for `[Risk] Account tier: small (equity=...)` at each restart to confirm
   `_tier_max_single = 0.12` is being applied.

---

## C2 — Raise Early-Loss Exit Threshold

### File
`src/position_manager.py`

### The Bug

```@/Users/vishnuvardhanmedara/Moonshot-CEX/src/position_manager.py:1061-1063
        _profit_lock_threshold = 1.0  # pct
        _early_loss_threshold = -0.3  # pct
        _early_loss_multiplier = 1.0
```

**Problem**: `-0.3%` threshold exits any trade that is -0.3% or worse at
`time_exit_hours × 1.0` (in choppy regime: 2h base × 0.50 × 1.0 = **1h**).

A crypto futures token with 0.3–0.8% ATR moves -0.3% in a **single candle** as
normal noise. This fires on trades that haven't failed — they just haven't moved
yet. Live data: 12 trades hit `time_exit_early_loss`, **0% WR**, -$11.58 net.

The early-loss check fires at:
- Choppy: 4h × 0.50 × 1.0 = **2h** — cut at 2h if -0.3%
- Bull/sideways: 4h × 0.75 × 1.0 = **3h** — cut at 3h if -0.3%

Raising to -1.0% and 1.5× delay:
- Choppy: 4h × 0.50 × 1.5 = **3h** — cut at 3h only if genuinely -1.0%
- Bull/sideways: 4h × 0.75 × 1.5 = **4.5h** — rare, trailing stop usually fires first

### The Fix

```@/Users/vishnuvardhanmedara/Moonshot-CEX/src/position_manager.py:1061-1063
        _profit_lock_threshold = 1.0  # pct
        _early_loss_threshold = -0.3  # pct
        _early_loss_multiplier = 1.0
```

Replace with:

```python
        _profit_lock_threshold = 1.0  # pct — unchanged
        # v9.3 C2: raised from -0.3% (normal ATR noise) to -1.0% (genuine failure).
        # 12 trades fired at -0.3% with 0% WR — killed before recovery. At -1.0%
        # a trade is genuinely stalled; the extra time (1.5× vs 1.0×) lets momentum
        # develop. SL at -2% still backstops true losers.
        _early_loss_threshold = -1.0  # pct — v9.3 C2 (was -0.3%)
        _early_loss_multiplier = 1.5  # v9.3 C2: fire at 1.5× base time (was 1.0×)
```

### Exact Diff

```
OLD line 1062:    _early_loss_threshold = -0.3  # pct
NEW:              _early_loss_threshold = -1.0  # pct — v9.3 C2 (was -0.3%)

OLD line 1063:    _early_loss_multiplier = 1.0
NEW:              _early_loss_multiplier = 1.5  # v9.3 C2: fire at 1.5× base time (was 1.0×)
```

### Impact Modelling

Before: trade at -0.3% for 2h → immediate exit, lock -$0.97 avg
After: trade must be **both** below -1.0% **and** past 3h (choppy) before early exit

Expected outcome for the 12 trades that previously hit early_loss:
- ~6 would have recovered to flat or small win (SL was -2%, noise range -0.3 to -1%)
- ~4 would exit via `time_exit_max` at 2× base: -$1.44 avg (similar to current)
- ~2 would hit SL at -2%: -$2.98 each (slightly worse)
- Net expected improvement: +$4–7 per cycle of 12 such trades

**Backfire risk**: Holds zombie positions 1h longer in choppy. Capital is tied up
that could be used for new trades. Mitigated by C4 (choppy max_positions=1 already
live) — there's only one slot anyway, not 3.

### Verification After Deploy

Watch logs for `[PM] time_exit_early_loss` — should appear 0–1× per day, not
5–6×/day. If you see daily `time_exit_early_loss` volume unchanged, raise threshold
further to -1.5%.

---

## Already Live — No Code Changes Needed

### C3 — Time-Based Profit Ratchet (LIVE)

```@/Users/vishnuvardhanmedara/Moonshot-CEX/src/position_manager.py:943-962
        # ── Time-based profit ratchet (+0.5% PnL after 1h) ──────────────────
        # v9.2 (Fix C): If a trade is in profit (≥0.5%) after 60 minutes, lock the floor.
        # This converts fade-back losers into BE trades.
        if pos.hold_time_hours() >= 1.0 and pnl_pct >= 0.5:
            if pos.side == "long":
                time_be_stop = pos.entry_price * 1.002
                if time_be_stop > pos.stop_loss:
                    ...
                    pos.stop_loss = time_be_stop
                    await self._update_exchange_sl(pos, pos.stop_loss)
```

ALPINE-style fade (green for 30min, then reversed to -0.40%) would now be capped at
BE+0.2% once it crossed +0.5% for >60min. Converts ALPINE -$7.57 → ~-$0.38.

### C4 — Choppy Max Positions = 1 (LIVE)

```@/Users/vishnuvardhanmedara/Moonshot-CEX/src/bigbrother.py:142-145
    "bull": 4,
    "sideways": 4,
    "bear": 2,
    "choppy": 1,
```

Limits fee drain. 98 choppy trades at $0.016/trade gross = fee-negative at $0.25 fees.
One slot means 50% fewer choppy entries.

---

## Deploy Sequence

```bash
# 1. Make changes locally
git add src/risk_manager.py src/position_manager.py
git commit -m "fix(sizing): C1 per-position notional cap + C2 early-loss threshold (v9.3)"
git push origin main

# 2. Deploy to VM
bash scripts/vm3.sh deploy

# 3. Confirm running
bash scripts/vm3.sh status
```

### Smoke-Test Checklist (first 30 min after deploy)

- [ ] Log line: `[Risk] FUTURES size: notional=$XXX` — confirm < $400 at current equity
- [ ] Log line: `[Risk] Account tier: small` — confirms `_tier_max_single=0.12` active
- [ ] No `time_exit_early_loss` firing on positions that have been open < 3h
- [ ] `time_exit_early_loss` only fires if `pnl_pct < -1.0` (grep logs to verify threshold)
- [ ] `[PM] Time-based profit ratchet` fires on any position green > 1h (C3 check)

---

## CHANGELOG Entry (prepend to CHANGELOG.md)

```markdown
## [v9.3] — 2026-05-21

### Fixed
- **C1 Risk sizing**: `max_notional` cap changed from `equity × 0.80 × leverage`
  (portfolio ceiling misapplied per-position) to `equity × tier_max_single × leverage`.
  Eliminates ALPINE/AT-style oversized losses ($7.57/$4.79 from <1% moves on $363 account).
  Margin floor changed from flat $150 to adaptive `min($30, equity × 5%)`.
- **C2 Early-loss threshold**: `_early_loss_threshold` raised from -0.3% to -1.0%
  and `_early_loss_multiplier` raised from 1.0× to 1.5×. Prevents noise-based exits
  (12 trades, 0% WR, -$11.58) on positions that haven't genuinely failed.
```

---

## Do NOT Touch

- **SL width at -2%**: correct for crypto ATR. Tightening to -1% causes noise
  stop-outs and kills the trailing stop edge. Root cause is position SIZE, not SL %.
- **`time_exit_max`**: firing at 2× time for flat/losing trades (WR=25%) is correct —
  cutting dead capital. Confirmed saving ~$1.54/trade vs running to full SL.
- **`REGIME_MAX_POSITIONS["choppy"] = 1`**: already at correct value.
- **`_profit_lock_threshold = 1.0`**: correct — don't change this; it's the floor for
  "still has upside" exemption from time_exit_max.
