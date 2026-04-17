from __future__ import annotations

from datetime import UTC, datetime, timedelta
import math

from common.models import MarketBar
from common.models import QuoteState
from features.feature_pipeline import FeaturePipeline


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


def _pipeline() -> FeaturePipeline:
    return FeaturePipeline(
        fast_period=3,
        slow_period=5,
        rsi_period=3,
        atr_period=3,
        volatility_period=5,
        breakout_lookback=5,
        spread_period=5,
        momentum_lookback=3,
    )


def test_feature_schema_snapshot_exposes_expected_contract() -> None:
    schema = _pipeline().schema_snapshot()

    assert schema.schema_name == "mt5_feature_snapshot"
    assert schema.schema_version == "1.0.0"
    assert "fast_ema" in schema.required_features
    assert "rsi" in schema.required_features
    assert "breakout_position" in schema.optional_features
    assert "session" in schema.labels


def test_feature_validation_rejects_schema_mismatch() -> None:
    pipeline = _pipeline()
    snapshot = pipeline.build_snapshot(make_trending_bars(30))
    snapshot.schema_version = "broken"

    validation = pipeline.validate_snapshot(snapshot)

    assert validation.is_valid is False
    assert any(issue.feature_name == "schema_version" for issue in validation.issues)


def test_feature_pipeline_only_applies_live_quote_to_latest_window() -> None:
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
    pipeline = _pipeline()

    snapshots = pipeline.build_snapshots(bars, quote_state=quote)

    assert math.isnan(snapshots[0].values["quote_mid"])
    assert snapshots[-1].values["quote_mid"] > 0.0
