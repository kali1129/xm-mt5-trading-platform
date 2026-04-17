"""Slot-pool failover for Codex live context analysis.

Implements a multi-slot failover system for Codex that mirrors the OpenClaw
event-bus pattern:

  - Rotates across N configured slot identities when the active slot is
    rate-limited, so analysis can continue uninterrupted.
  - Queues requests to disk (OpenClaw-style pending/acked/failed dirs) when
    all slots are exhausted.
  - Returns ``LLMFailoverDecision``-compatible outcomes so the coordinator's
    existing gate logic works without changes.
  - Exposes ``drain_queue()`` for operator-triggered or scheduled replay once
    slots recover.

Slot lifecycle
--------------
  AVAILABLE  ──► RATE_LIMITED  ──► (cooldown expires) ──► AVAILABLE
                      │
                      └──► (all slots exhausted) ──► queue request to disk

Queue lifecycle (mirrors OpenClaw EventBus)
-------------------------------------------
  pending/  ──► acked/   (drain_queue: success)
            └─► failed/  (drain_queue: error after max_delivery_attempts)
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml

from common.clock import ensure_utc, utc_now
from common.ids import new_trace_id
from integrations.backoff_policy import BoundedExponentialBackoffPolicy
from integrations.codex_guardrails import (
    CodexLiveDecision,
    CodexRateLimitError,
    CodexTimeoutError,
)
from integrations.codex_response_parser import CodexResponseParseError
from integrations.fallback_modes import (
    FallbackBehavior,
    FallbackMode,
    resolve_fallback_behavior,
    strictest_fallback_mode,
)
from integrations.llm_failover import (
    LLMFailoverDecision,
    LLMInvocationOutcome,
    LLMRequestContext,
    _dedupe_reason_codes,  # noqa: PLC2701 – shared private helper
    _json_safe,            # noqa: PLC2701 – shared private helper
)
from monitoring.failover_audit import FailoverAuditLogger


# ---------------------------------------------------------------------------
# Type aliases
# ---------------------------------------------------------------------------

RequestFn = Callable[[int, str], Any]  # (attempt, slot_id) -> CodexLiveDecision
SleepFn = Callable[[float], None]
NowFn = Callable[[], datetime]


# ---------------------------------------------------------------------------
# Slot state
# ---------------------------------------------------------------------------

class CodexSlotState(StrEnum):
    """Lifecycle state of a single Codex slot."""

    AVAILABLE = "AVAILABLE"
    RATE_LIMITED = "RATE_LIMITED"


@dataclass
class CodexSlot:
    """One rotating slot identity for Codex requests."""

    slot_id: str
    state: CodexSlotState = CodexSlotState.AVAILABLE
    rate_limited_at: datetime | None = None
    cooldown_seconds: float = 60.0
    delivery_attempts: int = 0

    def is_available(self, *, now: datetime) -> bool:
        if self.state == CodexSlotState.AVAILABLE:
            return True
        if self.rate_limited_at is None:
            return True
        elapsed = (ensure_utc(now) - ensure_utc(self.rate_limited_at)).total_seconds()
        if elapsed >= self.cooldown_seconds:
            self.state = CodexSlotState.AVAILABLE
            self.rate_limited_at = None
            return True
        return False

    def mark_rate_limited(self, *, now: datetime, cooldown_seconds: float | None = None) -> None:
        self.state = CodexSlotState.RATE_LIMITED
        self.rate_limited_at = ensure_utc(now)
        if cooldown_seconds is not None:
            self.cooldown_seconds = cooldown_seconds

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot_id": self.slot_id,
            "state": self.state.value,
            "rate_limited_at": self.rate_limited_at.isoformat() if self.rate_limited_at else None,
            "cooldown_seconds": self.cooldown_seconds,
            "delivery_attempts": self.delivery_attempts,
        }


class CodexSlotPool:
    """Manages N Codex slots with round-robin rotation and per-slot cooldowns."""

    def __init__(
        self,
        slot_count: int = 3,
        default_cooldown_seconds: float = 60.0,
        *,
        logger: logging.Logger | None = None,
        now_fn: NowFn | None = None,
    ) -> None:
        if slot_count < 1:
            raise ValueError("slot_count must be at least 1.")
        self.default_cooldown_seconds = default_cooldown_seconds
        self.logger = logger or logging.getLogger(__name__)
        self.now_fn = now_fn or utc_now
        self._slots: list[CodexSlot] = [
            CodexSlot(
                slot_id=f"codex-slot-{i}",
                cooldown_seconds=default_cooldown_seconds,
            )
            for i in range(slot_count)
        ]
        self._cursor: int = 0

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @property
    def slot_count(self) -> int:
        return len(self._slots)

    @property
    def available_count(self) -> int:
        now = self.now_fn()
        return sum(1 for slot in self._slots if slot.is_available(now=now))

    @property
    def all_rate_limited(self) -> bool:
        return self.available_count == 0

    def acquire(self) -> CodexSlot | None:
        """Return the next available slot using round-robin, or None."""
        now = self.now_fn()
        for _ in range(len(self._slots)):
            slot = self._slots[self._cursor % len(self._slots)]
            self._cursor += 1
            if slot.is_available(now=now):
                return slot
        return None

    def mark_rate_limited(
        self,
        slot_id: str,
        *,
        cooldown_seconds: float | None = None,
    ) -> None:
        now = self.now_fn()
        for slot in self._slots:
            if slot.slot_id == slot_id:
                effective_cooldown = cooldown_seconds or self.default_cooldown_seconds
                slot.mark_rate_limited(now=now, cooldown_seconds=effective_cooldown)
                self.logger.warning(
                    "codex_slot rate_limited slot_id=%s cooldown=%.0fs available=%d/%d",
                    slot_id,
                    effective_cooldown,
                    self.available_count,
                    self.slot_count,
                )
                return
        self.logger.warning("codex_slot mark_rate_limited: unknown slot_id=%s", slot_id)

    def snapshot(self) -> list[dict[str, Any]]:
        return [slot.to_dict() for slot in self._slots]

    def soonest_recovery_seconds(self, *, now: datetime | None = None) -> float | None:
        """Return how many seconds until the soonest rate-limited slot recovers."""
        effective_now = ensure_utc(now or self.now_fn())
        remaining: list[float] = []
        for slot in self._slots:
            if slot.state == CodexSlotState.RATE_LIMITED and slot.rate_limited_at is not None:
                elapsed = (effective_now - ensure_utc(slot.rate_limited_at)).total_seconds()
                remaining.append(max(0.0, slot.cooldown_seconds - elapsed))
        return min(remaining) if remaining else None


# ---------------------------------------------------------------------------
# OpenClaw-style queue for Codex context requests
# ---------------------------------------------------------------------------

class CodexQueueState(StrEnum):
    PENDING = "PENDING"
    ACKED = "ACKED"
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True)
class CodexQueuedRequest:
    """A deferred Codex context analysis request with delivery metadata."""

    request_id: str
    correlation_id: str
    queued_at: datetime
    symbol: str | None
    task_type: str
    reason_code: str
    reason_details: str
    context: dict[str, Any]
    payload: dict[str, Any]
    state: CodexQueueState = CodexQueueState.PENDING
    delivery_attempts: int = 0
    last_error: str | None = None
    updated_at: datetime = field(default_factory=utc_now)

    def __post_init__(self) -> None:
        object.__setattr__(self, "queued_at", ensure_utc(self.queued_at))
        object.__setattr__(self, "updated_at", ensure_utc(self.updated_at))

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "correlation_id": self.correlation_id,
            "queued_at": self.queued_at.isoformat(),
            "symbol": self.symbol,
            "task_type": self.task_type,
            "reason_code": self.reason_code,
            "reason_details": self.reason_details,
            "context": _json_safe(self.context),
            "payload": _json_safe(self.payload),
            "state": self.state.value,
            "delivery_attempts": self.delivery_attempts,
            "last_error": self.last_error,
            "updated_at": self.updated_at.isoformat(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CodexQueuedRequest:
        return cls(
            request_id=str(data["request_id"]),
            correlation_id=str(data["correlation_id"]),
            queued_at=datetime.fromisoformat(str(data["queued_at"])),
            symbol=data.get("symbol"),
            task_type=str(data.get("task_type", "live_context_review")),
            reason_code=str(data.get("reason_code", "RATE_LIMIT")),
            reason_details=str(data.get("reason_details", "")),
            context=dict(data.get("context", {})),
            payload=dict(data.get("payload", {})),
            state=CodexQueueState(str(data.get("state", "PENDING"))),
            delivery_attempts=int(data.get("delivery_attempts", 0)),
            last_error=data.get("last_error"),
            updated_at=datetime.fromisoformat(str(data["updated_at"])) if data.get("updated_at") else utc_now(),
        )


class CodexContextQueue:
    """File-backed queue for deferred Codex context analysis requests.

    Mirrors the OpenClaw EventBus pattern:
      queue_root/
        pending/   – requests waiting for an available slot
        acked/     – successfully replayed requests
        failed/    – requests that exceeded max delivery attempts
    """

    def __init__(
        self,
        queue_root: Path,
        *,
        max_delivery_attempts: int = 3,
        logger: logging.Logger | None = None,
    ) -> None:
        self.queue_root = queue_root
        self.max_delivery_attempts = max_delivery_attempts
        self.logger = logger or logging.getLogger(__name__)
        self.pending_dir = queue_root / "pending"
        self.acked_dir = queue_root / "acked"
        self.failed_dir = queue_root / "failed"

    # ------------------------------------------------------------------
    # Write operations
    # ------------------------------------------------------------------

    def publish(
        self,
        *,
        request_id: str,
        correlation_id: str,
        symbol: str | None,
        task_type: str,
        reason_code: str,
        reason_details: str,
        context: dict[str, Any],
        payload: dict[str, Any],
    ) -> Path:
        """Queue a new context request. Returns the queue path (idempotent)."""
        self._ensure_dirs()
        existing = self._find_existing(request_id)
        if existing is not None:
            self.logger.debug("codex_queue duplicate request_id=%s path=%s", request_id, existing)
            return existing

        queued = CodexQueuedRequest(
            request_id=request_id,
            correlation_id=correlation_id,
            queued_at=utc_now(),
            symbol=symbol,
            task_type=task_type,
            reason_code=reason_code,
            reason_details=reason_details,
            context=context,
            payload=payload,
        )
        target = self.pending_dir / f"{request_id}.json"
        temp = target.with_suffix(".json.tmp")
        temp.write_text(json.dumps(queued.to_dict(), sort_keys=True), encoding="utf-8")
        temp.replace(target)
        self.logger.info(
            "codex_queue published request_id=%s symbol=%s reason=%s",
            request_id,
            symbol,
            reason_code,
        )
        return target

    def ack(self, request_id: str) -> CodexQueuedRequest:
        """Move a pending request to acked/."""
        return self._transition(request_id=request_id, target_state=CodexQueueState.ACKED)

    def fail(self, request_id: str, reason: str) -> CodexQueuedRequest:
        """Move a pending request to failed/."""
        return self._transition(
            request_id=request_id,
            target_state=CodexQueueState.FAILED,
            last_error=reason,
        )

    def retry(self, request_id: str) -> CodexQueuedRequest:
        """Increment delivery_attempts on a pending request (for re-dispatch)."""
        path = self.pending_dir / f"{request_id}.json"
        if not path.exists():
            raise FileNotFoundError(f"Pending codex request not found: {request_id}")
        existing = self._read(path)
        updated = CodexQueuedRequest(
            request_id=existing.request_id,
            correlation_id=existing.correlation_id,
            queued_at=existing.queued_at,
            symbol=existing.symbol,
            task_type=existing.task_type,
            reason_code=existing.reason_code,
            reason_details=existing.reason_details,
            context=existing.context,
            payload=existing.payload,
            state=CodexQueueState.PENDING,
            delivery_attempts=existing.delivery_attempts + 1,
            updated_at=utc_now(),
        )
        path.write_text(json.dumps(updated.to_dict(), sort_keys=True), encoding="utf-8")
        return updated

    def requeue_failed(self, request_id: str) -> CodexQueuedRequest:
        """Move a failed request back to pending for operator-triggered retry."""
        self._ensure_dirs()
        source = self.failed_dir / f"{request_id}.json"
        if not source.exists():
            raise FileNotFoundError(f"Failed codex request not found: {request_id}")
        existing = self._read(source)
        updated = CodexQueuedRequest(
            request_id=existing.request_id,
            correlation_id=existing.correlation_id,
            queued_at=existing.queued_at,
            symbol=existing.symbol,
            task_type=existing.task_type,
            reason_code=existing.reason_code,
            reason_details=existing.reason_details,
            context=existing.context,
            payload=existing.payload,
            state=CodexQueueState.PENDING,
            delivery_attempts=existing.delivery_attempts,
            updated_at=utc_now(),
        )
        target = self.pending_dir / source.name
        temp = target.with_suffix(".json.tmp")
        temp.write_text(json.dumps(updated.to_dict(), sort_keys=True), encoding="utf-8")
        temp.replace(target)
        source.unlink(missing_ok=True)
        return updated

    # ------------------------------------------------------------------
    # Read operations
    # ------------------------------------------------------------------

    def list_pending(self, limit: int | None = None) -> list[CodexQueuedRequest]:
        self._ensure_dirs()
        paths = sorted(self.pending_dir.glob("*.json"))
        if limit is not None:
            paths = paths[:limit]
        return [self._read(p) for p in paths]

    def list_failed(self, limit: int | None = None) -> list[CodexQueuedRequest]:
        self._ensure_dirs()
        paths = sorted(self.failed_dir.glob("*.json"))
        if limit is not None:
            paths = paths[:limit]
        return [self._read(p) for p in paths]

    def pending_count(self) -> int:
        self._ensure_dirs()
        return len(list(self.pending_dir.glob("*.json")))

    def failed_count(self) -> int:
        self._ensure_dirs()
        return len(list(self.failed_dir.glob("*.json")))

    def purge_stale(self, *, max_age_seconds: float, now: datetime | None = None) -> int:
        """Move pending requests older than max_age_seconds to failed/. Returns count."""
        self._ensure_dirs()
        effective_now = ensure_utc(now or utc_now())
        count = 0
        for path in list(self.pending_dir.glob("*.json")):
            try:
                req = self._read(path)
                age = (effective_now - req.queued_at).total_seconds()
                if age > max_age_seconds:
                    self._transition(request_id=req.request_id, target_state=CodexQueueState.FAILED, last_error="STALE")
                    count += 1
            except Exception as exc:
                self.logger.warning("codex_queue purge_stale error path=%s: %s", path, exc)
        return count

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _transition(
        self,
        *,
        request_id: str,
        target_state: CodexQueueState,
        last_error: str | None = None,
    ) -> CodexQueuedRequest:
        self._ensure_dirs()
        source = self.pending_dir / f"{request_id}.json"
        if not source.exists():
            raise FileNotFoundError(f"Pending codex request not found: {request_id}")
        existing = self._read(source)
        updated = CodexQueuedRequest(
            request_id=existing.request_id,
            correlation_id=existing.correlation_id,
            queued_at=existing.queued_at,
            symbol=existing.symbol,
            task_type=existing.task_type,
            reason_code=existing.reason_code,
            reason_details=existing.reason_details,
            context=existing.context,
            payload=existing.payload,
            state=target_state,
            delivery_attempts=existing.delivery_attempts,
            last_error=last_error,
            updated_at=utc_now(),
        )
        target_dir = self.acked_dir if target_state == CodexQueueState.ACKED else self.failed_dir
        target = target_dir / source.name
        temp = target.with_suffix(".json.tmp")
        temp.write_text(json.dumps(updated.to_dict(), sort_keys=True), encoding="utf-8")
        temp.replace(target)
        source.unlink(missing_ok=True)
        return updated

    def _find_existing(self, request_id: str) -> Path | None:
        for directory in (self.pending_dir, self.acked_dir, self.failed_dir):
            candidate = directory / f"{request_id}.json"
            if candidate.exists():
                return candidate
        return None

    def _read(self, path: Path) -> CodexQueuedRequest:
        return CodexQueuedRequest.from_dict(json.loads(path.read_text(encoding="utf-8")))

    def _ensure_dirs(self) -> None:
        self.pending_dir.mkdir(parents=True, exist_ok=True)
        self.acked_dir.mkdir(parents=True, exist_ok=True)
        self.failed_dir.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------
# Policy
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class CodexSlotFailoverPolicy:
    """Configuration for the Codex slot-pool failover controller."""

    slot_count: int
    slot_cooldown_seconds: float
    default_mode: FallbackMode
    stale_request_after_seconds: int
    critical_context_required_for_new_entries: bool
    queue_root: Path
    audit_log_path: Path
    max_delivery_attempts: int
    stale_queue_purge_after_seconds: float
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
    ) -> CodexSlotFailoverPolicy:
        def _resolve(path_str: str) -> Path:
            p = Path(path_str)
            if p.is_absolute():
                return p
            if root_path is not None:
                return (root_path / p).resolve()
            return p.resolve()

        slots_section = dict(payload.get("codex_slots", payload))
        backoff_section = dict(slots_section.get("backoff", {}))
        reason_modes_section = dict(slots_section.get("reason_modes", {}))

        return cls(
            slot_count=int(slots_section.get("slot_count", 3)),
            slot_cooldown_seconds=float(slots_section.get("slot_cooldown_seconds", 60.0)),
            default_mode=FallbackMode(str(slots_section.get("default_mode", "QUEUE_CONTEXT_ANALYSIS"))),
            stale_request_after_seconds=int(slots_section.get("stale_request_after_seconds", 30)),
            critical_context_required_for_new_entries=bool(
                slots_section.get("critical_context_required_for_new_entries", True)
            ),
            queue_root=_resolve(
                str(slots_section.get("queue_root", "data/codex_context_queue"))
            ),
            audit_log_path=_resolve(
                str(slots_section.get("audit_log_path", "logs/codex_slot_failover_audit.jsonl"))
            ),
            max_delivery_attempts=int(slots_section.get("max_delivery_attempts", 3)),
            stale_queue_purge_after_seconds=float(
                slots_section.get("stale_queue_purge_after_seconds", 300.0)
            ),
            backoff_policy=BoundedExponentialBackoffPolicy(
                max_attempts=int(backoff_section.get("max_attempts", 2)),
                initial_delay_seconds=float(backoff_section.get("initial_delay_seconds", 1.0)),
                multiplier=float(backoff_section.get("multiplier", 2.0)),
                max_delay_seconds=float(backoff_section.get("max_delay_seconds", 8.0)),
                retryable_reason_codes=tuple(
                    str(item).upper()
                    for item in backoff_section.get(
                        "retryable_reason_codes", ["CODEX_RATE_LIMIT", "CODEX_TIMEOUT"]
                    )
                ),
            ),
            reason_modes={
                str(k).upper(): FallbackMode(str(v))
                for k, v in reason_modes_section.items()
            },
        )


def load_codex_slot_policy(
    path: str | Path,
    *,
    root_path: Path | None = None,
) -> CodexSlotFailoverPolicy:
    config_path = Path(path).resolve()
    with config_path.open("r", encoding="utf-8") as handle:
        payload = yaml.safe_load(handle) or {}
    inferred_root = root_path or (
        config_path.parent.parent if config_path.parent.name == "config" else config_path.parent
    )
    return CodexSlotFailoverPolicy.from_dict(payload, root_path=inferred_root)


# ---------------------------------------------------------------------------
# Drain result
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class CodexDrainResult:
    """Summary of a queue drain pass."""

    processed: int
    succeeded: int
    failed: int
    skipped_no_slot: int
    elapsed_seconds: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "processed": self.processed,
            "succeeded": self.succeeded,
            "failed": self.failed,
            "skipped_no_slot": self.skipped_no_slot,
            "elapsed_seconds": round(self.elapsed_seconds, 3),
        }


# ---------------------------------------------------------------------------
# Main controller
# ---------------------------------------------------------------------------

_CONTEXT_CRITICAL_REASON_CODES = {
    "CODEX_RATE_LIMIT",
    "CODEX_TIMEOUT",
    "CODEX_UNAVAILABLE",
    "CODEX_TRANSPORT_UNAVAILABLE",
    "CODEX_TRANSPORT_ERROR",
    "ALL_SLOTS_EXHAUSTED",
    "STALE_REQUEST",
}


class CodexSlotFailoverController:
    """Slot-pool failover controller for Codex live context analysis.

    Usage
    -----
    Replace the bare ``execute_with_failover`` call in the coordinator with::

        outcome = self.codex_slot_controller.execute_with_slots(
            lambda attempt, slot_id: self.codex_adapter.review_live_context(
                ...
                correlation_id=f"{trace_id}:{slot_id}",
                allow_fallback=False,
            ),
            context=request_context,
            queue_payload={...},  # market context to store in queue
        )

    When all slots are exhausted the request is queued to disk and a
    ``QUEUE_CONTEXT_ANALYSIS`` failover decision is returned.  Call
    ``drain_queue()`` (e.g., from a scheduled task) to replay queued
    requests when slots recover.
    """

    def __init__(
        self,
        policy: CodexSlotFailoverPolicy,
        *,
        logger: logging.Logger | None = None,
        sleep_fn: SleepFn | None = None,
        now_fn: NowFn | None = None,
    ) -> None:
        self.policy = policy
        self.logger = logger or logging.getLogger(__name__)
        self.sleep_fn = sleep_fn or time.sleep
        self.now_fn = now_fn or utc_now
        self.slot_pool = CodexSlotPool(
            slot_count=policy.slot_count,
            default_cooldown_seconds=policy.slot_cooldown_seconds,
            logger=self.logger,
            now_fn=self.now_fn,
        )
        self.context_queue = CodexContextQueue(
            queue_root=policy.queue_root,
            max_delivery_attempts=policy.max_delivery_attempts,
            logger=self.logger,
        )
        self.audit_logger = FailoverAuditLogger(policy.audit_log_path, logger=self.logger)

    # ------------------------------------------------------------------
    # Main execution path
    # ------------------------------------------------------------------

    def execute_with_slots(
        self,
        request_fn: RequestFn,
        *,
        context: LLMRequestContext,
        queue_payload: dict[str, Any] | None = None,
    ) -> LLMInvocationOutcome:
        """Execute a Codex live-context request with slot rotation and queue fallback.

        Parameters
        ----------
        request_fn:
            Callable ``(attempt, slot_id) -> CodexLiveDecision``.
            Raise ``CodexRateLimitError`` to trigger slot rotation.
        context:
            LLMRequestContext describing the trade decision frame.
        queue_payload:
            Additional market data to store in the disk queue if all slots
            are exhausted (headlines, market context, etc.).
        """
        if self._is_stale(context):
            return self._stale_outcome(context, attempts=0)

        max_attempts = max(1, self.policy.backoff_policy.max_attempts)
        slot: CodexSlot | None = None

        for attempt in range(1, max_attempts + 1):
            slot = self.slot_pool.acquire()
            if slot is None:
                return self._queue_and_decide(
                    context=context,
                    reason_code="ALL_SLOTS_EXHAUSTED",
                    reason_details="All Codex slots are rate-limited; request queued for deferred analysis.",
                    attempts=attempt,
                    queue_payload=queue_payload or {},
                )

            try:
                response = request_fn(attempt, slot.slot_id)
                self._audit(
                    event_type="codex_slot_success",
                    correlation_id=context.correlation_id,
                    summary=f"Codex slot {slot.slot_id} succeeded attempt={attempt}",
                    reason_codes=(),
                    mode=None,
                    payload={
                        "slot_id": slot.slot_id,
                        "attempt": attempt,
                        "request_id": context.request_id,
                    },
                )
                return LLMInvocationOutcome(
                    success=True,
                    correlation_id=context.correlation_id,
                    request_id=context.request_id,
                    attempts=attempt,
                    response=response,
                )

            except Exception as exc:
                reason_code = self._classify(exc)
                is_rate_limit = reason_code in ("CODEX_RATE_LIMIT", "RATE_LIMIT")

                if is_rate_limit:
                    self.slot_pool.mark_rate_limited(
                        slot.slot_id,
                        cooldown_seconds=self.policy.slot_cooldown_seconds,
                    )
                    # Try next slot on next iteration (no sleep for slot rotation)
                    self.logger.info(
                        "codex_slot rate_limited slot=%s attempt=%d, rotating…",
                        slot.slot_id,
                        attempt,
                    )
                    continue

                # Non-rate-limit error: check backoff policy
                if self.policy.backoff_policy.should_retry(reason_code, attempt=attempt):
                    schedule = self.policy.backoff_policy.schedule(attempt, now=self.now_fn())
                    if self._would_be_stale(context, delay_seconds=schedule.delay_seconds):
                        return self._stale_outcome(context, attempts=attempt)
                    self.logger.info(
                        "codex_slot retry scheduled slot=%s reason=%s delay=%.2fs",
                        slot.slot_id,
                        reason_code,
                        schedule.delay_seconds,
                    )
                    if schedule.delay_seconds > 0:
                        self.sleep_fn(schedule.delay_seconds)
                    continue

                # Non-retryable error → failover decision (no queue)
                decision = self._build_decision(
                    context=context,
                    reason_code=reason_code,
                    reason_details=str(exc),
                    attempts=attempt,
                    queued_request_path=None,
                )
                return LLMInvocationOutcome(
                    success=False,
                    correlation_id=context.correlation_id,
                    request_id=context.request_id,
                    attempts=attempt,
                    failover_decision=decision,
                )

        # All attempts exhausted, all slots rate-limited
        return self._queue_and_decide(
            context=context,
            reason_code="ALL_SLOTS_EXHAUSTED",
            reason_details="Codex slot pool exhausted after all retry attempts.",
            attempts=max_attempts,
            queue_payload=queue_payload or {},
        )

    # ------------------------------------------------------------------
    # Queue drain (operator / scheduled)
    # ------------------------------------------------------------------

    def drain_queue(
        self,
        request_fn: RequestFn,
        *,
        max_items: int = 10,
        context_factory: Callable[[CodexQueuedRequest], LLMRequestContext] | None = None,
    ) -> CodexDrainResult:
        """Replay pending queued requests when slots have recovered.

        Parameters
        ----------
        request_fn:
            Same signature as ``execute_with_slots``.
        max_items:
            Maximum number of requests to drain per call.
        context_factory:
            Optional factory to build an ``LLMRequestContext`` from a queued
            request.  Defaults to a sensible reconstruction.
        """
        started = time.perf_counter()
        pending = self.context_queue.list_pending(limit=max_items)
        succeeded = failed = skipped = 0

        for queued in pending:
            if self.slot_pool.all_rate_limited:
                skipped += len(pending) - (succeeded + failed + skipped)
                break

            ctx = (context_factory(queued) if context_factory else self._default_context(queued))

            # Skip if stale
            if self._is_stale(ctx):
                self.context_queue.fail(queued.request_id, "STALE_DURING_DRAIN")
                failed += 1
                continue

            # Skip if exceeded max delivery attempts
            if queued.delivery_attempts >= self.policy.max_delivery_attempts:
                self.context_queue.fail(queued.request_id, "MAX_DELIVERY_ATTEMPTS_EXCEEDED")
                failed += 1
                continue

            slot = self.slot_pool.acquire()
            if slot is None:
                skipped += 1
                continue

            try:
                self.context_queue.retry(queued.request_id)
                request_fn(1, slot.slot_id)
                self.context_queue.ack(queued.request_id)
                succeeded += 1
                self.logger.info(
                    "codex_queue drained request_id=%s slot=%s",
                    queued.request_id,
                    slot.slot_id,
                )
            except Exception as exc:
                reason = self._classify(exc)
                if reason in ("CODEX_RATE_LIMIT", "RATE_LIMIT"):
                    self.slot_pool.mark_rate_limited(slot.slot_id)
                    skipped += 1
                else:
                    self.context_queue.fail(queued.request_id, str(exc))
                    failed += 1
                self.logger.warning(
                    "codex_queue drain failed request_id=%s slot=%s reason=%s: %s",
                    queued.request_id,
                    slot.slot_id,
                    reason,
                    exc,
                )

        elapsed = time.perf_counter() - started
        result = CodexDrainResult(
            processed=len(pending),
            succeeded=succeeded,
            failed=failed,
            skipped_no_slot=skipped,
            elapsed_seconds=elapsed,
        )
        self._audit(
            event_type="codex_queue_drain",
            correlation_id="system",
            summary=(
                f"Queue drain: processed={result.processed} succeeded={result.succeeded} "
                f"failed={result.failed} skipped={result.skipped_no_slot}"
            ),
            reason_codes=(),
            mode=None,
            payload=result.to_dict(),
        )
        return result

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------

    def slot_snapshot(self) -> dict[str, Any]:
        return {
            "slots": self.slot_pool.snapshot(),
            "available": self.slot_pool.available_count,
            "total": self.slot_pool.slot_count,
            "all_rate_limited": self.slot_pool.all_rate_limited,
            "pending_queue": self.context_queue.pending_count(),
            "failed_queue": self.context_queue.failed_count(),
            "soonest_recovery_seconds": self.slot_pool.soonest_recovery_seconds(),
        }

    def purge_stale_queue(self) -> int:
        """Remove stale pending requests. Returns count purged."""
        return self.context_queue.purge_stale(
            max_age_seconds=self.policy.stale_queue_purge_after_seconds,
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _classify(self, exc: Exception) -> str:
        message = str(exc).lower()
        if isinstance(exc, CodexRateLimitError) or "rate limit" in message:
            return "CODEX_RATE_LIMIT"
        if isinstance(exc, (TimeoutError, CodexTimeoutError)) or "timeout" in message:
            return "CODEX_TIMEOUT"
        if isinstance(exc, CodexResponseParseError):
            return "CODEX_RESPONSE_INVALID"
        if "transport is not configured" in message:
            return "CODEX_TRANSPORT_UNAVAILABLE"
        if "not configured" in message or "unavailable" in message or "connection" in message:
            return "CODEX_UNAVAILABLE"
        return "CODEX_TRANSPORT_ERROR"

    def _is_stale(self, context: LLMRequestContext) -> bool:
        age = (self.now_fn() - context.created_at).total_seconds()
        return age > self.policy.stale_request_after_seconds

    def _would_be_stale(self, context: LLMRequestContext, *, delay_seconds: float) -> bool:
        future_age = (
            self.now_fn() + timedelta(seconds=delay_seconds) - context.created_at
        ).total_seconds()
        return future_age > self.policy.stale_request_after_seconds

    def _behavior(
        self,
        reason_codes: tuple[str, ...],
        *,
        requested_new_trade: bool,
    ) -> FallbackBehavior:
        modes = [self.policy.mode_for_reason(code) for code in reason_codes] or [
            self.policy.default_mode
        ]
        selected = strictest_fallback_mode(modes)
        if (
            self.policy.critical_context_required_for_new_entries
            and requested_new_trade
            and any(code in _CONTEXT_CRITICAL_REASON_CODES for code in reason_codes)
            and resolve_fallback_behavior(selected).allow_new_trades
        ):
            selected = FallbackMode.REVIEW_REQUIRED
        return resolve_fallback_behavior(selected)

    def _build_decision(
        self,
        *,
        context: LLMRequestContext,
        reason_code: str,
        reason_details: str,
        attempts: int,
        queued_request_path: Path | None,
        stale_request: bool = False,
    ) -> LLMFailoverDecision:
        reason_codes = _dedupe_reason_codes((reason_code,))
        behavior = self._behavior(reason_codes, requested_new_trade=context.requested_new_trade)
        operator_summary = (
            f"CODEX_SLOT failover -> {behavior.mode.value} "
            f"symbol={context.symbol or 'UNKNOWN'} "
            f"reasons={','.join(reason_codes)} "
            f"new_trades={'allowed' if behavior.allow_new_trades else 'blocked'} "
            f"attempts={attempts}"
        )
        audit_message = (
            f"Codex slot failover mode={behavior.mode.value} "
            f"task={context.task_type} reasons={','.join(reason_codes)} "
            f"new_trades={'allow' if behavior.allow_new_trades else 'block'}"
            + (f" queue={queued_request_path}" if queued_request_path else "")
        )
        decision = LLMFailoverDecision(
            correlation_id=context.correlation_id,
            request_id=context.request_id,
            task_type=context.task_type,
            timestamp=self.now_fn(),
            mode=behavior.mode,
            reason_code=reason_codes[0],
            reason_codes=reason_codes,
            allow_new_trades=behavior.allow_new_trades,
            allow_manage_open_positions=behavior.allow_manage_open_positions,
            manage_open_positions_only=behavior.manage_open_positions_only,
            queue_context_analysis=behavior.queue_context_analysis,
            review_required=behavior.review_required,
            pause_service=behavior.pause_service,
            stale_request=stale_request,
            retry_scheduled=False,
            retry_delay_seconds=self.slot_pool.soonest_recovery_seconds(),
            queued_request_path=queued_request_path,
            reason_details=reason_details,
            operator_summary=operator_summary,
            audit_message=audit_message,
            source="codex_slot",
        )
        self._audit(
            event_type="codex_slot_failover_applied",
            correlation_id=context.correlation_id,
            summary=operator_summary,
            reason_codes=reason_codes,
            mode=behavior.mode.value,
            payload={
                "attempts": attempts,
                "decision": decision.to_dict(),
                "context": context.to_dict(),
                "slot_snapshot": self.slot_snapshot(),
            },
        )
        self.logger.warning(
            "codex_slot failover correlation_id=%s reasons=%s mode=%s",
            context.correlation_id,
            ",".join(reason_codes),
            behavior.mode.value,
        )
        return decision

    def _queue_and_decide(
        self,
        *,
        context: LLMRequestContext,
        reason_code: str,
        reason_details: str,
        attempts: int,
        queue_payload: dict[str, Any],
    ) -> LLMInvocationOutcome:
        queued_path = self.context_queue.publish(
            request_id=context.request_id,
            correlation_id=context.correlation_id,
            symbol=context.symbol,
            task_type=context.task_type,
            reason_code=reason_code,
            reason_details=reason_details,
            context=context.to_dict(),
            payload=queue_payload,
        )
        decision = self._build_decision(
            context=context,
            reason_code=reason_code,
            reason_details=reason_details,
            attempts=attempts,
            queued_request_path=queued_path,
        )
        return LLMInvocationOutcome(
            success=False,
            correlation_id=context.correlation_id,
            request_id=context.request_id,
            attempts=attempts,
            failover_decision=decision,
        )

    def _stale_outcome(
        self, context: LLMRequestContext, *, attempts: int
    ) -> LLMInvocationOutcome:
        decision = self._build_decision(
            context=context,
            reason_code="STALE_REQUEST",
            reason_details="Codex slot request exceeded stale threshold.",
            attempts=attempts,
            queued_request_path=None,
            stale_request=True,
        )
        return LLMInvocationOutcome(
            success=False,
            correlation_id=context.correlation_id,
            request_id=context.request_id,
            attempts=attempts,
            failover_decision=decision,
        )

    @staticmethod
    def _default_context(queued: CodexQueuedRequest) -> LLMRequestContext:
        return LLMRequestContext(
            correlation_id=queued.correlation_id,
            request_id=queued.request_id,
            task_type=queued.task_type,
            created_at=queued.queued_at,
            symbol=queued.symbol,
            requested_new_trade=bool(queued.context.get("requested_new_trade", True)),
            has_open_positions=bool(queued.context.get("has_open_positions", False)),
            metadata=dict(queued.context.get("metadata", {})),
        )

    def _audit(
        self,
        *,
        event_type: str,
        correlation_id: str,
        summary: str,
        reason_codes: tuple[str, ...],
        mode: str | None,
        payload: dict[str, Any],
    ) -> None:
        self.audit_logger.record(
            event_type=event_type,
            correlation_id=correlation_id,
            source="codex_slot",
            summary=summary,
            reason_codes=reason_codes,
            mode=mode,
            payload=payload,
        )


# ---------------------------------------------------------------------------
# Public surface
# ---------------------------------------------------------------------------

__all__ = [
    "CodexContextQueue",
    "CodexDrainResult",
    "CodexQueuedRequest",
    "CodexQueueState",
    "CodexSlot",
    "CodexSlotFailoverController",
    "CodexSlotFailoverPolicy",
    "CodexSlotPool",
    "CodexSlotState",
    "load_codex_slot_policy",
]
