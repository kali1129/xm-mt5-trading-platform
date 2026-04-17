from __future__ import annotations

from datetime import UTC, datetime, timedelta

from common.models import MarketBar, QuoteState
from market_data.cache import MarketDataCache


def make_bar(timestamp: datetime, close: float) -> MarketBar:
    return MarketBar(
        symbol="EURUSD",
        timeframe="M5",
        timestamp=timestamp,
        open=close - 0.0001,
        high=close + 0.0002,
        low=close - 0.0002,
        close=close,
        volume=100.0,
        spread_points=10,
    )


def test_market_data_cache_replaces_duplicate_and_rejects_out_of_order() -> None:
    cache = MarketDataCache(max_bars_per_stream=5)
    start = datetime(2024, 1, 2, 10, 0, tzinfo=UTC)

    assert cache.append_bar(make_bar(start, 1.1000)) is True
    assert cache.append_bar(make_bar(start + timedelta(minutes=5), 1.1005)) is True
    assert cache.append_bar(make_bar(start + timedelta(minutes=5), 1.1010)) is True
    assert cache.append_bar(make_bar(start + timedelta(minutes=3), 1.0990)) is False

    series = cache.get_series("EURUSD", "M5")
    assert len(series.bars) == 2
    assert series.bars[-1].close == 1.1010


def test_market_data_cache_returns_rolling_window_and_latest_quote() -> None:
    cache = MarketDataCache(max_bars_per_stream=10)
    start = datetime(2024, 1, 2, 10, 0, tzinfo=UTC)
    for index in range(6):
        cache.append_bar(make_bar(start + timedelta(minutes=5 * index), 1.1000 + index * 0.0001))

    quote = QuoteState(
        symbol="EURUSD",
        timestamp=start + timedelta(minutes=25),
        bid=1.1005,
        ask=1.1007,
        spread_points=20.0,
    )
    assert cache.update_quote(quote) is True

    window = cache.get_series("EURUSD", "M5", count=3)
    assert len(window.bars) == 3
    assert window.quote_state is not None
    assert cache.latest_quote("EURUSD") is not None
