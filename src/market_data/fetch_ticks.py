"""Fetch and normalize latest quote snapshots for live, paper, and backtest modes."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import logging
from typing import Any, Iterable

from common.models import MarketBar, QuoteState
from market_data.quality_checks import MarketDataQualityChecker


@dataclass(slots=True)
class TickRequest:
    """Parameters for fetching a latest quote snapshot."""

    symbol: str
    mode: str = "live"


class MT5TickFetcher:
    """Fetch latest quotes from a local MT5 terminal."""

    def __init__(
        self,
        *,
        mt5_path: str | None = None,
        mt5_module: Any | None = None,
        logger: logging.Logger | None = None,
        quality_checker: MarketDataQualityChecker | None = None,
    ) -> None:
        self.mt5_path = mt5_path
        self.mt5_module = mt5_module
        self.logger = logger or logging.getLogger("xm_bot.market_data.ticks")
        self.quality_checker = quality_checker or MarketDataQualityChecker()
        self._connected = False

    def _mt5(self) -> Any:
        if self.mt5_module is not None:
            return self.mt5_module
        try:
            import MetaTrader5 as mt5  # type: ignore[import-not-found]
        except ImportError as exc:  # pragma: no cover - depends on local installation
            raise RuntimeError("MetaTrader5 package is not installed.") from exc
        return mt5

    def connect(self) -> None:
        """Initialize MT5 for quote access."""

        mt5 = self._mt5()
        initialized = mt5.initialize(path=self.mt5_path) if self.mt5_path else mt5.initialize()
        if not initialized:
            raise RuntimeError(f"Failed to initialize MT5 for ticks: {mt5.last_error()}")
        self._connected = True

    def close(self) -> None:
        """Shutdown the MT5 bridge when appropriate."""

        if self._connected:
            self._mt5().shutdown()
            self._connected = False

    def fetch(self, request: TickRequest) -> QuoteState:
        """Fetch one normalized quote snapshot."""

        mt5 = self._mt5()
        should_close = False
        if not self._connected:
            self.connect()
            should_close = True

        try:
            tick = mt5.symbol_info_tick(request.symbol)
            symbol_info = mt5.symbol_info(request.symbol)
            if tick is None or symbol_info is None:
                raise RuntimeError(f"Failed to fetch MT5 tick for {request.symbol}: {mt5.last_error()}")

            timestamp = datetime.fromtimestamp(int(tick.time), tz=UTC)
            point = float(getattr(symbol_info, "point", 0.0)) or 1.0
            spread_points = float(tick.ask - tick.bid) / point
            quote = QuoteState(
                symbol=request.symbol,
                timestamp=timestamp,
                bid=float(tick.bid),
                ask=float(tick.ask),
                last=float(getattr(tick, "last", 0.0)) or None,
                volume=float(getattr(tick, "volume", 0.0)) or None,
                spread_points=spread_points,
                quote_age_seconds=int((datetime.now(UTC) - timestamp).total_seconds()),
                terminal_connected=True,
                trade_allowed=bool(getattr(symbol_info, "visible", True)),
                session_status="CONNECTED",
                source_mode=request.mode,
            )
            report = self.quality_checker.check_quote(quote)
            if report.flags:
                self.logger.warning(
                    "Quote anomalies for %s: %s",
                    request.symbol,
                    [flag.code for flag in report.flags],
                )
            return quote
        finally:
            if should_close:
                self.close()


class InMemoryTickFetcher:
    """Fetch quotes from preloaded quotes or derive them from bars."""

    def __init__(
        self,
        *,
        quotes: Iterable[QuoteState] | None = None,
        bars: Iterable[MarketBar] | None = None,
        logger: logging.Logger | None = None,
        quality_checker: MarketDataQualityChecker | None = None,
    ) -> None:
        self.logger = logger or logging.getLogger("xm_bot.market_data.in_memory_ticks")
        self.quality_checker = quality_checker or MarketDataQualityChecker()
        self._quotes = {quote.symbol: quote for quote in quotes or []}
        self._bars = list(bars or [])

    def fetch(self, request: TickRequest) -> QuoteState:
        """Return a preloaded quote or derive one from the latest matching bar."""

        quote = self._quotes.get(request.symbol)
        if quote is None:
            matches = [bar for bar in self._bars if bar.symbol == request.symbol]
            if not matches:
                raise RuntimeError(f"No quote or bars available for symbol {request.symbol}.")
            latest = max(matches, key=lambda item: item.timestamp)
            quote = QuoteState(
                symbol=latest.symbol,
                timestamp=latest.timestamp,
                bid=latest.close,
                ask=latest.close + (latest.spread_points * 0.00001),
                last=latest.close,
                volume=latest.volume,
                spread_points=float(latest.spread_points),
                source_mode=request.mode,
            )
        report = self.quality_checker.check_quote(quote)
        if report.flags:
            self.logger.warning(
                "Derived quote anomalies for %s: %s",
                request.symbol,
                [flag.code for flag in report.flags],
            )
        return quote
