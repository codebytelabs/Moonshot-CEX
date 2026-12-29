"""
Trend sleeve — equal-weight ≤5 liquid majors, weekly rebalance, spot only.

Path-forward strategy 1 (THE live product). Long or 100% cash per asset.
No stops, no leverage, no shorts.

CLI:
  python -m src.portfolio.trend_sleeve once
  python -m src.portfolio.trend_sleeve maintain

Env (defaults safe / paper):
  TREND_LIVE=0|1          # 0 = dry-run log only (default)
  TREND_LOOKBACK=50
  TREND_SYMBOLS=BTC/USDT,ETH/USDT,SOL/USDT,ADA/USDT,DOGE/USDT
  TREND_EQUITY_USD=150
  TREND_REBALANCE_WEEKDAY=0   # Mon=0 … Sun=6 (UTC)
  TREND_LOOP_HOURS=24
  TREND_WAREHOUSE=data/warehouse/ohlcv
  TREND_STATE=data/trend_sleeve_state.json
  DEX_LIVE must stay 0 — this module never touches DEX.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from loguru import logger

from src.strategies.trend_core import signal as trend_signal

# Hard caps — never leverage / never short via this sleeve
MAX_SYMBOLS = 5
DEFAULT_SYMBOLS = ("BTC/USDT", "ETH/USDT", "SOL/USDT", "ADA/USDT", "DOGE/USDT")


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_f(name: str, default: float) -> float:
    return float(os.getenv(name, str(default)))


def _env_i(name: str, default: int) -> int:
    return int(os.getenv(name, str(default)))


@dataclass
class TrendConfig:
    live: bool = field(default_factory=lambda: _env_bool("TREND_LIVE", False))
    lookback: int = field(default_factory=lambda: _env_i("TREND_LOOKBACK", 50))
    symbols: tuple[str, ...] = field(default_factory=lambda: _parse_symbols())
    equity_usd: float = field(default_factory=lambda: _env_f("TREND_EQUITY_USD", 150.0))
    min_order_usd: float = field(default_factory=lambda: _env_f("TREND_MIN_ORDER_USD", 8.0))
    rebalance_weekday: int = field(default_factory=lambda: _env_i("TREND_REBALANCE_WEEKDAY", 0))
    loop_hours: float = field(default_factory=lambda: _env_f("TREND_LOOP_HOURS", 24.0))
    warehouse: Path = field(
        default_factory=lambda: Path(os.getenv("TREND_WAREHOUSE", "data/warehouse/ohlcv"))
    )
    state_path: Path = field(
        default_factory=lambda: Path(os.getenv("TREND_STATE", "data/trend_sleeve_state.json"))
    )
    timeframe: str = field(default_factory=lambda: os.getenv("TREND_TF", "1h"))
    # bars per day for 1h warehouse ≈ 24
    bars_per_day: int = field(default_factory=lambda: _env_i("TREND_BARS_PER_DAY", 24))


def _parse_symbols() -> tuple[str, ...]:
    raw = os.getenv("TREND_SYMBOLS", ",".join(DEFAULT_SYMBOLS))
    syms = [s.strip() for s in raw.split(",") if s.strip()]
    return tuple(syms[:MAX_SYMBOLS])


def _stem(symbol: str) -> str:
    base = symbol.split(":")[0].replace("/", "_")
    parts = base.split("_")
    return f"{parts[0]}_{parts[1]}" if len(parts) >= 2 else base


def load_closes(cfg: TrendConfig, symbol: str) -> list[float]:
    path = cfg.warehouse / f"{_stem(symbol)}_{cfg.timeframe}.parquet"
    if not path.exists():
        logger.warning(f"[TrendSleeve] missing OHLCV {path}")
        return []
    try:
        import pandas as pd
        df = pd.read_parquet(path)
    except Exception as e:
        logger.warning(f"[TrendSleeve] read fail {path}: {e}")
        return []
    if df.empty or "close" not in df.columns:
        return []
    return [float(x) for x in df["close"].tolist()]


def daily_closes(closes_1h: list[float], bars_per_day: int = 24) -> list[float]:
    """Downsample hourly closes to ~daily (last bar of each day)."""
    if bars_per_day <= 1 or len(closes_1h) < bars_per_day:
        return closes_1h
    out: list[float] = []
    for i in range(bars_per_day - 1, len(closes_1h), bars_per_day):
        out.append(closes_1h[i])
    if not out or out[-1] != closes_1h[-1]:
        out.append(closes_1h[-1])
    return out


def target_weights(cfg: TrendConfig, asof: int | None = None) -> dict[str, float]:
    """Equal slot per symbol: long → 1/N of equity; cash → 0 (that slot stays USDT)."""
    n = max(1, len(cfg.symbols))
    slot = 1.0 / n
    out: dict[str, float] = {}
    for sym in cfg.symbols:
        closes = daily_closes(load_closes(cfg, sym), cfg.bars_per_day)
        sig = trend_signal(sym, asof=asof, lookback_days=cfg.lookback, closes=closes)
        out[sym] = slot if sig == "long" else 0.0
    return out


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"positions": {}, "last_rebalance_ts": 0, "last_weekday": None}
    try:
        return json.loads(path.read_text())
    except Exception:
        return {"positions": {}, "last_rebalance_ts": 0, "last_weekday": None}


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2))


def should_rebalance(cfg: TrendConfig, state: dict[str, Any], now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    if now.weekday() != cfg.rebalance_weekday:
        return False
    last = state.get("last_rebalance_ts") or 0
    # Once per calendar week (6.5d min gap)
    return (now.timestamp() - float(last)) >= 6.5 * 86400


def _dry_actions(cfg: TrendConfig, weights: dict[str, float]) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    for sym, w in weights.items():
        target_usd = round(cfg.equity_usd * w, 2)
        action = {
            "symbol": sym,
            "target_weight": w,
            "target_usd": target_usd,
            "side": "buy" if target_usd > 0 else "sell_to_usdt",
            "leverage": 1,
            "mode": "spot",
            "dry_run": True,
            "status": "dry_run",
        }
        logger.info(f"[TrendSleeve] DRY {action['side']} {sym} usd={target_usd} w={w:.2f}")
        actions.append(action)
    return actions


async def _live_spot_rebalance(cfg: TrendConfig, weights: dict[str, float]) -> list[dict[str, Any]]:
    """Spot market buy/sell toward targets. Leverage never set — spot only."""
    from src.config import get_settings
    from src.exchange_ccxt import ExchangeConnector

    settings = get_settings()
    actions: list[dict[str, Any]] = []
    ex = ExchangeConnector(
        name="binance",
        api_key=settings.binance_api_key,
        api_secret=settings.binance_api_secret,
        extra={"options": {"defaultType": "spot"}},
    )
    try:
        await ex.initialize()
        bal = await ex.fetch_balance()
        usdt_free = float((bal.get("USDT") or {}).get("free") or 0.0)
        if usdt_free < max(10.0, cfg.min_order_usd):
            logger.error(
                f"[TrendSleeve] insufficient spot USDT free={usdt_free:.2f} "
                f"(need ≥{max(10.0, cfg.min_order_usd):.0f}). Fund Binance spot — refusing buys."
            )
            return [
                {
                    "status": "insufficient_usdt",
                    "usdt_free": usdt_free,
                    "equity_target": cfg.equity_usd,
                    "dry_run": False,
                }
            ]
        for sym, w in weights.items():
            target_usd = cfg.equity_usd * w
            action: dict[str, Any] = {
                "symbol": sym,
                "target_weight": w,
                "target_usd": round(target_usd, 2),
                "side": "buy" if target_usd > 0 else "sell_to_usdt",
                "leverage": 1,
                "mode": "spot",
                "dry_run": False,
            }
            try:
                ticker = await ex.fetch_ticker(sym)
                price = float(ticker.get("last") or ticker.get("close") or 0.0)
                if price <= 0:
                    action["status"] = "no_price"
                    actions.append(action)
                    continue
                base = sym.split("/")[0]
                held = float((bal.get(base) or {}).get("free") or 0.0)
                held_usd = held * price
                delta = target_usd - held_usd
                if abs(delta) < max(5.0, cfg.equity_usd * 0.02):
                    action["status"] = "in_band"
                elif delta > 0:
                    order = await ex.create_market_buy(sym, delta / price)
                    action["status"] = "bought"
                    action["order_id"] = order.get("id")
                else:
                    sell_amt = min(held, abs(delta) / price)
                    if sell_amt > 0:
                        order = await ex.create_market_sell(sym, sell_amt)
                        action["status"] = "sold"
                        action["order_id"] = order.get("id")
                    else:
                        action["status"] = "flat"
            except Exception as e:
                action["status"] = "error"
                action["error"] = str(e)
                logger.warning(f"[TrendSleeve] live order failed {sym}: {e}")
            actions.append(action)
    finally:
        await ex.close()
    return actions


def run_once(cfg: TrendConfig | None = None, force: bool = False) -> dict[str, Any]:
    """Compute targets and rebalance if weekday / force. Dry-run unless TREND_LIVE=1."""
    cfg = cfg or TrendConfig()
    if os.getenv("DEX_LIVE", "0") == "1":
        logger.error("[TrendSleeve] refusing: DEX_LIVE=1 (must stay 0)")
        return {"ok": False, "error": "DEX_LIVE must be 0"}

    state = load_state(cfg.state_path)
    now = datetime.now(timezone.utc)
    weights = target_weights(cfg, asof=int(now.timestamp()))
    longs = [s for s, w in weights.items() if w > 0]
    invested = sum(weights.values())
    plan: dict[str, Any] = {
        "ts": int(now.timestamp()),
        "live": bool(cfg.live),
        "lookback": cfg.lookback,
        "symbols": list(cfg.symbols),
        "weights": weights,
        "longs": longs,
        "cash_pct": round(1.0 - invested, 6),
        "leverage": 1,
        "mode": "spot",
    }
    logger.info(
        f"[TrendSleeve] targets longs={longs or 'CASH'} equity={cfg.equity_usd} "
        f"live={cfg.live} lookback={cfg.lookback}"
    )

    do_reb = force or should_rebalance(cfg, state, now)
    actions: list[dict[str, Any]] = []
    if do_reb:
        if cfg.live:
            actions = asyncio.run(_live_spot_rebalance(cfg, weights))
        else:
            actions = _dry_actions(cfg, weights)
        okish = True
        if cfg.live and actions:
            # Don't mark week done if we couldn't fund / all errors
            statuses = [a.get("status") for a in actions]
            if any(s == "insufficient_usdt" for s in statuses):
                okish = False
            elif actions and all(s in {"error", "insufficient_usdt"} for s in statuses if s):
                okish = False
        if okish:
            state["positions"] = {s: w for s, w in weights.items()}
            state["last_rebalance_ts"] = int(now.timestamp())
            state["last_weekday"] = now.weekday()
            state["last_plan"] = {k: v for k, v in plan.items() if k != "actions"}
            save_state(cfg.state_path, state)
        else:
            logger.warning("[TrendSleeve] rebalance NOT committed (funding/errors)")
            state["last_attempt"] = {"ts": int(now.timestamp()), "actions": actions}
            save_state(cfg.state_path, state)
    else:
        logger.info("[TrendSleeve] skip rebalance (not weekday or too soon)")

    plan["rebalanced"] = do_reb
    plan["actions"] = actions
    return plan


def maintain_forever(cfg: TrendConfig | None = None) -> None:
    cfg = cfg or TrendConfig()
    logger.info(
        f"[TrendSleeve] maintain loop every {cfg.loop_hours}h "
        f"live={cfg.live} symbols={cfg.symbols}"
    )
    # First cycle: force if no prior rebalance or TREND_FORCE_START=1
    state0 = load_state(cfg.state_path)
    force_first = _env_bool("TREND_FORCE_START", False) or not state0.get("last_rebalance_ts")
    first = True
    while True:
        try:
            run_once(cfg, force=bool(first and force_first))
            first = False
        except Exception as e:
            logger.exception(f"[TrendSleeve] cycle error: {e}")
        time.sleep(max(60.0, cfg.loop_hours * 3600.0))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="trend_sleeve", description="Spot trend long-or-cash sleeve")
    sub = p.add_subparsers(dest="cmd", required=True)
    once = sub.add_parser("once", help="Single target + optional rebalance")
    once.add_argument("--force", action="store_true", help="Rebalance even if not weekday")
    sub.add_parser("maintain", help="Loop on TREND_LOOP_HOURS")
    sub.add_parser("targets", help="Print target weights only (no orders)")
    args = p.parse_args(argv)
    cfg = TrendConfig()
    if args.cmd == "targets":
        w = target_weights(cfg)
        print(json.dumps({"weights": w, "live": cfg.live, "lookback": cfg.lookback}, indent=2))
        return 0
    if args.cmd == "once":
        out = run_once(cfg, force=bool(getattr(args, "force", False)))
        print(json.dumps(out, indent=2))
        return 0 if out.get("ok", True) is not False else 1
    if args.cmd == "maintain":
        maintain_forever(cfg)
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
