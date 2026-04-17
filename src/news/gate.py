"""Compatibility wrapper around the bounded pre-trade news gate."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Iterable

from common.clock import utc_now
from common.models import NewsEvent, NewsGateDecision
from decision.pretrade_gate import PreTradeGate
from monitoring.news_audit_log import NewsAuditLogger
from news.collector import CollectedHeadline, HeadlineCollector, InMemoryHeadlineSource
from settings.models import NewsSettings


class StaticNewsProvider:
    """Simple in-memory provider used by demo, tests, and backtests."""

    def __init__(
        self,
        events: Iterable[NewsEvent] | None = None,
        headlines: Iterable[CollectedHeadline] | None = None,
    ) -> None:
        self._events = list(events or [])
        self._headlines = list(headlines or [])

    def events_for_symbol(self, symbol: str, *, as_of: datetime | None = None) -> list[NewsEvent]:
        del as_of
        normalized_symbol = symbol.upper()
        return [
            event
            for event in self._events
            if not event.symbols or normalized_symbol in [item.upper() for item in event.symbols]
        ]

    def headlines_for_symbol(self, symbol: str, *, as_of: datetime | None = None) -> list[CollectedHeadline]:
        del as_of
        if not symbol:
            return list(self._headlines)
        normalized_symbol = symbol.upper()
        return [
            headline
            for headline in self._headlines
            if normalized_symbol in [str(item).upper() for item in headline.metadata.get("symbols", [])]
            or not headline.metadata.get("symbols")
        ]

    def context_timestamp_for_symbol(
        self,
        symbol: str,
        *,
        as_of: datetime | None = None,
    ) -> datetime | None:
        headlines = self.headlines_for_symbol(symbol, as_of=as_of)
        if not headlines:
            status = self.collector.last_collection_status
            if status.total_sources > 0 and status.available:
                return status.collected_at
            return None
        return max(headline.published_at for headline in headlines)


class CollectorNewsProvider:
    """Collector-backed provider used by the runtime coordinator path."""

    def __init__(
        self,
        collector: HeadlineCollector,
        *,
        lookback_minutes: int,
        per_source_limit: int,
        events: Iterable[NewsEvent] | None = None,
    ) -> None:
        self.collector = collector
        self.lookback_minutes = lookback_minutes
        self.per_source_limit = per_source_limit
        self._events = list(events or [])

    def events_for_symbol(self, symbol: str, *, as_of: datetime | None = None) -> list[NewsEvent]:
        del as_of
        normalized_symbol = symbol.upper()
        return [
            event
            for event in self._events
            if not event.symbols or normalized_symbol in [item.upper() for item in event.symbols]
        ]

    def headlines_for_symbol(self, symbol: str, *, as_of: datetime | None = None) -> list[CollectedHeadline]:
        del symbol
        reference = as_of or utc_now()
        return self.collector.collect_recent(
            as_of=reference,
            lookback_minutes=self.lookback_minutes,
            per_source_limit=self.per_source_limit,
        )

    def context_timestamp_for_symbol(
        self,
        symbol: str,
        *,
        as_of: datetime | None = None,
    ) -> datetime | None:
        headlines = self.headlines_for_symbol(symbol, as_of=as_of)
        if not headlines:
            status = self.collector.last_collection_status
            if status.total_sources > 0 and status.available:
                return status.collected_at
            return None
        return max(headline.published_at for headline in headlines)


class NewsGate:
    """Compatibility wrapper that returns the legacy NewsGateDecision contract."""

    def __init__(
        self,
        settings: NewsSettings,
        *,
        config_path: Path | None = None,
        collector: HeadlineCollector | None = None,
        audit_logger: NewsAuditLogger | None = None,
    ) -> None:
        self.settings = settings
        self.pretrade_gate = PreTradeGate.from_yaml(
            settings,
            config_path=config_path,
            collector=collector,
            audit_logger=audit_logger,
        )
        self.last_bounded_decision = None

    @property
    def collector(self) -> HeadlineCollector:
        return self.pretrade_gate.collector

    @property
    def config(self):
        return self.pretrade_gate.config

    @classmethod
    def with_static_provider(
        cls,
        settings: NewsSettings,
        provider: StaticNewsProvider,
        *,
        config_path: Path | None = None,
        audit_logger: NewsAuditLogger | None = None,
    ) -> "NewsGate":
        collector = HeadlineCollector(
            sources=[InMemoryHeadlineSource("static_provider", provider.headlines_for_symbol(""))],
        )
        return cls(settings, config_path=config_path, collector=collector, audit_logger=audit_logger)

    def evaluate(
        self,
        as_of: datetime,
        symbol: str,
        events: list[NewsEvent],
        context_timestamp: datetime | None,
        headlines: list[CollectedHeadline] | None = None,
        analysis_context: dict[str, object] | None = None,
    ) -> NewsGateDecision:
        bounded = self.pretrade_gate.evaluate(
            as_of=as_of,
            symbol=symbol,
            events=events,
            context_timestamp=context_timestamp,
            headlines=headlines,
            analysis_context=analysis_context,
        )
        self.last_bounded_decision = bounded
        return bounded.to_news_gate_decision()
