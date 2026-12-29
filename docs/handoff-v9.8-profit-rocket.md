# Handoff: Profit Rocket v9.8

Target file: docs/handoff-v9.8-profit-rocket.md
Baseline: v9.7 (alt-breadth rally override in BigBrother, shadow engines on)
Constraint: only changes with ≥90% confidence of improving net PnL, each with a guardrail. Bear hard gate (server.py:1324) is untouched.

## Ticker universe

Live funnel as measured (627 pairs scanned):

1. `WatcherAgent.scan()` (src/watcher.py:63) — all USDT pairs → stablecoin/wrapped blacklist → volume ≥ $2M (`WATCHER_MIN_VOLUME_24H_USD`, ×0.3 in bear/choppy) → spread guard (1.0% bull/sideways, 1.5% bear) → composite setup score (EMA ribbon / BB squeeze / VWAP, + volume modifier) → top 30 (`WATCHER_TOP_N`, config.py:96), with short-quota carve-outs.
2. Breadth computed over the full 627-pair universe before filtering (watcher.py:81-101): `pct_up5` (share of alts +5% on 24h) and `median_24h`, stored in `watcher.last_breadth`.
3. `AnalyzerAgent.analyze()` (src/analyzer.py:44) — 4-timeframe TA on the top 30, hard gates (4H EMA99, anti-chase, RSI), keeps top 12 (`ANALYZER_TOP_N`) above min score 40 (+3 bear, +5 choppy).
4. Bayesian decide → v8.0 merge (backend/server.py:1304-1360): RegimeEngine (unlimited) > old strategy pipeline (vwap_momentum only) > legacy analyzer (2 slots). Bear hard gate drops everything at server.py:1324.

Note: the RegimeEngine pipeline (server.py:1248-1266) re-scans the watcher and consumes the **same top-30** — every signal source in the system sees only watcher's top 30.

## Diagnosis

Live incident: tape with `pct_up5 = 17.5%` (broad alt rally; ~110 of 627 alts up ≥5%) produced **zero long entries**.

Three compounding causes, all confirmed in code:

1. **EMA99 macro gate blocks the entire rally cohort.** analyzer.py:123 blocks longs when 4H close < EMA99×0.98. In a rally that starts from a downtrend bottom, nearly every mover is still below its 4H EMA99 (a ~16-day-lookback EMA) — the gate is structurally unable to admit early-rally longs. The strongest movers are blocked precisely when breadth says the move is real.
2. **v9.7 breadth override threshold misses the observed tape.** bigbrother.py:482 requires `pct_up5 >= 0.20 or median_24h >= 2.5` to override choppy→sideways. At 17.5% the override fails, regime stays choppy, analyzer min score rises +5, and short-quota logic (watcher.py:210-217) gives up to 60% of the top-30 to shorts — shrinking the long candidate pool in a long tape.
3. **Watcher ranking is setup-score-driven, not strength-driven.** `_score_symbol` (watcher.py:320-458) actively penalizes extension (price > EMA5×1.03 → −30 pts), so the actual rally leaders rank low and often miss the top 30 entirely. The analyzer's fast-track (analyzer.py:231-267) can admit pumping tokens past lagging gates — but only if they reach the analyzer at all.

Net effect: in rally tape the funnel starves at both ends — leaders don't make top-30, and what does make it gets killed by EMA99.

## P0 changes (90%+ only) with file/line/spec

### P0-1 — Breadth-aware EMA99 tolerance — ACCEPT, confidence 92%

When the market-wide tape confirms a broad rally, relax (never remove) the EMA99 long gate.

- **src/config.py** (insert after line 101, Analyzer section):
  - `breadth_rally_pct_up5: float = Field(default=0.15, alias="BREADTH_RALLY_PCT_UP5")`
  - `breadth_rally_median_24h: float = Field(default=1.5, alias="BREADTH_RALLY_MEDIAN_24H")`
  - `ema99_rally_tolerance: float = Field(default=0.95, alias="EMA99_RALLY_TOLERANCE")`
- **src/analyzer.py:44** — `analyze(self, candidates, regime="sideways", breadth: Optional[dict] = None)`; thread `breadth` into `_analyze_symbol`.
- **src/analyzer.py:123** — replace fixed `* 0.98`:
  ```python
  _rally = bool(breadth
                and float(breadth.get("pct_up5") or 0) >= cfg.breadth_rally_pct_up5
                and float(breadth.get("median_24h") or 0) >= cfg.breadth_rally_median_24h)
  _tol = cfg.ema99_rally_tolerance if _rally else 0.98
  if direction == "long" and closes_4h[-1] < ema99_4h * _tol:
      ... return None
  ```
  Log explicitly when the relaxed tolerance admits a symbol (grep-able: `EMA99 RALLY TOLERANCE`).
- **backend/server.py:1209** — `setups = await _analyzer.analyze(cands, regime=current_regime, breadth=_watcher.last_breadth)`.

Guardrails: requires BOTH pct_up5≥15% AND median_24h≥+1.5% (double confirmation, stricter than the v9.7 OR); gate is relaxed 0.98→0.95, never disabled; short side untouched; all downstream protections remain (anti-chase ≥5% pullback block, RSI gates, R:R≥1.8 rejection, universal 2% SL cap analyzer.py:564-579, Bayesian threshold, bear hard gate).
Why 92%: current behavior in this exact tape is 0 long entries — pure opportunity cost. Risk per admitted trade is capped at 2% SL; only the *frequency* in breadth-confirmed tape changes.

### P0-2 — Lower BigBrother breadth override 20%→15% — ACCEPT, confidence 93%

- **src/bigbrother.py:482** — change `if _pct_up5 >= 0.20 or _median_24h >= 2.5:` to `if _pct_up5 >= 0.15 or _median_24h >= 2.5:` (read the 0.15 from `cfg.breadth_rally_pct_up5` to keep one knob).

Guardrails: only flips choppy→sideways when BTC is flat (the enclosing −1.2%..+1.2% branch, bigbrother.py:477); does not touch bull/bear detection or the bear hard gate; sideways still applies full analyzer gates (min score 40 vs choppy 45).
Why 93%: directly fixes the observed miss at 17.5%. 15% of 600+ alts up ≥5% simultaneously is not chop by any definition; the cost of misclassifying real chop as sideways is bounded by every downstream gate.

### P0-3 — Relative-strength rank bonus in watcher during rally tape — ACCEPT, confidence 90%

- **src/watcher.py** (`_score_symbol`, after line 437 `score = max(0.0, best_setup_score) + vol_pts`):
  ```python
  # v9.8: rally-tape relative strength — surface actual leaders to analyzer
  _b = self.last_breadth or {}
  if (not for_short and not inverted
          and float(_b.get("pct_up5") or 0) >= 0.15
          and float(_b.get("median_24h") or 0) >= 1.5
          and pct_change_24h > 0):
      rs_pts = min(pct_change_24h * 0.67, 10.0)   # +10 max at 24h ≥ +15%
      score += rs_pts
      score_breakdown["rs_rally"] = round(rs_pts, 1)
  ```
  (Move the `pct_change_24h = float(ticker.get("percentage") or 0.0)` assignment from line 440 above this block.) `last_breadth` is set at watcher.py:93 before any scoring, so it's available.

Guardrails: capped at +10 pts (vs setup scores of 30-80) — a tiebreaker, not an override; longs only; only under the same double breadth confirmation as P0-1; changes only *which* candidates the analyzer sees — every analyzer gate still applies.
Why 90% (borderline, honest): cross-sectional 24h RS is the strongest documented ranking signal in broad crypto rallies, and the current −30 overextension penalty actively buries leaders. Residual 10%: RS-chasing admits some late entries; the anti-chase gate (≥5% pullback-from-high block) and fast-track exhaustion checks are the existing backstop. The +10 cap is what keeps this above the bar — do not raise it in this release.

## P1 optional

- **WATCHER_TOP_N 30→40 (not 50), telemetry-gated.** config.py:96. Each extra candidate costs up to 4 OHLCV fetches in the analyzer (Redis TTL 240s softens this), and the watcher is scanned **twice** per cycle (legacy + RegimeEngine pipelines, server.py:1202 and 1255). Ship only with a cycle-duration log assertion (< 25s p95 on VM4); revert if breached. Profit confidence ~70%: analyzer `top_n=12` and `max_positions=3` are the binding constraints, so widening the funnel mostly helps when P0-3 reorders it.
- **Reuse one watcher scan per cycle.** Cache the `cands` from `_legacy_pipeline` and pass to `_regime_engine_pipeline` instead of re-scanning (server.py:1255). Pure cost/latency win, no signal change. Do after the 72h test to avoid confounding.

## Rejected (<90%)

- **Merge RegimeEngine/breakout signals into the analyzer queue even if not in watcher top-30 — REJECT, confidence ~60%.** The premise is false in current code: RegimeEngine consumes the watcher top-30 itself (server.py:1255-1259), so it cannot produce signals for symbols outside the top-30 — there is nothing to merge. Additionally, RegimeEngine signals already *bypass* the analyzer and its EMA99 gate entirely (merged directly at server.py:1313-1318); routing them through the analyzer would add gating, reducing entries, the opposite of the goal. The real fix for top-30 starvation is P0-3 (+P1 top_n).
- **WATCHER_TOP_N 30→50 — REJECT at 50 in this release.** ~200 OHLCV fetches/cycle on a 30s cycle with a double watcher scan risks rate-limit stalls and cycle overruns that would corrupt the 72h test. Demoted to P1 at 40 with telemetry.

## Test plan VM4 72h

1. Deploy v9.8 to VM4 in current paper/demo mode; do not change `SHORTS_ENABLED`, bear gate, or risk caps. Set `BREADTH_RALLY_PCT_UP5=0.15`, `BREADTH_RALLY_MEDIAN_24H=1.5`, `EMA99_RALLY_TOLERANCE=0.95`.
2. Instrumentation to verify (grep logs):
   - `EMA99 RALLY TOLERANCE` admissions per day, and what fraction subsequently pass all remaining gates.
   - `ALT RALLY OVERRIDE` firings at pct_up5 in [15%, 20%) — the band P0-2 newly unlocks.
   - `rs_rally` in watcher score_breakdown — confirm leaders entering top-30 that previously missed it.
   - Cycle duration p95 (must stay < 25s).
3. Success criteria at 72h (vs prior 72h on VM4):
   - Long entries during breadth-confirmed windows > 0 (currently 0 — the headline fix).
   - Win rate on rally-tolerance-admitted trades ≥ 45% and net PnL ≥ 0 on that cohort.
   - No regression in non-rally windows (entries/PnL within noise of baseline).
   - Zero bear-gate violations (grep `BEAR REGIME HARD GATE` — count must equal drops, no entries after).
4. Rollback triggers (any one): rally-cohort net PnL < −2% of equity; consecutive-loss breaker fires twice in rally windows; cycle p95 > 25s. Rollback = revert the three env knobs to disable (set `BREADTH_RALLY_PCT_UP5=1.0`) — no code revert needed, which is why the thresholds are config-driven.
5. If green at 72h: run `scripts/live_performance_audit.py` on the window, then consider P1 items.

## Files touched

| Action | Path | Notes |
|--------|------|-------|
| modify | src/config.py | 3 new fields after line 101 (analyzer section) |
| modify | src/analyzer.py | `analyze()` signature line 44; EMA99 gate lines 119-128 |
| modify | src/watcher.py | RS rally bonus in `_score_symbol` after line 437 |
| modify | src/bigbrother.py | line 482 threshold 0.20 → cfg-driven 0.15 |
| modify | backend/server.py | line 1209 pass `breadth=_watcher.last_breadth` |
| create | docs/handoff-v9.8-profit-rocket.md | this document |

---

## Addendum (planner d7cc034b — code-verified, Jun 12)

Shipped above: breadth-aware EMA99 + breadth override 15% + RS rank bonus.

**Additional P0 (not yet built):** `vwap_momentum.py` partial-candle `vol_ratio` bug — in-progress 1h candle vs 20-bar completed average structurally understates volume first ~40min/hour; 81% WR strategy fires mostly late hour. Fix: pro-rate `volumes_1h[-1]` by elapsed fraction (floor 0.25), avg from `[-21:-1]`.

**Hygiene (P1):** `bb_mean_rev` weight 1.0 in sideways but `bb_mean_reversion` not in server allowlist → 100% signals dead. Zero weight or allowlist (allowlist rejected — negative EV).

**Planner conflict noted:** d7cc034b rejected breadth 20→15% as curve-fit; a6b37919 accepted at 93%. Shipped version uses 15% — rollback via `BREADTH_RALLY_PCT_UP5=1.0` if 72h test fails.
