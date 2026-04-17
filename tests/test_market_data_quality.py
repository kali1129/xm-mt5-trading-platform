from __future__ import annotations

from datetime import UTC, datetime, timedelta

from common.models import MarketBar, MarketBarSeries, QuoteState
from market_data.quality_checks import MarketDataQualityChecker, QualityThresholds


def make_bar(
    *,
    timestamp: datetime,
    close: float = 1.1000,
    volume: float = 100.0,
    spread_points: int = 10,
) -> MarketBar:
    return MarketBar(
        symbol="EURUSD",
        timeframe="M5",
        timestamp=timestamp,
        open=close - 0.0001,
        high=close + 0.0002,
        low=close - 0.0002,
        close=close,
        volume=volume,
        spread_points=spread_points,
    )


def test_quality_checker_detects_duplicate_missing_zero_volume_and_spread() -> None:
    start = datetime(2024, 1, 2, 10, 0, tzinfo=UTC)
    series = MarketBarSeries(
        symbol="EURUSD",
        timeframe="M5",
        source_mode="backtest",
        bars=[
            make_bar(timestamp=start),
            make_bar(timestamp=start + timedelta(minutes=5), volume=0.0),
            make_bar(timestamp=start + timedelta(minutes=5), spread_points=12),
            make_bar(timestamp=start + timedelta(minutes=20), spread_points=45),
        ],
    )
    checker = MarketDataQualityChecker(
        QualityThresholds(stale_after_seconds=3_600, max_spread_points=20)
    )

    report = checker.check_bar_series(series, as_of=start + timedelta(minutes=20))
    codes = {flag.code for flag in report.flags}

    assert "DUPLICATE_BAR" in codes
    assert "MISSING_BARS" in codes
    assert "ZERO_VOLUME_ANOMALY" in codes
    assert "SPREAD_OUTLIER" in codes


def test_quality_checker_detects_out_of_order_and_stale_quote() -> None:
    now = datetime.now(UTC)
    series = MarketBarSeries(
        symbol="EURUSD",
        timeframe="M5",
        source_mode="paper",
        bars=[
            make_bar(timestamp=now),
            make_bar(timestamp=now - timedelta(minutes=5)),
        ],
    )
    checker = MarketDataQualityChecker(QualityThresholds(stale_after_seconds=10, max_spread_points=20))
    bar_report = checker.check_bar_series(series, as_of=now)
    quote_report = checker.check_quote(
        QuoteState(
            symbol="EURUSD",
            timestamp=now - timedelta(seconds=30),
            bid=1.1,
            ask=1.1005,
            spread_points=50.0,
        ),
        as_of=now,
    )

    assert any(flag.code == "OUT_OF_ORDER_TIMESTAMPS" for flag in bar_report.flags)
    assert any(flag.code == "STALE_MARKET_STATE" for flag in quote_report.flags)
    assert any(flag.code == "SPREAD_OUTLIER" for flag in quote_report.flags)


def test_quality_checker_detects_invalid_symbol_and_timeframe() -> None:
    checker = MarketDataQualityChecker()

    symbol_report = checker.validate_symbol("bad symbol!")
    timeframe_report = checker.validate_timeframe("M2")

    assert symbol_report.has_errors is True
    assert timeframe_report.has_errors is True
