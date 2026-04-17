"""Shared enumerations."""

from __future__ import annotations

from enum import Enum


class RuntimeMode(str, Enum):
    """Supported runtime modes."""

    DEMO = "demo"
    PAPER = "paper"
    BACKTEST = "backtest"
    LIVE = "live"


class SignalAction(str, Enum):
    """Deterministic signal actions."""

    BUY = "buy"
    SELL = "sell"
    HOLD = "hold"


class GateState(str, Enum):
    """Possible outcomes of the news/context gate."""

    ALLOW = "allow"
    REDUCE_SIZE = "reduce_size"
    BLOCK_NEW_ENTRIES = "block_new_entries"
    REVIEW_REQUIRED = "review_required"


class ImpactLevel(str, Enum):
    """Impact levels for contextual events."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class OrderStatus(str, Enum):
    """Execution and routing states."""

    SKIPPED = "skipped"
    SIMULATED = "simulated"
    FILLED = "filled"
    REJECTED = "rejected"
    ERROR = "error"


class RiskDisposition(str, Enum):
    """Deterministic outcomes from the hard risk layer."""

    ALLOW = "allow"
    BLOCK = "block"
    REDUCE_RISK = "reduce_risk"
