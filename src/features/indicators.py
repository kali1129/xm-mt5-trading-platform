"""Deterministic technical indicators used by the feature pipeline."""

from __future__ import annotations

import math
from typing import Iterable, Sequence

from common.models import MarketBar


MISSING_VALUE = math.nan


def _is_valid_number(value: float | int | None) -> bool:
    return value is not None and not isinstance(value, bool) and math.isfinite(float(value))


def _coerce_series(values: Iterable[float | int | None]) -> list[float]:
    coerced: list[float] = []
    for value in values:
        if _is_valid_number(value):
            coerced.append(float(value))
        else:
            coerced.append(MISSING_VALUE)
    return coerced


def _window_is_finite(values: Sequence[float]) -> bool:
    return all(math.isfinite(value) for value in values)


def sma_series(values: Sequence[float | int | None], period: int) -> list[float]:
    """Return a trailing SMA series with `nan` until enough history exists."""

    if period <= 0:
        raise ValueError("period must be positive.")
    clean = _coerce_series(values)
    result = [MISSING_VALUE] * len(clean)
    for index in range(period - 1, len(clean)):
        window = clean[index - period + 1 : index + 1]
        if not _window_is_finite(window):
            continue
        result[index] = sum(window) / float(period)
    return result


def sma(values: Sequence[float | int | None], period: int) -> float:
    """Return the latest SMA value or `nan` when unavailable."""

    series = sma_series(values, period)
    return series[-1] if series else MISSING_VALUE


def ema_series(values: Sequence[float | int | None], period: int) -> list[float]:
    """Return a trailing EMA series seeded from the first valid SMA window."""

    if period <= 0:
        raise ValueError("period must be positive.")
    clean = _coerce_series(values)
    result = [MISSING_VALUE] * len(clean)
    if not clean:
        return result

    multiplier = 2.0 / (period + 1.0)
    previous_ema = MISSING_VALUE

    for index in range(len(clean)):
        current = clean[index]
        if not math.isfinite(current):
            previous_ema = MISSING_VALUE
            continue
        if index < period - 1:
            continue
        if not math.isfinite(previous_ema):
            window = clean[index - period + 1 : index + 1]
            if not _window_is_finite(window):
                continue
            previous_ema = sum(window) / float(period)
            result[index] = previous_ema
            continue
        previous_ema = ((current - previous_ema) * multiplier) + previous_ema
        result[index] = previous_ema
    return result


def ema(values: Sequence[float | int | None], period: int) -> float:
    """Return the latest EMA value or `nan` when unavailable."""

    series = ema_series(values, period)
    return series[-1] if series else MISSING_VALUE


def rsi_series(values: Sequence[float | int | None], period: int) -> list[float]:
    """Return the Wilder RSI series."""

    if period <= 0:
        raise ValueError("period must be positive.")
    clean = _coerce_series(values)
    result = [MISSING_VALUE] * len(clean)
    if len(clean) <= period:
        return result

    gains: list[float] = [0.0] * len(clean)
    losses: list[float] = [0.0] * len(clean)
    for index in range(1, len(clean)):
        current = clean[index]
        previous = clean[index - 1]
        if not math.isfinite(current) or not math.isfinite(previous):
            gains[index] = MISSING_VALUE
            losses[index] = MISSING_VALUE
            continue
        delta = current - previous
        gains[index] = max(delta, 0.0)
        losses[index] = abs(min(delta, 0.0))

    average_gain = MISSING_VALUE
    average_loss = MISSING_VALUE
    for index in range(period, len(clean)):
        if index == period:
            gain_window = gains[1 : period + 1]
            loss_window = losses[1 : period + 1]
            if not _window_is_finite(gain_window) or not _window_is_finite(loss_window):
                continue
            average_gain = sum(gain_window) / float(period)
            average_loss = sum(loss_window) / float(period)
        else:
            gain = gains[index]
            loss = losses[index]
            if not math.isfinite(gain) or not math.isfinite(loss):
                average_gain = MISSING_VALUE
                average_loss = MISSING_VALUE
                continue
            if not math.isfinite(average_gain) or not math.isfinite(average_loss):
                window_gain = gains[index - period + 1 : index + 1]
                window_loss = losses[index - period + 1 : index + 1]
                if not _window_is_finite(window_gain) or not _window_is_finite(window_loss):
                    continue
                average_gain = sum(window_gain) / float(period)
                average_loss = sum(window_loss) / float(period)
            else:
                average_gain = ((average_gain * (period - 1)) + gain) / float(period)
                average_loss = ((average_loss * (period - 1)) + loss) / float(period)

        if average_loss == 0.0:
            result[index] = 100.0
        else:
            relative_strength = average_gain / average_loss
            result[index] = 100.0 - (100.0 / (1.0 + relative_strength))
    return result


def rsi(values: Sequence[float | int | None], period: int) -> float:
    """Return the latest RSI value or `nan` when unavailable."""

    series = rsi_series(values, period)
    return series[-1] if series else MISSING_VALUE


def true_range_series(bars: Sequence[MarketBar]) -> list[float]:
    """Return the classic true-range series."""

    result = [MISSING_VALUE] * len(bars)
    for index, bar in enumerate(bars):
        if index == 0:
            result[index] = bar.high - bar.low
            continue
        previous_close = bars[index - 1].close
        tr = max(
            bar.high - bar.low,
            abs(bar.high - previous_close),
            abs(bar.low - previous_close),
        )
        result[index] = tr
    return result


def atr_series(bars: Sequence[MarketBar], period: int) -> list[float]:
    """Return Wilder ATR values over closed bars only."""

    if period <= 0:
        raise ValueError("period must be positive.")
    true_ranges = true_range_series(bars)
    result = [MISSING_VALUE] * len(true_ranges)
    previous_atr = MISSING_VALUE
    for index in range(len(true_ranges)):
        if index < period - 1:
            continue
        if index == period - 1:
            window = true_ranges[:period]
            if not _window_is_finite(window):
                continue
            previous_atr = sum(window) / float(period)
            result[index] = previous_atr
            continue
        current_tr = true_ranges[index]
        if not math.isfinite(current_tr):
            previous_atr = MISSING_VALUE
            continue
        if not math.isfinite(previous_atr):
            window = true_ranges[index - period + 1 : index + 1]
            if not _window_is_finite(window):
                continue
            previous_atr = sum(window) / float(period)
        else:
            previous_atr = ((previous_atr * (period - 1)) + current_tr) / float(period)
        result[index] = previous_atr
    return result


def atr(bars: Sequence[MarketBar], period: int) -> float:
    """Return the latest ATR value or `nan` when unavailable."""

    series = atr_series(bars, period)
    return series[-1] if series else MISSING_VALUE
