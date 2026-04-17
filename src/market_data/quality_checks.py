"""Reusable market-data validation helpers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import logging
import re

from common.models import (
    DataQualityFlag,
    MarketBarSeries,
    MarketDataQualityReport,
    QuoteState,
)
from common.timeframes import normalize_timeframe, timeframe_to_timedelta

_SYMBOL_PATTERN = re.compile(r"^[A-Z0-9._-]{3,32}$")


@dataclass(slots=True)
class QualityThresholds:
    """Thresholds used by the quality checker."""

    stale_after_seconds: int = 30
    max_spread_points: float | None = None
    allow_zero_volume: bool = False


class MarketDataQualityChecker:
    """Checks market data integrity and emits structured quality flags."""

    def __init__(
        self,
        thresholds: QualityThresholds | None = None,
        *,
        logger: logging.Logger | None = None,
    ) -> None:
        self.thresholds = thresholds or QualityThresholds()
        self.logger = logger or logging.getLogger("xm_bot.market_data.quality")

    def _flag(
        self,
        report: MarketDataQualityReport,
        *,
        code: str,
        severity: str,
        message: str,
        affected_timestamps: list[datetime] | None = None,
        metadata: dict[str, object] | None = None,
    ) -> None:
        report.add_flag(
            DataQualityFlag(
                code=code,
                severity=severity,
                message=message,
                affected_timestamps=list(affected_timestamps or []),
                metadata=dict(metadata or {}),
            )
        )
        log = self.logger.error if severity.lower() == "error" else self.logger.warning
        log("%s: %s", code, message)

    def validate_symbol(self, symbol: str) -> MarketDataQualityReport:
        """Validate symbol formatting."""

        report = MarketDataQualityReport(
            symbol=symbol,
            timeframe=None,
            generated_at=datetime.now(UTC),
        )
        if not symbol or not _SYMBOL_PATTERN.fullmatch(symbol.upper()):
            self._flag(
                report,
                code="INVALID_SYMBOL",
                severity="error",
                message=f"Symbol '{symbol}' is not valid for the market-data pipeline.",
            )
        return report

    def validate_timeframe(self, timeframe: str) -> MarketDataQualityReport:
        """Validate timeframe strings."""

        report = MarketDataQualityReport(
            symbol="",
            timeframe=timeframe,
            generated_at=datetime.now(UTC),
        )
        try:
            normalize_timeframe(timeframe)
        except ValueError:
            self._flag(
                report,
                code="INVALID_TIMEFRAME",
                severity="error",
                message=f"Timeframe '{timeframe}' is not supported.",
            )
        return report

    def check_bar_series(
        self,
        series: MarketBarSeries,
        *,
        as_of: datetime | None = None,
    ) -> MarketDataQualityReport:
        """Check ordered bars for gaps, duplicates, stale state, and spread anomalies."""

        report = MarketDataQualityReport(
            symbol=series.symbol,
            timeframe=series.timeframe,
            generated_at=datetime.now(UTC),
        )
        report.extend(self.validate_symbol(series.symbol))
        report.extend(self.validate_timeframe(series.timeframe))
        if report.has_errors:
            return report

        if not series.bars:
            self._flag(
                report,
                code="EMPTY_SERIES",
                severity="error",
                message="Bar series is empty.",
            )
            return report

        expected_delta = timeframe_to_timedelta(series.timeframe)
        seen: set[datetime] = set()
        previous_timestamp: datetime | None = None

        for bar in series.bars:
            if bar.timestamp in seen:
                self._flag(
                    report,
                    code="DUPLICATE_BAR",
                    severity="error",
                    message=f"Duplicate bar at {bar.timestamp.isoformat()}.",
                    affected_timestamps=[bar.timestamp],
                )
            seen.add(bar.timestamp)

            if previous_timestamp is not None:
                if bar.timestamp < previous_timestamp:
                    self._flag(
                        report,
                        code="OUT_OF_ORDER_TIMESTAMPS",
                        severity="error",
                        message="Bar timestamps are out of order.",
                        affected_timestamps=[previous_timestamp, bar.timestamp],
                    )
                elif bar.timestamp - previous_timestamp > expected_delta:
                    missing = int((bar.timestamp - previous_timestamp) / expected_delta) - 1
                    if missing > 0:
                        self._flag(
                            report,
                            code="MISSING_BARS",
                            severity="warning",
                            message=(
                                f"Detected {missing} missing bar(s) between "
                                f"{previous_timestamp.isoformat()} and {bar.timestamp.isoformat()}."
                            ),
                            affected_timestamps=[previous_timestamp, bar.timestamp],
                            metadata={"missing_bars": missing},
                        )

            if not self.thresholds.allow_zero_volume and bar.volume <= 0:
                self._flag(
                    report,
                    code="ZERO_VOLUME_ANOMALY",
                    severity="warning",
                    message=f"Bar at {bar.timestamp.isoformat()} has non-positive volume.",
                    affected_timestamps=[bar.timestamp],
                )

            if (
                self.thresholds.max_spread_points is not None
                and bar.spread_points > self.thresholds.max_spread_points
            ):
                self._flag(
                    report,
                    code="SPREAD_OUTLIER",
                    severity="warning",
                    message=(
                        f"Bar spread {bar.spread_points} exceeds "
                        f"threshold {self.thresholds.max_spread_points}."
                    ),
                    affected_timestamps=[bar.timestamp],
                    metadata={"spread_points": bar.spread_points},
                )

            previous_timestamp = bar.timestamp

        reference = as_of.astimezone(UTC) if as_of is not None else datetime.now(UTC)
        latest_bar = series.latest
        if latest_bar is not None and (reference - latest_bar.timestamp).total_seconds() > self.thresholds.stale_after_seconds:
            self._flag(
                report,
                code="STALE_MARKET_STATE",
                severity="warning",
                message=(
                    f"Latest bar is stale by more than {self.thresholds.stale_after_seconds} seconds."
                ),
                affected_timestamps=[latest_bar.timestamp],
            )

        return report

    def check_quote(
        self,
        quote: QuoteState,
        *,
        as_of: datetime | None = None,
    ) -> MarketDataQualityReport:
        """Check quote freshness, spread, and symbol formatting."""

        report = MarketDataQualityReport(
            symbol=quote.symbol,
            timeframe=None,
            generated_at=datetime.now(UTC),
        )
        report.extend(self.validate_symbol(quote.symbol))

        reference = as_of.astimezone(UTC) if as_of is not None else datetime.now(UTC)
        if (reference - quote.timestamp).total_seconds() > self.thresholds.stale_after_seconds:
            self._flag(
                report,
                code="STALE_MARKET_STATE",
                severity="warning",
                message=(
                    f"Quote is older than {self.thresholds.stale_after_seconds} seconds."
                ),
                affected_timestamps=[quote.timestamp],
            )

        if (
            self.thresholds.max_spread_points is not None
            and quote.spread_points > self.thresholds.max_spread_points
        ):
            self._flag(
                report,
                code="SPREAD_OUTLIER",
                severity="warning",
                message=(
                    f"Quote spread {quote.spread_points} exceeds "
                    f"threshold {self.thresholds.max_spread_points}."
                ),
                affected_timestamps=[quote.timestamp],
                metadata={"spread_points": quote.spread_points},
            )

        if quote.bid <= 0 or quote.ask <= 0 or quote.ask < quote.bid:
            self._flag(
                report,
                code="INVALID_QUOTE",
                severity="error",
                message="Quote bid/ask values are invalid.",
                affected_timestamps=[quote.timestamp],
            )

        return report
