from __future__ import annotations

from datetime import UTC, datetime

from integrations.backoff_policy import BoundedExponentialBackoffPolicy
from integrations.fallback_modes import FallbackMode
from integrations.llm_failover import LLMFailoverController, LLMFailoverPolicy, LLMRequestContext


def _policy(tmp_path, *, default_mode: FallbackMode = FallbackMode.REVIEW_REQUIRED) -> LLMFailoverPolicy:
    return LLMFailoverPolicy(
        default_mode=default_mode,
        stale_request_after_seconds=30,
        critical_context_required_for_new_entries=True,
        reconciliation_pending_threshold=3,
        reconciliation_deferred_threshold=2,
        duplicate_runtime_process_threshold=2,
        audit_log_path=tmp_path / "logs" / "llm_failover_audit.jsonl",
        queue_dir=tmp_path / "queue" / "pending",
        backoff_policy=BoundedExponentialBackoffPolicy(
            max_attempts=2,
            initial_delay_seconds=0.1,
            multiplier=2.0,
            max_delay_seconds=1.0,
            retryable_reason_codes=("RATE_LIMIT",),
        ),
        reason_modes={
            "RATE_LIMIT": FallbackMode.QUEUE_CONTEXT_ANALYSIS,
            "MALFORMED_RESPONSE": FallbackMode.REVIEW_REQUIRED,
            "UNAVAILABLE": FallbackMode.NO_NEW_TRADES,
            "CODEX_UNAVAILABLE": FallbackMode.NO_NEW_TRADES,
        },
    )


def test_failover_unavailable_blocks_new_trades(tmp_path) -> None:
    now = datetime(2024, 1, 2, tzinfo=UTC)
    controller = LLMFailoverController(_policy(tmp_path), now_fn=lambda: now)
    context = LLMRequestContext(
        correlation_id="corr-unavailable",
        request_id="req-unavailable",
        task_type="live_context_review",
        created_at=now,
        symbol="EURUSD",
        requested_new_trade=True,
        has_open_positions=True,
    )

    outcome = controller.execute_with_failover(
        lambda _attempt: (_ for _ in ()).throw(RuntimeError("service unavailable")),
        context=context,
    )

    assert outcome.success is False
    assert outcome.failover_decision is not None
    assert outcome.failover_decision.mode == FallbackMode.NO_NEW_TRADES
    assert outcome.failover_decision.allow_new_trades is False
    assert outcome.failover_decision.allow_manage_open_positions is True


def test_failover_queue_mode_reuses_existing_request_path(tmp_path) -> None:
    now = datetime(2024, 1, 2, tzinfo=UTC)
    controller = LLMFailoverController(_policy(tmp_path), now_fn=lambda: now, sleep_fn=lambda _s: None)
    context = LLMRequestContext(
        correlation_id="corr-queue",
        request_id="req-queue",
        task_type="live_context_review",
        created_at=now,
        symbol="XAUUSD",
    )

    first = controller.apply_failover(
        context=context,
        reason_code="RATE_LIMIT",
        reason_details="limit",
        attempts=1,
    )
    second = controller.apply_failover(
        context=context,
        reason_code="RATE_LIMIT",
        reason_details="limit",
        attempts=2,
    )

    assert first.queued_request_path is not None
    assert second.queued_request_path == first.queued_request_path
    assert first.queued_request_path.exists()
