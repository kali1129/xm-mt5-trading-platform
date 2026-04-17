"""Bounded pre-trade news and context gate.

This module never places trades and never bypasses the risk engine. It only
produces conservative context for pre-trade filtering.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from math import ceil
from pathlib import Path
from typing import Any

import yaml

from analysis.profile_models import AnalysisChainResult, AnalysisProfileContext
from analysis.profile_runner import ProfileRunner
from common.enums import GateState, ImpactLevel
from common.models import NewsGateDecision, NewsEvent
from monitoring.news_audit_log import NewsAuditLogger
from news.codex_news_gate import CodexGateAssessment, CodexNewsGate
from news.collector import (
    CollectedHeadline,
    HeadlineCollector,
    HttpJsonHeadlineSource,
    JsonFileHeadlineSource,
)
from news.event_calendar import CalendarEvent, EventCalendar
from news.headline_normalizer import HeadlineNormalizer, NormalizedHeadline
from news.relevance_ranker import RankedHeadline, RelevanceRanker
from news.sentiment_guard import SentimentGuard, SentimentGuardResult
from settings.models import NewsSettings


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _impact_rank(level: ImpactLevel) -> int:
    return {
        ImpactLevel.LOW: 1,
        ImpactLevel.MEDIUM: 2,
        ImpactLevel.HIGH: 3,
    }[level]


def _max_impact(*levels: ImpactLevel) -> ImpactLevel:
    current = ImpactLevel.LOW
    for level in levels:
        if _impact_rank(level) > _impact_rank(current):
            current = level
    return current


def _read_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def _resolve_repo_relative(path: Path, *, config_path: Path | None) -> Path:
    if path.is_absolute():
        return path
    if config_path is None:
        return path.resolve()
    root_path = config_path.parent.parent if config_path.parent.name == "config" else config_path.parent
    return (root_path / path).resolve()


def _default_analysis_config_path(config_path: Path | None) -> Path | None:
    if config_path is None:
        return None
    candidate = config_path.parent / "analysis-profiles.yaml"
    return candidate if candidate.exists() else None


def _gate_rank(gate: str) -> int:
    return {
        "ALLOW": 0,
        "REDUCE_RISK": 1,
        "REVIEW": 2,
        "BLOCK": 3,
    }.get(gate, 2)


def _build_collector_from_yaml(
    config: PreTradeGateConfig,
    *,
    config_path: Path | None,
) -> HeadlineCollector:
    sources = []
    raw = _read_yaml(config_path).get("news", {}) if config_path is not None and config_path.exists() else {}
    for index, item in enumerate(raw.get("sources", [])):
        if not isinstance(item, dict):
            continue
        source_name = str(item.get("source_name") or item.get("name") or f"source-{index:03d}")
        source_type = str(item.get("type", "json_file")).strip().lower()
        if source_type == "json_file" and item.get("path"):
            path = _resolve_repo_relative(Path(str(item["path"])), config_path=config_path)
            sources.append(JsonFileHeadlineSource(source_name, path))
            continue
        if source_type == "http_json" and item.get("url"):
            headers_raw = item.get("headers", {})
            headers = (
                {str(key): str(value) for key, value in headers_raw.items()}
                if isinstance(headers_raw, dict)
                else {}
            )
            sources.append(
                HttpJsonHeadlineSource(
                    source_name,
                    str(item["url"]),
                    headers=headers,
                    timeout_seconds=float(item.get("timeout_seconds", 5.0)),
                )
            )
    return HeadlineCollector(sources=sources, approved_sources=config.approved_sources)


@dataclass(frozen=True, slots=True)
class PreTradeGateConfig:
    """Configuration for the bounded news and context gate."""

    approved_sources: list[str] = field(default_factory=list)
    collector_lookback_minutes: int = 180
    collector_per_source_limit: int = 50
    headline_stale_after_minutes: int = 90
    minimum_relevance_score: float = 0.35
    allow_valid_for_minutes: int = 15
    reduce_valid_for_minutes: int = 10
    review_valid_for_minutes: int = 5
    block_valid_for_minutes: int = 5
    empty_news_valid_for_minutes: int = 5
    symbol_aliases: dict[str, list[str]] = field(default_factory=dict)
    asset_class_by_symbol: dict[str, str] = field(default_factory=dict)
    macro_theme_keywords: dict[str, list[str]] = field(default_factory=dict)
    macro_themes_by_symbol: dict[str, list[str]] = field(default_factory=dict)
    calendar_events: tuple[CalendarEvent, ...] = ()

    @classmethod
    def from_yaml(cls, path: Path | None) -> "PreTradeGateConfig":
        if path is None or not path.exists():
            return cls()
        raw = _read_yaml(path).get("news", {})
        collector_raw = raw.get("collector", {})
        staleness_raw = raw.get("staleness", {})
        validity_raw = raw.get("validity", {})
        relevance_raw = raw.get("relevance", {})
        calendar_raw = raw.get("calendar", {})
        events_raw = calendar_raw.get("events", [])

        events: list[CalendarEvent] = []
        for index, item in enumerate(events_raw):
            if not isinstance(item, dict):
                continue
            events.append(
                CalendarEvent(
                    event_id=str(item.get("event_id") or f"config-event-{index:03d}"),
                    title=str(item["title"]),
                    timestamp=_ensure_utc(datetime.fromisoformat(str(item["timestamp"]).replace("Z", "+00:00"))),
                    impact_level=ImpactLevel(str(item.get("impact_level", "medium")).lower()),
                    symbols=tuple(str(symbol).upper() for symbol in item.get("symbols", [])),
                    asset_classes=tuple(str(asset_class).upper() for asset_class in item.get("asset_classes", [])),
                    macro_theme=str(item["macro_theme"]) if item.get("macro_theme") else None,
                    source=str(item.get("source", "config_calendar")),
                    window_before_minutes=int(item.get("window_before_minutes", 30)),
                    window_after_minutes=int(item.get("window_after_minutes", 30)),
                )
            )

        return cls(
            approved_sources=[str(source) for source in raw.get("approved_sources", [])],
            collector_lookback_minutes=int(collector_raw.get("lookback_minutes", 180)),
            collector_per_source_limit=int(collector_raw.get("per_source_limit", 50)),
            headline_stale_after_minutes=int(staleness_raw.get("headline_stale_after_minutes", 90)),
            minimum_relevance_score=float(relevance_raw.get("minimum_score", 0.35)),
            allow_valid_for_minutes=int(validity_raw.get("allow_minutes", 15)),
            reduce_valid_for_minutes=int(validity_raw.get("reduce_risk_minutes", 10)),
            review_valid_for_minutes=int(validity_raw.get("review_minutes", 5)),
            block_valid_for_minutes=int(validity_raw.get("block_minutes", 5)),
            empty_news_valid_for_minutes=int(validity_raw.get("empty_news_minutes", 5)),
            symbol_aliases={
                str(symbol).upper(): [str(alias) for alias in aliases]
                for symbol, aliases in raw.get("symbol_aliases", {}).items()
            },
            asset_class_by_symbol={
                str(symbol).upper(): str(asset_class).upper()
                for symbol, asset_class in raw.get("asset_class_by_symbol", {}).items()
            },
            macro_theme_keywords={
                str(theme): [str(keyword) for keyword in keywords]
                for theme, keywords in raw.get("macro_theme_keywords", {}).items()
            },
            macro_themes_by_symbol={
                str(symbol).upper(): [str(theme) for theme in themes]
                for symbol, themes in raw.get("macro_themes_by_symbol", {}).items()
            },
            calendar_events=tuple(events),
        )


@dataclass(frozen=True, slots=True)
class PreTradeGateDecision:
    """Bounded decision context for pre-trade filtering."""

    symbol: str
    timestamp: datetime
    decision_gate: str
    impact_level: ImpactLevel
    reasons: tuple[str, ...]
    source_count: int
    valid_for_minutes: int
    confidence_info: dict[str, Any] = field(default_factory=dict)
    relevant_headlines: tuple[RankedHeadline, ...] = ()
    stale_headlines: tuple[RankedHeadline, ...] = ()
    active_events: tuple[CalendarEvent, ...] = ()
    analysis_chain: AnalysisChainResult | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", _ensure_utc(self.timestamp))

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "timestamp": self.timestamp.isoformat(),
            "decision_gate": self.decision_gate,
            "impact_level": self.impact_level.value,
            "reasons": list(self.reasons),
            "source_count": self.source_count,
            "valid_for_minutes": self.valid_for_minutes,
            "confidence_info": dict(self.confidence_info),
            "relevant_headlines": [headline.to_dict() for headline in self.relevant_headlines],
            "stale_headlines": [headline.to_dict() for headline in self.stale_headlines],
            "active_events": [event.to_dict() for event in self.active_events],
            "analysis_chain": None if self.analysis_chain is None else self.analysis_chain.to_dict(),
        }

    def to_news_gate_decision(self) -> NewsGateDecision:
        mapping = {
            "ALLOW": (GateState.ALLOW, 1.0),
            "BLOCK": (GateState.BLOCK_NEW_ENTRIES, 0.0),
            "REDUCE_RISK": (GateState.REDUCE_SIZE, 0.70),
            "REVIEW": (GateState.REVIEW_REQUIRED, 0.0),
        }
        state, reduce_factor = mapping[self.decision_gate]
        reason = ";".join(self.reasons) if self.reasons else self.decision_gate
        return NewsGateDecision(state=state, reason=reason, reduce_factor=reduce_factor)


class PreTradeGate:
    """Collects, ranks, and summarizes news context into a bounded gate."""

    def __init__(
        self,
        settings: NewsSettings,
        *,
        config: PreTradeGateConfig | None = None,
        collector: HeadlineCollector | None = None,
        normalizer: HeadlineNormalizer | None = None,
        ranker: RelevanceRanker | None = None,
        sentiment_guard: SentimentGuard | None = None,
        codex_gate: CodexNewsGate | None = None,
        audit_logger: NewsAuditLogger | None = None,
        profile_runner: ProfileRunner | None = None,
    ) -> None:
        self.settings = settings
        self.config = config or PreTradeGateConfig()
        self.collector = collector or HeadlineCollector(approved_sources=self.config.approved_sources)
        self.normalizer = normalizer or HeadlineNormalizer(
            symbol_aliases=self.config.symbol_aliases,
            asset_class_by_symbol=self.config.asset_class_by_symbol,
            macro_theme_keywords=self.config.macro_theme_keywords,
        )
        self.ranker = ranker or RelevanceRanker(
            symbol_aliases=self.config.symbol_aliases,
            asset_class_by_symbol=self.config.asset_class_by_symbol,
            macro_themes_by_symbol=self.config.macro_themes_by_symbol,
            minimum_score=self.config.minimum_relevance_score,
        )
        self.sentiment_guard = sentiment_guard or SentimentGuard()
        self.codex_gate = codex_gate or CodexNewsGate()
        self.audit_logger = audit_logger
        self.profile_runner = profile_runner

    @classmethod
    def from_yaml(
        cls,
        settings: NewsSettings,
        *,
        config_path: Path | None,
        collector: HeadlineCollector | None = None,
        audit_logger: NewsAuditLogger | None = None,
        analysis_config_path: Path | None = None,
    ) -> "PreTradeGate":
        config = PreTradeGateConfig.from_yaml(config_path)
        resolved_analysis_path = analysis_config_path or _default_analysis_config_path(config_path)
        return cls(
            settings,
            config=config,
            collector=collector or _build_collector_from_yaml(config, config_path=config_path),
            audit_logger=audit_logger,
            profile_runner=ProfileRunner.from_yaml(resolved_analysis_path),
        )

    def _collect_headlines(
        self,
        *,
        as_of: datetime,
        headlines: list[CollectedHeadline] | None,
    ) -> list[CollectedHeadline]:
        if headlines is not None:
            return list(headlines)
        return self.collector.collect_recent(
            as_of=as_of,
            lookback_minutes=self.config.collector_lookback_minutes,
            per_source_limit=self.config.collector_per_source_limit,
        )

    def _build_calendar(self, events: list[NewsEvent]) -> EventCalendar:
        calendar = EventCalendar(self.config.calendar_events)
        calendar.extend(
            EventCalendar.from_news_events(
                events,
                default_before_minutes=self.settings.block_high_impact_minutes_before,
                default_after_minutes=self.settings.block_high_impact_minutes_after,
            ).events
        )
        return calendar

    def _valid_for_minutes(
        self,
        *,
        gate: str,
        active_high_window_minutes: float | None,
    ) -> int:
        if gate == "BLOCK" and active_high_window_minutes is not None:
            return max(1, min(self.config.block_valid_for_minutes, ceil(active_high_window_minutes)))
        if gate == "BLOCK":
            return self.config.block_valid_for_minutes
        if gate == "REDUCE_RISK":
            return self.config.reduce_valid_for_minutes
        if gate == "REVIEW":
            return self.config.review_valid_for_minutes
        return self.config.allow_valid_for_minutes

    def evaluate(
        self,
        *,
        as_of: datetime,
        symbol: str,
        events: list[NewsEvent],
        context_timestamp: datetime | None,
        headlines: list[CollectedHeadline] | None = None,
        analysis_context: dict[str, Any] | None = None,
    ) -> PreTradeGateDecision:
        reference = _ensure_utc(as_of)
        normalized_symbol = symbol.upper()

        if not self.settings.enabled:
            decision = PreTradeGateDecision(
                symbol=normalized_symbol,
                timestamp=reference,
                decision_gate="ALLOW",
                impact_level=ImpactLevel.LOW,
                reasons=("NEWS_GATE_DISABLED",),
                source_count=0,
                valid_for_minutes=self.config.allow_valid_for_minutes,
                confidence_info={"score": 1.0, "source": "deterministic_news_gate", "notes": ["Gate disabled."]},
            )
            if self.audit_logger is not None:
                self.audit_logger.record({"decision": decision.to_dict()})
            return decision

        collected = self._collect_headlines(as_of=reference, headlines=headlines)
        effective_context_timestamp = _ensure_utc(context_timestamp) if context_timestamp is not None else None
        if collected:
            latest_headline_timestamp = max(headline.published_at for headline in collected)
            if effective_context_timestamp is None or latest_headline_timestamp > effective_context_timestamp:
                effective_context_timestamp = latest_headline_timestamp
        collector_status = self.collector.last_collection_status
        if (
            effective_context_timestamp is None
            and collector_status.total_sources > 0
            and collector_status.available
        ):
            effective_context_timestamp = collector_status.collected_at
        context_age_seconds = (
            max(0.0, (reference - effective_context_timestamp).total_seconds())
            if effective_context_timestamp is not None
            else None
        )
        normalized: list[NormalizedHeadline] = self.normalizer.normalize_many(collected, as_of=reference)
        relevant = self.ranker.rank(symbol=normalized_symbol, headlines=normalized)
        sentiment = self.sentiment_guard.evaluate(
            headlines=relevant,
            as_of=reference,
            stale_after_minutes=self.config.headline_stale_after_minutes,
        )
        calendar = self._build_calendar(events)
        windows = calendar.windows_for_symbol(
            as_of=reference,
            symbol=normalized_symbol,
            asset_class=self.ranker.asset_class_for_symbol(normalized_symbol),
        )
        assessment: CodexGateAssessment = self.codex_gate.assess(
            symbol=normalized_symbol,
            active_windows=windows,
            sentiment=sentiment,
        )
        analysis_chain: AnalysisChainResult | None = None

        reasons = list(assessment.reasons)
        if effective_context_timestamp is None:
            assessment = CodexGateAssessment(
                decision_gate="REVIEW",
                impact_level=_max_impact(assessment.impact_level, ImpactLevel.MEDIUM),
                reasons=tuple(reasons + ["MISSING_CONTEXT_TIMESTAMP"]),
                confidence_info={
                    "score": 0.0,
                    "source": "deterministic_news_gate",
                    "notes": ["Missing context timestamp."],
                },
            )
        elif context_age_seconds is not None and context_age_seconds > self.settings.stale_after_seconds:
            assessment = CodexGateAssessment(
                decision_gate="REVIEW",
                impact_level=_max_impact(assessment.impact_level, ImpactLevel.MEDIUM),
                reasons=tuple(reasons + ["CONTEXT_TIMESTAMP_STALE"]),
                confidence_info={
                    "score": 0.20,
                    "source": "deterministic_news_gate",
                    "notes": ["The news context timestamp is stale."],
                },
            )

        if self.profile_runner is not None and self.profile_runner.config.enabled:
            analysis_payload = dict(analysis_context or {})
            market_data = dict(analysis_payload.get("market_data", {}))
            operational_state = dict(analysis_payload.get("operational_state", {}))
            anomaly_signals = tuple(str(item) for item in analysis_payload.get("anomaly_signals", []))
            log_lines = tuple(str(item) for item in analysis_payload.get("log_lines", []))
            metadata = analysis_payload.get("metadata", {})
            metadata_payload = dict(metadata) if isinstance(metadata, dict) else {}
            analysis_chain = self.profile_runner.run_default_chain(
                context=AnalysisProfileContext(
                    symbol=normalized_symbol,
                    timestamp=reference,
                    timeframe=str(analysis_payload.get("timeframe")) if analysis_payload.get("timeframe") else None,
                    context_age_seconds=context_age_seconds,
                    collected_headlines=tuple(headline.to_dict() for headline in collected),
                    relevant_headlines=tuple(headline.to_dict() for headline in relevant),
                    stale_headlines=tuple(headline.to_dict() for headline in sentiment.stale_headlines),
                    active_events=tuple(window.event.to_dict() for window in windows if window.active),
                    market_data=market_data if market_data else None,
                    operational_state=operational_state if operational_state else None,
                    anomaly_signals=anomaly_signals if analysis_payload.get("anomaly_signals") is not None else None,
                    log_lines=log_lines if analysis_payload.get("log_lines") is not None else None,
                    metadata={
                        **metadata_payload,
                        "context_timestamp_present": effective_context_timestamp is not None,
                        "sentiment_conflicting": sentiment.conflicting,
                        "sentiment_state": sentiment.sentiment_state,
                        "base_assessment_gate": assessment.decision_gate,
                    },
                )
            )
            if _gate_rank(analysis_chain.decision_gate.value) > _gate_rank(assessment.decision_gate):
                assessment = CodexGateAssessment(
                    decision_gate=analysis_chain.decision_gate.value,
                    impact_level=_max_impact(assessment.impact_level, analysis_chain.impact_level),
                    reasons=tuple(dict.fromkeys([*assessment.reasons, *analysis_chain.reason_codes])),
                    confidence_info={
                        "score": 0.50,
                        "source": "deterministic_news_gate+analysis_profiles",
                        "notes": [analysis_chain.summary],
                    },
                )
            else:
                assessment = CodexGateAssessment(
                    decision_gate=assessment.decision_gate,
                    impact_level=_max_impact(assessment.impact_level, analysis_chain.impact_level),
                    reasons=tuple(dict.fromkeys([*assessment.reasons, *analysis_chain.reason_codes])),
                    confidence_info={
                        **dict(assessment.confidence_info),
                        "analysis_chain": analysis_chain.to_dict(),
                    },
                )

        if not relevant and not windows and assessment.decision_gate == "ALLOW":
            reasons = ["EMPTY_NEWS_FALLBACK"] if not collected else ["NO_RELEVANT_HEADLINES"]
            valid_for = self.config.empty_news_valid_for_minutes
        else:
            reasons = list(assessment.reasons)
            active_high_window = next(
                (
                    (window.ends_at - reference).total_seconds() / 60.0
                    for window in windows
                    if window.active and window.event.impact_level == ImpactLevel.HIGH
                ),
                None,
            )
            valid_for = self._valid_for_minutes(
                gate=assessment.decision_gate,
                active_high_window_minutes=active_high_window,
            )

        source_names = {headline.headline.source for headline in sentiment.fresh_headlines}
        source_names.update(headline.headline.source for headline in sentiment.stale_headlines)
        source_names.update(window.event.source for window in windows if window.active)
        source_count = len(source_names)
        decision = PreTradeGateDecision(
            symbol=normalized_symbol,
            timestamp=reference,
            decision_gate=assessment.decision_gate,
            impact_level=_max_impact(
                assessment.impact_level,
                max((window.event.impact_level for window in windows if window.active), default=ImpactLevel.LOW),
            ),
            reasons=tuple(dict.fromkeys(reasons)),
            source_count=source_count,
            valid_for_minutes=valid_for,
            confidence_info=dict(assessment.confidence_info),
            relevant_headlines=tuple(sentiment.fresh_headlines),
            stale_headlines=tuple(sentiment.stale_headlines),
            active_events=tuple(window.event for window in windows if window.active),
            analysis_chain=analysis_chain,
        )
        if self.audit_logger is not None:
            self.audit_logger.record(
                {
                    "decision": decision.to_dict(),
                    "context_age_seconds": context_age_seconds,
                    "effective_context_timestamp": (
                        effective_context_timestamp.isoformat()
                        if effective_context_timestamp is not None
                        else None
                    ),
                    "raw_headline_count": len(collected),
                    "normalized_headline_count": len(normalized),
                    "relevant_headline_count": len(relevant),
                    "sentiment": {
                        "state": sentiment.sentiment_state,
                        "reasons": list(sentiment.reasons),
                        "confidence_info": dict(sentiment.confidence_info),
                    },
                    "analysis_chain": None if analysis_chain is None else analysis_chain.to_dict(),
                }
            )
        return decision
