"""Structured deterministic prompt templates for bounded Codex workflows."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
import json
from typing import Any, Sequence

PROMPT_VERSION = "2026-04-05"


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _json_dump(payload: dict[str, Any]) -> str:
    return json.dumps(payload, indent=2, sort_keys=True)


@dataclass(frozen=True, slots=True)
class CodexPromptEnvelope:
    """One deterministic prompt envelope with explicit schema and context."""

    task_type: str
    correlation_id: str
    created_at: datetime
    prompt: str
    prompt_version: str = PROMPT_VERSION
    schema_name: str = ""
    request_payload: dict[str, Any] = field(default_factory=dict)
    request_summary: dict[str, Any] = field(default_factory=dict)
    response_schema: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "created_at", _ensure_utc(self.created_at))

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_type": self.task_type,
            "correlation_id": self.correlation_id,
            "created_at": self.created_at.isoformat(),
            "prompt_version": self.prompt_version,
            "schema_name": self.schema_name,
            "prompt": self.prompt,
            "request_payload": dict(self.request_payload),
            "request_summary": dict(self.request_summary),
            "response_schema": dict(self.response_schema),
        }


class CodexPromptBuilder:
    """Builds deterministic prompt strings for bounded Codex tasks."""

    def __init__(self) -> None:
        self.live_gate_schema = {
            "correlation_id": {"type": "string", "required": True},
            "decision_gate": {
                "type": "string",
                "allowed": ["ALLOW", "BLOCK", "REDUCE_RISK", "REVIEW"],
            },
            "impact_level": {
                "type": "string",
                "allowed": ["low", "medium", "high"],
            },
            "reasons": {"type": "array<string>", "min_items": 1, "max_items": 5},
            "source_count": {"type": "integer", "min": 0},
            "valid_for_minutes": {"type": "integer", "min": 1, "max": 15},
            "summary": {"type": "string", "max_length": 240},
            "confidence_info": {
                "type": "object",
                "required_keys": ["score", "source", "notes"],
            },
        }

    def _prompt_lines(
        self,
        *,
        task_type: str,
        correlation_id: str,
        schema_name: str,
        instructions: Sequence[str],
        request_payload: dict[str, Any],
        request_summary: dict[str, Any],
        response_schema: dict[str, Any],
    ) -> str:
        lines = [
            "ROLE=CODEX_BOUNDED_ANALYST",
            f"PROMPT_VERSION={PROMPT_VERSION}",
            f"TASK_TYPE={task_type}",
            f"SCHEMA_NAME={schema_name}",
            f"CORRELATION_ID={correlation_id}",
            "GLOBAL_RULES:",
            "1. Advisory only. Never place trades.",
            "2. Never widen live risk limits or bypass the risk engine.",
            "3. Return JSON only. Do not include markdown or commentary.",
            "4. If context is insufficient or conflicting, prefer conservative outputs.",
            "TASK_RULES:",
        ]
        lines.extend(f"- {instruction}" for instruction in instructions)
        lines.extend(
            [
                "RESPONSE_SCHEMA_JSON:",
                _json_dump(response_schema),
                "REQUEST_SUMMARY_JSON:",
                _json_dump(request_summary),
                "REQUEST_CONTEXT_JSON:",
                _json_dump(request_payload),
                "RETURN_JSON_ONLY=true",
            ]
        )
        return "\n".join(lines)

    @staticmethod
    def _live_context_summary(
        *,
        symbol: str,
        headlines: Sequence[dict[str, Any]],
        anomaly_signals: Sequence[str],
        log_lines: Sequence[str],
        market_context: dict[str, Any],
    ) -> dict[str, Any]:
        market_context_keys = sorted(str(key) for key in market_context)
        missing_market_fields = [
            field_name
            for field_name in ("symbol", "timeframe", "timestamp")
            if not str(market_context.get(field_name, "")).strip()
        ]
        has_signal_inputs = bool(headlines or anomaly_signals or log_lines)
        return {
            "symbol": symbol,
            "headline_count": len(headlines),
            "anomaly_signal_count": len(anomaly_signals),
            "log_line_count": len(log_lines),
            "market_context_keys": market_context_keys,
            "missing_market_fields": missing_market_fields,
            "has_signal_inputs": has_signal_inputs,
            "context_complete": bool(symbol.strip()) and has_signal_inputs and not missing_market_fields,
        }

    @staticmethod
    def _advisory_summary(
        *,
        item_count: int,
        subject: str,
    ) -> dict[str, Any]:
        return {
            "subject": subject,
            "item_count": item_count,
            "context_complete": item_count > 0,
        }

    def build_maintenance_prompt(self, recent_event_lines: Sequence[str]) -> CodexPromptEnvelope:
        correlation_id = "maintenance-preview"
        request_payload = {
            "recent_operational_context": list(recent_event_lines),
        }
        request_summary = self._advisory_summary(
            item_count=len(recent_event_lines),
            subject="recent_operational_context",
        )
        schema = {
            "correlation_id": {"type": "string", "required": True},
            "classification": {
                "type": "string",
                "allowed": ["SUMMARY", "REVIEW_REQUIRED"],
            },
            "summary": {"type": "string", "max_length": 400},
            "reasons": {"type": "array<string>", "min_items": 1, "max_items": 5},
            "bounded_actions": {"type": "array<string>", "min_items": 0, "max_items": 5},
            "confidence_info": {
                "type": "object",
                "required_keys": ["score", "source", "notes"],
            },
        }
        prompt = self._prompt_lines(
            task_type="maintenance_summary",
            correlation_id=correlation_id,
            schema_name="codex_maintenance_summary_v1",
            instructions=[
                "Summarize maintenance context only.",
                "Do not propose live execution actions.",
                "Echo the exact correlation_id in the response.",
            ],
            request_payload=request_payload,
            request_summary=request_summary,
            response_schema=schema,
        )
        return CodexPromptEnvelope(
            task_type="maintenance_summary",
            correlation_id=correlation_id,
            created_at=datetime.now(UTC),
            schema_name="codex_maintenance_summary_v1",
            prompt=prompt,
            request_payload=request_payload,
            request_summary=request_summary,
            response_schema=schema,
        )

    def build_live_context_prompt(
        self,
        *,
        correlation_id: str,
        symbol: str,
        headlines: Sequence[dict[str, Any]],
        anomaly_signals: Sequence[str],
        log_lines: Sequence[str],
        market_context: dict[str, Any] | None = None,
    ) -> CodexPromptEnvelope:
        normalized_market_context = dict(market_context or {})
        request_summary = self._live_context_summary(
            symbol=symbol,
            headlines=headlines,
            anomaly_signals=anomaly_signals,
            log_lines=log_lines,
            market_context=normalized_market_context,
        )
        request_payload = {
            "symbol": symbol,
            "headlines": list(headlines),
            "anomaly_signals": list(anomaly_signals),
            "recent_log_lines": list(log_lines),
            "market_context": normalized_market_context,
            "input_summary": request_summary,
        }
        prompt = self._prompt_lines(
            task_type="live_context_review",
            correlation_id=correlation_id,
            schema_name="codex_live_context_v2",
            instructions=[
                "Choose exactly one decision_gate from the allowed values.",
                "Use only the supplied context. Do not invent market data.",
                "If signals conflict or freshness is doubtful, return REVIEW.",
                "If request_summary.context_complete is false, return REVIEW with reason CONTEXT_INCOMPLETE.",
                "Echo the exact correlation_id in the response.",
            ],
            request_payload=request_payload,
            request_summary=request_summary,
            response_schema=self.live_gate_schema,
        )
        return CodexPromptEnvelope(
            task_type="live_context_review",
            correlation_id=correlation_id,
            created_at=datetime.now(UTC),
            schema_name="codex_live_context_v2",
            prompt=prompt,
            request_payload=request_payload,
            request_summary=request_summary,
            response_schema=self.live_gate_schema,
        )

    def build_anomaly_explanation_prompt(
        self,
        *,
        correlation_id: str,
        anomaly_type: str,
        evidence: dict[str, Any],
    ) -> CodexPromptEnvelope:
        schema = {
            "correlation_id": {"type": "string", "required": True},
            "classification": {
                "type": "string",
                "allowed": ["KNOWN_ISSUE", "ENVIRONMENTAL", "DATA_QUALITY", "REVIEW_REQUIRED"],
            },
            "summary": {"type": "string", "max_length": 400},
            "reasons": {"type": "array<string>", "min_items": 1, "max_items": 5},
            "bounded_actions": {"type": "array<string>", "min_items": 0, "max_items": 5},
            "confidence_info": {
                "type": "object",
                "required_keys": ["score", "source", "notes"],
            },
        }
        request_payload = {
            "anomaly_type": anomaly_type,
            "evidence": dict(evidence),
        }
        request_summary = self._advisory_summary(
            item_count=len(request_payload["evidence"]),
            subject=anomaly_type,
        )
        prompt = self._prompt_lines(
            task_type="anomaly_explanation",
            correlation_id=correlation_id,
            schema_name="codex_anomaly_explanation_v1",
            instructions=[
                "Explain the anomaly conservatively.",
                "Bounded actions may only describe investigation steps.",
                "Echo the exact correlation_id in the response.",
            ],
            request_payload=request_payload,
            request_summary=request_summary,
            response_schema=schema,
        )
        return CodexPromptEnvelope(
            task_type="anomaly_explanation",
            correlation_id=correlation_id,
            created_at=datetime.now(UTC),
            schema_name="codex_anomaly_explanation_v1",
            prompt=prompt,
            request_payload=request_payload,
            request_summary=request_summary,
            response_schema=schema,
        )

    def build_log_summary_prompt(
        self,
        *,
        correlation_id: str,
        log_lines: Sequence[str],
    ) -> CodexPromptEnvelope:
        schema = {
            "correlation_id": {"type": "string", "required": True},
            "classification": {
                "type": "string",
                "allowed": ["SUMMARY", "REVIEW_REQUIRED"],
            },
            "summary": {"type": "string", "max_length": 500},
            "reasons": {"type": "array<string>", "min_items": 1, "max_items": 5},
            "bounded_actions": {"type": "array<string>", "min_items": 0, "max_items": 5},
            "confidence_info": {
                "type": "object",
                "required_keys": ["score", "source", "notes"],
            },
        }
        request_payload = {"recent_log_lines": list(log_lines)}
        request_summary = self._advisory_summary(
            item_count=len(log_lines),
            subject="recent_log_lines",
        )
        prompt = self._prompt_lines(
            task_type="log_summary",
            correlation_id=correlation_id,
            schema_name="codex_log_summary_v1",
            instructions=[
                "Summarize only the supplied logs.",
                "Do not recommend live execution changes.",
                "Echo the exact correlation_id in the response.",
            ],
            request_payload=request_payload,
            request_summary=request_summary,
            response_schema=schema,
        )
        return CodexPromptEnvelope(
            task_type="log_summary",
            correlation_id=correlation_id,
            created_at=datetime.now(UTC),
            schema_name="codex_log_summary_v1",
            prompt=prompt,
            request_payload=request_payload,
            request_summary=request_summary,
            response_schema=schema,
        )

    def build_incident_classification_prompt(
        self,
        *,
        correlation_id: str,
        title: str,
        details: Sequence[str],
    ) -> CodexPromptEnvelope:
        schema = {
            "correlation_id": {"type": "string", "required": True},
            "classification": {
                "type": "string",
                "allowed": ["INFO", "WARNING", "CRITICAL_REVIEW", "REVIEW_REQUIRED"],
            },
            "summary": {"type": "string", "max_length": 400},
            "reasons": {"type": "array<string>", "min_items": 1, "max_items": 5},
            "bounded_actions": {"type": "array<string>", "min_items": 0, "max_items": 5},
            "confidence_info": {
                "type": "object",
                "required_keys": ["score", "source", "notes"],
            },
        }
        request_payload = {"title": title, "details": list(details)}
        request_summary = self._advisory_summary(
            item_count=len(details),
            subject=title,
        )
        prompt = self._prompt_lines(
            task_type="incident_classification",
            correlation_id=correlation_id,
            schema_name="codex_incident_classification_v1",
            instructions=[
                "Classify the incident conservatively.",
                "If the impact is uncertain, return REVIEW_REQUIRED or CRITICAL_REVIEW.",
                "Echo the exact correlation_id in the response.",
            ],
            request_payload=request_payload,
            request_summary=request_summary,
            response_schema=schema,
        )
        return CodexPromptEnvelope(
            task_type="incident_classification",
            correlation_id=correlation_id,
            created_at=datetime.now(UTC),
            schema_name="codex_incident_classification_v1",
            prompt=prompt,
            request_payload=request_payload,
            request_summary=request_summary,
            response_schema=schema,
        )

    def build_patch_suggestion_prompt(
        self,
        *,
        correlation_id: str,
        issue_summary: str,
        affected_paths: Sequence[str],
    ) -> CodexPromptEnvelope:
        schema = {
            "correlation_id": {"type": "string", "required": True},
            "classification": {
                "type": "string",
                "allowed": ["PATCH_SUGGESTION_ONLY", "REVIEW_REQUIRED"],
            },
            "summary": {"type": "string", "max_length": 500},
            "reasons": {"type": "array<string>", "min_items": 1, "max_items": 5},
            "bounded_actions": {"type": "array<string>", "min_items": 0, "max_items": 8},
            "confidence_info": {
                "type": "object",
                "required_keys": ["score", "source", "notes"],
            },
        }
        request_payload = {
            "issue_summary": issue_summary,
            "affected_paths": list(affected_paths),
        }
        request_summary = self._advisory_summary(
            item_count=len(affected_paths),
            subject=issue_summary,
        )
        prompt = self._prompt_lines(
            task_type="patch_suggestion",
            correlation_id=correlation_id,
            schema_name="codex_patch_suggestion_v1",
            instructions=[
                "Suggest bounded patch workflow steps only.",
                "Do not produce patches or modify runtime configuration.",
                "Echo the exact correlation_id in the response.",
            ],
            request_payload=request_payload,
            request_summary=request_summary,
            response_schema=schema,
        )
        return CodexPromptEnvelope(
            task_type="patch_suggestion",
            correlation_id=correlation_id,
            created_at=datetime.now(UTC),
            schema_name="codex_patch_suggestion_v1",
            prompt=prompt,
            request_payload=request_payload,
            request_summary=request_summary,
            response_schema=schema,
        )
