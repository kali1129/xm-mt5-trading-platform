from __future__ import annotations

from datetime import UTC, datetime

from common.enums import GateState
from news.collector import HeadlineCollector, InMemoryHeadlineSource
from news.gate import CollectorNewsProvider, NewsGate
from settings.models import NewsSettings
from tests.factories import make_high_impact_event


def test_news_gate_blocks_high_impact_event() -> None:
    gate = NewsGate(
        NewsSettings(
            enabled=True,
            stale_after_seconds=900,
            block_high_impact_minutes_before=30,
            block_high_impact_minutes_after=30,
            reduce_medium_impact=True,
        )
    )
    as_of = datetime(2024, 1, 2, 10, 0, tzinfo=UTC)
    decision = gate.evaluate(
        as_of=as_of,
        symbol="EURUSD",
        events=[make_high_impact_event()],
        context_timestamp=as_of,
    )

    assert decision.state == GateState.BLOCK_NEW_ENTRIES


def test_news_gate_reviews_stale_context_timestamp() -> None:
    gate = NewsGate(
        NewsSettings(
            enabled=True,
            stale_after_seconds=60,
            block_high_impact_minutes_before=30,
            block_high_impact_minutes_after=30,
            reduce_medium_impact=True,
        )
    )
    as_of = datetime(2024, 1, 2, 10, 5, tzinfo=UTC)
    stale_context = datetime(2024, 1, 2, 10, 0, tzinfo=UTC)

    decision = gate.evaluate(
        as_of=as_of,
        symbol="EURUSD",
        events=[],
        context_timestamp=stale_context,
    )

    assert decision.state == GateState.REVIEW_REQUIRED
    assert "CONTEXT_TIMESTAMP_STALE" in decision.reason


def test_news_gate_returns_bounded_legacy_mapping() -> None:
    gate = NewsGate(
        NewsSettings(
            enabled=True,
            stale_after_seconds=900,
            block_high_impact_minutes_before=30,
            block_high_impact_minutes_after=30,
            reduce_medium_impact=True,
        )
    )
    as_of = datetime(2024, 1, 2, 10, 0, tzinfo=UTC)

    decision = gate.evaluate(
        as_of=as_of,
        symbol="EURUSD",
        events=[],
        context_timestamp=as_of,
    )

    assert decision.state in {
        GateState.ALLOW,
        GateState.REDUCE_SIZE,
        GateState.BLOCK_NEW_ENTRIES,
        GateState.REVIEW_REQUIRED,
    }


def test_collector_news_provider_uses_collection_timestamp_when_sources_are_healthy_but_empty() -> None:
    as_of = datetime(2024, 1, 2, 10, 0, tzinfo=UTC)
    collector = HeadlineCollector(
        sources=[InMemoryHeadlineSource("rss_primary", [])],
        approved_sources=["rss_primary"],
    )
    provider = CollectorNewsProvider(
        collector,
        lookback_minutes=180,
        per_source_limit=20,
    )

    context_timestamp = provider.context_timestamp_for_symbol("EURUSD", as_of=as_of)

    assert context_timestamp == collector.last_collection_status.collected_at
