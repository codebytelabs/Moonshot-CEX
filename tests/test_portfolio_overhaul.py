import pytest
import numpy as np
import pandas as pd

from src.engines.carry_engine import FundingCarryEngine, FundingOpportunity
from src.engines.relative_strength_engine import RelativeStrengthAsset, RelativeStrengthEngine
from src.engines.stat_arb_engine import PairCandidate, StatArbEngine
from src.portfolio.allocator import PortfolioAllocator
from src.portfolio.execution import MultiLegExecutionCoordinator
from src.portfolio.intent import HedgeRole, IntentType, LegIntent, StrategyIntent
from src.portfolio.position import PortfolioPosition, PositionLeg, PositionStatus
from src.portfolio.regime_oracle import MarketState, RegimeOracleV2
from src.portfolio.promotion_gates import PaperTradingGate, PaperTradingStats
from src.portfolio.risk import PortfolioRiskManager
from src.research.backtest import BacktestRunner, BacktestTrade
from src.research.cost_model import CostModel


def test_strategy_intent_exposure_math():
    intent = StrategyIntent(
        engine_name="relative_strength",
        legs=[
            LegIntent("BTC/USDT", "long", target_notional_usd=1000, leverage=2),
            LegIntent("ETH/USDT", "short", target_notional_usd=900, leverage=3),
        ],
    )

    assert intent.gross_notional() == 1900
    assert intent.net_notional() == 100
    assert intent.total_margin() == 800


def test_portfolio_position_serialization_and_neutrality():
    position = PortfolioPosition(
        strategy_id="abc",
        engine_name="stat_arb",
        intent_type="pair_spread",
        legs=[
            PositionLeg("BTC/USDT", "long", 100, 1, 100, 50, 2, status=PositionStatus.OPEN),
            PositionLeg("ETH/USDT", "short", 100, 1, 98, 49, 2, hedge_role=HedgeRole.SPREAD_LEG, status=PositionStatus.OPEN),
        ],
    )

    restored = PortfolioPosition.from_dict(position.to_dict())

    assert restored.is_market_neutral(tolerance_pct=2)
    assert restored.margin_used() == 99
    assert restored.legs[1].hedge_role == HedgeRole.SPREAD_LEG


def test_portfolio_risk_blocks_single_symbol_breach():
    intent = StrategyIntent(
        engine_name="funding_carry",
        intent_type=IntentType.CARRY,
        confidence=0.8,
        risk_budget_pct=0.2,
        legs=[LegIntent("BTC/USDT", "short", target_notional_usd=19_000, target_margin_usd=16_000, leverage=2)],
    )

    decision = PortfolioRiskManager().assess_intent(intent, equity_usd=100_000, regime="sideways_carry")

    assert not decision.approved
    assert "single symbol" in decision.reason


def test_allocator_disables_engines_in_liquidation_stress():
    intent = StrategyIntent(
        engine_name="stat_arb",
        confidence=0.8,
        risk_budget_pct=0.01,
        legs=[
            LegIntent("BTC/USDT", "long", target_notional_usd=1000, target_margin_usd=500, leverage=2),
            LegIntent("ETH/USDT", "short", target_notional_usd=1000, target_margin_usd=500, leverage=2),
        ],
    )

    result = PortfolioAllocator().allocate([intent], equity_usd=100_000, open_positions=[], regime="liquidation_stress")

    assert not result[0].decision.approved


def test_carry_engine_generates_positive_funding_short_intent():
    engine = FundingCarryEngine(min_apr=0.20)
    opp = FundingOpportunity("SOL/USDT", funding_rate_8h=0.0004, quote_volume_usd=200_000_000, mark_price=100)

    intents = engine.generate_intents([opp], equity_usd=100_000, hedge_symbol="BTC/USDT")

    assert len(intents) == 1
    assert intents[0].legs[0].side == "short"
    assert intents[0].legs[1].side == "long"
    assert engine.funding_pnl_usd(10_000, 0.0004, "short") == 4


def test_relative_strength_engine_builds_long_short_basket():
    assets = [
        RelativeStrengthAsset("A/USDT", 0.04, 0.10, 0.05, 100_000_000),
        RelativeStrengthAsset("B/USDT", 0.03, 0.08, 0.05, 100_000_000),
        RelativeStrengthAsset("C/USDT", 0.02, 0.06, 0.05, 100_000_000),
        RelativeStrengthAsset("D/USDT", -0.01, -0.04, 0.05, 100_000_000),
        RelativeStrengthAsset("E/USDT", -0.02, -0.05, 0.05, 100_000_000),
        RelativeStrengthAsset("F/USDT", -0.03, -0.08, 0.05, 100_000_000),
    ]

    intents = RelativeStrengthEngine(basket_size=2).generate_intents(assets, equity_usd=100_000)

    assert len(intents) == 1
    assert sum(1 for leg in intents[0].legs if leg.side == "long") == 2
    assert sum(1 for leg in intents[0].legs if leg.side == "short") == 2


def test_stat_arb_engine_detects_spread_intent():
    idx = pd.date_range("2024-01-01", periods=120, freq="h")
    x = pd.Series(np.linspace(100, 220, 120), index=idx, dtype=float)
    rng = np.random.default_rng(1)
    residual = []
    value = 0.0
    for _ in range(120):
        value = 0.7 * value + rng.normal(0, 0.01)
        residual.append(value)
    y = pd.Series(np.exp(np.log(x) + 0.7 + np.array(residual)), index=idx)
    y.iloc[-1] = y.iloc[-1] * 1.02

    pair = PairCandidate("Y/USDT", "X/USDT", y, x, min_correlation=0.5)
    engine = StatArbEngine(entry_z=1.5, max_half_life=500)

    intents = engine.generate_intents([pair], equity_usd=100_000)

    assert len(intents) == 1
    assert intents[0].intent_type == IntentType.PAIR_SPREAD
    assert len(intents[0].legs) == 2


def test_regime_oracle_blocks_liquidation_stress():
    regime = RegimeOracleV2().classify(MarketState(0, 0, 9.0, 1.0, 0.4, 0.0, 0.8, 0.9))

    assert regime == "liquidation_stress"


def test_cost_model_and_backtest_runner_apply_costs():
    costs = CostModel(taker_fee_bps=5, slippage_bps=5, spread_bps=2)
    cost = costs.entry_exit_cost_usd(10_000)
    trades = [BacktestTrade("2024-01-01", "s1", pnl_usd=100 - cost, gross_pnl_usd=100, cost_usd=cost)]

    result = BacktestRunner(initial_equity_usd=10_000, cost_model=costs).run_from_trades("demo", trades)

    assert result.metrics["total_trades"] == 1
    assert result.metrics["total_pnl_usd"] < 100
    assert "insufficient sample size" in result.failure_reasons


def test_paper_trading_gate_blocks_failed_unwinds():
    stats = PaperTradingStats(
        calendar_days=30,
        carry_funding_windows=30,
        relative_strength_signals=50,
        stat_arb_signals=50,
        unreconciled_positions=0,
        failed_unwinds=1,
        dashboard_db_pnl_diff_usd=0,
        critical_execution_bugs=0,
        risk_budget_violations=0,
        max_symbol_pnl_contribution_pct=20,
        backtest_consistency_score=0.8,
    )

    result = PaperTradingGate().evaluate(stats)

    assert not result.passed
    assert "failed unwind occurred" in result.reasons


class DummyExecution:
    def __init__(self):
        self.entries = []
        self.exits = []

    async def enter_position(self, symbol, side, amount_usd, price, setup_type="", leverage=1, direction="long"):
        self.entries.append(symbol)
        if symbol == "FAIL/USDT":
            raise RuntimeError("simulated leg failure")
        return {"order_id": symbol, "filled_price": price, "filled_amount": amount_usd / price, "amount_usd": amount_usd, "fee_usd": 1, "leverage": leverage}

    async def exit_position(self, symbol, amount, price, reason="", direction="long"):
        self.exits.append(symbol)
        return {"order_id": f"exit-{symbol}", "fee_usd": 1}


@pytest.mark.asyncio
async def test_multi_leg_partial_failure_unwinds_filled_leg():
    coordinator = MultiLegExecutionCoordinator(DummyExecution())
    intent = StrategyIntent(
        engine_name="stat_arb",
        legs=[
            LegIntent("OK/USDT", "long", target_notional_usd=1000, target_margin_usd=500, leverage=2),
            LegIntent("FAIL/USDT", "short", target_notional_usd=1000, target_margin_usd=500, leverage=2),
        ],
    )

    with pytest.raises(RuntimeError):
        await coordinator.execute_intent(intent, {"OK/USDT": 10, "FAIL/USDT": 10})

    assert coordinator.execution_core.exits == ["OK/USDT"]
