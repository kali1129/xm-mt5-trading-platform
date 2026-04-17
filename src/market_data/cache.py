"""Efficient rolling cache for bars and quote snapshots."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
import logging

from common.models import MarketBar, MarketBarSeries, QuoteState
from common.timeframes import normalize_timeframe


@dataclass(frozen=True, slots=True)
class CacheKey:
    """Cache key for one symbol/timeframe stream."""

    symbol: str
    timeframe: str


class MarketDataCache:
    """In-memory rolling cache for recent bars and quotes."""

    def __init__(
        self,
        *,
        max_bars_per_stream: int = 2_000,
        logger: logging.Logger | None = None,
    ) -> None:
        self.max_bars_per_stream = max_bars_per_stream
        self.logger = logger or logging.getLogger("xm_bot.market_data.cache")
        self._bars: dict[CacheKey, deque[MarketBar]] = {}
        self._quotes: dict[str, QuoteState] = {}

    def _key(self, symbol: str, timeframe: str) -> CacheKey:
        normalized = normalize_timeframe(timeframe)
        return CacheKey(symbol=symbol, timeframe=normalized.value)

    def append_bar(self, bar: MarketBar) -> bool:
        """Append one bar when it is not stale, duplicate, or out of order."""

        key = self._key(bar.symbol, bar.timeframe)
        stream = self._bars.setdefault(key, deque(maxlen=self.max_bars_per_stream))

        if stream:
            latest = stream[-1]
            if bar.timestamp < latest.timestamp:
                self.logger.warning(
                    "Ignoring out-of-order bar for %s %s at %s.",
                    bar.symbol,
                    bar.timeframe,
                    bar.timestamp.isoformat(),
                )
                return False
            if bar.timestamp == latest.timestamp:
                self.logger.warning(
                    "Replacing duplicate bar for %s %s at %s.",
                    bar.symbol,
                    bar.timeframe,
                    bar.timestamp.isoformat(),
                )
                stream[-1] = bar
                return True

        stream.append(bar)
        return True

    def extend_bars(self, bars: list[MarketBar]) -> int:
        """Append a batch of bars and return the number accepted."""

        accepted = 0
        for bar in bars:
            if self.append_bar(bar):
                accepted += 1
        return accepted

    def update_quote(self, quote: QuoteState) -> bool:
        """Update the latest quote if it is not older than the cached one."""

        existing = self._quotes.get(quote.symbol)
        if existing is not None and quote.timestamp < existing.timestamp:
            self.logger.warning(
                "Ignoring out-of-order quote for %s at %s.",
                quote.symbol,
                quote.timestamp.isoformat(),
            )
            return False
        self._quotes[quote.symbol] = quote
        return True

    def get_series(
        self,
        symbol: str,
        timeframe: str,
        *,
        count: int | None = None,
        source_mode: str = "cache",
    ) -> MarketBarSeries:
        """Return the latest window for a symbol/timeframe stream."""

        key = self._key(symbol, timeframe)
        bars = list(self._bars.get(key, deque()))
        if count is not None:
            bars = bars[-count:]
        return MarketBarSeries(
            symbol=symbol,
            timeframe=key.timeframe,
            bars=bars,
            source_mode=source_mode,
            quote_state=self._quotes.get(symbol),
        )

    def latest_quote(self, symbol: str) -> QuoteState | None:
        """Return the latest quote snapshot for a symbol."""

        return self._quotes.get(symbol)

    def snapshot_time(self, symbol: str, timeframe: str) -> datetime | None:
        """Return the timestamp of the most recent cached bar."""

        latest = self.get_series(symbol, timeframe).latest
        if latest is None:
            return None
        return latest.timestamp.astimezone(UTC)
