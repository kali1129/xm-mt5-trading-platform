"""Compatibility wrapper for the paper-trading simulator."""

from paper.simulator import (
    PaperBlockedTrade,
    PaperBroker,
    PaperPnLSummary,
    PaperPosition,
    PaperPositionState,
    PaperRunResult,
    PaperStrategyLogEntry,
    PaperTradeLedgerEntry,
)

__all__ = [
    "PaperBlockedTrade",
    "PaperBroker",
    "PaperPnLSummary",
    "PaperPosition",
    "PaperPositionState",
    "PaperRunResult",
    "PaperStrategyLogEntry",
    "PaperTradeLedgerEntry",
]
