"""Trend and momentum feature helpers."""

from __future__ import annotations

import math
from typing import Sequence

from common.models import MarketBar

from features.indicators import MISSING_VALUE, ema, sma


def momentum_feature(closes: Sequence[float], lookback: int) -> float:
    """Return close-to-close momentum over a configurable lookback."""

    if lookback <= 0:
        raise ValueError("lookback must be positive.")
    if len(closes) <= lookback:
        return MISSING_VALUE
    previous = closes[-lookback - 1]
    current = closes[-1]
    if previous == 0.0:
        return MISSING_VALUE
    return (current / previous) - 1.0


def recent_momentum_features(closes: Sequence[float], lookback: int) -> dict[str, float]:
    """Return recent momentum and return features."""

    feature_1 = momentum_feature(closes, 1)
    feature_n = momentum_feature(closes, lookback)
    acceleration = MISSING_VALUE
    if math.isfinite(feature_1) and math.isfinite(feature_n):
        acceleration = feature_1 - feature_n
    return {
        "return_1": feature_1,
        f"return_{lookback}": feature_n,
        "momentum_acceleration": acceleration,
    }


def trend_features(
    bars: Sequence[MarketBar],
    *,
    fast_period: int,
    slow_period: int,
    momentum_lookback: int,
) -> dict[str, float]:
    """Return moving-average and momentum trend features."""

    closes = [bar.close for bar in bars]
    fast_sma = sma(closes, fast_period)
    slow_sma = sma(closes, slow_period)
    fast_ema = ema(closes, fast_period)
    slow_ema = ema(closes, slow_period)
    sma_gap = fast_sma - slow_sma if math.isfinite(fast_sma) and math.isfinite(slow_sma) else MISSING_VALUE
    ema_gap = fast_ema - slow_ema if math.isfinite(fast_ema) and math.isfinite(slow_ema) else MISSING_VALUE
    normalized_gap = (
        ema_gap / closes[-1]
        if math.isfinite(ema_gap) and closes and closes[-1] != 0.0
        else MISSING_VALUE
    )
    values = {
        "fast_sma": fast_sma,
        "slow_sma": slow_sma,
        "fast_ema": fast_ema,
        "slow_ema": slow_ema,
        "trend_gap": sma_gap,
        "ema_gap": ema_gap,
        "normalized_trend_gap": normalized_gap,
        "close_vs_fast_ema": closes[-1] - fast_ema if math.isfinite(fast_ema) else MISSING_VALUE,
        "close_vs_slow_ema": closes[-1] - slow_ema if math.isfinite(slow_ema) else MISSING_VALUE,
    }
    values.update(recent_momentum_features(closes, momentum_lookback))
    return values
