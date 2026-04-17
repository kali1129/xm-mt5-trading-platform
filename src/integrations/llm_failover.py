"""Failover policy for degraded Codex and runtime operation."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
import json
import logging
from pathlib import Path
import time
from typing import Any

import yaml

from common.clock import ensure_utc, utc_now
from integrations.backoff_policy import BoundedExponentialBackoffPolicy, RetrySchedule
from integrations.codex_guardrails import CodexRateLimitError, CodexTimeoutError
from integrations.codex_response_parser import CodexResponseParseError
from integrations.fallback_modes import (
    FallbackBehavior,
    FallbackMode,
    resolve_fallback_behavior,
    strictest_fallback_mode,
)
from monitoring.failover_audit import FailoverAuditLogger


SleepFn = Callable[[float], None]
AuditHook = Callable[[dict[str, Any]], None]
RequestFn = Callable[[int], Any]
NowFn = Callable[[], datetime]

_CONTEXT_CRITICAL_REASON_CODES = {
    "RATE_LIMIT",
    "TIMEOUT",
    "UNAVAILABLE",
    "MALFORMED_RESPONSE",
    "STALE_REQUEST",
    "CODEX_UNAVAILABLE",
    "NEWS_COLLECTOR_UNAVAILABLE",
    "TELEGRAM_CONTROL_UNAVAILABLE",
    "STARTUP_SELF_CHECK_DEGRADED",
    "LOCAL_CONTROL_PLANE_DEGRADED",
    "LOCAL_CONTROL_AUTH_UNAVAILABLE",
}


def _json_safe(value: Any) -> Any:
    if hasattr(value, "to_dict") and callable(value.to_dict):
        return _json_safe(value.to_dict())
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    return value


def _resolve_repo_relative(path: Path, root_path: Path | None = None) -> Path:
    if path.is_absolute():
        return path
    if root_path is not None:
        return (root_path / path).resolve()
    return path.resolve()


def _dedupe_reason_codes(*reason_groups: str | list[str] | tuple[str, ...] | set[str]) -> tuple[str, ...]:
    ordered: list[str] = []
    seen: set[str] = set()
    for group in reason_groups:
        values = group if isinstance(group, (list, tuple, set)) else (group,)
        for raw_value in values:
            candidate = str(raw_value).strip().upper()
            if not candidate or candidate in seen:
                continue
            seen.add(candidate)
            ordered.append(candidate)
    return tuple(ordered)


@dataclass(frozen=True, slots=True)
class LLMFailoverPolicy:
    """Typed configuration for degraded LLM and runtime operation."""

    default_mode: FallbackMode
    stale_request_after_seconds: int
    critical_context_required_for_new_entries: bool
    reconciliation_pending_threshold: int
    reconciliation_deferred_threshold: int
    duplicate_runtime_process_threshold: int
    audit_log_path: Path
    queue_dir: Path
    backoff_policy: BoundedExponentialBackoffPolicy
    reason_modes: dict[str, FallbackMode] = field(default_factory=dict)

    def mode_for_reason(self, reason_code: str) -> FallbackMode:
        return self.reason_modes.get(reason_code, self.default_mode)

    @classmethod
    def from_dict(
        cls,
        payload: Mapping[str, Any],
        *,
        root_path: Path | None = None,
    ) -> LLMFailoverPolicy:
        policy_payload = dict(payload.get("policy", payload))
        backoff_payload = dict(policy_payload.get("backoff", {}))
        reason_modes_payload = dict(policy_payload.get("reason_modes", {}))
        thresholds_payload = dict(
            policy_payload.get("thresholds", policy_payload.get("escalation", {}))
        )

        return cls(
            default_mode=FallbackMode(str(policy_payload.get("default_mode", "REVIEW_REQUIRED"))),
            stale_request_after_seconds=int(policy_payload.get("stale_request_after_seconds", 30)),
            critical_context_required_for_new_entries=bool(
                policy_payload.get("critical_context_required_for_new_entries", True)
            ),
            reconciliation_pending_threshold=int(
                thresholds_payload.get("reconciliation_pending_threshold", 3)
            ),
            reconciliation_deferred_threshold=int(
                thresholds_payload.get("reconciliation_deferred_threshold", 2)
            ),
            duplicate_runtime_process_threshold=int(
                thresholds_payload.get("duplicate_runtime_process_threshold", 2)
            ),
            audit_log_path=_resolve_repo_relative(
                Path(str(policy_payload.get("audit_log_path", "logs/llm_failover_audit.jsonl"))),
                root_path=root_path,
            ),
            queue_dir=_resolve_repo_relative(
                Path(str(policy_payload.get("queue_dir", "data/llm_context_queue/pending"))),
                root_path=root_path,
            ),
            backoff_policy=BoundedExponentialBackoffPolicy(
                max_attempts=int(backoff_payload.get("max_attempts", 2)),
                initial_delay_seconds=float(backoff_payload.get("initial_delay_seconds", 1.0)),
                multiplier=float(backoff_payload.get("multiplier", 2.0)),
                max_delay_seconds=float(backoff_payload.get("max_delay_seconds", 8.0)),
                retryable_reason_codes=tuple(
                    str(item).upper()
                    for item in backoff_payload.get("retryable_reason_codes", ["RATE_LIMIT", "TIMEOUT"])
                ),
            ),
            reason_modes={
                str(key).upper(): FallbackMode(str(value))
                for key, value in reason_modes_payload.items()
            },
        )


def load_failover_policy(path: str | Path, *, root_path: Path | None = None) -> LLMFailoverPolicy:
    """Load the failover policy from YAML."""

    config_path = Path(path).resolve()
    with config_path.open("r", encoding="utf-8") as handle:
        payload = yaml.safe_load(handle) or {}
    inferred_root = root_path or (
        config_path.parent.parent if config_path.parent.name == "config" else config_path.parent
    )
    return LLMFailoverPolicy.from_dict(payload, root_path=inferred_root)


@dataclass(frozen=True, slots=True)
class LLMRequestContext:
    """Context metadata for one Codex request subject to failover policy."""

    correlation_id: str
    request_id: str
    task_type: str
    created_at: datetime
    symbol: str | None = None
    requested_new_trade: bool = True
    has_open_positions: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "created_at", ensure_utc(self.created_at))

    def to_dict(self) -> dict[str, Any]:
        return {
            "correlation_id": self.correlation_id,
            "request_id": self.request_id,
            "task_type": self.task_type,
            "created_at": self.created_at.isoformat(),
            "symbol": self.symbol,
            "requested_new_trade": self.requested_new_trade,
            "has_open_positions": self.has_open_positions,
            "metadata": _json_safe(self.metadata),
        }


@dataclass(frozen=True, slots=True)
class OperationalFailoverSnapshot:
    """Observed runtime conditions that may require degraded operation."""

    correlation_id: str
    timestamp: datetime
    symbol: str | None = None
    requested_new_trade: bool = True
    has_open_positions: bool = False
    codex_available: bool | None = None
    news_collector_available: bool | None = None
    mt5_connected: bool | None = None
    bridge_message_age_seconds: float | None = None
    max_bridge_message_age_seconds: int | None = None
    reconciliation_pending_count: int = 0
    reconciliation_deferred_count: int = 0
    telegram_control_available: bool | None = None
    startup_degraded: bool = False
    startup_reason_codes: tuple[str, ...] = ()
    duplicate_runtime_processes: int = 0
    local_control_plane_available: bool | None = None
    local_control_auth_configured: bool | None = None
    manual_reason_codes: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", ensure_utc(self.timestamp))
        object.__setattr__(self, "startup_reason_codes", _dedupe_reason_codes(self.startup_reason_codes))
        object.__setattr__(self, "manual_reason_codes", _dedupe_reason_codes(self.manual_reason_codes))

    def to_dict(self) -> dict[str, Any]:
        return {
            "correlation_id": self.correlation_id,
            "timestamp": self.timestamp.isoformat(),
            "symbol": self.symbol,
            "requested_new_trade": self.requested_new_trade,
            "has_open_positions": self.has_open_positions,
            "codex_available": self.codex_available,
            "news_collector_available": self.news_collector_available,
            "mt5_connected": self.mt5_connected,
            "bridge_message_age_seconds": self.bridge_message_age_seconds,
            "max_bridge_message_age_seconds": self.max_bridge_message_age_seconds,
            "reconciliation_pending_count": self.reconciliation_pending_count,
            "reconciliation_deferred_count": self.reconciliation_deferred_count,
            "telegram_control_available": self.telegram_control_available,
            "startup_degraded": self.startup_degraded,
            "startup_reason_codes": list(self.startup_reason_codes),
            "duplicate_runtime_processes": self.duplicate_runtime_processes,
            "local_control_plane_available": self.local_control_plane_available,
            "local_control_auth_configured": self.local_control_auth_configured,
            "manual_reason_codes": list(self.manual_reason_codes),
            "metadata": _json_safe(self.metadata),
        }


@dataclass(frozen=True, slots=True)
class LLMFailoverDecision:
    """One bounded decision produced when LLM or runtime operation degrades."""

    correlation_id: str
    request_id: str
    task_type: str
    timestamp: datetime
    mode: FallbackMode
    reason_code: str
    reason_codes: tuple[str, ...]
    allow_new_trades: bool
    allow_manage_open_positions: bool
    manage_open_positions_only: bool
    queue_context_analysis: bool
    review_required: bool
    pause_service: bool
    stale_request: bool
    retry_scheduled: bool
    retry_delay_seconds: float | None
    queued_request_path: Path | None
    reason_details: str
    operator_summary: str
    audit_message: str
    source: str = "llm"

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", ensure_utc(self.timestamp))
        object.__setattr__(self, "reason_codes", _dedupe_reason_codes(self.reason_codes))

    def to_dict(self) -> dict[str, Any]:
        return {
            "correlation_id": self.correlation_id,
            "request_id": self.request_id,
            "task_type": self.task_type,
            "timestamp": self.timestamp.isoformat(),
            "mode": self.mode.value,
            "reason_code": self.reason_code,
            "reason_codes": list(self.reason_codes),
            "allow_new_trades": self.allow_new_trades,
            "allow_manage_open_positions": self.allow_manage_open_positions,
            "manage_open_positions_only": self.manage_open_positions_only,
            "queue_context_analysis": self.queue_context_analysis,
            "review_required": self.review_required,
            "pause_service": self.pause_service,
            "stale_request": self.stale_request,
            "retry_scheduled": self.retry_scheduled,
            "retry_delay_seconds": self.retry_delay_seconds,
            "queued_request_path": str(self.queued_request_path) if self.queued_request_path else None,
            "reason_details": self.reason_details,
            "operator_summary": self.operator_summary,
            "audit_message": self.audit_message,
            "source": self.source,
            "notification_severity": self.notification_severity,
            "monitoring_only": self.monitoring_only,
        }

    @property
    def notification_severity(self) -> str:
        if self.pause_service:
            return "CRITICAL"
        if not self.allow_new_trades and not self.allow_manage_open_positions:
            return "ERROR"
        if self.review_required or self.manage_open_positions_only or not self.allow_new_trades:
            return "WARNING"
        return "INFO"

    @property
    def monitoring_only(self) -> bool:
        return (not self.allow_new_trades) and self.allow_manage_open_positions


@dataclass(frozen=True, slots=True)
class LLMInvocationOutcome:
    """Outcome of an LLM request executed under failover policy."""

    success: bool
    correlation_id: str
    request_id: str
    attempts: int
    response: Any | None = None
    failover_decision: LLMFailoverDecision | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "success": self.success,
            "correlation_id": self.correlation_id,
            "request_id": self.request_id,
            "attempts": self.attempts,
            "response": _json_safe(self.response),
            "failover_decision": _json_safe(self.failover_decision),
        }


class LLMFailoverController:
    """Applies deterministic retries and conservative failover modes."""

    def __init__(
        self,
        policy: LLMFailoverPolicy,
        *,
        logger: logging.Logger | None = None,
        audit_hook: AuditHook | None = None,
        sleep_fn: SleepFn | None = None,
        now_fn: NowFn | None = None,
    ) -> None:
        self.policy = policy
        self.logger = logger or logging.getLogger(__name__)
        self.audit_hook = audit_hook
        self.sleep_fn = sleep_fn or time.sleep
        self.now_fn = now_fn or utc_now
        self.audit_logger = FailoverAuditLogger(policy.audit_log_path, logger=self.logger)

    def execute_with_failover(
        self,
        request: RequestFn,
        *,
        context: LLMRequestContext,
    ) -> LLMInvocationOutcome:
        if self._is_stale(context):
            decision = self.apply_failover(
                context=context,
                reason_code="STALE_REQUEST",
                reason_details="Request exceeded stale threshold before dispatch.",
                stale_request=True,
                attempts=0,
                source="llm",
            )
            return LLMInvocationOutcome(
                success=False,
                correlation_id=context.correlation_id,
                request_id=context.request_id,
                attempts=0,
                failover_decision=decision,
            )

        max_attempts = max(1, self.policy.backoff_policy.max_attempts)
        for attempt in range(1, max_attempts + 1):
            try:
                response = request(attempt)
                return LLMInvocationOutcome(
                    success=True,
                    correlation_id=context.correlation_id,
                    request_id=context.request_id,
                    attempts=attempt,
                    response=response,
                )
            except Exception as exc:
                reason_code = self.classify_failure(exc)
                if self.policy.backoff_policy.should_retry(reason_code, attempt=attempt):
                    schedule = self.policy.backoff_policy.schedule(attempt, now=self.now_fn())
                    if self._would_be_stale_after_delay(context, schedule):
                        decision = self.apply_failover(
                            context=context,
                            reason_code="STALE_REQUEST",
                            reason_details=(
                                f"Retry delay would exceed stale threshold after {reason_code.lower()}."
                            ),
                            stale_request=True,
                            attempts=attempt,
                            source="llm",
                        )
                        return LLMInvocationOutcome(
                            success=False,
                            correlation_id=context.correlation_id,
                            request_id=context.request_id,
                            attempts=attempt,
                            failover_decision=decision,
                        )
                    self._record_retry(
                        context=context,
                        reason_code=reason_code,
                        reason_details=str(exc),
                        schedule=schedule,
                        attempt=attempt,
                    )
                    if schedule.delay_seconds > 0:
                        self.sleep_fn(schedule.delay_seconds)
                    continue

                decision = self.apply_failover(
                    context=context,
                    reason_code=reason_code,
                    reason_details=str(exc),
                    attempts=attempt,
                    source="llm",
                )
                return LLMInvocationOutcome(
                    success=False,
                    correlation_id=context.correlation_id,
                    request_id=context.request_id,
                    attempts=attempt,
                    failover_decision=decision,
                )

        decision = self.apply_failover(
            context=context,
            reason_code="UNKNOWN_ERROR",
            reason_details="Reached unexpected failover termination.",
            attempts=max_attempts,
            source="llm",
        )
        return LLMInvocationOutcome(
            success=False,
            correlation_id=context.correlation_id,
            request_id=context.request_id,
            attempts=max_attempts,
            failover_decision=decision,
        )

    def evaluate_operational_snapshot(
        self,
        snapshot: OperationalFailoverSnapshot,
    ) -> LLMFailoverDecision | None:
        reason_codes = self._derive_operational_reason_codes(snapshot)
        if not reason_codes:
            return None
        context = LLMRequestContext(
            correlation_id=snapshot.correlation_id,
            request_id=f"{snapshot.correlation_id}:runtime-failover",
            task_type="runtime_operational_failover",
            created_at=snapshot.timestamp,
            symbol=snapshot.symbol,
            requested_new_trade=snapshot.requested_new_trade,
            has_open_positions=snapshot.has_open_positions,
            metadata=snapshot.metadata,
        )
        reason_details = self._build_runtime_reason_details(snapshot, reason_codes)
        return self.apply_failover(
            context=context,
            reason_code=reason_codes[0],
            reason_codes=reason_codes,
            reason_details=reason_details,
            attempts=0,
            source="operational",
        )

    def combine_decisions(
        self,
        *decisions: LLMFailoverDecision,
        context: LLMRequestContext,
    ) -> LLMFailoverDecision | None:
        active = [decision for decision in decisions if decision is not None]
        if not active:
            return None
        strictest_existing = max(
            active,
            key=lambda item: resolve_fallback_behavior(item.mode).escalation_rank,
        )
        reason_codes = _dedupe_reason_codes(*(item.reason_codes for item in active))
        behavior = self._behavior_for_reasons(
            reason_codes,
            requested_new_trade=context.requested_new_trade,
        )
        queued_request_path = next(
            (item.queued_request_path for item in active if item.queued_request_path is not None),
            None,
        )
        reason_details = " | ".join(
            item.reason_details.strip()
            for item in active
            if item.reason_details.strip()
        )
        operator_summary = self._build_operator_summary(
            source="combined",
            context=context,
            reason_codes=reason_codes,
            behavior=behavior,
        )
        audit_message = self._build_audit_message(
            context=context,
            reason_codes=reason_codes,
            behavior=behavior,
            queued_request_path=queued_request_path,
        )
        retry_delays = [
            float(item.retry_delay_seconds)
            for item in active
            if item.retry_delay_seconds is not None
        ]
        return LLMFailoverDecision(
            correlation_id=context.correlation_id,
            request_id=context.request_id,
            task_type=context.task_type,
            timestamp=self.now_fn(),
            mode=behavior.mode,
            reason_code=strictest_existing.reason_code,
            reason_codes=reason_codes,
            allow_new_trades=behavior.allow_new_trades,
            allow_manage_open_positions=behavior.allow_manage_open_positions,
            manage_open_positions_only=behavior.manage_open_positions_only,
            queue_context_analysis=behavior.queue_context_analysis,
            review_required=behavior.review_required,
            pause_service=behavior.pause_service,
            stale_request=any(item.stale_request for item in active),
            retry_scheduled=any(item.retry_scheduled for item in active),
            retry_delay_seconds=max(retry_delays) if retry_delays else None,
            queued_request_path=queued_request_path,
            reason_details=reason_details,
            operator_summary=operator_summary,
            audit_message=audit_message,
            source="combined",
        )

    def apply_failover(
        self,
        *,
        context: LLMRequestContext,
        reason_code: str,
        reason_details: str,
        attempts: int,
        stale_request: bool = False,
        reason_codes: tuple[str, ...] | None = None,
        source: str = "llm",
    ) -> LLMFailoverDecision:
        normalized_reason_codes = _dedupe_reason_codes(reason_codes or (), reason_code)
        behavior = self._behavior_for_reasons(
            normalized_reason_codes,
            requested_new_trade=context.requested_new_trade,
        )
        queued_request_path = (
            self._queue_context_request(context, normalized_reason_codes[0], reason_details)
            if behavior.queue_context_analysis
            else None
        )
        operator_summary = self._build_operator_summary(
            source=source,
            context=context,
            reason_codes=normalized_reason_codes,
            behavior=behavior,
        )
        audit_message = self._build_audit_message(
            context=context,
            reason_codes=normalized_reason_codes,
            behavior=behavior,
            queued_request_path=queued_request_path,
        )
        decision = LLMFailoverDecision(
            correlation_id=context.correlation_id,
            request_id=context.request_id,
            task_type=context.task_type,
            timestamp=self.now_fn(),
            mode=behavior.mode,
            reason_code=normalized_reason_codes[0],
            reason_codes=normalized_reason_codes,
            allow_new_trades=behavior.allow_new_trades,
            allow_manage_open_positions=behavior.allow_manage_open_positions,
            manage_open_positions_only=behavior.manage_open_positions_only,
            queue_context_analysis=behavior.queue_context_analysis,
            review_required=behavior.review_required,
            pause_service=behavior.pause_service,
            stale_request=stale_request,
            retry_scheduled=False,
            retry_delay_seconds=None,
            queued_request_path=queued_request_path,
            reason_details=reason_details,
            operator_summary=operator_summary,
            audit_message=audit_message,
            source=source,
        )
        self._audit(
            event_type="llm_failover_applied" if source == "llm" else "runtime_failover_applied",
            correlation_id=context.correlation_id,
            source=source,
            summary=decision.operator_summary,
            reason_codes=decision.reason_codes,
            mode=decision.mode.value,
            payload={
                "attempts": attempts,
                "decision": decision.to_dict(),
                "context": context.to_dict(),
            },
        )
        self.logger.warning(
            "failover applied source=%s correlation_id=%s request_id=%s reasons=%s mode=%s",
            source,
            context.correlation_id,
            context.request_id,
            ",".join(decision.reason_codes),
            decision.mode.value,
        )
        return decision

    def classify_failure(self, exc: Exception) -> str:
        message = str(exc).lower()
        if isinstance(exc, CodexRateLimitError) or "rate limit" in message:
            return "RATE_LIMIT"
        if isinstance(exc, (TimeoutError, CodexTimeoutError)) or "timeout" in message:
            return "TIMEOUT"
        if isinstance(exc, CodexResponseParseError):
            return "MALFORMED_RESPONSE"
        if "transport is not configured" in message or "service unavailable" in message:
            return "CODEX_UNAVAILABLE"
        if "not configured" in message or "unavailable" in message or "connection" in message:
            return "UNAVAILABLE"
        return "UNKNOWN_ERROR"

    def _derive_operational_reason_codes(
        self,
        snapshot: OperationalFailoverSnapshot,
    ) -> tuple[str, ...]:
        reasons: list[str] = []
        if snapshot.codex_available is False:
            reasons.append("CODEX_UNAVAILABLE")
        if snapshot.news_collector_available is False:
            reasons.append("NEWS_COLLECTOR_UNAVAILABLE")
        if snapshot.mt5_connected is False:
            reasons.append("MT5_DISCONNECTED")
        if (
            snapshot.bridge_message_age_seconds is not None
            and snapshot.max_bridge_message_age_seconds is not None
            and snapshot.bridge_message_age_seconds > snapshot.max_bridge_message_age_seconds
        ):
            reasons.append("STALE_BRIDGE_MESSAGES")
        if snapshot.reconciliation_pending_count >= self.policy.reconciliation_pending_threshold:
            reasons.append("REPEATED_RECONCILIATION_PENDING")
        if snapshot.reconciliation_deferred_count >= self.policy.reconciliation_deferred_threshold:
            reasons.append("REPEATED_RECONCILIATION_DEFERRED")
        if snapshot.telegram_control_available is False:
            reasons.append("TELEGRAM_CONTROL_UNAVAILABLE")
        if snapshot.startup_degraded:
            reasons.append("STARTUP_SELF_CHECK_DEGRADED")
        if snapshot.duplicate_runtime_processes >= self.policy.duplicate_runtime_process_threshold:
            reasons.append("DUPLICATE_RUNTIME_PROCESSES")
        if snapshot.local_control_plane_available is False:
            reasons.append("LOCAL_CONTROL_PLANE_DEGRADED")
        if snapshot.local_control_auth_configured is False:
            reasons.append("LOCAL_CONTROL_AUTH_UNAVAILABLE")
        return _dedupe_reason_codes(reasons, snapshot.startup_reason_codes, snapshot.manual_reason_codes)

    def _build_runtime_reason_details(
        self,
        snapshot: OperationalFailoverSnapshot,
        reason_codes: tuple[str, ...],
    ) -> str:
        details = {
            "reason_codes": list(reason_codes),
            "mt5_connected": snapshot.mt5_connected,
            "bridge_message_age_seconds": snapshot.bridge_message_age_seconds,
            "max_bridge_message_age_seconds": snapshot.max_bridge_message_age_seconds,
            "reconciliation_pending_count": snapshot.reconciliation_pending_count,
            "reconciliation_deferred_count": snapshot.reconciliation_deferred_count,
            "telegram_control_available": snapshot.telegram_control_available,
            "startup_degraded": snapshot.startup_degraded,
            "startup_reason_codes": list(snapshot.startup_reason_codes),
            "duplicate_runtime_processes": snapshot.duplicate_runtime_processes,
            "local_control_plane_available": snapshot.local_control_plane_available,
            "local_control_auth_configured": snapshot.local_control_auth_configured,
            "metadata": snapshot.metadata,
        }
        return json.dumps(_json_safe(details), sort_keys=True)

    def _behavior_for_reasons(
        self,
        reason_codes: tuple[str, ...],
        *,
        requested_new_trade: bool,
    ) -> FallbackBehavior:
        modes = [self.policy.mode_for_reason(code) for code in reason_codes] or [self.policy.default_mode]
        selected_mode = strictest_fallback_mode(modes)
        if (
            self.policy.critical_context_required_for_new_entries
            and requested_new_trade
            and any(code in _CONTEXT_CRITICAL_REASON_CODES for code in reason_codes)
            and resolve_fallback_behavior(selected_mode).allow_new_trades
        ):
            selected_mode = FallbackMode.REVIEW_REQUIRED
        return resolve_fallback_behavior(selected_mode)

    def _is_stale(self, context: LLMRequestContext) -> bool:
        age_seconds = (self.now_fn() - context.created_at).total_seconds()
        return age_seconds > self.policy.stale_request_after_seconds

    def _would_be_stale_after_delay(
        self,
        context: LLMRequestContext,
        schedule: RetrySchedule,
    ) -> bool:
        future_age_seconds = (schedule.retry_at - context.created_at).total_seconds()
        return future_age_seconds > self.policy.stale_request_after_seconds

    def _record_retry(
        self,
        *,
        context: LLMRequestContext,
        reason_code: str,
        reason_details: str,
        schedule: RetrySchedule,
        attempt: int,
    ) -> None:
        behavior = self._behavior_for_reasons((reason_code,), requested_new_trade=context.requested_new_trade)
        summary = (
            f"Retry scheduled for degraded LLM request reason={reason_code} attempt={attempt} "
            f"delay_seconds={schedule.delay_seconds:.2f} default_mode_if_exhausted={behavior.mode.value}"
        )
        self._audit(
            event_type="llm_retry_scheduled",
            correlation_id=context.correlation_id,
            source="llm",
            summary=summary,
            reason_codes=(reason_code,),
            mode=behavior.mode.value,
            payload={
                "request_id": context.request_id,
                "task_type": context.task_type,
                "reason_details": reason_details,
                "attempt": attempt,
                "schedule": schedule.to_dict(),
            },
        )
        self.logger.info(
            "LLM retry scheduled correlation_id=%s request_id=%s reason=%s delay=%.2f",
            context.correlation_id,
            context.request_id,
            reason_code,
            schedule.delay_seconds,
        )

    def _queue_context_request(
        self,
        context: LLMRequestContext,
        reason_code: str,
        reason_details: str,
    ) -> Path:
        self.policy.queue_dir.mkdir(parents=True, exist_ok=True)
        queue_path = self.policy.queue_dir / f"{context.request_id}.json"
        if queue_path.exists():
            return queue_path
        payload = {
            "queued_at": self.now_fn().isoformat(),
            "correlation_id": context.correlation_id,
            "request_id": context.request_id,
            "task_type": context.task_type,
            "symbol": context.symbol,
            "reason_code": reason_code,
            "reason_details": reason_details,
            "context": context.to_dict(),
        }
        temp_path = queue_path.with_suffix(".json.tmp")
        temp_path.write_text(json.dumps(_json_safe(payload), sort_keys=True), encoding="utf-8")
        temp_path.replace(queue_path)
        return queue_path

    def _build_operator_summary(
        self,
        *,
        source: str,
        context: LLMRequestContext,
        reason_codes: tuple[str, ...],
        behavior: FallbackBehavior,
    ) -> str:
        symbol = context.symbol or "UNKNOWN"
        monitoring_only = (not behavior.allow_new_trades) and behavior.allow_manage_open_positions
        return (
            f"{source.upper()} failover -> {behavior.mode.value} for {context.task_type} "
            f"symbol={symbol}; reasons={','.join(reason_codes)}; "
            f"new_trades={'allowed' if behavior.allow_new_trades else 'blocked'}; "
            f"open_position_management={'allowed' if behavior.allow_manage_open_positions else 'blocked'}; "
            f"manage_open_positions_only={'yes' if behavior.manage_open_positions_only else 'no'}; "
            f"monitoring_only={'yes' if monitoring_only else 'no'}"
        )

    def _build_audit_message(
        self,
        *,
        context: LLMRequestContext,
        reason_codes: tuple[str, ...],
        behavior: FallbackBehavior,
        queued_request_path: Path | None,
    ) -> str:
        queue_note = f"; queue={queued_request_path}" if queued_request_path is not None else ""
        return (
            f"Failover mode {behavior.mode.value} applied for task={context.task_type}; "
            f"reasons={','.join(reason_codes)}; "
            f"new_trades={'allow' if behavior.allow_new_trades else 'block'}; "
            f"manage_open_positions={'allow' if behavior.allow_manage_open_positions else 'block'}"
            f"{queue_note}"
        )

    def _audit(
        self,
        *,
        event_type: str,
        correlation_id: str,
        source: str,
        summary: str,
        reason_codes: tuple[str, ...],
        mode: str | None,
        payload: dict[str, Any],
    ) -> None:
        record = self.audit_logger.record(
            event_type=event_type,
            correlation_id=correlation_id,
            source=source,
            summary=summary,
            reason_codes=reason_codes,
            mode=mode,
            payload=payload,
        )
        if self.audit_hook is not None:
            try:
                self.audit_hook(record)
            except Exception as exc:  # pragma: no cover - defensive audit hook path
                self.logger.warning("LLM failover audit hook failed: %s", exc)


__all__ = [
    "LLMFailoverController",
    "LLMFailoverDecision",
    "LLMFailoverPolicy",
    "LLMInvocationOutcome",
    "LLMRequestContext",
    "OperationalFailoverSnapshot",
    "load_failover_policy",
]
