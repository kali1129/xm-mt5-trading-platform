"""Starter deterministic momentum strategy."""

from __future__ import annotations

from common.enums import SignalAction
from common.models import FeatureSnapshot, Signal


class DeterministicMomentumStrategy:
    """Simple moving-average gap strategy used for starter workflows."""

    def __init__(self, min_signal_strength: float, allow_short: bool) -> None:
        self.min_signal_strength = min_signal_strength
        self.allow_short = allow_short

    def generate(self, snapshot: FeatureSnapshot, trace_id: str) -> Signal:
        trend_gap = snapshot.values["trend_gap"]
        if abs(trend_gap) < self.min_signal_strength:
            return Signal(
                action=SignalAction.HOLD,
                strength=abs(trend_gap),
                reason="Trend gap below configured threshold.",
                trace_id=trace_id,
            )

        if trend_gap > 0.0:
            return Signal(
                action=SignalAction.BUY,
                strength=trend_gap,
                reason="Fast SMA is above slow SMA.",
                trace_id=trace_id,
            )

        if self.allow_short:
            return Signal(
                action=SignalAction.SELL,
                strength=abs(trend_gap),
                reason="Fast SMA is below slow SMA.",
                trace_id=trace_id,
            )

        return Signal(
            action=SignalAction.HOLD,
            strength=abs(trend_gap),
            reason="Short signals are disabled by configuration.",
            trace_id=trace_id,
        )
