"""Deterministic spread, slippage, and commission helpers for backtests."""

from __future__ import annotations

from dataclasses import dataclass

from common.enums import SignalAction
from common.models import MarketBar


def estimate_point_size(symbol: str, reference_price: float) -> float:
    """Return a conservative point-size estimate by symbol family."""

    normalized = symbol.upper()
    if normalized.startswith("XAU"):
        return 0.01
    if normalized.startswith("XAG"):
        return 0.001
    if normalized.endswith("JPY"):
        return 0.001
    if reference_price >= 20.0:
        return 0.01
    return 0.00001


@dataclass(frozen=True, slots=True)
class SlippageSettings:
    """Settings for deterministic slippage approximation."""

    base_points: float = 1.0
    spread_weight: float = 0.15
    range_weight: float = 0.02
    max_points: float = 8.0


@dataclass(frozen=True, slots=True)
class CommissionSettings:
    """Simple fixed-per-lot commission hook."""

    per_lot: float = 0.0
    minimum_per_side: float = 0.0


class FixedCommissionModel:
    """Deterministic commission model applied per side."""

    def __init__(self, settings: CommissionSettings | None = None) -> None:
        self.settings = settings or CommissionSettings()

    def calculate(self, *, symbol: str, lots: float) -> float:
        del symbol
        if lots <= 0.0 or self.settings.per_lot <= 0.0:
            return 0.0
        return max(self.settings.minimum_per_side, lots * self.settings.per_lot)


class DeterministicSlippageModel:
    """Conservative deterministic slippage model driven by spread and range."""

    def __init__(self, settings: SlippageSettings | None = None) -> None:
        self.settings = settings or SlippageSettings()

    def point_size(self, symbol: str, reference_price: float) -> float:
        return estimate_point_size(symbol, reference_price)

    def spread_price(self, bar: MarketBar) -> float:
        point = self.point_size(bar.symbol, bar.close)
        return float(bar.spread_points) * point

    def quote_from_open(self, bar: MarketBar) -> tuple[float, float]:
        """Approximate opening bid/ask from bar open and spread."""

        spread = self.spread_price(bar)
        half = spread / 2.0
        return bar.open - half, bar.open + half

    def slippage_price(
        self,
        bar: MarketBar,
        *,
        exit_type: str | None = None,
    ) -> float:
        point = self.point_size(bar.symbol, bar.close)
        range_points = abs(bar.high - bar.low) / point if point > 0 else 0.0
        slippage_points = (
            self.settings.base_points
            + (float(bar.spread_points) * self.settings.spread_weight)
            + (range_points * self.settings.range_weight)
        )
        if exit_type == "TAKE_PROFIT":
            slippage_points *= 0.75
        slippage_points = min(slippage_points, self.settings.max_points)
        return slippage_points * point

    def apply_entry(
        self,
        *,
        action: SignalAction,
        bar: MarketBar,
    ) -> tuple[float, float]:
        """Return fill price and applied slippage for the market entry."""

        bid, ask = self.quote_from_open(bar)
        slippage = self.slippage_price(bar)
        if action == SignalAction.BUY:
            return ask + slippage, slippage
        return bid - slippage, slippage

    def apply_exit(
        self,
        *,
        action: SignalAction,
        target_price: float,
        bar: MarketBar,
        exit_type: str,
    ) -> tuple[float, float]:
        """Return fill price and applied slippage for an exit."""

        slippage = self.slippage_price(bar, exit_type=exit_type)
        if action == SignalAction.BUY:
            if exit_type == "STOP_LOSS":
                return target_price - slippage, slippage
            return target_price - slippage, slippage
        if exit_type == "STOP_LOSS":
            return target_price + slippage, slippage
        return target_price + slippage, slippage
