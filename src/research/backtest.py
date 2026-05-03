from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd

from .cost_model import CostModel


@dataclass
class BacktestTrade:
    timestamp: Any
    strategy_id: str
    pnl_usd: float
    gross_pnl_usd: float
    cost_usd: float
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class BacktestResult:
    name: str
    trades: List[BacktestTrade]
    equity_curve: pd.Series
    metrics: Dict[str, float]
    regime_metrics: Dict[str, Dict[str, float]] = field(default_factory=dict)
    stress_metrics: Dict[str, Dict[str, float]] = field(default_factory=dict)
    passed: bool = False
    failure_reasons: List[str] = field(default_factory=list)


class BacktestRunner:
    def __init__(self, initial_equity_usd: float = 10_000.0, cost_model: Optional[CostModel] = None):
        self.initial_equity_usd = initial_equity_usd
        self.cost_model = cost_model or CostModel()

    def run_from_trades(self, name: str, trades: Iterable[BacktestTrade], regimes: Optional[pd.Series] = None) -> BacktestResult:
        trade_list = sorted(list(trades), key=lambda t: t.timestamp)
        equity = self.initial_equity_usd
        curve_points: List[Tuple[Any, float]] = []
        for trade in trade_list:
            equity += trade.pnl_usd
            curve_points.append((trade.timestamp, equity))

        if curve_points:
            equity_curve = pd.Series([v for _, v in curve_points], index=[t for t, _ in curve_points])
        else:
            equity_curve = pd.Series(dtype=float)

        metrics = self.compute_metrics(trade_list, equity_curve)
        regime_metrics = self._regime_metrics(trade_list, regimes) if regimes is not None else {}
        passed, reasons = self.evaluate_gates(metrics)
        return BacktestResult(name, trade_list, equity_curve, metrics, regime_metrics, passed=passed, failure_reasons=reasons)

    def walk_forward(
        self,
        frame: pd.DataFrame,
        signal_fn: Callable[[pd.DataFrame, pd.DataFrame], Iterable[BacktestTrade]],
        train_size: int,
        test_size: int,
        name: str = "walk_forward",
    ) -> BacktestResult:
        all_trades: List[BacktestTrade] = []
        start = 0
        while start + train_size + test_size <= len(frame):
            train = frame.iloc[start:start + train_size]
            test = frame.iloc[start + train_size:start + train_size + test_size]
            all_trades.extend(signal_fn(train, test))
            start += test_size
        return self.run_from_trades(name, all_trades)

    def stress_costs(self, name: str, trades: Iterable[BacktestTrade], multipliers: Iterable[float] = (1.5, 2.0)) -> Dict[str, BacktestResult]:
        original = list(trades)
        results: Dict[str, BacktestResult] = {}
        for multiplier in multipliers:
            stressed = [
                BacktestTrade(
                    timestamp=t.timestamp,
                    strategy_id=t.strategy_id,
                    pnl_usd=t.gross_pnl_usd - t.cost_usd * multiplier,
                    gross_pnl_usd=t.gross_pnl_usd,
                    cost_usd=t.cost_usd * multiplier,
                    metadata=t.metadata,
                )
                for t in original
            ]
            results[f"{multiplier}x_cost"] = self.run_from_trades(f"{name}_{multiplier}x_cost", stressed)
        return results

    def compute_metrics(self, trades: List[BacktestTrade], equity_curve: pd.Series) -> Dict[str, float]:
        pnls = np.array([t.pnl_usd for t in trades], dtype=float)
        total_pnl = float(pnls.sum()) if len(pnls) else 0.0
        wins = pnls[pnls > 0]
        losses = pnls[pnls < 0]
        returns = equity_curve.pct_change().dropna() if not equity_curve.empty else pd.Series(dtype=float)
        drawdown = self._max_drawdown(equity_curve)
        sharpe = float((returns.mean() / returns.std()) * np.sqrt(365 * 24)) if len(returns) > 1 and returns.std() > 0 else 0.0
        calmar = float((total_pnl / self.initial_equity_usd) / abs(drawdown)) if drawdown < 0 else 0.0
        return {
            "total_trades": float(len(trades)),
            "total_pnl_usd": total_pnl,
            "return_pct": total_pnl / self.initial_equity_usd * 100,
            "win_rate": float(len(wins) / len(pnls)) if len(pnls) else 0.0,
            "avg_win_usd": float(wins.mean()) if len(wins) else 0.0,
            "avg_loss_usd": float(losses.mean()) if len(losses) else 0.0,
            "expectancy_usd": float(pnls.mean()) if len(pnls) else 0.0,
            "max_drawdown_pct": drawdown * 100,
            "sharpe": sharpe,
            "calmar": calmar,
            "cost_usd": float(sum(t.cost_usd for t in trades)),
            "gross_pnl_usd": float(sum(t.gross_pnl_usd for t in trades)),
        }

    def evaluate_gates(self, metrics: Dict[str, float]) -> Tuple[bool, List[str]]:
        reasons: List[str] = []
        if metrics["total_trades"] < 30:
            reasons.append("insufficient sample size")
        if metrics["expectancy_usd"] <= 0:
            reasons.append("non-positive expectancy")
        if metrics["max_drawdown_pct"] < -20:
            reasons.append("drawdown exceeds generic research gate")
        if metrics["total_trades"] >= 30 and metrics["sharpe"] < 0.5:
            reasons.append("sharpe below generic research gate")
        return not reasons, reasons

    def _max_drawdown(self, equity_curve: pd.Series) -> float:
        if equity_curve.empty:
            return 0.0
        running_max = equity_curve.cummax()
        drawdowns = equity_curve / running_max - 1.0
        return float(drawdowns.min())

    def _regime_metrics(self, trades: List[BacktestTrade], regimes: pd.Series) -> Dict[str, Dict[str, float]]:
        buckets: Dict[str, List[BacktestTrade]] = {}
        for trade in trades:
            try:
                regime = str(regimes.loc[trade.timestamp])
            except Exception:
                regime = "unknown"
            buckets.setdefault(regime, []).append(trade)
        return {regime: self.compute_metrics(bucket, pd.Series(dtype=float)) for regime, bucket in buckets.items()}
