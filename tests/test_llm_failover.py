from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from integrations.backoff_policy import BoundedExponentialBackoffPolicy
from integrations.codex_guardrails import CodexRateLimitError
from integrations.codex_response_parser import CodexResponseParseError
from integrations.fallback_modes import FallbackMode, resolve_fallback_behavior
from integrations.llm_failover import (
    LLMFailoverController,
    LLMFailoverPolicy,
    LLMRequestContext,
    OperationalFailoverSnapshot,
    load_failover_policy,
)


def _policy(tmp_path: Path, *, reason_modes: dict[str, FallbackMode] | None = None) -> LLMFailoverPolicy:
    return LLMFailoverPolicy(
        default_mode=FallbackMode.REVIEW_REQUIRED,
        stale_request_after_seconds=30,
        critical_context_required_for_new_entries=True,
        reconciliation_pending_threshold=3,
        reconciliation_deferred_threshold=2,
        duplicate_runtime_process_threshold=2,
        audit_log_path=tmp_path / "logs" / "audit.jsonl",
        queue_dir=tmp_path / "queue" / "pending",
        backoff_policy=BoundedExponentialBackoffPolicy(
            max_attempts=2,
            initial_delay_seconds=0.5,
            multiplier=2.0,
            max_delay_seconds=4.0,
            retryable_reason_codes=("RATE_LIMIT", "TIMEOUT"),
        ),
        reason_modes={key.upper(): value for key, value in (reason_modes or {}).items()},
    )


def test_load_failover_policy_from_yaml(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    policy_path = config_dir / "failover.yaml"
    policy_path.write_text(
        """
policy:
  default_mode: REVIEW_REQUIRED
  critical_context_required_for_new_entries: true
  stale_request_after_seconds: 25
  audit_log_path: logs/custom_failover.jsonl
  queue_dir: data/context_queue/pending
  reason_modes:
    RATE_LIMIT: QUEUE_CONTEXT_ANALYSIS
    UNAVAILABLE: NO_NEW_TRADES
  thresholds:
    reconciliation_pending_threshold: 4
    reconciliation_deferred_threshold: 3
    duplicate_runtime_process_threshold: 2
  backoff:
    max_attempts: 3
    initial_delay_seconds: 0.5
    multiplier: 2.0
    max_delay_seconds: 4.0
    retryable_reason_codes: [RATE_LIMIT]
""",
        encoding="utf-8",
    )

    policy = load_failover_policy(policy_path, root_path=tmp_path)

    assert policy.default_mode == FallbackMode.REVIEW_REQUIRED
    assert policy.stale_request_after_seconds == 25
    assert policy.critical_context_required_for_new_entries is True
    assert policy.reason_modes["RATE_LIMIT"] == FallbackMode.QUEUE_CONTEXT_ANALYSIS
    assert policy.reconciliation_pending_threshold == 4
    assert policy.audit_log_path == tmp_path / "logs" / "custom_failover.jsonl"
    assert policy.queue_dir == tmp_path / "data" / "context_queue" / "pending"
    assert policy.backoff_policy.max_attempts == 3


def test_llm_failover_rate_limit_retries_then_succeeds(tmp_path: Path) -> None:
    attempts: list[int] = []
    delays: list[float] = []
    now = datetime(2024, 1, 2, tzinfo=UTC)
    controller = LLMFailoverController(
        _policy(tmp_path, reason_modes={"RATE_LIMIT": FallbackMode.QUEUE_CONTEXT_ANALYSIS}),
        sleep_fn=delays.append,
        now_fn=lambda: now,
    )
    context = LLMRequestContext(
        correlation_id="corr-1",
        request_id="req-1",
        task_type="live_context_review",
        created_at=now,
        symbol="EURUSD",
    )

    def request(attempt: int) -> str:
        attempts.append(attempt)
        if attempt == 1:
            raise CodexRateLimitError("rate limit")
        return "ok"

    outcome = controller.execute_with_failover(request, context=context)

    assert outcome.success is True
    assert outcome.response == "ok"
    assert outcome.attempts == 2
    assert outcome.failover_decision is None
    assert delays == [0.5]


def test_llm_failover_rate_limit_exhaustion_queues_request_and_logs(tmp_path: Path) -> None:
    delays: list[float] = []
    now = datetime(2024, 1, 2, tzinfo=UTC)
    controller = LLMFailoverController(
        _policy(tmp_path, reason_modes={"RATE_LIMIT": FallbackMode.QUEUE_CONTEXT_ANALYSIS}),
        sleep_fn=delays.append,
        now_fn=lambda: now,
    )
    context = LLMRequestContext(
        correlation_id="corr-2",
        request_id="req-2",
        task_type="live_context_review",
        created_at=now,
        symbol="XAUUSD",
    )

    outcome = controller.execute_with_failover(
        lambda _attempt: (_ for _ in ()).throw(CodexRateLimitError("rate limit")),
        context=context,
    )

    assert outcome.success is False
    assert outcome.failover_decision is not None
    decision = outcome.failover_decision
    assert decision.mode == FallbackMode.QUEUE_CONTEXT_ANALYSIS
    assert decision.allow_new_trades is False
    assert decision.queue_context_analysis is True
    assert decision.queued_request_path is not None
    assert decision.queued_request_path.exists()
    assert delays == [0.5]

    queue_payload = json.loads(decision.queued_request_path.read_text(encoding="utf-8"))
    assert queue_payload["request_id"] == "req-2"
    assert queue_payload["reason_code"] == "RATE_LIMIT"

    audit_lines = controller.policy.audit_log_path.read_text(encoding="utf-8").splitlines()
    assert any("llm_failover_applied" in line for line in audit_lines)


def test_llm_failover_invalidates_stale_request_before_retry(tmp_path: Path) -> None:
    now = datetime(2024, 1, 2, tzinfo=UTC)
    controller = LLMFailoverController(
        LLMFailoverPolicy(
            default_mode=FallbackMode.REVIEW_REQUIRED,
            stale_request_after_seconds=1,
            critical_context_required_for_new_entries=True,
            reconciliation_pending_threshold=3,
            reconciliation_deferred_threshold=2,
            duplicate_runtime_process_threshold=2,
            audit_log_path=tmp_path / "logs" / "audit.jsonl",
            queue_dir=tmp_path / "queue" / "pending",
            backoff_policy=BoundedExponentialBackoffPolicy(
                max_attempts=2,
                initial_delay_seconds=2.0,
                multiplier=2.0,
                max_delay_seconds=4.0,
                retryable_reason_codes=("RATE_LIMIT",),
            ),
            reason_modes={"STALE_REQUEST": FallbackMode.NO_NEW_TRADES},
        ),
        sleep_fn=lambda _seconds: None,
        now_fn=lambda: now,
    )
    context = LLMRequestContext(
        correlation_id="corr-3",
        request_id="req-3",
        task_type="live_context_review",
        created_at=now,
        symbol="EURUSD",
    )

    outcome = controller.execute_with_failover(
        lambda _attempt: (_ for _ in ()).throw(CodexRateLimitError("rate limit")),
        context=context,
    )

    assert outcome.success is False
    assert outcome.failover_decision is not None
    decision = outcome.failover_decision
    assert decision.reason_code == "STALE_REQUEST"
    assert decision.mode == FallbackMode.NO_NEW_TRADES
    assert decision.stale_request is True
    assert decision.allow_new_trades is False


def test_timeout_and_malformed_responses_map_to_expected_modes(tmp_path: Path) -> None:
    now = datetime(2024, 1, 2, tzinfo=UTC)
    controller = LLMFailoverController(
        _policy(
            tmp_path,
            reason_modes={
                "TIMEOUT": FallbackMode.REVIEW_REQUIRED,
                "MALFORMED_RESPONSE": FallbackMode.REVIEW_REQUIRED,
            },
        ),
        sleep_fn=lambda _seconds: None,
        now_fn=lambda: now,
    )
    context = LLMRequestContext(
        correlation_id="corr-timeout",
        request_id="req-timeout",
        task_type="live_context_review",
        created_at=now,
        symbol="BTCUSD",
    )

    timeout_outcome = controller.execute_with_failover(
        lambda _attempt: (_ for _ in ()).throw(TimeoutError("timeout")),
        context=context,
    )
    malformed_outcome = controller.execute_with_failover(
        lambda _attempt: (_ for _ in ()).throw(CodexResponseParseError("bad schema")),
        context=context,
    )

    assert timeout_outcome.failover_decision is not None
    assert malformed_outcome.failover_decision is not None
    assert timeout_outcome.failover_decision.mode == FallbackMode.REVIEW_REQUIRED
    assert malformed_outcome.failover_decision.reason_code == "MALFORMED_RESPONSE"


def test_operational_snapshot_supports_all_required_runtime_scenarios(tmp_path: Path) -> None:
    controller = LLMFailoverController(
        _policy(
            tmp_path,
            reason_modes={
                "CODEX_UNAVAILABLE": FallbackMode.NO_NEW_TRADES,
                "NEWS_COLLECTOR_UNAVAILABLE": FallbackMode.NO_NEW_TRADES,
                "MT5_DISCONNECTED": FallbackMode.PAUSE_SERVICE,
                "STALE_BRIDGE_MESSAGES": FallbackMode.NO_NEW_TRADES,
                "REPEATED_RECONCILIATION_PENDING": FallbackMode.MANAGE_OPEN_POSITIONS_ONLY,
                "REPEATED_RECONCILIATION_DEFERRED": FallbackMode.MANAGE_OPEN_POSITIONS_ONLY,
                "TELEGRAM_CONTROL_UNAVAILABLE": FallbackMode.REVIEW_REQUIRED,
                "STARTUP_SELF_CHECK_DEGRADED": FallbackMode.REVIEW_REQUIRED,
                "DUPLICATE_RUNTIME_PROCESSES": FallbackMode.PAUSE_SERVICE,
                "LOCAL_CONTROL_PLANE_DEGRADED": FallbackMode.REVIEW_REQUIRED,
                "LOCAL_CONTROL_AUTH_UNAVAILABLE": FallbackMode.REVIEW_REQUIRED,
            },
        ),
        now_fn=lambda: datetime(2024, 1, 2, tzinfo=UTC),
    )

    decision = controller.evaluate_operational_snapshot(
        OperationalFailoverSnapshot(
            correlation_id="runtime-001",
            timestamp=datetime(2024, 1, 2, tzinfo=UTC),
            symbol="EURUSD",
            codex_available=False,
            news_collector_available=False,
            mt5_connected=False,
            bridge_message_age_seconds=120.0,
            max_bridge_message_age_seconds=30,
            reconciliation_pending_count=3,
            reconciliation_deferred_count=2,
            telegram_control_available=False,
            startup_degraded=True,
            startup_reason_codes=("telegram_control",),
            duplicate_runtime_processes=2,
            local_control_plane_available=False,
            local_control_auth_configured=False,
        )
    )

    assert decision is not None
    assert decision.mode == FallbackMode.PAUSE_SERVICE
    assert decision.pause_service is True
    assert decision.allow_new_trades is False
    assert "CODEX_UNAVAILABLE" in decision.reason_codes
    assert "NEWS_COLLECTOR_UNAVAILABLE" in decision.reason_codes
    assert "MT5_DISCONNECTED" in decision.reason_codes
    assert "STALE_BRIDGE_MESSAGES" in decision.reason_codes
    assert "REPEATED_RECONCILIATION_PENDING" in decision.reason_codes
    assert "REPEATED_RECONCILIATION_DEFERRED" in decision.reason_codes
    assert "TELEGRAM_CONTROL_UNAVAILABLE" in decision.reason_codes
    assert "STARTUP_SELF_CHECK_DEGRADED" in decision.reason_codes
    assert "DUPLICATE_RUNTIME_PROCESSES" in decision.reason_codes
    assert "LOCAL_CONTROL_PLANE_DEGRADED" in decision.reason_codes
    assert "LOCAL_CONTROL_AUTH_UNAVAILABLE" in decision.reason_codes


def test_operational_failover_uses_manage_open_positions_only_for_reconciliation_escalation(tmp_path: Path) -> None:
    controller = LLMFailoverController(
        _policy(
            tmp_path,
            reason_modes={"REPEATED_RECONCILIATION_PENDING": FallbackMode.MANAGE_OPEN_POSITIONS_ONLY},
        )
    )

    decision = controller.evaluate_operational_snapshot(
        OperationalFailoverSnapshot(
            correlation_id="runtime-002",
            timestamp=datetime(2024, 1, 2, tzinfo=UTC),
            symbol="XAUUSD",
            has_open_positions=True,
            reconciliation_pending_count=3,
        )
    )

    assert decision is not None
    assert decision.mode == FallbackMode.MANAGE_OPEN_POSITIONS_ONLY
    assert decision.manage_open_positions_only is True
    assert decision.allow_manage_open_positions is True
    assert decision.allow_new_trades is False


def test_quant_only_mode_behavior_allows_quant_pipeline() -> None:
    behavior = resolve_fallback_behavior(FallbackMode.QUANT_ONLY)

    assert behavior.allow_new_trades is True
    assert behavior.allow_manage_open_positions is True
    assert behavior.review_required is False


def test_pause_service_mode_behavior_blocks_management_and_entries() -> None:
    behavior = resolve_fallback_behavior(FallbackMode.PAUSE_SERVICE)

    assert behavior.pause_service is True
    assert behavior.allow_new_trades is False
    assert behavior.allow_manage_open_positions is False
    assert behavior.review_required is True
