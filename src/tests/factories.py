"""Test factories shared by the external test suite."""

from __future__ import annotations

from datetime import UTC, datetime

from common.enums import GateState, ImpactLevel, SignalAction
from common.models import AccountSnapshot, MarketBar, NewsEvent, NewsGateDecision, Signal


def make_bar(close: float = 1.1000, spread_points: int = 12) -> MarketBar:
    return MarketBar(
        symbol="EURUSD",
        timeframe="M5",
        timestamp=datetime(2024, 1, 2, 10, 0, tzinfo=UTC),
        open=close - 0.0001,
        high=close + 0.0002,
        low=close - 0.0002,
        close=close,
        volume=100.0,
        spread_points=spread_points,
    )


def make_signal(
    action: SignalAction = SignalAction.BUY,
    trace_id: str = "trace-test",
    strength: float = 0.75,
) -> Signal:
    return Signal(action=action, strength=strength, reason="test signal", trace_id=trace_id)


def make_account(**overrides: object) -> AccountSnapshot:
    snapshot = AccountSnapshot(
        balance=10_000.0,
        equity=10_000.0,
        free_margin=10_000.0,
        day_start_equity=10_000.0,
        open_positions=0,
        peak_equity=10_000.0,
    )
    for key, value in overrides.items():
        setattr(snapshot, key, value)
    return snapshot


def make_gate(state: GateState = GateState.ALLOW) -> NewsGateDecision:
    return NewsGateDecision(state=state, reason="test gate", reduce_factor=0.5 if state == GateState.REDUCE_SIZE else 1.0)


def make_high_impact_event() -> NewsEvent:
    return NewsEvent(
        timestamp=datetime(2024, 1, 2, 10, 15, tzinfo=UTC),
        title="Central bank decision",
        impact=ImpactLevel.HIGH,
        symbols=["EURUSD"],
    )
