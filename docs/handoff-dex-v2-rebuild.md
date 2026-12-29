# MoonshotDEX v2 — Post-mortem & rebuild plan (2026-07-12)

## Executive summary
- **Live trading STOPPED** (`DEX_LIVE=0`, `DEX_AUTONOMOUS=0`).
- Wallet: **~$219 peak → ~$154** (ETH ~$112 + tokens ~$42) ≈ **−30%**.
- Not a one-off rug — **systematic churn + late entries + failed-tx gas + gap SL**.
- Do **not** re-arm live until shadow paper proves edge.

## What happened (facts)
| Metric | Value |
|--------|------:|
| NAV peak | $218.76 |
| NAV now (est.) | ~$154 |
| Fills logged | 83 (74 buys / 9 sells) |
| Successful buys | 12 |
| Failed buys | **62** (many `$1` retries) |
| Sells | mostly `cut_loss_*` or `not_in_desk` |
| Cut losses realized | −25% to **−48%** (slippage/gaps) |

Repeated log pattern every ~10m: `BUY $1` → `estimateGas reverted` → gas wasted.

## Root causes
1. **Late entries** — DexScreener trending/boosts = already hot; we bought strength that mean-reverted.
2. **Failed-buy loop** — same broken route retried every cycle (no blacklist).
3. **Execution** — V3 `amountOutMinimum=0` + wide meme slippage; exits worse than −25% SL.
4. **Cadence** — discovery+risk every 10m; too slow for exits, too eager for new buys.
5. **No account kill** — no daily max-loss circuit breaker.
6. **Went live too early** — paper dry-run was minutes, not days ([CoinBureau bot mistakes](https://coinbureau.com/guides/crypto-trading-bot-mistakes-to-avoid): paper before live).

## Research takeaways
- Bots amplify bad rules; fees/gas/slippage erase thin edges.
- Need written rules, realistic costs, **paper/shadow**, max positions 1–3 first live, kill switch.
- RH meme meta is V3-heavy; wrong pool/fee/retry = death by a thousand reverts.

## Rebuild pillars (v2)
1. **Default OFF** — live requires explicit arm + daily loss cap.
2. **Shadow paper** — same signals/sizing, simulated fills with fee+slip model, ≥7 days.
3. **Fail blacklist** — `coin_id` / pair cool-down after revert (e.g. 6h).
4. **Dual loop** — marks/exits every 60–120s; discovery every 10–15m.
5. **Hard minOut** — never 0; abort if quote impact > X%.
6. **Entry filters** — ban already-extended H24, min liq, symbol hygiene (`$1`, etc.).
7. **Risk** — tighter SL or smaller size; max 2–3 positions; no rotate until shadow green.
8. **Dashboard** — always show wallet+token NAV even when paused.

## Status
- [x] Kill live
- [x] v2 risk loop + blacklist + shadow + hard minOut + daily circuit
- [ ] Re-arm only after shadow review (≥7 days paper edge)

## Deploy shadow (VM5)
```bash
# LIVE stays 0. Fresh shadow DB. Dual loop 90s / 15m.
systemctl restart moonshot-dex
journalctl -u moonshot-dex -f
```
