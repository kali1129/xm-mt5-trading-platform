"""Shared strategy interfaces for deterministic decision modules.

Example:
    ```python
    from features.feature_pipeline import FeaturePipeline
    from strategies.ema_rsi_trend import EMARSITrendStrategy

    pipeline = FeaturePipeline(fast_period=5, slow_period=20)
    snapshot = pipeline.build_snapshot(bars)
    strategy = EMARSITrendStrategy()
    decision = strategy.evaluate(snapshot)
    signal = strategy.generate(snapshot, trace_id="demo-001")
    ```
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
import math
from enum import Enum
from typing import Mapping, Protocol

from common.enums import SignalAction
from common.models import FeatureSnapshot, Signal


ConfidenceValue = bool | float | int | str


class StrategyDirection(str, Enum):
    """Normalized deterministic directions emitted by baseline strategies."""

    LONG = "LONG"
    SHORT = "SHORT"
    FLAT = "FLAT"


@dataclass(slots=True)
class StrategyDecision:
    """Strategy output before risk controls or routing are applied."""

    strategy_name: str
    direction: StrategyDirection
    rationale_codes: tuple[str, ...] = ()
    confidence_info: dict[str, ConfidenceValue] = field(default_factory=dict)

    def to_signal(self, trace_id: str) -> Signal:
        """Adapt a strategy decision to the legacy signal contract."""

        action_map = {
            StrategyDirection.LONG: SignalAction.BUY,
            StrategyDirection.SHORT: SignalAction.SELL,
            StrategyDirection.FLAT: SignalAction.HOLD,
        }
        strength = 0.0 if self.direction == StrategyDirection.FLAT else 1.0
        raw_score = self.confidence_info.get("score")
        if isinstance(raw_score, (int, float)) and math.isfinite(float(raw_score)):
            strength = max(0.0, min(float(raw_score), 1.0))
        reason = ",".join(self.rationale_codes) if self.rationale_codes else "NO_SIGNAL"
        return Signal(
            action=action_map[self.direction],
            strength=strength,
            reason=reason,
            trace_id=trace_id,
        )


class SignalGeneratingStrategy(Protocol):
    """Protocol used by the coordinator and tests."""

    name: str

    def generate(self, snapshot: FeatureSnapshot, trace_id: str) -> Signal:
        """Return the legacy signal contract."""


class BaseStrategy(ABC):
    """Base class for deterministic, auditable strategy modules."""

    name: str

    @abstractmethod
    def evaluate(self, snapshot: FeatureSnapshot) -> StrategyDecision:
        """Evaluate one feature snapshot and return a deterministic direction."""

    def generate(self, snapshot: FeatureSnapshot, trace_id: str) -> Signal:
        """Return a legacy signal for the existing risk engine."""

        return self.evaluate(snapshot).to_signal(trace_id)

    def long(
        self,
        *codes: str,
        confidence_info: Mapping[str, ConfidenceValue] | None = None,
    ) -> StrategyDecision:
        return StrategyDecision(
            strategy_name=self.name,
            direction=StrategyDirection.LONG,
            rationale_codes=tuple(codes),
            confidence_info=dict(confidence_info or {}),
        )

    def short(
        self,
        *codes: str,
        confidence_info: Mapping[str, ConfidenceValue] | None = None,
    ) -> StrategyDecision:
        return StrategyDecision(
            strategy_name=self.name,
            direction=StrategyDirection.SHORT,
            rationale_codes=tuple(codes),
            confidence_info=dict(confidence_info or {}),
        )

    def flat(
        self,
        *codes: str,
        confidence_info: Mapping[str, ConfidenceValue] | None = None,
    ) -> StrategyDecision:
        return StrategyDecision(
            strategy_name=self.name,
            direction=StrategyDirection.FLAT,
            rationale_codes=tuple(codes),
            confidence_info=dict(confidence_info or {}),
        )

    @staticmethod
    def require_features(
        snapshot: FeatureSnapshot,
        feature_names: tuple[str, ...],
    ) -> tuple[bool, tuple[str, ...]]:
        """Return whether the snapshot has all finite required features."""

        missing: list[str] = []
        for feature_name in feature_names:
            raw_value = snapshot.values.get(feature_name, math.nan)
            try:
                value = float(raw_value)
            except (TypeError, ValueError):
                missing.append(feature_name)
                continue
            if not math.isfinite(value):
                missing.append(feature_name)
        return (not missing, tuple(f"MISSING_{name.upper()}" for name in missing))

    @staticmethod
    def session_label(snapshot: FeatureSnapshot) -> str:
        """Return the normalized session label attached to a snapshot."""

        return snapshot.labels.get("session", "UNKNOWN").upper()

    @staticmethod
    def session_is_allowed(snapshot: FeatureSnapshot, allowed_sessions: tuple[str, ...]) -> bool:
        """Return True when the snapshot session is in the configured allow list."""

        return BaseStrategy.session_label(snapshot) in {value.upper() for value in allowed_sessions}

    @staticmethod
    def numeric(snapshot: FeatureSnapshot, feature_name: str) -> float:
        """Return a feature as float, or `nan` when unavailable."""

        raw_value = snapshot.values.get(feature_name, math.nan)
        try:
            return float(raw_value)
        except (TypeError, ValueError):
            return math.nan

    @staticmethod
    def bounded_score(*components: float) -> float:
        """Average positive components into a 0..1 confidence score for logs."""

        finite = [max(0.0, min(value, 1.0)) for value in components if math.isfinite(value)]
        if not finite:
            return 0.0
        return round(sum(finite) / len(finite), 4)
