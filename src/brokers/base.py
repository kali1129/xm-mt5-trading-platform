"""Broker contracts."""

from __future__ import annotations

from abc import ABC, abstractmethod

from common.models import AccountSnapshot, ExecutionReport, TradeIntent


class Broker(ABC):
    """Abstract broker interface."""

    @abstractmethod
    def connect(self) -> None:
        """Establish any required connections."""

    @abstractmethod
    def shutdown(self) -> None:
        """Release broker resources."""

    @abstractmethod
    def get_account_snapshot(self, symbol: str, mark_price: float | None = None) -> AccountSnapshot:
        """Return account state used by the risk engine."""

    @abstractmethod
    def place_order(self, intent: TradeIntent) -> ExecutionReport:
        """Submit or simulate a market order."""
