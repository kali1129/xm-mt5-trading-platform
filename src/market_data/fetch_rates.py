"""Fetch and normalize OHLCV bars for live, paper, and backtest modes."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import logging
from typing import Any, Iterable, Sequence

from common.models import MarketBar, MarketBarSeries, QuoteState
from common.timeframes import normalize_timeframe, timeframe_to_mt5_constant
from market_data.quality_checks import MarketDataQualityChecker


@dataclass(slots=True)
class RatesRequest:
    """Parameters for fetching a bar window."""

    symbol: str
    timeframe: str
    count: int
    mode: str = "live"
    start: datetime | None = None
    end: datetime | None = None


def _record_value(record: Any, field: str) -> Any:
    if isinstance(record, dict):
        return record[field]
    if hasattr(record, field):
        return getattr(record, field)
    try:
        return record[field]
    except Exception as exc:  # pragma: no cover - defensive
        raise KeyError(field) from exc


def _to_utc_from_epoch(seconds: int | float) -> datetime:
    return datetime.fromtimestamp(float(seconds), tz=UTC)


def _normalize_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _normalize_bars(
    records: Sequence[Any],
    *,
    symbol: str,
    timeframe: str,
    source_mode: str,
    quote_state: QuoteState | None = None,
    quality_checker: MarketDataQualityChecker | None = None,
) -> MarketBarSeries:
    bars = [
        MarketBar(
            symbol=symbol,
            timeframe=timeframe,
            timestamp=_to_utc_from_epoch(_record_value(record, "time")),
            open=float(_record_value(record, "open")),
            high=float(_record_value(record, "high")),
            low=float(_record_value(record, "low")),
            close=float(_record_value(record, "close")),
            volume=float(_record_value(record, "tick_volume")),
            spread_points=int(_record_value(record, "spread")),
        )
        for record in records
    ]
    series = MarketBarSeries(
        symbol=symbol,
        timeframe=timeframe,
        bars=bars,
        source_mode=source_mode,
        quote_state=quote_state,
    )
    if quality_checker is not None:
        series.quality_report = quality_checker.check_bar_series(series)
    return series


class MT5RatesFetcher:
    """Fetch OHLCV bars from a local MT5 terminal."""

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
        self.logger = logger or logging.getLogger("xm_bot.market_data.rates")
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
        """Initialize the MT5 Python bridge."""

        mt5 = self._mt5()
        initialized = mt5.initialize(path=self.mt5_path) if self.mt5_path else mt5.initialize()
        if not initialized:
            raise RuntimeError(f"Failed to initialize MT5 for rates: {mt5.last_error()}")
        self._connected = True

    def close(self) -> None:
        """Shutdown the MT5 Python bridge when it was initialized here."""

        if self._connected:
            self._mt5().shutdown()
            self._connected = False

    def fetch(self, request: RatesRequest) -> MarketBarSeries:
        """Fetch and normalize one OHLCV bar window."""

        timeframe = normalize_timeframe(request.timeframe)
        if request.count <= 0:
            raise ValueError("count must be positive.")

        mt5 = self._mt5()
        should_close = False
        if not self._connected:
            self.connect()
            should_close = True

        try:
            timeframe_const = timeframe_to_mt5_constant(mt5, timeframe)
            if request.start is not None and request.end is not None:
                raw_rates = mt5.copy_rates_range(
                    request.symbol,
                    timeframe_const,
                    _normalize_datetime(request.start),
                    _normalize_datetime(request.end),
                )
            else:
                raw_rates = mt5.copy_rates_from_pos(
                    request.symbol,
                    timeframe_const,
                    0,
                    request.count,
                )
            if raw_rates is None:
                raise RuntimeError(f"Failed to fetch MT5 rates: {mt5.last_error()}")
            series = _normalize_bars(
                raw_rates,
                symbol=request.symbol,
                timeframe=timeframe.value,
                source_mode=request.mode,
                quality_checker=self.quality_checker,
            )
            if series.quality_report is not None and series.quality_report.flags:
                self.logger.warning(
                    "Rates anomalies for %s %s: %s",
                    request.symbol,
                    timeframe.value,
                    [flag.code for flag in series.quality_report.flags],
                )
            if not series.bars:
                self.logger.warning("MT5 returned zero bars for %s %s.", request.symbol, timeframe.value)
            return series
        finally:
            if should_close:
                self.close()


class InMemoryRatesFetcher:
    """Fetch normalized bars from preloaded data for paper or backtest mode."""

    def __init__(
        self,
        bars: Iterable[MarketBar],
        *,
        logger: logging.Logger | None = None,
        quality_checker: MarketDataQualityChecker | None = None,
    ) -> None:
        self._bars = list(bars)
        self.logger = logger or logging.getLogger("xm_bot.market_data.in_memory_rates")
        self.quality_checker = quality_checker or MarketDataQualityChecker()

    def fetch(self, request: RatesRequest) -> MarketBarSeries:
        """Return filtered bars from the in-memory source."""

        timeframe = normalize_timeframe(request.timeframe).value
        filtered = [
            bar
            for bar in self._bars
            if bar.symbol == request.symbol and bar.timeframe.upper() == timeframe
        ]
        if request.end is not None:
            filtered = [bar for bar in filtered if bar.timestamp <= _normalize_datetime(request.end)]
        if request.start is not None:
            filtered = [bar for bar in filtered if bar.timestamp >= _normalize_datetime(request.start)]
        filtered = sorted(filtered, key=lambda item: item.timestamp)
        window = filtered[-request.count :]

        series = MarketBarSeries(
            symbol=request.symbol,
            timeframe=timeframe,
            bars=list(window),
            source_mode=request.mode,
        )
        series.quality_report = self.quality_checker.check_bar_series(series)
        if series.quality_report.flags:
            self.logger.warning(
                "In-memory rate anomalies for %s %s: %s",
                request.symbol,
                timeframe,
                [flag.code for flag in series.quality_report.flags],
            )
        if not series.bars:
            self.logger.warning("In-memory source returned zero bars for %s %s.", request.symbol, timeframe)
        return series
