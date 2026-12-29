"""15-minute tail-risk watchdog for Moonshot-CEX v10 (Apex Crypto)."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Mapping

from src.apex.carry_engine import HysteresisCarryEngine
from src.apex.config import ApexConfig
from src.apex.models import CarrySlot, MarketQuote, PortfolioSnapshot

FLASH_CRASH_BTC_24H_THRESHOLD = -0.12
DEFAULT_MAX_PORTFOLIO_DD = 0.20
DEFAULT_EMERGENCY_FUNDING_8H = -0.0002
_MAX_ALERT_HISTORY = 200


def _ensure_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _is_finite(val: Any) -> bool:
    return (
        isinstance(val, (int, float))
        and not isinstance(val, bool)
        and math.isfinite(float(val))
    )


class RiskSentinel:
    """Evaluates flash-crash circuit breakers, emergency funding exits, and margin health.

    Emits deduplicated alerts keyed by ``(flag_type, symbol, utc_hour)``.
    """

    def __init__(self, carry_engine: HysteresisCarryEngine | None = None) -> None:
        self._carry_engine = carry_engine
        self._seen_keys: set[tuple[str, str, str]] = set()
        self.alerts: list[dict[str, Any]] = []

    def _emit(
        self,
        emitted: list[dict[str, Any]],
        *,
        flag_type: str,
        symbol: str,
        severity: str,
        action: str,
        message: str,
        utc_hour: str,
        ts_iso: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        key = (flag_type, symbol, utc_hour)
        if key in self._seen_keys:
            return
        self._seen_keys.add(key)

        flag: dict[str, Any] = {
            "flag_type": flag_type,
            "symbol": symbol,
            "severity": severity,
            "action": action,
            "message": message,
            "utc_hour": utc_hour,
            "ts": ts_iso,
        }
        if metadata:
            flag.update(metadata)

        emitted.append(flag)
        self.alerts.append(flag)
        if len(self.alerts) > _MAX_ALERT_HISTORY:
            self.alerts = self.alerts[-_MAX_ALERT_HISTORY:]

    def evaluate(
        self,
        snapshot: PortfolioSnapshot,
        quotes: Mapping[str, MarketQuote],
        btc_24h_return: float,
        current_dd: float,
        carry_slots: Mapping[str, CarrySlot],
        cfg: ApexConfig,
        now_utc: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Evaluate live risk conditions and return newly emitted sentinel flags."""
        ts_dt = _ensure_utc(now_utc)
        utc_hour = ts_dt.strftime("%Y-%m-%dT%H")
        ts_iso = ts_dt.isoformat()
        emitted: list[dict[str, Any]] = []

        max_dd = abs(float(getattr(cfg, "max_portfolio_dd", DEFAULT_MAX_PORTFOLIO_DD)))
        emergency_rate = float(
            getattr(
                cfg,
                "carry_emergency_single_8h",
                getattr(cfg, "carry_emergency_rate_8h", DEFAULT_EMERGENCY_FUNDING_8H),
            )
        )

        # 1. Flash-crash / hard portfolio drawdown circuit breaker
        btc_ret = float(btc_24h_return) if _is_finite(btc_24h_return) else 0.0
        dd = float(current_dd) if _is_finite(current_dd) else 0.0
        btc_triggered = btc_ret <= FLASH_CRASH_BTC_24H_THRESHOLD
        dd_triggered = dd <= -max_dd

        if btc_triggered or dd_triggered:
            reasons: list[str] = []
            if btc_triggered:
                reasons.append(
                    f"BTC 24h return {btc_ret:.2%} <= {FLASH_CRASH_BTC_24H_THRESHOLD:.0%}"
                )
            if dd_triggered:
                reasons.append(f"portfolio drawdown {dd:.2%} <= {-max_dd:.0%}")
            self._emit(
                emitted,
                flag_type="FLASH_CRASH_HALT",
                symbol="PORTFOLIO",
                severity="CRITICAL",
                action="HALT_NEW_ENTRIES",
                message="; ".join(reasons),
                utc_hour=utc_hour,
                ts_iso=ts_iso,
                metadata={
                    "btc_24h_return": btc_ret,
                    "current_dd": dd,
                    "max_portfolio_dd": max_dd,
                    "nav_usd": float(snapshot.nav_usd),
                },
            )

        # 2. Emergency negative funding cut (do not wait for next 8h boundary)
        for symbol in sorted(carry_slots):
            quote = quotes.get(symbol)
            if quote is None or not _is_finite(quote.funding_rate_8h):
                continue
            rate = float(quote.funding_rate_8h)
            if rate < emergency_rate:
                self._emit(
                    emitted,
                    flag_type="EMERGENCY_NEG_FUNDING",
                    symbol=symbol,
                    severity="HIGH",
                    action="CLOSE_CARRY_SLOT",
                    message=(
                        f"{symbol} live funding {rate:.6f} < emergency threshold "
                        f"{emergency_rate:.6f}"
                    ),
                    utc_hour=utc_hour,
                    ts_iso=ts_iso,
                    metadata={
                        "funding_rate_8h": rate,
                        "threshold_8h": emergency_rate,
                    },
                )

        # 3. Perp isolated margin-health guard (>35% unrealized loss of margin)
        if carry_slots:
            engine = self._carry_engine or HysteresisCarryEngine(cfg)
            for symbol in sorted(carry_slots):
                slot = carry_slots[symbol]
                quote = quotes.get(symbol)
                if quote is None:
                    continue
                spot_price = 0.5 * (float(quote.spot_bid) + float(quote.spot_ask))
                perp_price = (
                    float(quote.mark_price)
                    if _is_finite(quote.mark_price) and float(quote.mark_price) > 0.0
                    else 0.5 * (float(quote.perp_bid) + float(quote.perp_ask))
                )
                if not (_is_finite(spot_price) and spot_price > 0.0 and _is_finite(perp_price) and perp_price > 0.0):
                    continue
                try:
                    report = engine.check_margin_health(slot, spot_price, perp_price)
                except ValueError:
                    continue
                if report.rebalance_required:
                    self._emit(
                        emitted,
                        flag_type="REBALANCE_MARGIN",
                        symbol=symbol,
                        severity="HIGH",
                        action="REBALANCE_MARGIN",
                        message=report.reason,
                        utc_hour=utc_hour,
                        ts_iso=ts_iso,
                        metadata={
                            "margin_drawdown_pct": report.margin_drawdown_pct,
                            "perp_upnl_usd": report.perp_upnl_usd,
                            "perp_margin_usd": report.perp_margin_usd,
                            "live_basis_bps": report.live_basis_bps,
                        },
                    )

        return emitted


__all__ = [
    "DEFAULT_EMERGENCY_FUNDING_8H",
    "DEFAULT_MAX_PORTFOLIO_DD",
    "FLASH_CRASH_BTC_24H_THRESHOLD",
    "RiskSentinel",
]
