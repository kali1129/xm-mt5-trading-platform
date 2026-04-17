from __future__ import annotations

from datetime import UTC, datetime

from common.models import FeatureSnapshot
from strategies.base import BaseStrategy, StrategyDecision, StrategyDirection
from strategies.breakout_volatility import BreakoutVolatilityStrategy
from strategies.ema_rsi_trend import EMARSITrendStrategy
from strategies.ensemble import EnsembleStrategy


def make_snapshot(**overrides: float | str | bool) -> FeatureSnapshot:
    values = {
        "fast_ema": 1.1012,
        "slow_ema": 1.1002,
        "normalized_trend_gap": 0.0009,
        "rsi": 61.0,
        "atr": 0.00035,
        "atr_pct": 0.00032,
        "spread_points": 12.0,
        "spread_zscore": 0.8,
        "breakout_range": 0.0008,
        "breakout_position": 0.96,
        "rolling_volatility": 0.00018,
        "candle_body": 0.00028,
        "candle_body_fraction": 0.78,
        "candle_close_location": 0.91,
        "return_1": 0.00024,
    }
    labels = {"session": "LONDON"}
    snapshot = FeatureSnapshot(
        symbol="EURUSD",
        timestamp=datetime(2024, 1, 2, 9, 0, tzinfo=UTC),
        values=values,
        is_fresh=True,
        labels=labels,
    )
    for key, value in overrides.items():
        if key.startswith("label_"):
            labels[key.removeprefix("label_")] = str(value)
        elif key == "is_fresh":
            snapshot.is_fresh = bool(value)
        else:
            snapshot.values[key] = float(value)
    return snapshot


class _FixedStrategy(BaseStrategy):
    name = "fixed"

    def __init__(self, direction: StrategyDirection) -> None:
        self._direction = direction

    def evaluate(self, snapshot: FeatureSnapshot) -> StrategyDecision:
        del snapshot
        if self._direction == StrategyDirection.LONG:
            return self.long("FIXED_LONG", confidence_info={"score": 1.0})
        if self._direction == StrategyDirection.SHORT:
            return self.short("FIXED_SHORT", confidence_info={"score": 1.0})
        return self.flat("FIXED_FLAT", confidence_info={"score": 0.0})


def test_ema_rsi_trend_is_deterministic_for_same_snapshot() -> None:
    strategy = EMARSITrendStrategy()
    snapshot = make_snapshot()

    first = strategy.evaluate(snapshot)
    second = strategy.evaluate(snapshot)

    assert first.direction == second.direction
    assert first.rationale_codes == second.rationale_codes
    assert first.confidence_info == second.confidence_info


def test_breakout_volatility_blocks_abnormal_spread_conditions() -> None:
    strategy = BreakoutVolatilityStrategy()

    decision = strategy.evaluate(make_snapshot(spread_points=40.0, spread_zscore=3.5))

    assert decision.direction == StrategyDirection.FLAT
    assert decision.rationale_codes[0] == "SPREAD_ABNORMAL"


def test_ensemble_returns_flat_when_children_conflict() -> None:
    strategy = EnsembleStrategy(
        strategies=[
            _FixedStrategy(StrategyDirection.LONG),
            _FixedStrategy(StrategyDirection.SHORT),
        ]
    )

    decision = strategy.evaluate(make_snapshot())

    assert decision.direction == StrategyDirection.FLAT
    assert decision.rationale_codes[0] == "ENSEMBLE_CONFLICT"
