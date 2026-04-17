from __future__ import annotations

from datetime import UTC, datetime

from common.models import FeatureSnapshot
from settings.models import StrategySettings
from strategies import build_strategy
from strategies.base import StrategyDirection
from strategies.breakout_volatility import BreakoutVolatilityStrategy
from strategies.ema_rsi_trend import EMARSITrendConfig, EMARSITrendStrategy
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


def test_ema_rsi_trend_returns_long_when_conditions_align() -> None:
    strategy = EMARSITrendStrategy(EMARSITrendConfig())

    decision = strategy.evaluate(make_snapshot())
    signal = strategy.generate(make_snapshot(), trace_id="ema-001")

    assert decision.direction == StrategyDirection.LONG
    assert "EMA_BULLISH" in decision.rationale_codes
    assert signal.action.value == "buy"


def test_ema_rsi_trend_returns_short_when_bearish_conditions_align() -> None:
    strategy = EMARSITrendStrategy(EMARSITrendConfig())
    snapshot = make_snapshot(
        fast_ema=1.0998,
        slow_ema=1.1008,
        normalized_trend_gap=-0.0007,
        rsi=39.0,
        candle_body=-0.0002,
        return_1=-0.0002,
    )

    decision = strategy.evaluate(snapshot)

    assert decision.direction == StrategyDirection.SHORT
    assert "RSI_SHORT_CONFIRMED" in decision.rationale_codes


def test_ema_rsi_trend_blocks_when_spread_is_too_high() -> None:
    strategy = EMARSITrendStrategy(EMARSITrendConfig(max_spread_points=15.0))

    decision = strategy.evaluate(make_snapshot(spread_points=25.0))

    assert decision.direction == StrategyDirection.FLAT
    assert decision.rationale_codes[0] == "SPREAD_TOO_HIGH"


def test_breakout_volatility_returns_long_for_confirmed_breakout() -> None:
    strategy = BreakoutVolatilityStrategy()

    decision = strategy.evaluate(make_snapshot())

    assert decision.direction == StrategyDirection.LONG
    assert "BREAKOUT_LONG_CONFIRMED" in decision.rationale_codes


def test_breakout_volatility_returns_short_for_downside_breakout() -> None:
    strategy = BreakoutVolatilityStrategy()
    snapshot = make_snapshot(
        breakout_position=0.04,
        return_1=-0.0003,
        candle_body=-0.00031,
        candle_body_fraction=0.8,
        candle_close_location=0.12,
    )

    decision = strategy.evaluate(snapshot)

    assert decision.direction == StrategyDirection.SHORT
    assert "BREAKOUT_SHORT_CONFIRMED" in decision.rationale_codes


def test_breakout_volatility_blocks_outside_allowed_sessions() -> None:
    strategy = BreakoutVolatilityStrategy()

    decision = strategy.evaluate(make_snapshot(label_session="ASIA"))

    assert decision.direction == StrategyDirection.FLAT
    assert decision.rationale_codes[0] == "SESSION_BLOCKED"


def test_ensemble_requires_consensus_by_default() -> None:
    strategy = EnsembleStrategy.from_mapping(
        {
            "mode": "consensus",
            "ema_rsi_trend": {
                "rsi_long_min": 55.0,
                "rsi_short_max": 45.0,
            },
            "breakout_volatility": {
                "min_breakout_position_long": 0.99,
            },
        },
        fast_period=8,
        slow_period=21,
    )

    decision = strategy.evaluate(make_snapshot())

    assert decision.direction == StrategyDirection.FLAT
    assert decision.rationale_codes[0] == "CONSENSUS_NOT_REACHED"


def test_strategy_factory_builds_ensemble_from_settings() -> None:
    settings = StrategySettings(
        name="ensemble",
        fast_period=8,
        slow_period=21,
        min_signal_strength=0.0,
        allow_short=True,
        params={
            "mode": "consensus",
            "ema_rsi_trend": {"rsi_long_min": 55.0},
            "breakout_volatility": {"min_breakout_position_long": 0.9},
        },
    )

    strategy = build_strategy(settings)
    decision = strategy.generate(make_snapshot(), trace_id="ensemble-001")

    assert isinstance(strategy, EnsembleStrategy)
    assert decision.action.value == "buy"
