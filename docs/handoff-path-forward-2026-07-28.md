# O5XG45F Handoff — Moonshot path forward (2026-07-28)

> Source: Opus5 XHigh planner + deep research. Live capital stays ETH/spot. DEX LIVE=0.

## Verdict: **Portfolio / growth — not intraday**

Arithmetic: measured CEX commission burn ~0.233%/day ≈ **~85%/yr** friction. Weekly portfolio at low turnover ≈ **2–3%/yr**. Live expectancy was statistically **zero** (t≈0.46 on 307 trades). Day-trading base rates: &lt;1% reliably profitable after fees (Barber/Odean Taiwan; Brazil futures persistence studies).

## Top 3

1. **Core trend sleeve** — long-or-cash liquid majors, spot, weekly rebalance (70–100% of any live capital).
2. **Gated liquid-momentum satellite** — reuse `yolo/`, paper-first, hard-capped (0% live until gates).
3. **Demote intraday stack** — timing + risk-off only; never initiates trades.

## Kill list (short)

- No DEX live re-arm until edge exists
- No new v9.x packs until shadow records **exits/PnL**
- No leverage / live shorts / funding carry at ~$150
- No promotion on outcome-conditioned cohorts or n&lt;100

## 30-day goal

Falsifiable measurement + trend sleeve that beats hold-ETH on **drawdown**. Profit is not the KPI at this size.

## Shipped 2026-07-28 (VM5)

| Service | State |
|---------|--------|
| `moonshot-trend` | **LIVE armed** (`TREND_LIVE=1`) — targets BTC/ETH/DOGE long @ 20% each |
| `moonshot-yolo` | Paper only |
| `moonshot-dex` | Shadow / `DEX_LIVE=0` |
| `moonshot-bot` | API up; `MAX_POSITIONS=0`, shorts off, YOLO live killed |

**Blocker:** Binance spot USDT ≈ **$0.02**. Capital still on Robinhood ETH (~$150). Trend sleeve refuses buys until spot is funded. Move USDT to Binance spot → next cycle fills (or `systemctl restart moonshot-trend` after deposit).

---

## Shipped (o5xg45f-builder) — 2026-07-28

### P0 — Shadow outcomes recordable
- `src/shadow_logger.py`: `signal_id`, close fields (`exit_ts`, `exit_price`, `exit_reason`, `pnl_pct`, `pnl_usd`, `mfe_pct`, `mae_pct`), `close_shadow_record`, `forward_mark_open_shadows`
- `scripts/close_shadow_from_warehouse.py` — close open rows from `data/warehouse/ohlcv`
- `src/research/promotion_gates.py` — **promotion path**; entry-time filters only (denies outcome-conditioned keys)
- Tests: `tests/test_path_forward_shadow.py`

### P1 — Core trend sleeve (live product surface)
- `src/strategies/trend_core.py` — `signal(...) -> "long"|"cash"` from lookback return sign
- `src/portfolio/trend_sleeve.py` — equal-weight ≤5 majors, weekly rebalance, **spot only**, no stops/leverage
- CLI: `python -m src.portfolio.trend_sleeve once|maintain|targets`
- Env: `TREND_LIVE` (default **0**), `TREND_LOOKBACK`, `TREND_SYMBOLS`, `TREND_EQUITY_USD`, `TREND_REBALANCE_WEEKDAY`, …
- Deploy: `deploy/moonshot-trend.service` (set `TREND_LIVE=1` only for spot majors; `DEX_LIVE=0`)
- Tests: `tests/test_path_forward_trend.py`

### P2 — YOLO satellite paper
- `deploy/moonshot-yolo.service` forced `YOLO_LIVE=0`, `YOLO_PAPER=1`, `YOLO_ROCKET=0`, weekly-ish loop

### Strategy 3 demote
- Notes on `src/strategies/regime_engine.py` + `__init__.py`: intraday ≠ capital allocator
- `src/portfolio/risk_off.py` — regime → cash dial (100/66/33)

### How to run

```bash
# Close open shadow records from warehouse
.venv/bin/python scripts/close_shadow_from_warehouse.py

# Trend sleeve dry-run (default TREND_LIVE=0)
.venv/bin/python -m src.portfolio.trend_sleeve targets
.venv/bin/python -m src.portfolio.trend_sleeve once --force

# YOLO paper basket
YOLO_PAPER=1 YOLO_LIVE=0 YOLO_ROCKET=0 .venv/bin/python -m yolo run

# Tests
.venv/bin/python -m pytest tests/test_path_forward_shadow.py tests/test_path_forward_trend.py -q
```

### Env cheat-sheet

| Var | Default | Notes |
|-----|---------|-------|
| `TREND_LIVE` | `0` | `1` = spot buy/sell majors only |
| `TREND_LOOKBACK` | `50` | days |
| `TREND_SYMBOLS` | BTC,ETH,SOL,ADA,DOGE | max 5 |
| `TREND_EQUITY_USD` | `150` | sleeve notional |
| `DEX_LIVE` | `0` | **must stay 0** |
| `YOLO_LIVE` | `0` | paper satellite |
| `YOLO_PAPER` | `1` | |
