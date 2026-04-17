"""Guardrails and safe fallbacks for bounded Codex integrations."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Mapping, Sequence

from integrations.codex_response_parser import ParsedCodexAdvisoryResponse, ParsedCodexLiveResponse


class CodexRateLimitError(RuntimeError):
    """Raised by transports when Codex is rate limited."""


class CodexTimeoutError(TimeoutError):
    """Raised by transports when a Codex call times out."""


@dataclass(frozen=True, slots=True)
class CodexRetryPolicy:
    """Deterministic retry policy used by the adapter."""

    max_attempts: int = 2
    initial_delay_seconds: float = 1.0
    backoff_multiplier: float = 2.0
    max_delay_seconds: float = 8.0

    def delay_for_attempt(self, attempt: int) -> float:
        if attempt <= 0:
            return 0.0
        delay = self.initial_delay_seconds * (self.backoff_multiplier ** (attempt - 1))
        return min(delay, self.max_delay_seconds)


@dataclass(frozen=True, slots=True)
class CodexLiveInputAssessment:
    """Assessment of whether live Codex context is sufficient to call the model."""

    sufficient: bool
    reason_codes: tuple[str, ...]
    summary: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "sufficient": self.sufficient,
            "reason_codes": list(self.reason_codes),
            "summary": self.summary,
            "details": dict(self.details),
        }


@dataclass(frozen=True, slots=True)
class CodexLiveDecision:
    """Final bounded live-context decision emitted by the adapter."""

    correlation_id: str
    timestamp: datetime
    decision_gate: str
    impact_level: str
    reasons: tuple[str, ...]
    source_count: int
    valid_for_minutes: int
    confidence_info: dict[str, Any] = field(default_factory=dict)
    summary: str = ""
    degraded: bool = False
    fallback_reason: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", self._ensure_utc(self.timestamp))

    @staticmethod
    def _ensure_utc(value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    def to_dict(self) -> dict[str, Any]:
        return {
            "correlation_id": self.correlation_id,
            "timestamp": self.timestamp.isoformat(),
            "decision_gate": self.decision_gate,
            "impact_level": self.impact_level,
            "reasons": list(self.reasons),
            "source_count": self.source_count,
            "valid_for_minutes": self.valid_for_minutes,
            "confidence_info": dict(self.confidence_info),
            "summary": self.summary,
            "degraded": self.degraded,
            "fallback_reason": self.fallback_reason,
        }


@dataclass(frozen=True, slots=True)
class CodexAdvisoryResult:
    """Final bounded result for non-live Codex workflows."""

    correlation_id: str
    timestamp: datetime
    task_type: str
    classification: str
    summary: str
    reasons: tuple[str, ...]
    bounded_actions: tuple[str, ...]
    confidence_info: dict[str, Any] = field(default_factory=dict)
    degraded: bool = False
    fallback_reason: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", CodexLiveDecision._ensure_utc(self.timestamp))

    def to_dict(self) -> dict[str, Any]:
        return {
            "correlation_id": self.correlation_id,
            "timestamp": self.timestamp.isoformat(),
            "task_type": self.task_type,
            "classification": self.classification,
            "summary": self.summary,
            "reasons": list(self.reasons),
            "bounded_actions": list(self.bounded_actions),
            "confidence_info": dict(self.confidence_info),
            "degraded": self.degraded,
            "fallback_reason": self.fallback_reason,
        }


class CodexGuardrails:
    """Applies conservative bounds and safe fallbacks to parsed Codex outputs."""

    def __init__(
        self,
        *,
        max_valid_for_minutes: int = 15,
        default_live_gate: str = "REVIEW",
        max_reasons: int = 5,
        max_bounded_actions: int = 8,
        required_market_context_fields: Sequence[str] = ("symbol", "timeframe", "timestamp"),
    ) -> None:
        self.max_valid_for_minutes = max_valid_for_minutes
        self.default_live_gate = default_live_gate
        self.max_reasons = max_reasons
        self.max_bounded_actions = max_bounded_actions
        self.required_market_context_fields = tuple(required_market_context_fields)

    def assess_live_context_inputs(
        self,
        *,
        symbol: str,
        headlines: Sequence[Mapping[str, Any]],
        anomaly_signals: Sequence[str],
        log_lines: Sequence[str],
        market_context: Mapping[str, Any] | None,
    ) -> CodexLiveInputAssessment:
        normalized_symbol = str(symbol).strip().upper()
        normalized_market_context = dict(market_context or {})
        reason_codes: list[str] = []
        news_context_state = str(normalized_market_context.get("news_context_state", "")).strip().upper()
        missing_market_fields = [
            field_name
            for field_name in self.required_market_context_fields
            if not str(normalized_market_context.get(field_name, "")).strip()
        ]
        if not normalized_symbol:
            reason_codes.append("SYMBOL_MISSING")
        if not headlines and not anomaly_signals and not log_lines:
            if news_context_state in {"EMPTY_HEALTHY", "POPULATED_HEALTHY", "NO_SOURCES_CONFIGURED"}:
                pass
            elif news_context_state == "STALE_SOURCE":
                reason_codes.append("NEWS_SOURCE_STALE")
            elif news_context_state == "UNAVAILABLE":
                reason_codes.append("NEWS_SOURCE_UNAVAILABLE")
            elif news_context_state == "SOURCE_NOT_POPULATED":
                reason_codes.append("NEWS_SOURCE_NOT_POPULATED")
            else:
                reason_codes.append("CONTEXT_SIGNALS_EMPTY")
        if missing_market_fields:
            reason_codes.append("CONTEXT_MARKET_FIELDS_MISSING")
        sufficient = not reason_codes
        summary = (
            "Codex live context inputs are sufficient."
            if sufficient
            else f"Codex live context inputs are incomplete: {', '.join(reason_codes)}"
        )
        return CodexLiveInputAssessment(
            sufficient=sufficient,
            reason_codes=tuple(reason_codes),
            summary=summary,
            details={
                "symbol": normalized_symbol,
                "headline_count": len(headlines),
                "anomaly_signal_count": len(anomaly_signals),
                "log_line_count": len(log_lines),
                "missing_market_fields": missing_market_fields,
                "news_context_state": news_context_state or None,
                "source_state_counts": dict(normalized_market_context.get("source_state_counts", {})),
            },
        )

    def validate_live_response(
        self,
        parsed: ParsedCodexLiveResponse,
        *,
        correlation_id: str,
        now: datetime | None = None,
    ) -> CodexLiveDecision:
        timestamp = now or datetime.now(UTC)
        reasons = tuple(parsed.reasons[: self.max_reasons]) or ("CODEX_NO_REASON",)
        valid_for_minutes = max(1, min(parsed.valid_for_minutes, self.max_valid_for_minutes))
        return CodexLiveDecision(
            correlation_id=correlation_id,
            timestamp=timestamp,
            decision_gate=parsed.decision_gate,
            impact_level=parsed.impact_level,
            reasons=reasons,
            source_count=max(0, parsed.source_count),
            valid_for_minutes=valid_for_minutes,
            confidence_info=dict(parsed.confidence_info),
            summary=parsed.summary.strip(),
            degraded=False,
            fallback_reason=None,
        )

    def validate_advisory_response(
        self,
        parsed: ParsedCodexAdvisoryResponse,
        *,
        correlation_id: str,
        task_type: str,
        now: datetime | None = None,
    ) -> CodexAdvisoryResult:
        timestamp = now or datetime.now(UTC)
        reasons = tuple(parsed.reasons[: self.max_reasons]) or ("CODEX_NO_REASON",)
        actions = tuple(parsed.bounded_actions[: self.max_bounded_actions])
        return CodexAdvisoryResult(
            correlation_id=correlation_id,
            timestamp=timestamp,
            task_type=task_type,
            classification=parsed.classification,
            summary=parsed.summary,
            reasons=reasons,
            bounded_actions=actions,
            confidence_info=dict(parsed.confidence_info),
            degraded=False,
            fallback_reason=None,
        )

    def fallback_live_decision(
        self,
        *,
        correlation_id: str,
        reason: str,
        now: datetime | None = None,
    ) -> CodexLiveDecision:
        timestamp = now or datetime.now(UTC)
        return CodexLiveDecision(
            correlation_id=correlation_id,
            timestamp=timestamp,
            decision_gate=self.default_live_gate,
            impact_level="medium",
            reasons=(reason,),
            source_count=0,
            valid_for_minutes=1,
            confidence_info={
                "score": 0.0,
                "source": "codex_guardrails",
                "notes": ["Fallback applied."],
            },
            summary="Fallback decision due to invalid or unavailable Codex response.",
            degraded=True,
            fallback_reason=reason,
        )

    def fallback_advisory_result(
        self,
        *,
        correlation_id: str,
        task_type: str,
        reason: str,
        now: datetime | None = None,
    ) -> CodexAdvisoryResult:
        timestamp = now or datetime.now(UTC)
        return CodexAdvisoryResult(
            correlation_id=correlation_id,
            timestamp=timestamp,
            task_type=task_type,
            classification="REVIEW_REQUIRED",
            summary="Fallback advisory due to invalid or unavailable Codex response.",
            reasons=(reason,),
            bounded_actions=("HUMAN_REVIEW",),
            confidence_info={
                "score": 0.0,
                "source": "codex_guardrails",
                "notes": ["Fallback applied."],
            },
            degraded=True,
            fallback_reason=reason,
        )

    def is_rate_limit_error(self, exc: BaseException) -> bool:
        return isinstance(exc, CodexRateLimitError) or "rate limit" in str(exc).lower()

    def is_timeout_error(self, exc: BaseException) -> bool:
        text = str(exc).lower()
        return isinstance(exc, (TimeoutError, CodexTimeoutError)) or "timeout" in text
