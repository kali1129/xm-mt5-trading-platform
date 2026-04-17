"""Session and spread filters."""

from __future__ import annotations

from common.models import MarketBar
from settings.models import FilterSettings


class SessionFilter:
    """Blocks signals outside configured trading hours or on wide spreads."""

    def __init__(self, settings: FilterSettings) -> None:
        self.settings = settings

    def evaluate(self, bar: MarketBar) -> tuple[bool, str]:
        if bar.timestamp.weekday() not in self.settings.allowed_weekdays:
            return False, "Weekday not allowed by session filter."
        if not (self.settings.start_hour_utc <= bar.timestamp.hour < self.settings.end_hour_utc):
            return False, "Hour outside configured trading window."
        if bar.spread_points > self.settings.max_spread_points:
            return False, "Spread exceeds configured maximum."
        return True, "Session filter passed."
