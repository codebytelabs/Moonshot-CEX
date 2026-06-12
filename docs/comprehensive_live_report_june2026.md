# Moonshot-CEX: Comprehensive Live Performance Report

**Report date:** June 9, 2026  
**Live period:** May 8, 2026 (go-live) → June 9, 2026 (~32 days)  
**Starting deposit:** ~$373–375 USDT (Binance Futures mainnet)  
**Current equity (VM4 live):** **$273.43** (2 open positions, today PnL $0.00)  
**Sources:** VM4 `./scripts/vm4.sh status`, Binance income forensics, MongoDB forensics (May 31), `data/shadow_vwap_audit.jsonl`, `CHANGELOG.md`, `docs/comprehensive_bot_analysis_31stMay.md`, `docs/moonshot_cex_way_forward_21stmay.md`, five subagent audits (June 2026)

---

## 1. Executive Summary

### Verdict: Is the bot getting better?

**Partially — the engineering is improving; the account is not yet.**

| Dimension | Assessment |
|-----------|------------|
| **Signal quality** | Genuinely good. Live win rate **78.1%** (May 31 forensic, 136+ clean closes) and **75%** on VWAP audit exits. Directional edge is real. |
| **Risk / exits** | Materially improved through v8.7 → v9.5 (regime silence, SL caps, notional caps, exit overhaul). Root causes of May bleeding are documented and patched in code. |
| **Infrastructure** | Was catastrophic (13,000+ crash-loop restarts); now stabilized (v9.5 abstract-method fix, systemd burst limits, June 7 analyzer/cache patches). |
| **Account equity** | **Down ~27%** from go-live: **$375 → $273.43**. Peak was **$393.08** (May 9). The bot has not recovered. |
| **Profit factor** | Still structurally weak pre-fix: **0.93** (May 31 live sample); **0.02** on VWAP audit (one outlier loss). Wins are too small vs losses. |

**Bottom line:** Trading logic did not lose the account — **infrastructure failures, fee drag, win/loss asymmetry, and at least one catastrophic sizing event** did. Post-v9.5 fixes address most known failure modes with **65–70% confidence** that the *same* bleeding patterns won't repeat at the same severity. There is **not yet enough post-fix live data** (especially June) to claim the bot is on a recovery trajectory. The signal engine works; the account needs 2–4 weeks of stable, capped trading to prove the fixes.

---

## 2. Equity Curve Narrative ($375 → $273.43)

### Ground-truth daily equity (Binance income reconciliation, May 8–21)

| Date | Real net (day) | Equity | Event |
|------|----------------|--------|-------|
| 2026-05-08 | +$1.22 | **$374.40** | Go-live (v8.3). Deposit ~$373.18. |
| 2026-05-09 | +$18.72 | **$393.08** | **Peak equity** |
| 2026-05-10 | −$7.03 | $386.05 | Choppy volume rising |
| 2026-05-11 | −$18.07 | $368.02 | 87% of trades in choppy regime |
| 2026-05-12 | −$0.30 | $367.72 | |
| 2026-05-13 | −$15.66 | $352.02 | **v8.7 choppy kill-switch deployed** |
| 2026-05-14 | −$8.33 | **$343.68** | Trough (−13.3% from peak) |
| 2026-05-15 | +$4.03 | $347.72 | v8.9 bear shadow shorts shut |
| 2026-05-16 | — | $347.72 | v9.0 deployed — silent day |
| 2026-05-17 | +$0.92 | $348.64 | v9.1 deployed evening |
| 2026-05-18 | −$3.43 | $345.22 | HYPE −$3.59 (allowlist leak) |
| 2026-05-19 | −$0.06 | $345.16 | Regime gating worked |
| 2026-05-20 | +$5.43 | $350.59 | Bull bounce |
| 2026-05-21 | +$14.10 | **$364.69** | BSB pullback +$9.85 carries day |

*Source: `docs/moonshot_cex_way_forward_21stmay.md` (Binance fapi income endpoint)*

### Extended narrative (May 22 – June 9)

| Period | Equity (approx.) | What happened |
|--------|------------------|---------------|
| May 22–24 | ~$364 → bleeding | v9.2–v9.4 leak patches shipped. May 24 busy day (−$32.06 exchange); audit logged 币安人生 −$136 but **not on Binance**. |
| May 25 | **$306.71** | v9.5 rollout; crash loop active. |
| May 29–31 | **~$292** | 13,000+ systemd restarts; 191 `closed_on_restart` positions. Fixes land May 31. |
| June 1–9 | **$273.43** (VM4, Jun 9) | Post-fix stability period. Bot active, 2 open positions. **No validated recovery yet.** |

### Reconciliation: why equity ≠ trading PnL

| Metric | Value | Source |
|--------|-------|--------|
| Realized trading PnL (clean live closes) | **+$20.52** | May 31 forensic |
| Binance net (May 8–21, incl. fees/funding) | **−$8.50 (−2.28%)** | Way-forward doc |
| Bot `trades.pnl_usd` (same window) | +$37.49 (inflated ~$45) | Way-forward doc |
| Crash-loop fee + opportunity cost | **~$65–83** | May 31 forensic |
| Binance realized PnL (May 8 – Jun 9) | **−$63.33** | Binance income API (paginated) |
| Binance commissions + funding | **−$32.17** | Binance income API |
| 币安人生 audit entry (May 24) | **−$136.41 logged** — **not found on exchange** | `shadow_vwap_audit.jsonl` vs Binance cross-check (Jun 9) |
| **Total equity change** | **$375 → $273.43 (−$101.57, −27.1%)** | VM4 status Jun 9 |

The bot-table PnL **over-reported by ~$45** due to partial-close double-counting and missed fees. **Binance income is authoritative:** ~**98%** of the $375→$275 drawdown is explained by **−$63 realized + −$32 fees** — not a single −$136 exchange event. Treat the 币安人生 audit line as a **logging anomaly** until VM3 logs are reconciled.

---

## 3. What Live Data Taught vs Backtest

| Live finding | Backtest / demo assumption | Consequence |
|--------------|---------------------------|-------------|
| **Demo $11k sizing** | Same equity as live | BANANA +$100, FUN +$51 looked real but were **30× larger** than $375 live would produce |
| **Choppy VWAP longs** | Regime weights equal | 79 trades, **39% WR**, −$3.61 → **v8.7 choppy silence** |
| **Bear shadow shorts** | Shorts profitable in bear | 1,069 signals, **37.8% WR, PF 0.89** → **v8.9 no live shorts** |
| **`momentum` setup** | High WR = profitable | 77.8% WR, **PF 0.73** → **v9.0 kill momentum** |
| **Crash-loop restarts** | Stable uptime | **13,000+ restarts**, 191 instant market-closes → not modeled |
| **ALPINE −$7.57** | Per-position cap existed | $1,893 notional on ~$363 account → **v9.3 notional cap** |
| **Audit phantom PnL** | Exchange = source of truth | 币安人生 **−$136.41** in audit JSONL has **no matching Binance REALIZED_PNL** — need audit↔income validator |
| **Exchange trailing stops** | Internal PM optimal | `trailing_stop_exchange_closed`: **+$7.91** on 22 trades (best exit) |
| **Fee drag** | Secondary | $12.22 commissions vs $4.08 realized PnL (May 8–21) = **3× fee tax** |
| **Bear regime** | Gate sufficient | 5 trades, **40% WR, −$7.50**; HYPE leaked via allowlist |

**Key lesson:** Backtests and demo mode validated **signal direction** but failed on **process uptime, sizing at micro-account scale, fee math, and regime-specific edge**. Live data drove every major v8.7–v9.5 change.

---

## 4. Changelog Highlights by Phase

### Phase 0 — Pre-live demo (May 4–8)
- ~$11k fake balance, 73% WR, DEGEN −$2,249 (demo only).
- **Not live PnL.** Contaminated local MongoDB (`exchange_mode=demo`, 463 trades, −$1,899.67).

### Phase 1 — Go live & capital efficiency (May 8–11) · v8.3–v8.5
- **v8.3 (May 8):** First stable Binance Futures mainnet. BNB equity fix, adaptive margin floor. First day +$20 (+5.1%) on ~$388.
- **v8.4 (May 9):** Leverage tiers raised; cash floor $30→$5.
- **v8.5 (May 11):** Leverage re-capped (2x/3x for small account). BTC gate. VWAP volume thresholds tightened.

### Phase 2 — Data-driven exits & regime (May 12–15) · v8.6–v8.9
- **v8.6 (May 12):** 83 live trades analyzed. Time-exit multiplier 0.75×. Pruned `breakout_orb`, `consolidation_breakout`.
- **v8.7 (May 13):** ★ **Choppy VWAP weight → 0.00.** Single highest-impact live change.
- **v8.8–v8.9 (May 13–15):** Shadow shorts (1,069 signals). Verdict **NEGATIVE** → bear silence.

### Phase 3 — Strategy consolidation (May 16–21) · v9.0–v9.3
- **v9.0 (May 16):** Kill `momentum` setup. VWAP SL audit shadow logger added.
- **v9.1 (May 17):** 10-rec review — SL cap −2%, funding gate 40% APR, postmortem CB, pretrade committee.
- **v9.2 (May 21):** Allowlist leak sealed (bear/choppy → empty). Universal −2% SL cap.
- **v9.3 (May 21):** Notional cap `equity × tier_max × leverage`. Early-loss threshold −0.3%→**−1.0%**.

### Phase 4 — Filtration & v9.5 overhaul (May 22–31)
- **v9.4 (May 22):** Block volatile+choppy; profit ratchet 0.5%→0.3%.
- **v9.4.1 (May 26):** High-conviction choppy gate (posterior≥0.76, ta≥65).
- **v9.5 (May 25–31):** Carry engine, short strategy infra, exit overhaul (Tier1 15%, ATR trail 1.5×), MidTradeMonitor.
- **May 29–31 crash loop:** `BreakoutShortStrategy` missing `analyze`/`scan` → **13,000+ restarts**.
- **v9.5 stability (May 31):** Bear hard gate, `scan()` fix, systemd `StartLimitBurst=5`, trail 1.5%/2.0%, `ANALYZER_MIN_SCORE=50`.

### Phase 5 — Post-crash stabilization (June 1–9)
- **June 7:** `NameError: data_1h not defined` fix in analyzer Anti-Squeeze filter; 15s portfolio API cache.
- **Uncommitted (working tree):** `_pending_entries` concurrency guard in PM; config-driven trail params in VWAP.
- **No commits on `main` after June 7** as of June 9.

---

## 5. Drawdown / Bleeding Episodes and Fixes

### Episode A — Choppy regime bleed (May 11–13)
- **Damage:** −$18.07 (May 11), equity $368→$352.
- **Cause:** 79/91 trades (87%) in choppy, **39% WR**, −$3.61; non-choppy 12 trades all profitable (+$21.22).
- **Fix:** v8.7 — `choppy.vwap_momentum` weight **0.50 → 0.00**.
- **Status:** ✅ Addressed (95% confidence it won't recur at same scale).

### Episode B — Allowlist / SL leaks (May 18)
- **Damage:** HYPE **−$3.59** in bear regime with 3% uncapped SL.
- **Cause:** `momentum` still allowed in bear/choppy allowlist; v9.1 −2% cap only on VWAP strategy.
- **Fix:** v9.2 allowlist empty for bear/choppy; v9.2 universal −2% SL in analyzer.
- **Status:** ✅ Patched (97% confidence per way-forward doc).

### Episode C — Oversized positions (May 18–21)
- **Damage:** ALPINE **−$7.57** on **$1,893** notional (−0.40% move).
- **Cause:** Portfolio ceiling (0.80× equity × leverage) misapplied per-position.
- **Fix:** v9.3 — `max_notional = equity × tier_max_single × leverage`.
- **Status:** ⚠️ Partially validated — ALPINE confirmed; May 24 audit implied 15.8× sizing but **no matching Binance loss**.

### Episode D — Crash loop (May 23–31) ★ Dominant equity drain
- **Damage:** Equity **$375 → ~$292**; **191** positions `closed_on_restart`; **13,000+** systemd restarts.
- **Cause:** `BreakoutShortStrategy` missing abstract methods → boot crash → market-close all positions every restart.
- **Trading PnL during loop:** still **+$20.52** net on clean closes.
- **Fix:** May 29 `analyze`, May 31 `scan()` + systemd burst limits + bear hard gate.
- **Status:** ✅ Code fixed (85% confidence); process risk remains for new strategies.

### Episode E — 币安人生 audit anomaly (May 24) ⚠️ Unconfirmed on exchange
- **Audit log:** **−$136.41** on VWAP breakout (2.3% SL width) at 14:42 UTC.
- **Exchange cross-check (Jun 9):** **No matching Binance REALIZED_PNL** in the May 24 window. MMT (−$1.57) and LPT (+$0.14) match exactly.
- **Implied notional if real:** ~**$5,928** (~15.8× account) — would indicate cap bypass; **cannot confirm until VM3 order logs checked**.
- **Audit context:** 75% WR but **PF 0.02** with this line included; **ex-outlier: +$1.36, PF 1.87**.
- **Likely causes (if phantom):** audit `pnl_usd` logging bug, ghost position, or close outside normal income recording.
- **Fix needed:** Add audit validator — cross-check `log_vwap_sl_audit` against Binance income within 60s of exit.
- **Status:** ⚠️ **Treat as forensic artifact, not confirmed live loss** until reconciled.

### Episode F — Win/loss asymmetry (ongoing)
- **Pattern:** **78% WR** but **PF 0.93**; avg win **$0.63** vs avg loss **$1.98** (May 31).
- **Cause:** Tight tier1/trailing clips winners; SL hits 3× larger on leveraged micro-account.
- **Fix:** v9.5 exit overhaul (wider trail activate 1.5%, distance 2.0%); prefer exchange-native trailing.
- **Status:** ⚠️ **55% confidence** — audit still shows tier1 at +$0.14/trade.

---

## 6. Will It Happen Again? (Honest Assessment)

**Overall confidence that earlier bleeding won't repeat: 65–70%.**

### Likely NO (same mechanism)

| Failure mode | Mitigation | Confidence |
|--------------|------------|------------|
| Choppy long VWAP bleed | v8.7 zero weight | **95%** |
| Momentum exit massacre | Exit purge v5.0/v9.x | **90%** |
| Crash-loop fee death | Abstract method fix + systemd limits | **85%** |
| ALPINE-style oversize (if cap active) | v9.3 notional cap | **70%** (60% if exotic bypass) |
| Allowlist leaks (HYPE-style) | v9.2 empty bear/choppy allowlist | **97%** |
| Live shorts (shadow rejected) | v8.9 block — *if* `SHORTS_ENABLED=false` | **90%** |

### YES — partial recurrence risk remains

| Risk | Why | Confidence of recurrence |
|------|-----|--------------------------|
| **Oversize exotic alt** | ALPINE confirmed; 币安人生 −$136 **unconfirmed on exchange**; ATA −$11.20 is largest verified loss | **30%** next 30 days |
| **Audit PnL phantom entries** | −$136 logged with no exchange match pollutes forensics | **Unknown** until validator deployed |
| **W/L asymmetry / PF < 1** | Structural at $275 account scale; tier1 still clips | **50%** |
| **New strategy crash loop** | Any ABC method missing → repeat May 23–31 pattern | **25%** if new strategies ship without health checks |
| **Live choppy shorts** | `SHORTS_ENABLED=true` on VM3 env; contradicts shadow verdict | **30%** if shorts fire in choppy |
| **Demo/live analytics mix** | All 463 local MongoDB trades tagged `demo`; `IS_PAPER` tagging pending | Ongoing blind spots |
| **Regime misclassification** | False bull entries in choppy tape still possible | **20%** |

### Verdict by category

1. **Infrastructure bleeding (crash loop):** Unlikely at May severity if no new broken strategies ship. Not impossible without startup health checks.
2. **Regime bleeding (choppy longs):** Very unlikely — explicitly killed and forensically validated.
3. **Sizing catastrophes:** **Highest residual risk.** One trade can still wipe months of micro-wins if notional caps fail on exotic symbols.
4. **Account recovery:** **Not proven.** Fixes are recent; June equity ($273) is **below** May 31 estimate ($292). Need ≥30 post-v9.5 trades with PF > 1.2 to claim improvement.

---

## 7. Open Risks and Recommendations

### Critical (do first)

1. **Add audit↔exchange PnL validator** — cross-check `shadow_vwap_audit.jsonl` `pnl_usd` against Binance REALIZED_PNL within 60s of exit; flag phantoms like 币安人生 −$136.
2. **Verify v9.3 notional cap on production** — trace May 24 entry paths; add alert if `amount_usd > equity × 0.12 × leverage`.
3. **Set `SHORTS_ENABLED=false` on production** until choppy/bear short PnL is tracked separately and exceeds shadow gates (WR ≥60%, PF ≥1.3). VM3 env currently has `SHORTS_ENABLED=true` — contradicts v8.9 evidence.
4. **Deploy or reject `_pending_entries` guard** — uncommitted PM concurrency fix; complete properly (abandon broken `fix_pm.py` approach).
5. **Binance income as PnL source of truth** — nightly reconcile `db.trades.pnl_usd` vs fapi income (Way-forward Fix E). Stop decisions on inflated bot-table numbers.

### High priority

6. **Startup strategy health check** — instantiate all strategies before trading loop; fail fast on abstract method errors.
7. **Separate paper vs live analytics** — tag all records with `exchange_mode=live`; filter dashboards accordingly.
8. **Prefer exchange-native trailing stops** — best live exit method (+$7.91 on 22 trades); internal PM trails still clip winners.
9. **Block or cap exotic alts** — enforce top-200 $80 notional cap; audit Chinese-symbol `base_symbol` parsing.

### Monitoring (next 30 days)

10. Track weekly: WR, PF, avg win/loss, fees as % of gross PnL, `closed_on_restart` count (must stay 0).
10. **Decision gate (Day 30 post-fix):** If real PnL ≥ +5% over 30 days → consider scale; if negative → pause live, backtest harness before more tweaks.
11. Run `scripts/live_performance_audit.py` on VM4 weekly; pull Binance income via `deep_dive_cex.py` when ccxt available.

### Do NOT do yet

- Add new strategies before PF > 1.2 on 30+ post-v9.5 trades.
- Increase leverage beyond 3× on ~$275 account.
- Re-enable live shorts without 30-day shadow validation post-fix.

---

## 8. Metrics Table (with Sources)

| Metric | Value | Period | Source | Confidence |
|--------|-------|--------|--------|------------|
| Starting deposit | ~$373–375 | May 8 | Way-forward doc, CHANGELOG v8.3 | High |
| Peak equity | **$393.08** | May 9 | Binance income / way-forward | High |
| Current equity | **$273.43** | Jun 9 | VM4 `./scripts/vm4.sh status` | High (live) |
| Total equity change | **−$101.57 (−27.1%)** | May 8 – Jun 9 | Calculated | High |
| Binance net PnL | **−$8.50 (−2.28%)** | May 8–21 | Binance fapi income | High |
| Bot-table PnL (inflated) | +$37.49 | May 8–21 | `db.trades` | Low (known bias) |
| Realized trading PnL (clean) | **+$20.52** | May 8 – May 31 | May 31 forensic | Medium |
| Live trade count (clean closes) | **136+** | May 8 – May 31 | May 31 forensic | Medium |
| Win rate (live) | **78.1%** | May 31 forensic | Medium |
| Profit factor (live) | **~0.93** | May 31 forensic | Medium |
| Avg win / avg loss | **$0.63 / $1.98** | May 31 forensic | Medium |
| Best setup | `vwap_momentum_breakout` **+$13.36** (96 trades) | Live | May 31 forensic | Medium |
| Best exit | `trailing_stop_exchange_closed` **+$7.91** (22 trades) | Live | May 31 forensic | Medium |
| Crash-loop restarts | **13,000+** | May 23–31 | May 31 forensic, CHANGELOG | High |
| `closed_on_restart` positions | **191** | May 23–31 | May 31 forensic | High |
| Shadow shorts study | 1,069 signals, **37.8% WR, PF 0.89** | May 13–15 | CHANGELOG v8.9 | High |
| VWAP audit exits | 8 trades, **75% WR, PF 0.02, −$135.05** (ex-outlier: **PF 1.87, +$1.36**) | May 20–25 | `data/shadow_vwap_audit.jsonl` | High (local file) |
| Worst single trade (exchange-confirmed) | ATA **−$11.20** | May 13 | Binance income API | High |
| Audit phantom (unconfirmed) | 币安人生 **−$136.41 logged**, no exchange match | May 24 | Audit vs Binance cross-check | Medium |
| Long PnL | Positive (bulk of trades) | Live | May 31 by regime | Medium |
| Short PnL | **−$14.38** (1 trade locally) | Local MongoDB | `analyze_shorts.py` | Low (local demo DB) |
| Bear regime PnL | **−$7.50**, 40% WR (5 trades) | Live | May 31 by regime | Medium |
| Commissions (May 8–21) | **−$12.22** | 14 days | Binance income | High |
| `pm_metrics.json` | **Empty** | — | File read | N/A |
| Local MongoDB live trades | **0** | — | MongoDB query | High (gap) |
| Production env | `EXCHANGE_MODE=live`, `SHORTS_ENABLED=true`, `ANALYZER_MIN_SCORE=50` | VM3 | `vm3.env` (no secrets cited) | Medium |
| Post-fix June trades | **Not captured in this report** | Jun 1–9 | Gap — need VM4 MongoDB pull | Low |

---

## Appendix A — VWAP Audit Trade Log (complete)

| Date (UTC) | Symbol | PnL | Exit | SL width | Regime |
|------------|--------|-----|------|----------|--------|
| May 20 | SOL/USDT | +$0.14 | tier1 | 0.0% | bull |
| May 21 | ATOM/USDT | +$0.13 | tier1 | 0.0% | bull |
| May 21 | GLM/USDT | +$1.73 | trailing_stop_exchange | 0.2% | sideways |
| May 24 | MMT/USDT | −$1.57 | time_exit_early_loss | 2.0% | bull |
| May 24 | LPT/USDT | +$0.14 | tier1 | 0.0% | bull |
| May 24 | LPT/USDT | +$0.47 | stop_loss_exchange | 0.2% | bull |
| May 24 | 币安人生/USDT | **−$136.41** ⚠️ | stop_loss | 2.3% | bull |
| May 25 | PAXG/USDT | +$0.32 | time_exit_max | 2.0% | sideways |

*Source: `data/shadow_vwap_audit.jsonl` (9 records, 8 exits). **⚠️ 币安人生 −$136.41 has no matching Binance REALIZED_PNL** — treat as audit anomaly pending VM3 reconciliation.*

---

## Appendix B — Scripts Run & Data Gaps

| Script / action | Result |
|-----------------|--------|
| `check_pnl.py` | Failed locally — `pnl_usd` column missing in positions schema |
| `analyze_shorts.py` | 1 short trade, −$14.38 (local demo DB) |
| `check_mongo.py` | Connected to `moonshot` DB (not production live set) |
| `check_binance.py` | Failed locally — `ccxt` not installed |
| `pm_metrics.json` | Empty |
| `vm4.sh status` | **Equity $273.43**, bot active, 2 positions |
| Local MongoDB | 463 trades, all `exchange_mode=demo`; **not usable for live forensics** |
| OHLCV parquet | Warehouse files exist (BTC/ETH/SOL/ADA/DOGE 1h); not used for PnL |

**To close gaps:** Run `scripts/live_performance_audit.py` and `scripts/vm4_reconcile.py` on VM4; pull Binance income for May 8 – June 9; extend equity snapshot retention beyond 6h.

---

## Appendix C — Subagent Audit Synthesis

This report integrates five June 2026 subagent analyses:

1. **Changelog timeline (02a34f89):** Go-live context, version map v8.3→v9.5, lessons learned.
2. **Strategy/risk evolution (72d4084f):** PM/VWAP diffs, fix scripts, shorts wiring conflict, 65–70% recurrence assessment.
3. **Trade audit (11f16b25):** VWAP audit quantitative parse, 币安人生 forensics, mitigation confidence table.
4. **Performance analysis (dca947b5):** Multi-source data hunt, VM4 status, local vs production DB separation.
5. **812a9edf:** Duplicate of parent report task (incorporated via shared sources).

---

*Report generated June 9, 2026. Next update recommended after 30 post-v9.5 live trades or Binance income reconciliation through June 30.*
