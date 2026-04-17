"""Reusable feature engineering pipeline for deterministic MT5 systems.

Example:
    ```python
    from features.feature_pipeline import FeaturePipeline
    from strategies.ema_rsi_trend import EMARSITrendStrategy

    pipeline = FeaturePipeline(fast_period=5, slow_period=20)
    snapshot = pipeline.build_snapshot(bars)
    strategy = EMARSITrendStrategy()
    decision = strategy.evaluate(snapshot)
    signal = strategy.generate(snapshot, trace_id="example-1")
    ```
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
import math
from typing import Iterable, Sequence

from common.models import FeatureSnapshot, MarketBar, MarketBarSeries, QuoteState
from features.indicators import MISSING_VALUE, atr, rsi
from features.session_features import session_features
from features.trend import trend_features
from features.volatility import (
    breakout_range_features,
    candle_structure_features,
    rolling_volatility,
)


SCHEMA_NAME = "mt5_feature_snapshot"
SCHEMA_VERSION = "1.0.0"


@dataclass(frozen=True, slots=True)
class FeatureSchemaSnapshot:
    """Describes the feature schema emitted by the pipeline."""

    schema_name: str
    schema_version: str
    required_features: tuple[str, ...]
    optional_features: tuple[str, ...]
    labels: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FeatureValidationIssue:
    """One validation finding for a feature snapshot."""

    feature_name: str
    severity: str
    message: str


@dataclass(slots=True)
class FeatureValidationResult:
    """Validation result for one feature snapshot."""

    issues: list[FeatureValidationIssue] = field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        return not any(issue.severity == "error" for issue in self.issues)

    def add(self, feature_name: str, severity: str, message: str) -> None:
        self.issues.append(
            FeatureValidationIssue(
                feature_name=feature_name,
                severity=severity,
                message=message,
            )
        )


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _coerce_bars(bars: Sequence[MarketBar] | MarketBarSeries) -> tuple[list[MarketBar], QuoteState | None]:
    if isinstance(bars, MarketBarSeries):
        return list(bars.bars), bars.quote_state
    return list(bars), None


class FeaturePipeline:
    """Feature engineering pipeline for deterministic bar-based systems."""

    def __init__(
        self,
        fast_period: int = 5,
        slow_period: int = 20,
        *,
        rsi_period: int = 14,
        atr_period: int = 14,
        volatility_period: int = 20,
        breakout_lookback: int = 20,
        spread_period: int = 20,
        momentum_lookback: int = 5,
    ) -> None:
        self.fast_period = fast_period
        self.slow_period = slow_period
        self.rsi_period = rsi_period
        self.atr_period = atr_period
        self.volatility_period = volatility_period
        self.breakout_lookback = breakout_lookback
        self.spread_period = spread_period
        self.momentum_lookback = momentum_lookback
        self.minimum_history = max(
            slow_period,
            rsi_period + 1,
            atr_period,
            volatility_period + 1,
            breakout_lookback,
            spread_period,
            momentum_lookback + 1,
        )

    def schema_snapshot(self) -> FeatureSchemaSnapshot:
        """Return the current feature schema definition."""

        return FeatureSchemaSnapshot(
            schema_name=SCHEMA_NAME,
            schema_version=SCHEMA_VERSION,
            required_features=(
                "fast_sma",
                "slow_sma",
                "fast_ema",
                "slow_ema",
                "trend_gap",
                "ema_gap",
                "rsi",
                "atr",
                "rolling_volatility",
                "breakout_range",
                "spread_points",
                "candle_body",
                "return_1",
            ),
            optional_features=(
                "atr_pct",
                "rolling_mean_spread",
                "rolling_max_spread",
                "spread_zscore",
                "breakout_position",
                f"return_{self.momentum_lookback}",
                "momentum_acceleration",
                "quote_bid",
                "quote_ask",
                "quote_mid",
                "quote_age_seconds",
            ),
            labels=("session",),
        )

    def _spread_features(self, bars: Sequence[MarketBar]) -> dict[str, float]:
        spreads = [float(bar.spread_points) for bar in bars]
        window = spreads[-self.spread_period :]
        if not window:
            return {
                "spread_points": MISSING_VALUE,
                "rolling_mean_spread": MISSING_VALUE,
                "rolling_max_spread": MISSING_VALUE,
                "spread_zscore": MISSING_VALUE,
            }
        mean_spread = sum(window) / len(window)
        variance = sum((value - mean_spread) ** 2 for value in window) / len(window)
        std_spread = math.sqrt(variance)
        current = window[-1]
        spread_zscore = 0.0 if std_spread == 0.0 else (current - mean_spread) / std_spread
        return {
            "spread_points": current,
            "rolling_mean_spread": mean_spread,
            "rolling_max_spread": max(window),
            "spread_zscore": spread_zscore,
        }

    def _quote_features(self, quote: QuoteState | None) -> dict[str, float]:
        if quote is None:
            return {
                "quote_bid": MISSING_VALUE,
                "quote_ask": MISSING_VALUE,
                "quote_mid": MISSING_VALUE,
                "quote_age_seconds": MISSING_VALUE,
                "quote_spread_points": MISSING_VALUE,
            }
        return {
            "quote_bid": quote.bid,
            "quote_ask": quote.ask,
            "quote_mid": quote.mid,
            "quote_age_seconds": float(quote.quote_age_seconds or 0),
            "quote_spread_points": float(quote.spread_points),
        }

    def _build_values(self, bars: Sequence[MarketBar], quote: QuoteState | None) -> tuple[dict[str, float], dict[str, str]]:
        closes = [bar.close for bar in bars]
        last_bar = bars[-1]

        values: dict[str, float] = {}
        values.update(
            trend_features(
                bars,
                fast_period=self.fast_period,
                slow_period=self.slow_period,
                momentum_lookback=self.momentum_lookback,
            )
        )
        values["rsi"] = rsi(closes, self.rsi_period)
        values["atr"] = atr(bars, self.atr_period)
        values["atr_pct"] = values["atr"] / last_bar.close if math.isfinite(values["atr"]) and last_bar.close != 0.0 else MISSING_VALUE
        values["rolling_volatility"] = rolling_volatility(closes, self.volatility_period)
        values.update(breakout_range_features(bars, self.breakout_lookback))
        values.update(self._spread_features(bars))
        values.update(candle_structure_features(last_bar))
        values.update(self._quote_features(quote))

        session = session_features(last_bar.timestamp)
        values.update(session.values)
        labels = {"session": session.label}
        values["close"] = last_bar.close
        values["open"] = last_bar.open
        values["high"] = last_bar.high
        values["low"] = last_bar.low
        values["volume"] = last_bar.volume
        return values, labels

    def validate_snapshot(self, snapshot: FeatureSnapshot) -> FeatureValidationResult:
        """Validate finite required features and schema metadata."""

        schema = self.schema_snapshot()
        result = FeatureValidationResult()
        if snapshot.schema_name != schema.schema_name:
            result.add("schema_name", "error", "Snapshot schema name does not match pipeline schema.")
        if snapshot.schema_version != schema.schema_version:
            result.add(
                "schema_version",
                "error",
                "Snapshot schema version does not match pipeline schema.",
            )

        for feature_name in schema.required_features:
            value = snapshot.values.get(feature_name, MISSING_VALUE)
            if not math.isfinite(value):
                result.add(
                    feature_name,
                    "error",
                    f"Required feature '{feature_name}' is missing or non-finite.",
                )
        return result

    def build_snapshot(
        self,
        bars: Sequence[MarketBar] | MarketBarSeries,
        *,
        quote_state: QuoteState | None = None,
        timestamp: datetime | None = None,
    ) -> FeatureSnapshot:
        """Build one latest feature snapshot from trailing bars only."""

        bar_list, series_quote = _coerce_bars(bars)
        effective_quote = quote_state or series_quote
        if len(bar_list) < self.minimum_history:
            raise ValueError(
                f"Need at least {self.minimum_history} bars, received {len(bar_list)}."
            )
        values, labels = self._build_values(bar_list, effective_quote)
        snapshot = FeatureSnapshot(
            symbol=bar_list[-1].symbol,
            timestamp=_ensure_utc(timestamp or bar_list[-1].timestamp),
            values=values,
            is_fresh=True,
            schema_name=SCHEMA_NAME,
            schema_version=SCHEMA_VERSION,
            labels=labels,
        )
        validation = self.validate_snapshot(snapshot)
        snapshot.validation_flags = [issue.feature_name for issue in validation.issues]
        snapshot.is_fresh = validation.is_valid
        return snapshot

    def build_snapshots(
        self,
        bars: Sequence[MarketBar] | MarketBarSeries,
        *,
        quote_state: QuoteState | None = None,
    ) -> list[FeatureSnapshot]:
        """Build one snapshot per trailing window without look-ahead bias."""

        bar_list, series_quote = _coerce_bars(bars)
        effective_quote = quote_state or series_quote
        snapshots: list[FeatureSnapshot] = []
        full_length = len(bar_list)
        for index in range(self.minimum_history, full_length + 1):
            window = bar_list[:index]
            window_quote = effective_quote if index == full_length else None
            snapshots.append(self.build_snapshot(window, quote_state=window_quote))
        return snapshots

    def build_records(
        self,
        bars: Sequence[MarketBar] | MarketBarSeries,
        *,
        quote_state: QuoteState | None = None,
    ) -> list[dict[str, object]]:
        """Build flat records suitable for DataFrames or CSV export."""

        return [snapshot.to_record() for snapshot in self.build_snapshots(bars, quote_state=quote_state)]

    def build_frame(
        self,
        bars: Sequence[MarketBar] | MarketBarSeries,
        *,
        quote_state: QuoteState | None = None,
    ) -> object:
        """Build a pandas DataFrame when pandas is available."""

        try:
            import pandas as pd
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise RuntimeError("pandas is not installed; use build_records() instead.") from exc
        return pd.DataFrame(self.build_records(bars, quote_state=quote_state))
