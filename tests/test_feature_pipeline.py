from __future__ import annotations

from datetime import UTC, datetime, timedelta

from common.models import MarketBar, QuoteState
from features.feature_pipeline import FeaturePipeline
from strategies.deterministic_momentum import DeterministicMomentumStrategy


def make_trending_bars(count: int) -> list[MarketBar]:
    bars: list[MarketBar] = []
    timestamp = datetime(2024, 1, 2, 8, 0, tzinfo=UTC)
    price = 1.1000
    for index in range(count):
        close = price + 0.0002 + (index * 0.00001)
        bars.append(
            MarketBar(
                symbol="EURUSD",
                timeframe="M5",
                timestamp=timestamp,
                open=price,
                high=max(price, close) + 0.00015,
                low=min(price, close) - 0.00010,
                close=close,
                volume=100.0 + index,
                spread_points=10 + (index % 3),
            )
        )
        price = close
        timestamp += timedelta(minutes=5)
    return bars


def test_feature_pipeline_builds_valid_snapshot_with_schema_and_labels() -> None:
    bars = make_trending_bars(30)
    quote = QuoteState(
        symbol="EURUSD",
        timestamp=bars[-1].timestamp,
        bid=bars[-1].close - 0.00005,
        ask=bars[-1].close + 0.00005,
        spread_points=10.0,
        quote_age_seconds=1,
        source_mode="live",
    )
    pipeline = FeaturePipeline(
        fast_period=3,
        slow_period=5,
        rsi_period=3,
        atr_period=3,
        volatility_period=5,
        breakout_lookback=5,
        spread_period=5,
        momentum_lookback=3,
    )

    snapshot = pipeline.build_snapshot(bars, quote_state=quote)
    validation = pipeline.validate_snapshot(snapshot)

    assert validation.is_valid is True
    assert snapshot.schema_name == "mt5_feature_snapshot"
    assert snapshot.schema_version == "1.0.0"
    assert snapshot.labels["session"] == "LONDON"
    assert snapshot.values["quote_mid"] > 0.0
    assert snapshot.values["rsi"] >= 0.0


def test_feature_pipeline_has_no_lookahead_bias_for_earlier_windows() -> None:
    bars = make_trending_bars(30)
    pipeline = FeaturePipeline(
        fast_period=3,
        slow_period=5,
        rsi_period=3,
        atr_period=3,
        volatility_period=5,
        breakout_lookback=5,
        spread_period=5,
        momentum_lookback=3,
    )
    standalone = pipeline.build_snapshot(bars[: pipeline.minimum_history])
    snapshots = pipeline.build_snapshots(bars)

    first_from_sequence = snapshots[0]
    assert standalone.values["trend_gap"] == first_from_sequence.values["trend_gap"]
    assert standalone.values["rsi"] == first_from_sequence.values["rsi"]
    assert standalone.values["atr"] == first_from_sequence.values["atr"]


def test_feature_pipeline_example_flows_into_strategy() -> None:
    bars = make_trending_bars(30)
    pipeline = FeaturePipeline(
        fast_period=3,
        slow_period=5,
        rsi_period=3,
        atr_period=3,
        volatility_period=5,
        breakout_lookback=5,
        spread_period=5,
        momentum_lookback=3,
    )
    snapshot = pipeline.build_snapshot(bars)
    strategy = DeterministicMomentumStrategy(min_signal_strength=0.0, allow_short=True)
    signal = strategy.generate(snapshot, trace_id="example")

    assert signal.action.value == "buy"
    assert signal.strength > 0.0


def test_feature_pipeline_build_records_returns_feature_rows() -> None:
    bars = make_trending_bars(30)
    pipeline = FeaturePipeline(
        fast_period=3,
        slow_period=5,
        rsi_period=3,
        atr_period=3,
        volatility_period=5,
        breakout_lookback=5,
        spread_period=5,
        momentum_lookback=3,
    )

    records = pipeline.build_records(bars)

    assert len(records) == len(bars) - pipeline.minimum_history + 1
    assert "trend_gap" in records[-1]
    assert "label_session" in records[-1]
