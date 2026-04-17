from __future__ import annotations

from collections import namedtuple
from datetime import UTC, datetime

from market_data.fetch_rates import MT5RatesFetcher, RatesRequest
from market_data.fetch_ticks import MT5TickFetcher, TickRequest


Tick = namedtuple("Tick", ["time", "bid", "ask", "last", "volume"])
SymbolInfo = namedtuple("SymbolInfo", ["point", "visible"])


class FakeMT5:
    TIMEFRAME_M5 = 5

    def __init__(self) -> None:
        self.initialized = False

    def initialize(self, path: str | None = None) -> bool:
        del path
        self.initialized = True
        return True

    def shutdown(self) -> None:
        self.initialized = False

    def last_error(self) -> tuple[int, str]:
        return (0, "ok")

    def copy_rates_from_pos(self, symbol: str, timeframe: int, start_pos: int, count: int):
        del symbol, timeframe, start_pos, count
        return [
            {
                "time": 1_704_190_800,
                "open": 1.1000,
                "high": 1.1005,
                "low": 1.0995,
                "close": 1.1003,
                "tick_volume": 120,
                "spread": 12,
            },
            {
                "time": 1_704_191_100,
                "open": 1.1003,
                "high": 1.1008,
                "low": 1.1000,
                "close": 1.1006,
                "tick_volume": 140,
                "spread": 13,
            },
        ]

    def symbol_info_tick(self, symbol: str) -> Tick:
        del symbol
        return Tick(time=1_704_191_100, bid=1.1005, ask=1.1007, last=1.1006, volume=12)

    def symbol_info(self, symbol: str) -> SymbolInfo:
        del symbol
        return SymbolInfo(point=0.0001, visible=True)


def test_mt5_rates_fetcher_normalizes_bar_series() -> None:
    fetcher = MT5RatesFetcher(mt5_module=FakeMT5())
    series = fetcher.fetch(RatesRequest(symbol="EURUSD", timeframe="M5", count=2, mode="live"))

    assert series.symbol == "EURUSD"
    assert len(series.bars) == 2
    assert series.latest is not None
    assert series.latest.timestamp.tzinfo == UTC
    assert series.to_records()[0]["close"] == 1.1003


def test_mt5_tick_fetcher_returns_quote_state() -> None:
    fetcher = MT5TickFetcher(mt5_module=FakeMT5())
    quote = fetcher.fetch(TickRequest(symbol="EURUSD", mode="paper"))

    assert quote.symbol == "EURUSD"
    assert quote.bid == 1.1005
    assert quote.ask == 1.1007
    assert quote.timestamp == datetime.fromtimestamp(1_704_191_100, tz=UTC)
