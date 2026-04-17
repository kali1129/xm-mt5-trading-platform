"""Deterministic strategies and factory helpers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from settings.models import StrategySettings
from strategies.base import (
    BaseStrategy,
    SignalGeneratingStrategy,
    StrategyDecision,
    StrategyDirection,
)
from strategies.breakout_volatility import (
    BreakoutVolatilityConfig,
    BreakoutVolatilityStrategy,
)
from strategies.deterministic_momentum import DeterministicMomentumStrategy
from strategies.ema_rsi_trend import EMARSITrendConfig, EMARSITrendStrategy
from strategies.ensemble import EnsembleConfig, EnsembleStrategy


def _as_mapping(value: object) -> Mapping[str, Any] | None:
    return value if isinstance(value, Mapping) else None


def build_strategy(settings: StrategySettings) -> SignalGeneratingStrategy:
    """Build a signal-compatible strategy from settings."""

    name = settings.name.strip().lower()
    params = dict(settings.params)
    if name == "deterministic_momentum":
        return DeterministicMomentumStrategy(
            min_signal_strength=settings.min_signal_strength,
            allow_short=settings.allow_short,
        )
    if name == "ema_rsi_trend":
        return EMARSITrendStrategy.from_mapping(
            params,
            fast_period=settings.fast_period,
            slow_period=settings.slow_period,
        )
    if name == "breakout_volatility":
        return BreakoutVolatilityStrategy.from_mapping(params)
    if name == "ensemble":
        return EnsembleStrategy.from_mapping(
            params,
            fast_period=settings.fast_period,
            slow_period=settings.slow_period,
        )
    raise ValueError(f"Unsupported strategy '{settings.name}'.")


__all__ = [
    "BaseStrategy",
    "BreakoutVolatilityConfig",
    "BreakoutVolatilityStrategy",
    "DeterministicMomentumStrategy",
    "EMARSITrendConfig",
    "EMARSITrendStrategy",
    "EnsembleConfig",
    "EnsembleStrategy",
    "SignalGeneratingStrategy",
    "StrategyDecision",
    "StrategyDirection",
    "build_strategy",
]
