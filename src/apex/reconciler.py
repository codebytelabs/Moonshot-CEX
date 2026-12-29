"""Ground-truth NAV tie-out reconciler and fill slippage auditor for Moonshot-CEX v10."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from .models import FillRecord, NavTieOutReport, PortfolioSnapshot

_EPS = 1e-9
_MAX_CARRY_DELTA_DRIFT = 0.02
_FUNDING_AMOUNT_KEYS: tuple[str, ...] = (
    "funding_usd",
    "amount_usd",
    "payment_usd",
    "net_funding_usd",
)


@dataclass(frozen=True)
class DetailedNavTieOutReport(NavTieOutReport):
    """NavTieOutReport extended with per-identity checks, breaks, and markdown export."""

    checks: list[dict[str, Any]] = field(default_factory=list)
    breaks: list[dict[str, Any]] = field(default_factory=list)

    def to_markdown(self) -> str:
        """Render this reconciliation report as human-readable Markdown."""
        return format_tieout_markdown(self)


def _is_perp_leg(leg: str) -> bool:
    norm = (leg or "").strip().lower()
    return "perp" in norm or "future" in norm


def _is_buy_side(side: str) -> bool:
    norm = (side or "").strip().lower()
    return norm in {"buy", "long", "cover", "buy_to_cover"}


def _is_sell_side(side: str) -> bool:
    norm = (side or "").strip().lower()
    return norm in {"sell", "short"}


def _extract_funding_amount(event: Mapping[str, Any]) -> float:
    for key in _FUNDING_AMOUNT_KEYS:
        if key in event and event[key] is not None:
            return float(event[key])
    return 0.0


def _make_check(
    name: str,
    expected: float,
    actual: float,
    tolerance: float,
    note: str = "",
    *,
    symbol: str | None = None,
) -> dict[str, Any]:
    diff = actual - expected
    abs_diff = abs(diff)
    passed = abs_diff <= tolerance + 1e-12
    row: dict[str, Any] = {
        "line": name,
        "expected": round(expected, 6),
        "actual": round(actual, 6),
        "diff": round(diff, 6),
        "abs_diff": round(abs_diff, 6),
        "tolerance": round(tolerance, 6),
        "passed": passed,
        "note": note,
    }
    if symbol is not None:
        row["symbol"] = symbol
    return row


def _replay_fills(fills: list[FillRecord]) -> dict[str, Any]:
    """Replay chronological fills to derive spot/perp inventory, cash flows, fees, and PnL."""
    spot_qty: dict[str, float] = {}
    spot_cost: dict[str, float] = {}
    spot_buy_cost = 0.0
    spot_sell_proceeds = 0.0
    spot_realized_pnl = 0.0

    # Short perp inventory (qty stored positive for short exposure; 1x isolated margin)
    perp_short_qty: dict[str, float] = {}
    perp_short_cost: dict[str, float] = {}
    perp_margin_posted = 0.0
    perp_margin_released = 0.0
    perp_realized_pnl = 0.0

    total_fees = 0.0
    has_perp_fills = False

    for fill in fills:
        qty = float(fill.qty)
        price = float(fill.fill_price)
        notional = float(fill.notional_usd) if fill.notional_usd is not None else qty * price
        fee = float(fill.fee_usd)
        total_fees += fee
        sym = fill.symbol

        if _is_perp_leg(fill.leg):
            has_perp_fills = True
            cur_qty = perp_short_qty.get(sym, 0.0)
            cur_cost = perp_short_cost.get(sym, 0.0)
            if _is_sell_side(fill.side):
                # Open/increase 1x isolated short perp position
                perp_short_qty[sym] = cur_qty + qty
                perp_short_cost[sym] = cur_cost + notional
                perp_margin_posted += notional
            elif _is_buy_side(fill.side):
                # Close/reduce short perp position
                closed = min(qty, cur_qty) if cur_qty > _EPS else 0.0
                if closed > _EPS:
                    avg_entry = cur_cost / cur_qty
                    released = avg_entry * closed
                    perp_margin_released += released
                    perp_realized_pnl += (avg_entry - price) * closed
                    rem_qty = cur_qty - closed
                    if rem_qty <= _EPS:
                        perp_short_qty.pop(sym, None)
                        perp_short_cost.pop(sym, None)
                    else:
                        perp_short_qty[sym] = rem_qty
                        perp_short_cost[sym] = max(0.0, cur_cost - released)
        else:
            cur_qty = spot_qty.get(sym, 0.0)
            cur_cost = spot_cost.get(sym, 0.0)
            if _is_buy_side(fill.side):
                spot_qty[sym] = cur_qty + qty
                spot_cost[sym] = cur_cost + notional
                spot_buy_cost += notional
            elif _is_sell_side(fill.side):
                spot_sell_proceeds += notional
                closed = min(qty, cur_qty) if cur_qty > _EPS else 0.0
                if closed > _EPS:
                    avg_cost = cur_cost / cur_qty
                    spot_realized_pnl += (price - avg_cost) * closed
                    rem_qty = cur_qty - closed
                    if rem_qty <= _EPS:
                        spot_qty.pop(sym, None)
                        spot_cost.pop(sym, None)
                    else:
                        spot_qty[sym] = rem_qty
                        spot_cost[sym] = max(0.0, cur_cost - avg_cost * closed)

    open_spot_cost_basis = sum(spot_cost.values())
    open_perp_margin = sum(perp_short_cost.values())

    return {
        "spot_qty": {k: v for k, v in spot_qty.items() if abs(v) > _EPS},
        "spot_cost": spot_cost,
        "spot_buy_cost": spot_buy_cost,
        "spot_sell_proceeds": spot_sell_proceeds,
        "spot_realized_pnl": spot_realized_pnl,
        "open_spot_cost_basis": open_spot_cost_basis,
        "perp_short_qty": {k: v for k, v in perp_short_qty.items() if abs(v) > _EPS},
        "perp_short_cost": perp_short_cost,
        "perp_margin_posted": perp_margin_posted,
        "perp_margin_released": perp_margin_released,
        "perp_realized_pnl": perp_realized_pnl,
        "open_perp_margin": open_perp_margin,
        "total_fees": total_fees,
        "has_perp_fills": has_perp_fills,
    }


def reconcile_nav(
    snapshot: PortfolioSnapshot,
    fills: list[FillRecord],
    funding_events: list[dict[str, Any]],
    starting_equity_usd: float,
    tolerance_usd: float = 0.05,
    mark_prices: Mapping[str, float] | None = None,
    *,
    perp_margin_posted_usd: float | None = None,
    perp_margin_released_usd: float | None = None,
    realized_pnl_usd: float | None = None,
    spot_upnl_usd: float | None = None,
) -> DetailedNavTieOutReport:
    """Verify 6 core ground-truth NAV identities for a portfolio snapshot.

    Identities checked:
    1. cash_balance
    2. spot_market_value
    3. carry_delta_neutrality (<= 2% per open carry slot)
    4. perp_equity (margin_usd + unrealized_pnl)
    5. total_nav (reported_nav == cash + spot_mv + perp_equity within tolerance)
    6. cumulative_pnl_identity (nav - starting_equity == realized + upnl + funding - fees)
    """
    tol = float(tolerance_usd)
    start_eq = float(starting_equity_usd)
    ledger = _replay_fills(fills or [])

    net_funding = sum(_extract_funding_amount(ev) for ev in (funding_events or []))
    total_fees = float(ledger["total_fees"])

    margin_posted = (
        float(perp_margin_posted_usd)
        if perp_margin_posted_usd is not None
        else float(ledger["perp_margin_posted"])
    )
    margin_released = (
        float(perp_margin_released_usd)
        if perp_margin_released_usd is not None
        else float(ledger["perp_margin_released"])
    )
    realized_pnl = (
        float(realized_pnl_usd)
        if realized_pnl_usd is not None
        else float(ledger["spot_realized_pnl"] + ledger["perp_realized_pnl"])
    )

    checks: list[dict[str, Any]] = []
    notes: list[str] = []

    # 1. cash_balance
    expected_cash = (
        start_eq
        + ledger["spot_sell_proceeds"]
        - ledger["spot_buy_cost"]
        + net_funding
        - total_fees
        - margin_posted
        + margin_released
        + ledger["perp_realized_pnl"]
    )
    actual_cash = float(snapshot.cash_usd)
    cash_check = _make_check(
        "cash_balance",
        expected_cash,
        actual_cash,
        tol,
        "Starting cash + proceeds - cost + funding - fees - margin posted + margin released",
    )
    checks.append(cash_check)

    # 2. spot_market_value
    actual_spot_mv = float(snapshot.spot_mv_usd)
    ledger_spot_qty: dict[str, float] = ledger["spot_qty"]
    if mark_prices is not None and all(sym in mark_prices for sym in ledger_spot_qty):
        expected_spot_mv = sum(
            qty * float(mark_prices[sym]) for sym, qty in ledger_spot_qty.items()
        )
        spot_note = "Ledger spot quantities * mark prices"
    elif not ledger_spot_qty and not snapshot.spot_positions:
        expected_spot_mv = 0.0
        spot_note = "No open spot positions"
    else:
        expected_spot_mv = actual_spot_mv
        spot_note = "Snapshot spot MV (mark prices not supplied)"
    spot_check = _make_check("spot_market_value", expected_spot_mv, actual_spot_mv, tol, spot_note)
    checks.append(spot_check)

    # Cross-check ledger vs snapshot spot quantities when fills exist
    if fills and snapshot.spot_positions:
        all_spot_syms = sorted(set(ledger_spot_qty) | set(snapshot.spot_positions))
        for sym in all_spot_syms:
            exp_q = float(ledger_spot_qty.get(sym, 0.0))
            act_q = float(snapshot.spot_positions.get(sym, 0.0))
            if abs(act_q - exp_q) > 1e-6:
                checks.append(
                    _make_check(
                        "spot_market_value",
                        exp_q,
                        act_q,
                        1e-6,
                        f"Spot quantity mismatch on {sym}",
                        symbol=sym,
                    )
                )

    # 3. carry_delta_neutrality
    carry_slots = snapshot.carry_slots or {}
    carry_breaks = 0
    for sym, slot in carry_slots.items():
        s_qty = float(slot.spot_qty)
        p_qty = float(slot.perp_qty)
        drift = abs(s_qty - p_qty) / max(abs(s_qty), _EPS)
        if drift > _MAX_CARRY_DELTA_DRIFT + 1e-12:
            carry_breaks += 1
            checks.append(
                {
                    "line": "carry_delta_neutrality",
                    "symbol": sym,
                    "expected": round(s_qty, 8),
                    "actual": round(p_qty, 8),
                    "diff": round(p_qty - s_qty, 8),
                    "abs_diff": round(drift, 6),
                    "tolerance": _MAX_CARRY_DELTA_DRIFT,
                    "passed": False,
                    "note": (
                        f"Carry slot {sym} delta drift {drift * 100:.2f}% "
                        f"exceeds {_MAX_CARRY_DELTA_DRIFT * 100:.1f}%"
                    ),
                }
            )
    if carry_breaks == 0:
        max_drift = max(
            (
                abs(float(s.spot_qty) - float(s.perp_qty)) / max(abs(float(s.spot_qty)), _EPS)
                for s in carry_slots.values()
            ),
            default=0.0,
        )
        checks.append(
            {
                "line": "carry_delta_neutrality",
                "expected": 0.0,
                "actual": round(max_drift, 6),
                "diff": round(max_drift, 6),
                "abs_diff": round(max_drift, 6),
                "tolerance": _MAX_CARRY_DELTA_DRIFT,
                "passed": True,
                "note": f"{len(carry_slots)} open carry slot(s) within 2.0% delta neutrality",
            }
        )

    # 4. perp_equity
    actual_perp_margin = float(snapshot.perp_margin_usd)
    actual_perp_upnl = float(snapshot.perp_upnl_usd)
    actual_perp_equity = actual_perp_margin + actual_perp_upnl

    ledger_perp_qty: dict[str, float] = ledger["perp_short_qty"]
    if perp_margin_posted_usd is not None or perp_margin_released_usd is not None:
        expected_perp_margin = max(0.0, margin_posted - margin_released)
    elif ledger["has_perp_fills"]:
        expected_perp_margin = float(ledger["open_perp_margin"])
    elif not snapshot.perp_positions and not carry_slots:
        expected_perp_margin = 0.0
    else:
        expected_perp_margin = actual_perp_margin

    if mark_prices is not None and all(sym in mark_prices for sym in ledger_perp_qty):
        expected_perp_upnl = sum(
            ledger["perp_short_cost"][sym] - qty * float(mark_prices[sym])
            for sym, qty in ledger_perp_qty.items()
        )
        perp_note = "Ledger perp margin + mark-to-market short perp uPnL"
    elif not ledger_perp_qty and not snapshot.perp_positions and not carry_slots:
        expected_perp_upnl = 0.0
        perp_note = "No open perp positions"
    else:
        expected_perp_upnl = actual_perp_upnl
        perp_note = "Ledger perp margin + snapshot perp uPnL"

    expected_perp_equity = expected_perp_margin + expected_perp_upnl
    perp_check = _make_check(
        "perp_equity",
        expected_perp_equity,
        actual_perp_equity,
        tol,
        perp_note,
    )
    checks.append(perp_check)

    # 5. total_nav
    reported_nav = float(snapshot.nav_usd)
    computed_nav = actual_cash + actual_spot_mv + actual_perp_equity
    nav_check = _make_check(
        "total_nav",
        computed_nav,
        reported_nav,
        tol,
        "cash + spot_mv + perp_margin + perp_upnl",
    )
    checks.append(nav_check)

    # 6. cumulative_pnl_identity
    if spot_upnl_usd is not None:
        spot_upnl = float(spot_upnl_usd)
    else:
        spot_upnl = expected_spot_mv - float(ledger["open_spot_cost_basis"])
    total_upnl = spot_upnl + expected_perp_upnl

    lhs_pnl = reported_nav - start_eq
    rhs_pnl = realized_pnl + total_upnl + net_funding - total_fees
    pnl_check = _make_check(
        "cumulative_pnl_identity",
        rhs_pnl,
        lhs_pnl,
        tol,
        "total_nav - starting_equity == realized_pnl + unrealized_pnl + funding - fees",
    )
    checks.append(pnl_check)

    # Also verify snapshot fee & funding accumulators match ledger if diverged
    if abs(float(snapshot.cumulative_fees_usd) - total_fees) > tol + 1e-12:
        notes.append(
            f"cumulative_fees_usd mismatch: snapshot={snapshot.cumulative_fees_usd:.4f}, "
            f"ledger={total_fees:.4f}"
        )
    if abs(float(snapshot.accrued_funding_usd) - net_funding) > tol + 1e-12:
        notes.append(
            f"accrued_funding_usd mismatch: snapshot={snapshot.accrued_funding_usd:.4f}, "
            f"events={net_funding:.4f}"
        )

    breaks = [chk for chk in checks if not chk["passed"]]
    for brk in breaks:
        sym_tag = f" [{brk['symbol']}]" if "symbol" in brk else ""
        notes.append(
            f"{brk['line']}{sym_tag}: expected={brk['expected']:.4f}, "
            f"actual={brk['actual']:.4f}, diff={brk['diff']:+.4f} "
            f"(tol={brk['tolerance']:.4f})"
        )

    break_count = len(breaks)
    passed = break_count == 0 and not (
        abs(float(snapshot.cumulative_fees_usd) - total_fees) > tol + 1e-12
        or abs(float(snapshot.accrued_funding_usd) - net_funding) > tol + 1e-12
    )
    if not passed and break_count == 0:
        break_count = len(notes)

    return DetailedNavTieOutReport(
        ts=snapshot.ts,
        reported_nav_usd=round(reported_nav, 6),
        computed_nav_usd=round(computed_nav, 6),
        cash_usd=round(actual_cash, 6),
        spot_mv_usd=round(actual_spot_mv, 6),
        perp_margin_usd=round(actual_perp_margin, 6),
        perp_upnl_usd=round(actual_perp_upnl, 6),
        accrued_funding_usd=round(float(snapshot.accrued_funding_usd), 6),
        cumulative_fees_usd=round(float(snapshot.cumulative_fees_usd), 6),
        diff_usd=round(reported_nav - computed_nav, 6),
        tolerance_usd=tol,
        passed=passed,
        break_count=break_count,
        notes=notes,
        checks=checks,
        breaks=breaks,
    )


def format_tieout_markdown(report: NavTieOutReport) -> str:
    """Render a NavTieOutReport (or DetailedNavTieOutReport) as Markdown."""
    status = "PASSED" if report.passed else "FAILED"
    lines = [
        f"# NAV Tie-Out Report — {status}",
        "",
        f"- **Timestamp:** `{report.ts}`",
        f"- **Status:** {status}",
        f"- **Breaks:** {report.break_count}",
        f"- **Tolerance:** ${report.tolerance_usd:.2f}",
        f"- **Reported NAV:** ${report.reported_nav_usd:,.2f}",
        f"- **Computed NAV:** ${report.computed_nav_usd:,.2f}",
        f"- **Diff:** ${report.diff_usd:+,.2f}",
        "",
    ]

    checks = getattr(report, "checks", None) or []
    if checks:
        lines.extend(
            [
                "| Identity | Expected | Actual | Diff | Tol | Status |",
                "| --- | ---: | ---: | ---: | ---: | :---: |",
            ]
        )
        for chk in checks:
            name = chk.get("line", "")
            if "symbol" in chk:
                name = f"{name} ({chk['symbol']})"
            badge = "PASS" if chk.get("passed") else "FAIL"
            lines.append(
                f"| {name} | {float(chk.get('expected', 0.0)):,.4f} | "
                f"{float(chk.get('actual', 0.0)):,.4f} | "
                f"{float(chk.get('diff', 0.0)):+,.4f} | "
                f"{float(chk.get('tolerance', 0.0)):.4f} | {badge} |"
            )
        lines.append("")

    if report.notes:
        lines.extend(["## Notes & Breaks", ""])
        for note in report.notes:
            lines.append(f"- {note}")
        lines.append("")

    return "\n".join(lines)


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (pct / 100.0) * (len(ordered) - 1)
    lo = int(rank)
    hi = min(lo + 1, len(ordered) - 1)
    frac = rank - lo
    return ordered[lo] + frac * (ordered[hi] - ordered[lo])


def _is_entry_fill(fill: FillRecord) -> bool:
    reason = (fill.reason or "").lower()
    if any(tok in reason for tok in ("exit", "close", "unwind", "reduce")):
        return False
    if any(tok in reason for tok in ("entry", "open")):
        return True
    if _is_perp_leg(fill.leg):
        return _is_sell_side(fill.side)
    return _is_buy_side(fill.side)


def audit_fill_slippage(fills: list[FillRecord]) -> dict[str, Any]:
    """Compute mean/p95 entry and exit slippage (bps) and maker/fee summary across fills."""
    if not fills:
        return {
            "fill_count": 0,
            "entry_count": 0,
            "exit_count": 0,
            "mean_slippage_bps": 0.0,
            "p95_slippage_bps": 0.0,
            "entry_mean_slippage_bps": 0.0,
            "entry_p95_slippage_bps": 0.0,
            "exit_mean_slippage_bps": 0.0,
            "exit_p95_slippage_bps": 0.0,
            "weighted_avg_slippage_bps": 0.0,
            "maker_count": 0,
            "taker_count": 0,
            "maker_ratio": 0.0,
            "total_notional_usd": 0.0,
            "total_fees_usd": 0.0,
        }

    all_bps: list[float] = []
    entry_bps: list[float] = []
    exit_bps: list[float] = []
    weighted_sum = 0.0
    total_notional = 0.0
    total_fees = 0.0
    maker_count = 0

    for fill in fills:
        bps = float(fill.slippage_bps)
        notional = abs(float(fill.notional_usd))
        all_bps.append(bps)
        if _is_entry_fill(fill):
            entry_bps.append(bps)
        else:
            exit_bps.append(bps)
        weighted_sum += bps * notional
        total_notional += notional
        total_fees += float(fill.fee_usd)
        if fill.is_maker:
            maker_count += 1

    def _mean(xs: list[float]) -> float:
        return sum(xs) / len(xs) if xs else 0.0

    count = len(fills)
    return {
        "fill_count": count,
        "entry_count": len(entry_bps),
        "exit_count": len(exit_bps),
        "mean_slippage_bps": round(_mean(all_bps), 4),
        "p95_slippage_bps": round(_percentile(all_bps, 95.0), 4),
        "entry_mean_slippage_bps": round(_mean(entry_bps), 4),
        "entry_p95_slippage_bps": round(_percentile(entry_bps, 95.0), 4),
        "exit_mean_slippage_bps": round(_mean(exit_bps), 4),
        "exit_p95_slippage_bps": round(_percentile(exit_bps, 95.0), 4),
        "weighted_avg_slippage_bps": round(
            weighted_sum / total_notional if total_notional > _EPS else 0.0, 4
        ),
        "maker_count": maker_count,
        "taker_count": count - maker_count,
        "maker_ratio": round(maker_count / count, 4),
        "total_notional_usd": round(total_notional, 4),
        "total_fees_usd": round(total_fees, 4),
    }
