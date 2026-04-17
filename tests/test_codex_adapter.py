from __future__ import annotations

import json

from integrations.codex_adapter import CodexMaintenanceAdapter
from integrations.codex_guardrails import CodexRateLimitError, CodexRetryPolicy
from integrations.codex_response_parser import CodexResponseParser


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


def test_codex_parser_accepts_fenced_json() -> None:
    parser = CodexResponseParser()

    parsed = parser.parse_live_context_response(
        f"```json\n{_live_response('cid-fenced')}\n```",
        expected_correlation_id="cid-fenced",
    )

    assert parsed.correlation_id == "cid-fenced"
    assert parsed.decision_gate == "BLOCK"
    assert parsed.impact_level == "high"


def test_codex_adapter_logs_interaction_summary_with_correlation_id(tmp_path) -> None:
    log_path = tmp_path / "codex_interactions.jsonl"
    adapter = CodexMaintenanceAdapter(
        transport=lambda **_: _advisory_response("cid-summary-log"),
        interaction_log_path=log_path,
    )

    result = adapter.summarize_logs(
        log_lines=["error_count=3"],
        correlation_id="cid-summary-log",
    )

    assert result.classification == "SUMMARY"
    records = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert records[0]["correlation_id"] == "cid-summary-log"
    assert records[0]["status"] == "success"
    assert records[0]["request_summary"]["item_count"] == 1
    assert records[0]["result_summary"]["classification"] == "SUMMARY"


def test_codex_adapter_rate_limit_exhaustion_falls_back_safely(tmp_path) -> None:
    adapter = CodexMaintenanceAdapter(
        transport=lambda **_: (_ for _ in ()).throw(CodexRateLimitError("rate limit")),
        interaction_log_path=tmp_path / "codex_interactions.jsonl",
        retry_policy=CodexRetryPolicy(max_attempts=2, initial_delay_seconds=0.01),
        sleep_fn=lambda _seconds: None,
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
        correlation_id="cid-rate-limit-fallback",
    )

    assert decision.decision_gate == "REVIEW"
    assert decision.degraded is True
    assert decision.fallback_reason == "CODEX_RATE_LIMIT"


def test_codex_adapter_rejects_correlation_id_mismatch_with_safe_fallback(tmp_path) -> None:
    log_path = tmp_path / "codex_interactions.jsonl"
    adapter = CodexMaintenanceAdapter(
        transport=lambda **_: _live_response("cid-other"),
        interaction_log_path=log_path,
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
        correlation_id="cid-expected",
    )

    records = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert decision.decision_gate == "REVIEW"
    assert decision.degraded is True
    assert decision.fallback_reason == "CODEX_RESPONSE_INVALID"
    assert records[-1]["status"] == "fallback"
    assert records[-1]["error"]["reason_code"] == "CODEX_RESPONSE_INVALID"


def test_codex_adapter_returns_review_when_context_is_incomplete(tmp_path) -> None:
    calls: list[int] = []

    def transport(**_: object) -> str:
        calls.append(1)
        return _live_response("cid-incomplete")

    adapter = CodexMaintenanceAdapter(
        transport=transport,
        interaction_log_path=tmp_path / "codex_interactions.jsonl",
    )

    decision = adapter.review_live_context(
        symbol="EURUSD",
        headlines=[],
        anomaly_signals=[],
        log_lines=[],
        market_context={"symbol": "EURUSD"},
        correlation_id="cid-incomplete",
    )

    records = [
        json.loads(line)
        for line in (tmp_path / "codex_interactions.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert calls == []
    assert decision.decision_gate == "REVIEW"
    assert decision.degraded is True
    assert decision.fallback_reason == "CONTEXT_INCOMPLETE"
    assert records[-1]["status"] == "incomplete_context"


def test_codex_adapter_accepts_healthy_empty_news_context_without_fallback(tmp_path) -> None:
    calls: list[int] = []

    def transport(**_: object) -> str:
        calls.append(1)
        return _live_response("cid-empty-healthy", decision_gate="ALLOW", impact_level="low")

    adapter = CodexMaintenanceAdapter(
        transport=transport,
        interaction_log_path=tmp_path / "codex_interactions.jsonl",
    )

    decision = adapter.review_live_context(
        symbol="BTCUSD",
        headlines=[],
        anomaly_signals=[],
        log_lines=[],
        market_context={
            "symbol": "BTCUSD",
            "timeframe": "M5",
            "timestamp": "2026-04-06T04:00:00+00:00",
            "news_context_state": "EMPTY_HEALTHY",
            "source_state_counts": {"EMPTY_HEALTHY": 1},
        },
        correlation_id="cid-empty-healthy",
    )

    assert calls == [1]
    assert decision.decision_gate == "ALLOW"
    assert decision.degraded is False


def test_codex_adapter_rejects_stale_news_context_without_transport_call(tmp_path) -> None:
    calls: list[int] = []

    def transport(**_: object) -> str:
        calls.append(1)
        return _live_response("cid-stale-news")

    adapter = CodexMaintenanceAdapter(
        transport=transport,
        interaction_log_path=tmp_path / "codex_interactions.jsonl",
    )

    decision = adapter.review_live_context(
        symbol="BTCUSD",
        headlines=[],
        anomaly_signals=[],
        log_lines=[],
        market_context={
            "symbol": "BTCUSD",
            "timeframe": "M5",
            "timestamp": "2026-04-06T04:00:00+00:00",
            "news_context_state": "STALE_SOURCE",
            "source_state_counts": {"STALE_SOURCE": 1},
        },
        correlation_id="cid-stale-news",
    )

    assert calls == []
    assert decision.decision_gate == "REVIEW"
    assert decision.degraded is True
    assert decision.fallback_reason == "CONTEXT_INCOMPLETE"


def test_codex_adapter_enforces_timeout_even_if_transport_returns(tmp_path) -> None:
    ticks = iter([0.0, 3.2, 3.2])
    adapter = CodexMaintenanceAdapter(
        transport=lambda **_: _live_response("cid-timeout"),
        interaction_log_path=tmp_path / "codex_interactions.jsonl",
        default_timeout_seconds=1.0,
        retry_policy=CodexRetryPolicy(max_attempts=1),
        perf_counter_fn=lambda: next(ticks),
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
        correlation_id="cid-timeout",
    )

    records = [
        json.loads(line)
        for line in (tmp_path / "codex_interactions.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert decision.decision_gate == "REVIEW"
    assert decision.degraded is True
    assert decision.fallback_reason == "CODEX_TIMEOUT"
    assert records[-1]["status"] == "fallback"
    assert records[-1]["error"]["reason_code"] == "CODEX_TIMEOUT"


def test_codex_adapter_rejects_non_bounded_live_gate_values(tmp_path) -> None:
    adapter = CodexMaintenanceAdapter(
        transport=lambda **_: _live_response("cid-invalid-gate", decision_gate="OPEN_LONG"),
        interaction_log_path=tmp_path / "codex_interactions.jsonl",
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
        correlation_id="cid-invalid-gate",
    )

    records = [
        json.loads(line)
        for line in (tmp_path / "codex_interactions.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert decision.decision_gate == "REVIEW"
    assert decision.degraded is True
    assert decision.fallback_reason == "CODEX_RESPONSE_INVALID"
    assert records[-1]["status"] == "fallback"
    assert records[-1]["error"]["reason_code"] == "CODEX_RESPONSE_INVALID"
