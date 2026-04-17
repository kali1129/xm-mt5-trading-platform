"""Bounded Codex integration adapter for live and maintenance workflows."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, is_dataclass
from datetime import UTC, datetime
import json
import logging
from pathlib import Path
import time
from typing import Any

from common.clock import utc_now
from common.ids import new_trace_id
from common.jsonl import append_jsonl
from integrations.codex_guardrails import (
    CodexAdvisoryResult,
    CodexGuardrails,
    CodexLiveInputAssessment,
    CodexLiveDecision,
    CodexRetryPolicy,
    CodexTimeoutError,
)
from integrations.codex_prompt_builder import CodexPromptBuilder, CodexPromptEnvelope
from integrations.codex_response_parser import CodexResponseParseError, CodexResponseParser


TransportLike = Callable[..., Any] | object
AuditHook = Callable[[dict[str, Any]], None]
SleepFn = Callable[[float], None]
PerfCounterFn = Callable[[], float]


def _new_correlation_id(prefix: str) -> str:
    timestamp = utc_now().strftime("%Y%m%dT%H%M%S%fZ")
    suffix = new_trace_id(prefix).split("-", maxsplit=1)[-1]
    return f"{prefix}-{timestamp}-{suffix}"


def _json_safe(value: Any) -> Any:
    if hasattr(value, "to_dict") and callable(value.to_dict):
        return _json_safe(value.to_dict())
    if is_dataclass(value):
        return _json_safe(asdict(value))
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    return value


class CodexMaintenanceAdapter:
    """Conservative adapter that keeps Codex outside the live execution path."""

    def __init__(
        self,
        *,
        transport: TransportLike | None = None,
        prompt_builder: CodexPromptBuilder | None = None,
        response_parser: CodexResponseParser | None = None,
        guardrails: CodexGuardrails | None = None,
        retry_policy: CodexRetryPolicy | None = None,
        logger: logging.Logger | None = None,
        interaction_log_path: Path | None = None,
        audit_hook: AuditHook | None = None,
        default_timeout_seconds: float = 5.0,
        sleep_fn: SleepFn | None = None,
        perf_counter_fn: PerfCounterFn | None = None,
    ) -> None:
        self.transport = transport
        self.prompt_builder = prompt_builder or CodexPromptBuilder()
        self.response_parser = response_parser or CodexResponseParser()
        self.guardrails = guardrails or CodexGuardrails()
        self.retry_policy = retry_policy or CodexRetryPolicy()
        self.logger = logger or logging.getLogger(__name__)
        self.interaction_log_path = interaction_log_path or Path("logs") / "codex_interactions.jsonl"
        self.audit_hook = audit_hook
        self.default_timeout_seconds = default_timeout_seconds
        self.sleep_fn = sleep_fn or time.sleep
        self.perf_counter_fn = perf_counter_fn or time.perf_counter

    @property
    def transport_configured(self) -> bool:
        return self.transport is not None

    def build_prompt(self, recent_event_lines: Sequence[str]) -> str:
        """Compatibility helper retained for startup-time maintenance previews."""

        return self.prompt_builder.build_maintenance_prompt(recent_event_lines).prompt

    def review_live_context(
        self,
        *,
        symbol: str,
        headlines: Sequence[Mapping[str, Any]],
        anomaly_signals: Sequence[str],
        log_lines: Sequence[str],
        market_context: Mapping[str, Any] | None = None,
        correlation_id: str | None = None,
        timeout_seconds: float | None = None,
        allow_fallback: bool = True,
    ) -> CodexLiveDecision:
        envelope = self.prompt_builder.build_live_context_prompt(
            correlation_id=correlation_id or _new_correlation_id("codex-live"),
            symbol=symbol,
            headlines=[dict(item) for item in headlines],
            anomaly_signals=anomaly_signals,
            log_lines=log_lines,
            market_context=dict(market_context or {}),
        )
        input_assessment = self.guardrails.assess_live_context_inputs(
            symbol=symbol,
            headlines=[dict(item) for item in headlines],
            anomaly_signals=anomaly_signals,
            log_lines=log_lines,
            market_context=dict(market_context or {}),
        )
        return self._invoke_live(
            envelope=envelope,
            timeout_seconds=timeout_seconds,
            allow_fallback=allow_fallback,
            input_assessment=input_assessment,
        )

    def explain_anomaly(
        self,
        *,
        anomaly_type: str,
        evidence: Mapping[str, Any],
        correlation_id: str | None = None,
        timeout_seconds: float | None = None,
    ) -> CodexAdvisoryResult:
        envelope = self.prompt_builder.build_anomaly_explanation_prompt(
            correlation_id=correlation_id or _new_correlation_id("codex-anomaly"),
            anomaly_type=anomaly_type,
            evidence=dict(evidence),
        )
        return self._invoke_advisory(envelope=envelope, timeout_seconds=timeout_seconds)

    def summarize_logs(
        self,
        *,
        log_lines: Sequence[str],
        correlation_id: str | None = None,
        timeout_seconds: float | None = None,
    ) -> CodexAdvisoryResult:
        envelope = self.prompt_builder.build_log_summary_prompt(
            correlation_id=correlation_id or _new_correlation_id("codex-logs"),
            log_lines=log_lines,
        )
        return self._invoke_advisory(envelope=envelope, timeout_seconds=timeout_seconds)

    def classify_incident(
        self,
        *,
        title: str,
        details: Sequence[str],
        correlation_id: str | None = None,
        timeout_seconds: float | None = None,
    ) -> CodexAdvisoryResult:
        envelope = self.prompt_builder.build_incident_classification_prompt(
            correlation_id=correlation_id or _new_correlation_id("codex-incident"),
            title=title,
            details=details,
        )
        return self._invoke_advisory(envelope=envelope, timeout_seconds=timeout_seconds)

    def suggest_patch_workflow(
        self,
        *,
        issue_summary: str,
        affected_paths: Sequence[str],
        correlation_id: str | None = None,
        timeout_seconds: float | None = None,
    ) -> CodexAdvisoryResult:
        envelope = self.prompt_builder.build_patch_suggestion_prompt(
            correlation_id=correlation_id or _new_correlation_id("codex-patch"),
            issue_summary=issue_summary,
            affected_paths=affected_paths,
        )
        return self._invoke_advisory(envelope=envelope, timeout_seconds=timeout_seconds)

    def _invoke_live(
        self,
        *,
        envelope: CodexPromptEnvelope,
        timeout_seconds: float | None,
        allow_fallback: bool,
        input_assessment: CodexLiveInputAssessment,
    ) -> CodexLiveDecision:
        max_attempts = max(1, self.retry_policy.max_attempts)
        effective_timeout = timeout_seconds or self.default_timeout_seconds
        if not input_assessment.sufficient:
            fallback = self.guardrails.fallback_live_decision(
                correlation_id=envelope.correlation_id,
                reason="CONTEXT_INCOMPLETE",
            )
            self._record_interaction(
                envelope=envelope,
                attempt=0,
                status="incomplete_context",
                duration_ms=0,
                raw_response=None,
                parsed_response=None,
                result=fallback,
                error={
                    "type": "CodexLiveInputAssessment",
                    "message": input_assessment.summary,
                    "reason_code": "CONTEXT_INCOMPLETE",
                    "input_assessment": input_assessment.to_dict(),
                },
            )
            return fallback
        for attempt in range(1, max_attempts + 1):
            started = self.perf_counter_fn()
            raw_response = None
            try:
                raw_response = self._invoke_transport(
                    prompt=envelope.prompt,
                    timeout_seconds=effective_timeout,
                    correlation_id=envelope.correlation_id,
                    task_type=envelope.task_type,
                )
                self._raise_if_timeout(
                    started=started,
                    timeout_seconds=effective_timeout,
                )
                parsed = self.response_parser.parse_live_context_response(
                    raw_response,
                    expected_correlation_id=envelope.correlation_id,
                )
                result = self.guardrails.validate_live_response(
                    parsed,
                    correlation_id=envelope.correlation_id,
                )
                self._record_interaction(
                    envelope=envelope,
                    attempt=attempt,
                    status="success",
                    duration_ms=self._elapsed_ms(started),
                    raw_response=raw_response,
                    parsed_response=parsed,
                    result=result,
                    error=None,
                )
                return result
            except Exception as exc:
                should_retry = self._should_retry(exc, attempt=attempt, max_attempts=max_attempts)
                reason = self._reason_code(exc)
                if should_retry:
                    delay_seconds = self.retry_policy.delay_for_attempt(attempt)
                    self._record_interaction(
                        envelope=envelope,
                        attempt=attempt,
                        status="retry",
                        duration_ms=self._elapsed_ms(started),
                        raw_response=raw_response,
                        parsed_response=None,
                        result=None,
                        error={
                            "type": type(exc).__name__,
                            "message": str(exc),
                            "reason_code": reason,
                            "retry_in_seconds": delay_seconds,
                        },
                    )
                    if delay_seconds > 0:
                        self.sleep_fn(delay_seconds)
                    continue

                fallback = self.guardrails.fallback_live_decision(
                    correlation_id=envelope.correlation_id,
                    reason=reason,
                )
                if not allow_fallback:
                    self._record_interaction(
                        envelope=envelope,
                        attempt=attempt,
                        status="error",
                        duration_ms=self._elapsed_ms(started),
                        raw_response=raw_response,
                        parsed_response=None,
                        result=None,
                        error={
                            "type": type(exc).__name__,
                            "message": str(exc),
                            "reason_code": reason,
                        },
                    )
                    raise
                self._record_interaction(
                    envelope=envelope,
                    attempt=attempt,
                    status="fallback",
                    duration_ms=self._elapsed_ms(started),
                    raw_response=raw_response,
                    parsed_response=None,
                    result=fallback,
                    error={
                        "type": type(exc).__name__,
                        "message": str(exc),
                        "reason_code": reason,
                    },
                )
                return fallback

        if not allow_fallback:
            raise RuntimeError("Codex live invocation exhausted retries without a response.")
        return self.guardrails.fallback_live_decision(
            correlation_id=envelope.correlation_id,
            reason="CODEX_UNREACHABLE",
        )

    def _invoke_advisory(
        self,
        *,
        envelope: CodexPromptEnvelope,
        timeout_seconds: float | None,
    ) -> CodexAdvisoryResult:
        max_attempts = max(1, self.retry_policy.max_attempts)
        effective_timeout = timeout_seconds or self.default_timeout_seconds
        allowed_classifications = self._allowed_classifications(envelope)

        for attempt in range(1, max_attempts + 1):
            started = time.perf_counter()
            raw_response = None
            try:
                raw_response = self._invoke_transport(
                    prompt=envelope.prompt,
                    timeout_seconds=effective_timeout,
                    correlation_id=envelope.correlation_id,
                    task_type=envelope.task_type,
                )
                self._raise_if_timeout(
                    started=started,
                    timeout_seconds=effective_timeout,
                )
                parsed = self.response_parser.parse_advisory_response(
                    raw_response,
                    expected_correlation_id=envelope.correlation_id,
                    allowed_classifications=allowed_classifications,
                )
                result = self.guardrails.validate_advisory_response(
                    parsed,
                    correlation_id=envelope.correlation_id,
                    task_type=envelope.task_type,
                )
                self._record_interaction(
                    envelope=envelope,
                    attempt=attempt,
                    status="success",
                    duration_ms=self._elapsed_ms(started),
                    raw_response=raw_response,
                    parsed_response=parsed,
                    result=result,
                    error=None,
                )
                return result
            except Exception as exc:
                should_retry = self._should_retry(exc, attempt=attempt, max_attempts=max_attempts)
                reason = self._reason_code(exc)
                if should_retry:
                    delay_seconds = self.retry_policy.delay_for_attempt(attempt)
                    self._record_interaction(
                        envelope=envelope,
                        attempt=attempt,
                        status="retry",
                        duration_ms=self._elapsed_ms(started),
                        raw_response=raw_response,
                        parsed_response=None,
                        result=None,
                        error={
                            "type": type(exc).__name__,
                            "message": str(exc),
                            "reason_code": reason,
                            "retry_in_seconds": delay_seconds,
                        },
                    )
                    if delay_seconds > 0:
                        self.sleep_fn(delay_seconds)
                    continue

                fallback = self.guardrails.fallback_advisory_result(
                    correlation_id=envelope.correlation_id,
                    task_type=envelope.task_type,
                    reason=reason,
                )
                self._record_interaction(
                    envelope=envelope,
                    attempt=attempt,
                    status="fallback",
                    duration_ms=self._elapsed_ms(started),
                    raw_response=raw_response,
                    parsed_response=None,
                    result=fallback,
                    error={
                        "type": type(exc).__name__,
                        "message": str(exc),
                        "reason_code": reason,
                    },
                )
                return fallback

        return self.guardrails.fallback_advisory_result(
            correlation_id=envelope.correlation_id,
            task_type=envelope.task_type,
            reason="CODEX_UNREACHABLE",
        )

    def _invoke_transport(
        self,
        *,
        prompt: str,
        timeout_seconds: float,
        correlation_id: str,
        task_type: str,
    ) -> str:
        if self.transport is None:
            raise RuntimeError("Codex transport is not configured.")

        target = self.transport
        response: Any
        if hasattr(target, "invoke") and callable(getattr(target, "invoke")):
            response = target.invoke(
                prompt=prompt,
                timeout_seconds=timeout_seconds,
                correlation_id=correlation_id,
                task_type=task_type,
            )
        elif hasattr(target, "complete") and callable(getattr(target, "complete")):
            response = target.complete(
                prompt=prompt,
                timeout_seconds=timeout_seconds,
                correlation_id=correlation_id,
                task_type=task_type,
            )
        elif callable(target):
            try:
                response = target(
                    prompt=prompt,
                    timeout_seconds=timeout_seconds,
                    correlation_id=correlation_id,
                    task_type=task_type,
                )
            except TypeError:
                response = target(prompt)
        else:
            raise RuntimeError("Codex transport is not callable.")
        return self._coerce_transport_response(response)

    def _coerce_transport_response(self, response: Any) -> str:
        if isinstance(response, str):
            return response
        if isinstance(response, dict):
            return json.dumps(response)

        output_text = getattr(response, "output_text", None)
        if isinstance(output_text, str):
            return output_text

        text = getattr(response, "text", None)
        if isinstance(text, str):
            return text

        content = getattr(response, "content", None)
        if isinstance(content, str):
            return content

        raise TypeError("Codex transport returned an unsupported response type.")

    def _should_retry(self, exc: Exception, *, attempt: int, max_attempts: int) -> bool:
        if attempt >= max_attempts:
            return False
        if self.guardrails.is_rate_limit_error(exc):
            return True
        if self.guardrails.is_timeout_error(exc):
            return True
        return False

    def _reason_code(self, exc: Exception) -> str:
        if isinstance(exc, CodexResponseParseError):
            return "CODEX_RESPONSE_INVALID"
        if self.guardrails.is_rate_limit_error(exc):
            return "CODEX_RATE_LIMIT"
        if self.guardrails.is_timeout_error(exc):
            return "CODEX_TIMEOUT"
        if isinstance(exc, RuntimeError) and "transport is not configured" in str(exc).lower():
            return "CODEX_TRANSPORT_UNAVAILABLE"
        return "CODEX_TRANSPORT_ERROR"

    def _record_interaction(
        self,
        *,
        envelope: CodexPromptEnvelope,
        attempt: int,
        status: str,
        duration_ms: int,
        raw_response: str | None,
        parsed_response: Any,
        result: Any,
        error: dict[str, Any] | None,
    ) -> None:
        record = {
            "timestamp": utc_now().isoformat(),
            "correlation_id": envelope.correlation_id,
            "task_type": envelope.task_type,
            "schema_name": envelope.schema_name,
            "prompt_version": envelope.prompt_version,
            "status": status,
            "attempt": attempt,
            "duration_ms": duration_ms,
            "prompt": envelope.prompt,
            "request_payload": envelope.request_payload,
            "request_summary": envelope.request_summary,
            "response_schema": envelope.response_schema,
            "raw_response": raw_response,
            "parsed_response": _json_safe(parsed_response),
            "result": _json_safe(result),
            "result_summary": self._result_summary(result),
            "error": _json_safe(error),
        }

        try:
            append_jsonl(self.interaction_log_path, _json_safe(record))
        except OSError as exc:
            self.logger.warning("Failed to write Codex interaction log: %s", exc)

        if self.audit_hook is not None:
            try:
                self.audit_hook(_json_safe(record))
            except Exception as exc:
                self.logger.warning("Codex audit hook failed: %s", exc)

        log_message = (
            "Codex interaction status=%s task=%s correlation_id=%s attempt=%s duration_ms=%s"
        )
        if status == "success":
            self.logger.info(
                log_message,
                status,
                envelope.task_type,
                envelope.correlation_id,
                attempt,
                duration_ms,
            )
        else:
            self.logger.warning(
                log_message,
                status,
                envelope.task_type,
                envelope.correlation_id,
                attempt,
                duration_ms,
            )

    @staticmethod
    def _allowed_classifications(envelope: CodexPromptEnvelope) -> set[str] | None:
        classification = envelope.response_schema.get("classification")
        if not isinstance(classification, dict):
            return None
        allowed = classification.get("allowed")
        if not isinstance(allowed, list):
            return None
        return {str(value).upper() for value in allowed}

    def _elapsed_ms(self, started: float) -> int:
        return int((self.perf_counter_fn() - started) * 1000)

    def _raise_if_timeout(self, *, started: float, timeout_seconds: float) -> None:
        elapsed_seconds = self.perf_counter_fn() - started
        if elapsed_seconds > timeout_seconds:
            raise CodexTimeoutError(
                f"Codex transport exceeded timeout of {timeout_seconds:.2f}s "
                f"(elapsed {elapsed_seconds:.2f}s)."
            )

    @staticmethod
    def _result_summary(result: Any) -> dict[str, Any] | None:
        if result is None:
            return None
        payload = _json_safe(result)
        if not isinstance(payload, dict):
            return {"value": payload}
        summary: dict[str, Any] = {}
        for key in (
            "correlation_id",
            "decision_gate",
            "classification",
            "degraded",
            "fallback_reason",
            "valid_for_minutes",
            "impact_level",
            "summary",
        ):
            if key in payload:
                summary[key] = payload[key]
        return summary
