"""News and context gating."""

from __future__ import annotations


__all__ = [
    "CalendarEvent",
    "CollectedHeadline",
    "EventCalendar",
    "HeadlineCollector",
    "HeadlineNormalizer",
    "InMemoryHeadlineSource",
    "NewsGate",
    "NormalizedHeadline",
    "RankedHeadline",
    "RelevanceRanker",
    "SentimentGuard",
    "SentimentGuardResult",
    "StaticNewsProvider",
]


def __getattr__(name: str) -> object:
    if name in {"CollectedHeadline", "HeadlineCollector", "InMemoryHeadlineSource"}:
        from news.collector import CollectedHeadline, HeadlineCollector, InMemoryHeadlineSource

        return {
            "CollectedHeadline": CollectedHeadline,
            "HeadlineCollector": HeadlineCollector,
            "InMemoryHeadlineSource": InMemoryHeadlineSource,
        }[name]
    if name in {"CalendarEvent", "EventCalendar"}:
        from news.event_calendar import CalendarEvent, EventCalendar

        return {"CalendarEvent": CalendarEvent, "EventCalendar": EventCalendar}[name]
    if name in {"HeadlineNormalizer", "NormalizedHeadline"}:
        from news.headline_normalizer import HeadlineNormalizer, NormalizedHeadline

        return {"HeadlineNormalizer": HeadlineNormalizer, "NormalizedHeadline": NormalizedHeadline}[name]
    if name in {"RankedHeadline", "RelevanceRanker"}:
        from news.relevance_ranker import RankedHeadline, RelevanceRanker

        return {"RankedHeadline": RankedHeadline, "RelevanceRanker": RelevanceRanker}[name]
    if name in {"SentimentGuard", "SentimentGuardResult"}:
        from news.sentiment_guard import SentimentGuard, SentimentGuardResult

        return {"SentimentGuard": SentimentGuard, "SentimentGuardResult": SentimentGuardResult}[name]
    if name in {"NewsGate", "StaticNewsProvider"}:
        from news.gate import NewsGate, StaticNewsProvider

        return {"NewsGate": NewsGate, "StaticNewsProvider": StaticNewsProvider}[name]
    raise AttributeError(name)
