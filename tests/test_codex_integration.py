from __future__ import annotations

import json

import pytest

from integrations.codex_adapter import CodexMaintenanceAdapter
from integrations.codex_guardrails import CodexRateLimitError, CodexRetryPolicy
from integrations.codex_response_parser import CodexResponseParseError, CodexResponseParser


def _live_response(correlation_id: str, **overrides: object) -> str:
    payload: dict[str, object] = {
        "correlation_id": correlation_id,
        "decision_gate": "BLOCK",
        "impact_level": "high",
        "reasons": ["HIGH_IMPACT_CONTEXT"],
        "source_count": 2,
        "valid_for_minutes": 3,
        "summary": "High-impact context detected.",
        "confidence_info": {
            "score": 0.6,
            "source": "codex",
            "notes": ["approved sources aligned"],
        },
    }
    payload.update(overrides)
    return json.dumps(payload)


def _advisory_response(correlation_id: str, **overrides: object) -> str:
    payload: dict[str, object] = {
        "correlation_id": correlation_id,
        "classification": "SUMMARY",
        "summary": "Log conditions summarized.",
        "reasons": ["ERROR_CLUSTER_DETECTED"],
        "bounded_actions": ["CHECK_LOG_ROTATION"],
        "confidence_info": {
            "score": 0.5,
            "source": "codex",
            "notes": ["bounded advisory only"],
        },
    }
    payload.update(overrides)
    return json.dumps(payload)


def test_build_prompt_remains_compatible() -> None:
    adapter = CodexMaintenanceAdapter()

    prompt = adapter.build_prompt(["Startup completed."])

    assert "TASK_TYPE=maintenance_summary" in prompt
    assert "Startup completed." in prompt
    assert "Never place trades." in prompt


def test_live_context_malformed_response_falls_back_and_logs(tmp_path) -> None:
    log_path = tmp_path / "codex_interactions.jsonl"
    adapter = CodexMaintenanceAdapter(
        transport=lambda **_: "not-json",
        interaction_log_path=log_path,
    )

    decision = adapter.review_live_context(
        symbol="EURUSD",
        headlines=[],
        anomaly_signals=["spread_outlier"],
        log_lines=["spread monitor raised anomaly"],
        market_context={
            "symbol": "EURUSD",
            "timeframe": "M5",
            "timestamp": "2026-04-05T12:00:00+00:00",
        },
        correlation_id="cid-live-malformed",
    )

    assert decision.decision_gate == "REVIEW"
    assert decision.degraded is True
    assert decision.fallback_reason == "CODEX_RESPONSE_INVALID"

    records = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert len(records) == 1
    assert records[0]["correlation_id"] == "cid-live-malformed"
    assert records[0]["status"] == "fallback"
    assert records[0]["error"]["reason_code"] == "CODEX_RESPONSE_INVALID"


def test_live_context_rate_limit_retries_then_succeeds(tmp_path) -> None:
    attempts: list[int] = []
    delays: list[float] = []

    def transport(**_: object) -> str:
        attempts.append(1)
        if len(attempts) == 1:
            raise CodexRateLimitError("rate limit")
        return _live_response("cid-live-retry")

    adapter = CodexMaintenanceAdapter(
        transport=transport,
        interaction_log_path=tmp_path / "codex_interactions.jsonl",
        retry_policy=CodexRetryPolicy(max_attempts=2, initial_delay_seconds=0.25),
        sleep_fn=delays.append,
    )

    decision = adapter.review_live_context(
        symbol="EURUSD",
        headlines=[{"headline_id": "h1", "title": "ECB update", "published_at": "2026-04-05T12:00:00+00:00"}],
        anomaly_signals=[],
        log_lines=[],
        market_context={
            "symbol": "EURUSD",
            "timeframe": "M5",
            "timestamp": "2026-04-05T12:00:00+00:00",
        },
        correlation_id="cid-live-retry",
    )

    assert decision.decision_gate == "BLOCK"
    assert decision.degraded is False
    assert len(attempts) == 2
    assert delays == [0.25]


def test_advisory_invalid_extra_key_falls_back(tmp_path) -> None:
    adapter = CodexMaintenanceAdapter(
        transport=lambda **_: _advisory_response("cid-advisory-invalid", extra_key="not allowed"),
        interaction_log_path=tmp_path / "codex_interactions.jsonl",
    )

    result = adapter.summarize_logs(
        log_lines=["error_count=3", "latency=high"],
        correlation_id="cid-advisory-invalid",
    )

    assert result.classification == "REVIEW_REQUIRED"
    assert result.degraded is True
    assert result.fallback_reason == "CODEX_RESPONSE_INVALID"


def test_live_context_without_transport_returns_safe_fallback(tmp_path) -> None:
    adapter = CodexMaintenanceAdapter(
        interaction_log_path=tmp_path / "codex_interactions.jsonl",
    )

    decision = adapter.review_live_context(
        symbol="XAUUSD",
        headlines=[{"headline_id": "h1", "title": "Gold outlook update", "published_at": "2026-04-05T12:00:00+00:00"}],
        anomaly_signals=[],
        log_lines=[],
        market_context={
            "symbol": "XAUUSD",
            "timeframe": "M5",
            "timestamp": "2026-04-05T12:00:00+00:00",
        },
        correlation_id="cid-no-transport",
    )

    assert decision.decision_gate == "REVIEW"
    assert decision.degraded is True
    assert decision.fallback_reason == "CODEX_TRANSPORT_UNAVAILABLE"


def test_response_parser_rejects_unsupported_live_key() -> None:
    parser = CodexResponseParser()

    with pytest.raises(CodexResponseParseError):
        parser.parse_live_context_response(
            _live_response("cid-live-parser", extra_key="not allowed"),
            expected_correlation_id="cid-live-parser",
        )
