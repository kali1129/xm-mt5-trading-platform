"""Volatility and range-oriented feature helpers."""

from __future__ import annotations

import math
from statistics import pstdev
from typing import Sequence

from common.models import MarketBar

from features.indicators import MISSING_VALUE, _coerce_series


def returns_series(values: Sequence[float | int | None]) -> list[float]:
    """Return simple close-to-close returns."""

    clean = _coerce_series(values)
    result = [MISSING_VALUE] * len(clean)
    for index in range(1, len(clean)):
        previous = clean[index - 1]
        current = clean[index]
        if not math.isfinite(previous) or not math.isfinite(current) or previous == 0.0:
            continue
        result[index] = (current / previous) - 1.0
    return result


def rolling_volatility_series(values: Sequence[float | int | None], period: int) -> list[float]:
    """Return trailing population standard deviation of returns."""

    if period <= 0:
        raise ValueError("period must be positive.")
    returns = returns_series(values)
    result = [MISSING_VALUE] * len(returns)
    for index in range(period, len(returns)):
        window = returns[index - period + 1 : index + 1]
        if any(not math.isfinite(value) for value in window):
            continue
        result[index] = pstdev(window)
    return result


def rolling_volatility(values: Sequence[float | int | None], period: int) -> float:
    """Return the latest rolling volatility or `nan` when unavailable."""

    series = rolling_volatility_series(values, period)
    return series[-1] if series else MISSING_VALUE


def breakout_range_features(bars: Sequence[MarketBar], lookback: int) -> dict[str, float]:
    """Return trailing breakout-range metrics over closed bars."""

    if lookback <= 0:
        raise ValueError("lookback must be positive.")
    if len(bars) < lookback:
        return {
            "breakout_high": MISSING_VALUE,
            "breakout_low": MISSING_VALUE,
            "breakout_range": MISSING_VALUE,
            "breakout_position": MISSING_VALUE,
        }

    window = bars[-lookback:]
    highest_high = max(bar.high for bar in window)
    lowest_low = min(bar.low for bar in window)
    current_close = window[-1].close
    range_size = highest_high - lowest_low
    if range_size <= 0.0:
        breakout_position = 0.5
    else:
        breakout_position = (current_close - lowest_low) / range_size
    return {
        "breakout_high": highest_high,
        "breakout_low": lowest_low,
        "breakout_range": range_size,
        "breakout_position": breakout_position,
    }


def candle_structure_features(bar: MarketBar) -> dict[str, float]:
    """Return deterministic candle-body and wick features."""

    full_range = max(bar.high - bar.low, 0.0)
    body = bar.close - bar.open
    upper_wick = bar.high - max(bar.open, bar.close)
    lower_wick = min(bar.open, bar.close) - bar.low
    if full_range <= 0.0:
        close_location = 0.5
        body_fraction = 0.0
    else:
        close_location = (bar.close - bar.low) / full_range
        body_fraction = abs(body) / full_range
    return {
        "candle_range": full_range,
        "candle_body": body,
        "candle_body_fraction": body_fraction,
        "candle_upper_wick": upper_wick,
        "candle_lower_wick": lower_wick,
        "candle_close_location": close_location,
        "candle_is_bullish": 1.0 if bar.close > bar.open else 0.0,
    }
