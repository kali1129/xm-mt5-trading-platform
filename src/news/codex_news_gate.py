"""Bounded Codex-style assessment for news gating.

This module never places trades. It only returns deterministic context for
pre-trade filtering.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from common.enums import ImpactLevel
from news.event_calendar import EventWindow
from news.sentiment_guard import SentimentGuardResult


@dataclass(frozen=True, slots=True)
class CodexGateAssessment:
    """Bounded context summary emitted before risk evaluation."""

    decision_gate: str
    impact_level: ImpactLevel
    reasons: tuple[str, ...]
    confidence_info: dict[str, object] = field(default_factory=dict)


class CodexNewsGate:
    """Deterministic analyst that summarizes news risk without executing trades."""

    def assess(
        self,
        *,
        symbol: str,
        active_windows: list[EventWindow],
        sentiment: SentimentGuardResult,
    ) -> CodexGateAssessment:
        del symbol
        reasons: list[str] = []
        impact_level = sentiment.highest_impact

        active_high_event = any(
            window.active and window.event.impact_level == ImpactLevel.HIGH
            for window in active_windows
        )
        active_medium_event = any(
            window.active and window.event.impact_level == ImpactLevel.MEDIUM
            for window in active_windows
        )
        if active_high_event:
            impact_level = ImpactLevel.HIGH
            reasons.append("EVENT_WINDOW_HIGH_IMPACT")
            return CodexGateAssessment(
                decision_gate="BLOCK",
                impact_level=impact_level,
                reasons=tuple(reasons),
                confidence_info={
                    "score": 0.95,
                    "source": "deterministic_news_gate",
                    "notes": ["Active high-impact event window."],
                },
            )

        if sentiment.stale_only:
            reasons.extend(sentiment.reasons or ("STALE_HEADLINES",))
            return CodexGateAssessment(
                decision_gate="REVIEW",
                impact_level=impact_level,
                reasons=tuple(reasons),
                confidence_info={
                    "score": 0.35,
                    "source": "deterministic_news_gate",
                    "notes": ["Only stale relevant headlines were available."],
                },
            )

        if sentiment.conflicting:
            reasons.extend(sentiment.reasons or ("CONFLICTING_HEADLINES",))
            impact = ImpactLevel.HIGH if impact_level == ImpactLevel.HIGH else ImpactLevel.MEDIUM
            return CodexGateAssessment(
                decision_gate="REVIEW",
                impact_level=impact,
                reasons=tuple(reasons),
                confidence_info={
                    "score": 0.30,
                    "source": "deterministic_news_gate",
                    "notes": ["Conflicting fresh headlines detected."],
                },
            )

        if active_medium_event:
            impact_level = ImpactLevel.MEDIUM if impact_level != ImpactLevel.HIGH else impact_level
            reasons.append("EVENT_WINDOW_MEDIUM_IMPACT")
            return CodexGateAssessment(
                decision_gate="REDUCE_RISK",
                impact_level=impact_level,
                reasons=tuple(reasons),
                confidence_info={
                    "score": 0.70,
                    "source": "deterministic_news_gate",
                    "notes": ["Active medium-impact event window."],
                },
            )

        if sentiment.fresh_headlines and impact_level in {ImpactLevel.HIGH, ImpactLevel.MEDIUM}:
            reasons.append("FRESH_RELEVANT_HEADLINES")
            return CodexGateAssessment(
                decision_gate="REDUCE_RISK",
                impact_level=impact_level,
                reasons=tuple(reasons),
                confidence_info={
                    "score": 0.65,
                    "source": "deterministic_news_gate",
                    "notes": ["Fresh relevant headlines present; reduce pre-trade risk."],
                },
            )

        if not sentiment.fresh_headlines and not sentiment.stale_headlines:
            reasons.append("EMPTY_NEWS_FALLBACK")
        elif not sentiment.fresh_headlines:
            reasons.append("NO_FRESH_RELEVANT_HEADLINES")
        else:
            reasons.append("NO_BLOCKING_NEWS")

        return CodexGateAssessment(
            decision_gate="ALLOW",
            impact_level=impact_level,
            reasons=tuple(reasons),
            confidence_info={
                "score": 0.80,
                "source": "deterministic_news_gate",
                "notes": ["No blocking or reducing context detected."],
            },
        )
