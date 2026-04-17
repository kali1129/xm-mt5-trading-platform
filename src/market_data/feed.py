"""Market data adapters for demo and MT5-backed operation."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

from common.models import MarketBar
from common.timeframes import timeframe_to_minutes


def _timeframe_minutes(timeframe: str) -> int:
    return timeframe_to_minutes(timeframe)


class SyntheticMarketDataFeed:
    """Deterministic synthetic feed used for demo mode and tests."""

    def __init__(self, symbol: str, timeframe: str, seed: int = 42) -> None:
        self.symbol = symbol
        self.timeframe = timeframe
        self.seed = seed

    def generate(
        self,
        count: int,
        start_price: float = 1.1000,
        *,
        start_time: datetime | None = None,
    ) -> list[MarketBar]:
        rng = random.Random(self.seed)
        bars: list[MarketBar] = []
        timestamp = start_time.astimezone(UTC) if start_time is not None else datetime(2024, 1, 1, 8, 0, tzinfo=UTC)
        price = start_price
        minutes = _timeframe_minutes(self.timeframe)

        for index in range(count):
            drift = 0.00004 if index % 30 < 15 else -0.00002
            shock = rng.uniform(-0.00025, 0.00025)
            close = max(0.5, price + drift + shock)
            high = max(price, close) + abs(rng.uniform(0.0, 0.00018))
            low = min(price, close) - abs(rng.uniform(0.0, 0.00018))
            bar = MarketBar(
                symbol=self.symbol,
                timeframe=self.timeframe,
                timestamp=timestamp,
                open=price,
                high=high,
                low=low,
                close=close,
                volume=float(100 + rng.randint(0, 150)),
                spread_points=10 + rng.randint(0, 15),
            )
            bars.append(bar)
            price = close
            timestamp += timedelta(minutes=minutes)

        return bars


class MT5MarketDataFeed:
    """Thin wrapper around the MetaTrader5 package for recent bars."""

    def __init__(self, symbol: str, timeframe: str, mt5_path: str | None = None) -> None:
        self.symbol = symbol
        self.timeframe = timeframe.upper()
        self.mt5_path = mt5_path

    def fetch_recent(self, count: int = 250) -> list[MarketBar]:
        try:
            import MetaTrader5 as mt5  # type: ignore[import-not-found]
        except ImportError as exc:  # pragma: no cover - depends on local installation
            raise RuntimeError("MetaTrader5 package is not installed.") from exc

        initialized = mt5.initialize(path=self.mt5_path) if self.mt5_path else mt5.initialize()
        if not initialized:
            raise RuntimeError(f"Failed to initialize MT5 for market data: {mt5.last_error()}")

        timeframe_const = getattr(mt5, f"TIMEFRAME_{self.timeframe}", None)
        if timeframe_const is None:
            raise ValueError(f"Unsupported MT5 timeframe: {self.timeframe}")

        rates = mt5.copy_rates_from_pos(self.symbol, timeframe_const, 0, count)
        if rates is None:
            raise RuntimeError(f"Failed to fetch MT5 rates: {mt5.last_error()}")

        bars: list[MarketBar] = []
        for rate in rates:
            bars.append(
                MarketBar(
                    symbol=self.symbol,
                    timeframe=self.timeframe,
                    timestamp=datetime.fromtimestamp(int(rate["time"]), tz=UTC),
                    open=float(rate["open"]),
                    high=float(rate["high"]),
                    low=float(rate["low"]),
                    close=float(rate["close"]),
                    volume=float(rate["tick_volume"]),
                    spread_points=int(rate.get("spread", 0)),
                )
            )
        return bars
