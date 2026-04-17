from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from analysis.profile_runner import ProfileRunner
from common.enums import ImpactLevel
from common.models import NewsEvent
from decision.pretrade_gate import PreTradeGate, PreTradeGateConfig
from news.collector import CollectedHeadline, HeadlineCollector, InMemoryHeadlineSource
from settings.models import NewsSettings


def _settings() -> NewsSettings:
    return NewsSettings(
        enabled=True,
        stale_after_seconds=900,
        block_high_impact_minutes_before=30,
        block_high_impact_minutes_after=30,
        reduce_medium_impact=True,
    )


def _config() -> PreTradeGateConfig:
    return PreTradeGateConfig(
        approved_sources=["rss_primary", "rss_secondary"],
        collector_lookback_minutes=240,
        collector_per_source_limit=20,
        headline_stale_after_minutes=30,
        minimum_relevance_score=0.35,
        symbol_aliases={
            "EURUSD": ["eurusd", "euro", "ecb", "fed", "dollar"],
            "XAUUSD": ["gold", "xau", "bullion", "fed"],
        },
        asset_class_by_symbol={
            "EURUSD": "FX",
            "XAUUSD": "METALS",
        },
        macro_theme_keywords={
            "inflation": ["inflation", "cpi"],
            "rates": ["rate", "fed", "ecb"],
            "labor": ["nfp", "jobs", "payrolls"],
        },
        macro_themes_by_symbol={
            "EURUSD": ["inflation", "rates", "labor"],
            "XAUUSD": ["inflation", "rates"],
        },
    )


def _headline(
    *,
    source: str,
    title: str,
    published_at: datetime,
    headline_id: str,
) -> CollectedHeadline:
    return CollectedHeadline(
        source=source,
        headline_id=headline_id,
        title=title,
        published_at=published_at,
    )


def test_pretrade_gate_reviews_stale_headlines() -> None:
    as_of = datetime(2026, 1, 9, 13, 0, tzinfo=UTC)
    collector = HeadlineCollector(
        sources=[
            InMemoryHeadlineSource(
                "rss_primary",
                [
                    _headline(
                        source="rss_primary",
                        headline_id="old-1",
                        title="ECB inflation outlook keeps euro traders on watch",
                        published_at=as_of - timedelta(minutes=120),
                    )
                ],
            )
        ],
        approved_sources=["rss_primary"],
    )
    gate = PreTradeGate(_settings(), config=_config(), collector=collector)

    decision = gate.evaluate(
        as_of=as_of,
        symbol="EURUSD",
        events=[],
        context_timestamp=as_of,
    )

    assert decision.decision_gate == "REVIEW"
    assert "STALE_HEADLINES" in decision.reasons
    assert decision.source_count == 1


def test_pretrade_gate_reviews_conflicting_headlines() -> None:
    as_of = datetime(2026, 1, 9, 13, 0, tzinfo=UTC)
    collector = HeadlineCollector(
        sources=[
            InMemoryHeadlineSource(
                "rss_primary",
                [
                        _headline(
                            source="rss_primary",
                            headline_id="pos-1",
                            title="Fed guidance boosts euro as inflation cools",
                            published_at=as_of - timedelta(minutes=5),
                        )
                    ],
                ),
            InMemoryHeadlineSource(
                "rss_secondary",
                [
                    _headline(
                        source="rss_secondary",
                        headline_id="neg-1",
                        title="ECB miss and weak jobs data drag euro lower",
                        published_at=as_of - timedelta(minutes=4),
                    )
                ],
            ),
        ],
        approved_sources=["rss_primary", "rss_secondary"],
    )
    gate = PreTradeGate(_settings(), config=_config(), collector=collector)

    decision = gate.evaluate(
        as_of=as_of,
        symbol="EURUSD",
        events=[],
        context_timestamp=as_of,
    )

    assert decision.decision_gate == "REVIEW"
    assert "CONFLICTING_HEADLINES" in decision.reasons
    assert decision.source_count == 2


def test_pretrade_gate_blocks_active_high_impact_event_window() -> None:
    as_of = datetime(2026, 1, 9, 13, 20, tzinfo=UTC)
    gate = PreTradeGate(_settings(), config=_config())

    decision = gate.evaluate(
        as_of=as_of,
        symbol="EURUSD",
        events=[
            NewsEvent(
                timestamp=datetime(2026, 1, 9, 13, 30, tzinfo=UTC),
                title="US Nonfarm Payrolls",
                impact=ImpactLevel.HIGH,
                symbols=["EURUSD"],
            )
        ],
        context_timestamp=as_of,
    )

    assert decision.decision_gate == "BLOCK"
    assert decision.impact_level == ImpactLevel.HIGH
    assert "EVENT_WINDOW_HIGH_IMPACT" in decision.reasons


def test_pretrade_gate_allows_unknown_symbol_when_news_is_irrelevant() -> None:
    as_of = datetime(2026, 1, 9, 13, 0, tzinfo=UTC)
    collector = HeadlineCollector(
        sources=[
            InMemoryHeadlineSource(
                "rss_primary",
                [
                    _headline(
                        source="rss_primary",
                        headline_id="eur-1",
                        title="ECB inflation outlook keeps euro in focus",
                        published_at=as_of - timedelta(minutes=10),
                    )
                ],
            )
        ],
        approved_sources=["rss_primary"],
    )
    gate = PreTradeGate(_settings(), config=_config(), collector=collector)

    decision = gate.evaluate(
        as_of=as_of,
        symbol="USDNOK",
        events=[],
        context_timestamp=as_of,
    )

    assert decision.decision_gate == "ALLOW"
    assert decision.source_count == 0
    assert "NO_RELEVANT_HEADLINES" in decision.reasons


def test_pretrade_gate_allows_empty_news_fallback() -> None:
    as_of = datetime(2026, 1, 9, 13, 0, tzinfo=UTC)
    gate = PreTradeGate(_settings(), config=_config())

    decision = gate.evaluate(
        as_of=as_of,
        symbol="EURUSD",
        events=[],
        context_timestamp=as_of,
    )

    assert decision.decision_gate == "ALLOW"
    assert decision.source_count == 0
    assert "EMPTY_NEWS_FALLBACK" in decision.reasons


def test_pretrade_gate_uses_collection_timestamp_for_healthy_empty_sources() -> None:
    as_of = datetime(2026, 1, 9, 13, 0, tzinfo=UTC)
    collector = HeadlineCollector(
        sources=[InMemoryHeadlineSource("rss_primary", [])],
        approved_sources=["rss_primary"],
    )
    gate = PreTradeGate(_settings(), config=_config(), collector=collector)

    decision = gate.evaluate(
        as_of=as_of,
        symbol="EURUSD",
        events=[],
        context_timestamp=None,
    )

    assert decision.decision_gate == "ALLOW"
    assert "MISSING_CONTEXT_TIMESTAMP" not in decision.reasons
    assert "EMPTY_NEWS_FALLBACK" in decision.reasons


def test_pretrade_gate_emits_analysis_chain_when_context_timestamp_is_missing() -> None:
    as_of = datetime(2026, 1, 9, 13, 0, tzinfo=UTC)
    repo_root = Path(__file__).resolve().parents[1]
    gate = PreTradeGate(
        _settings(),
        config=_config(),
        profile_runner=ProfileRunner.from_yaml(repo_root / "config" / "analysis-profiles.yaml"),
    )

    decision = gate.evaluate(
        as_of=as_of,
        symbol="EURUSD",
        events=[],
        context_timestamp=None,
        analysis_context={
            "timeframe": "M5",
            "market_data": {"spread_points": 12, "quote_age_seconds": 0, "terminal_connected": True},
            "operational_state": {"session_allowed": True, "session_reason": "allowed"},
            "anomaly_signals": [],
            "log_lines": [],
        },
    )

    assert decision.decision_gate == "REVIEW"
    assert "MISSING_CONTEXT_TIMESTAMP" in decision.reasons
    assert decision.analysis_chain is not None
    assert decision.analysis_chain.decision_gate.value == "REVIEW"
