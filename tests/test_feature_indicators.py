from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import pytest

from common.models import MarketBar
from features.indicators import atr, atr_series, ema_series, rsi, sma_series


def make_bar(index: int, *, open_: float, high: float, low: float, close: float) -> MarketBar:
    return MarketBar(
        symbol="EURUSD",
        timeframe="M5",
        timestamp=datetime(2024, 1, 2, 10, 0, tzinfo=UTC) + timedelta(minutes=5 * index),
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=100.0,
        spread_points=10,
    )


def test_sma_series_is_correct() -> None:
    series = sma_series([1, 2, 3, 4, 5], 3)

    assert math.isnan(series[0])
    assert math.isnan(series[1])
    assert series[2] == pytest.approx(2.0)
    assert series[3] == pytest.approx(3.0)
    assert series[4] == pytest.approx(4.0)


def test_ema_series_is_correct_for_linear_input() -> None:
    series = ema_series([1, 2, 3, 4, 5], 3)

    assert math.isnan(series[0])
    assert math.isnan(series[1])
    assert series[2] == pytest.approx(2.0)
    assert series[3] == pytest.approx(3.0)
    assert series[4] == pytest.approx(4.0)


def test_rsi_reaches_one_hundred_on_strictly_rising_series() -> None:
    value = rsi([1, 2, 3, 4, 5], 3)

    assert value == pytest.approx(100.0)


def test_atr_matches_constant_true_range() -> None:
    bars = [
        make_bar(0, open_=8, high=10, low=8, close=9),
        make_bar(1, open_=9, high=11, low=9, close=10),
        make_bar(2, open_=10, high=12, low=10, close=11),
    ]

    series = atr_series(bars, 3)

    assert math.isnan(series[0])
    assert math.isnan(series[1])
    assert atr(bars, 3) == pytest.approx(2.0)
