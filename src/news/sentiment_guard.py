"""Sentiment and conflict checks for relevant headline sets."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from common.enums import ImpactLevel
from news.relevance_ranker import RankedHeadline


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class SentimentGuardResult:
    """Conflict, freshness, and impact summary for one symbol."""

    source_count: int
    fresh_headlines: tuple[RankedHeadline, ...]
    stale_headlines: tuple[RankedHeadline, ...]
    conflicting: bool
    sentiment_state: str
    highest_impact: ImpactLevel
    reasons: tuple[str, ...] = ()
    confidence_info: dict[str, object] = field(default_factory=dict)

    @property
    def stale_only(self) -> bool:
        return not self.fresh_headlines and bool(self.stale_headlines)


class SentimentGuard:
    """Detects stale or conflicting headline sets before trading."""

    def evaluate(
        self,
        *,
        headlines: list[RankedHeadline],
        as_of: datetime,
        stale_after_minutes: int,
    ) -> SentimentGuardResult:
        reference = _ensure_utc(as_of)
        fresh: list[RankedHeadline] = []
        stale: list[RankedHeadline] = []
        source_names: set[str] = set()
        sentiment_labels: set[str] = set()
        highest_impact = ImpactLevel.LOW

        for ranked in headlines:
            source_names.add(ranked.headline.source)
            if ranked.headline.is_stale(as_of=reference, stale_after_minutes=stale_after_minutes):
                stale.append(ranked)
                continue
            fresh.append(ranked)
            if ranked.headline.sentiment_label in {"positive", "negative"}:
                sentiment_labels.add(ranked.headline.sentiment_label)
            if ranked.headline.impact_level == ImpactLevel.HIGH:
                highest_impact = ImpactLevel.HIGH
            elif ranked.headline.impact_level == ImpactLevel.MEDIUM and highest_impact != ImpactLevel.HIGH:
                highest_impact = ImpactLevel.MEDIUM

        conflicting = len(sentiment_labels) > 1
        reasons: list[str] = []
        if stale and not fresh:
            reasons.append("STALE_HEADLINES")
        if conflicting:
            reasons.append("CONFLICTING_HEADLINES")
        if not headlines:
            reasons.append("NO_RELEVANT_HEADLINES")

        sentiment_state = "neutral"
        if conflicting:
            sentiment_state = "conflicting"
        elif "positive" in sentiment_labels:
            sentiment_state = "positive"
        elif "negative" in sentiment_labels:
            sentiment_state = "negative"
        elif stale and not fresh:
            sentiment_state = "stale"

        confidence = {
            "fresh_count": len(fresh),
            "stale_count": len(stale),
            "source_count": len(source_names),
            "conflicting": conflicting,
        }
        return SentimentGuardResult(
            source_count=len(source_names),
            fresh_headlines=tuple(fresh),
            stale_headlines=tuple(stale),
            conflicting=conflicting,
            sentiment_state=sentiment_state,
            highest_impact=highest_impact,
            reasons=tuple(reasons),
            confidence_info=confidence,
        )
