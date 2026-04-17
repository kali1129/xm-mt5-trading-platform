"""Strict response parsing for bounded Codex integrations."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from typing import Any


ALLOWED_LIVE_GATES = {"ALLOW", "BLOCK", "REDUCE_RISK", "REVIEW"}
ALLOWED_IMPACT_LEVELS = {"low", "medium", "high"}


class CodexResponseParseError(ValueError):
    """Raised when a Codex response does not match the required schema."""


def _strip_code_fences(raw: str) -> str:
    text = raw.strip()
    if not text.startswith("```"):
        return text
    lines = text.splitlines()
    if lines and lines[0].startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines).strip()


def _load_json_object(raw: str) -> dict[str, Any]:
    try:
        payload = json.loads(_strip_code_fences(raw))
    except json.JSONDecodeError as exc:
        raise CodexResponseParseError("Response is not valid JSON.") from exc
    if not isinstance(payload, dict):
        raise CodexResponseParseError("Response root must be a JSON object.")
    return payload


def _require_only_keys(payload: dict[str, Any], *, allowed: set[str], context: str) -> None:
    extra = set(payload) - allowed
    if extra:
        raise CodexResponseParseError(f"{context} contains unsupported keys: {sorted(extra)}")


def _require_string(payload: dict[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise CodexResponseParseError(f"{key} must be a non-empty string.")
    return value.strip()


def _optional_string(payload: dict[str, Any], key: str, default: str = "") -> str:
    value = payload.get(key, default)
    if value is None:
        return default
    if not isinstance(value, str):
        raise CodexResponseParseError(f"{key} must be a string.")
    return value


def _require_max_length(value: str, *, key: str, max_length: int) -> str:
    if len(value) > max_length:
        raise CodexResponseParseError(f"{key} exceeds maximum length {max_length}.")
    return value


def _require_string_list(
    payload: dict[str, Any],
    key: str,
    *,
    min_items: int = 1,
    max_items: int | None = None,
) -> tuple[str, ...]:
    value = payload.get(key)
    if not isinstance(value, list):
        raise CodexResponseParseError(f"{key} must be a string array.")
    if len(value) < min_items:
        raise CodexResponseParseError(f"{key} must contain at least {min_items} items.")
    if max_items is not None and len(value) > max_items:
        raise CodexResponseParseError(f"{key} must contain at most {max_items} items.")
    clean: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            raise CodexResponseParseError(f"{key}[{index}] must be a non-empty string.")
        clean.append(item.strip())
    return tuple(clean)


def _optional_string_list(payload: dict[str, Any], key: str) -> tuple[str, ...]:
    value = payload.get(key, [])
    if not isinstance(value, list):
        raise CodexResponseParseError(f"{key} must be a string array.")
    clean: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            raise CodexResponseParseError(f"{key}[{index}] must be a non-empty string.")
        clean.append(item.strip())
    return tuple(clean)


def _optional_int(payload: dict[str, Any], key: str, default: int) -> int:
    value = payload.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool):
        raise CodexResponseParseError(f"{key} must be an integer.")
    return value


def _require_confidence(payload: dict[str, Any]) -> dict[str, Any]:
    value = payload.get("confidence_info")
    if not isinstance(value, dict):
        raise CodexResponseParseError("confidence_info must be an object.")
    score = value.get("score", 0.0)
    if not isinstance(score, (int, float)) or isinstance(score, bool):
        raise CodexResponseParseError("confidence_info.score must be numeric.")
    if score < 0.0 or score > 1.0:
        raise CodexResponseParseError("confidence_info.score must be between 0 and 1.")
    source = value.get("source", "codex")
    if not isinstance(source, str) or not source.strip():
        raise CodexResponseParseError("confidence_info.source must be a non-empty string.")
    notes = value.get("notes", [])
    if not isinstance(notes, list):
        raise CodexResponseParseError("confidence_info.notes must be a string array.")
    clean_notes: list[str] = []
    for index, item in enumerate(notes):
        if not isinstance(item, str):
            raise CodexResponseParseError(f"confidence_info.notes[{index}] must be a string.")
        clean_notes.append(item)
    return {
        "score": float(score),
        "source": source.strip(),
        "notes": clean_notes,
    }


@dataclass(frozen=True, slots=True)
class ParsedCodexLiveResponse:
    """Strictly parsed live-context response."""

    correlation_id: str
    decision_gate: str
    impact_level: str
    reasons: tuple[str, ...]
    source_count: int
    valid_for_minutes: int
    summary: str
    confidence_info: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ParsedCodexAdvisoryResponse:
    """Strictly parsed advisory response for non-live workflows."""

    correlation_id: str
    classification: str
    summary: str
    reasons: tuple[str, ...]
    bounded_actions: tuple[str, ...]
    confidence_info: dict[str, Any] = field(default_factory=dict)


class CodexResponseParser:
    """Parses Codex responses into bounded typed objects."""

    def parse_live_context_response(
        self,
        raw: str,
        *,
        expected_correlation_id: str,
    ) -> ParsedCodexLiveResponse:
        payload = _load_json_object(raw)
        _require_only_keys(
            payload,
            allowed={
                "correlation_id",
                "decision_gate",
                "impact_level",
                "reasons",
                "source_count",
                "valid_for_minutes",
                "summary",
                "confidence_info",
            },
            context="live_context_response",
        )
        correlation_id = _require_string(payload, "correlation_id")
        if correlation_id != expected_correlation_id:
            raise CodexResponseParseError("correlation_id does not match the request.")
        decision_gate = _require_string(payload, "decision_gate").upper()
        if decision_gate not in ALLOWED_LIVE_GATES:
            raise CodexResponseParseError(
                f"decision_gate must be one of {sorted(ALLOWED_LIVE_GATES)}."
            )
        impact_level = _optional_string(payload, "impact_level", "medium").lower()
        if impact_level not in ALLOWED_IMPACT_LEVELS:
            raise CodexResponseParseError(
                f"impact_level must be one of {sorted(ALLOWED_IMPACT_LEVELS)}."
            )
        source_count = _optional_int(payload, "source_count", 0)
        if source_count < 0:
            raise CodexResponseParseError("source_count must be non-negative.")
        valid_for_minutes = _optional_int(payload, "valid_for_minutes", 5)
        if valid_for_minutes <= 0:
            raise CodexResponseParseError("valid_for_minutes must be positive.")
        if valid_for_minutes > 15:
            raise CodexResponseParseError("valid_for_minutes must not exceed 15.")
        summary = _require_max_length(
            _require_string(payload, "summary"),
            key="summary",
            max_length=240,
        )
        return ParsedCodexLiveResponse(
            correlation_id=correlation_id,
            decision_gate=decision_gate,
            impact_level=impact_level,
            reasons=_require_string_list(payload, "reasons", min_items=1, max_items=8),
            source_count=source_count,
            valid_for_minutes=valid_for_minutes,
            summary=summary,
            confidence_info=_require_confidence(payload),
        )

    def parse_advisory_response(
        self,
        raw: str,
        *,
        expected_correlation_id: str,
        allowed_classifications: set[str] | None = None,
    ) -> ParsedCodexAdvisoryResponse:
        payload = _load_json_object(raw)
        _require_only_keys(
            payload,
            allowed={
                "correlation_id",
                "classification",
                "summary",
                "reasons",
                "bounded_actions",
                "confidence_info",
            },
            context="advisory_response",
        )
        correlation_id = _require_string(payload, "correlation_id")
        if correlation_id != expected_correlation_id:
            raise CodexResponseParseError("correlation_id does not match the request.")
        classification = _require_string(payload, "classification").upper()
        if allowed_classifications is not None and classification not in allowed_classifications:
            raise CodexResponseParseError(
                f"classification must be one of {sorted(allowed_classifications)}."
            )
        return ParsedCodexAdvisoryResponse(
            correlation_id=correlation_id,
            classification=classification,
            summary=_require_max_length(_require_string(payload, "summary"), key="summary", max_length=500),
            reasons=_require_string_list(payload, "reasons", min_items=1, max_items=8),
            bounded_actions=_optional_string_list(payload, "bounded_actions"),
            confidence_info=_require_confidence(payload),
        )
