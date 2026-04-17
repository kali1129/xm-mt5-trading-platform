"""Legacy OpenClaw event model and queue retained for historical reference."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
import json
import logging
from pathlib import Path
from typing import Any

from common.ids import new_trace_id


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _json_safe(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    return value


class OpenClawEventType(StrEnum):
    """Operational event families supported by OpenClaw."""

    INCIDENT_SUMMARY = "INCIDENT_SUMMARY"
    NEWS_PACKAGE = "NEWS_PACKAGE"
    DASHBOARD_SNAPSHOT = "DASHBOARD_SNAPSHOT"
    TASK_ROUTE = "TASK_ROUTE"
    CONTEXT_REVIEW_REQUEST = "CONTEXT_REVIEW_REQUEST"
    ALERT_FORWARD = "ALERT_FORWARD"


class OpenClawPriority(StrEnum):
    """Coarse operational priority values."""

    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class OpenClawBoundedCommand(StrEnum):
    """Explicitly allowed orchestration commands."""

    SUMMARIZE_INCIDENT = "SUMMARIZE_INCIDENT"
    AGGREGATE_NEWS = "AGGREGATE_NEWS"
    UPDATE_DASHBOARD = "UPDATE_DASHBOARD"
    ROUTE_NON_CRITICAL_TASK = "ROUTE_NON_CRITICAL_TASK"
    QUEUE_CONTEXT_REVIEW = "QUEUE_CONTEXT_REVIEW"
    FORWARD_ALERT = "FORWARD_ALERT"


class OpenClawMessageState(StrEnum):
    """Queue lifecycle states for OpenClaw messages."""

    PENDING = "PENDING"
    ACKED = "ACKED"
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True)
class OpenClawEvent:
    """One bounded orchestration event for OpenClaw."""

    event_id: str
    correlation_id: str
    created_at: datetime
    event_type: OpenClawEventType
    source_system: str
    summary: str
    priority: OpenClawPriority
    payload: dict[str, Any] = field(default_factory=dict)
    bounded_commands: tuple[OpenClawBoundedCommand, ...] = field(default_factory=tuple)
    tags: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        object.__setattr__(self, "created_at", _ensure_utc(self.created_at))
        if not self.event_id.strip():
            raise ValueError("event_id must be non-empty.")
        if not self.correlation_id.strip():
            raise ValueError("correlation_id must be non-empty.")
        if not self.source_system.strip():
            raise ValueError("source_system must be non-empty.")
        if not self.summary.strip():
            raise ValueError("summary must be non-empty.")
        if not self.bounded_commands:
            raise ValueError("bounded_commands must include at least one allowed command.")

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "correlation_id": self.correlation_id,
            "created_at": self.created_at.isoformat(),
            "event_type": self.event_type.value,
            "source_system": self.source_system,
            "summary": self.summary,
            "priority": self.priority.value,
            "payload": _json_safe(self.payload),
            "bounded_commands": [command.value for command in self.bounded_commands],
            "tags": list(self.tags),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> OpenClawEvent:
        commands_raw = payload.get("bounded_commands", [])
        tags_raw = payload.get("tags", [])
        return cls(
            event_id=str(payload["event_id"]),
            correlation_id=str(payload["correlation_id"]),
            created_at=datetime.fromisoformat(str(payload["created_at"])),
            event_type=OpenClawEventType(str(payload["event_type"])),
            source_system=str(payload["source_system"]),
            summary=str(payload["summary"]),
            priority=OpenClawPriority(str(payload["priority"])),
            payload=dict(payload.get("payload", {})),
            bounded_commands=tuple(OpenClawBoundedCommand(str(item)) for item in commands_raw),
            tags=tuple(str(item) for item in tags_raw),
        )


@dataclass(frozen=True, slots=True)
class OpenClawQueueMessage:
    """A queued OpenClaw event with delivery metadata."""

    event: OpenClawEvent
    state: OpenClawMessageState
    delivery_attempts: int = 0
    updated_at: datetime = field(default_factory=_utc_now)
    last_error: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "updated_at", _ensure_utc(self.updated_at))
        if self.delivery_attempts < 0:
            raise ValueError("delivery_attempts must be non-negative.")

    def to_dict(self) -> dict[str, Any]:
        return {
            "event": self.event.to_dict(),
            "state": self.state.value,
            "delivery_attempts": self.delivery_attempts,
            "updated_at": self.updated_at.isoformat(),
            "last_error": self.last_error,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> OpenClawQueueMessage:
        return cls(
            event=OpenClawEvent.from_dict(dict(payload["event"])),
            state=OpenClawMessageState(str(payload["state"])),
            delivery_attempts=int(payload.get("delivery_attempts", 0)),
            updated_at=datetime.fromisoformat(str(payload["updated_at"])),
            last_error=str(payload["last_error"]) if payload.get("last_error") is not None else None,
        )


@dataclass(frozen=True, slots=True)
class OpenClawPublishResult:
    """Outcome of publishing an event to the OpenClaw queue."""

    event_id: str
    correlation_id: str
    status: str
    queue_path: Path

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "correlation_id": self.correlation_id,
            "status": self.status,
            "queue_path": str(self.queue_path),
        }


class OpenClawEventBus:
    """File-backed event queue with duplicate protection and explicit state transitions."""

    def __init__(self, queue_root: Path, logger: logging.Logger | None = None) -> None:
        self.queue_root = queue_root
        self.logger = logger or logging.getLogger(__name__)
        self.pending_dir = self.queue_root / "pending"
        self.acked_dir = self.queue_root / "acked"
        self.failed_dir = self.queue_root / "failed"

    def publish(self, event: OpenClawEvent) -> OpenClawPublishResult:
        self._ensure_dirs()
        existing = self._find_existing_path(event.event_id)
        if existing is not None:
            return OpenClawPublishResult(
                event_id=event.event_id,
                correlation_id=event.correlation_id,
                status="duplicate",
                queue_path=existing,
            )

        message = OpenClawQueueMessage(event=event, state=OpenClawMessageState.PENDING)
        target = self.pending_dir / f"{event.event_id}.json"
        temp_path = target.with_suffix(".json.tmp")
        temp_path.write_text(json.dumps(message.to_dict(), sort_keys=True), encoding="utf-8")
        temp_path.replace(target)
        return OpenClawPublishResult(
            event_id=event.event_id,
            correlation_id=event.correlation_id,
            status="published",
            queue_path=target,
        )

    def list_pending(self, limit: int | None = None) -> list[OpenClawQueueMessage]:
        self._ensure_dirs()
        paths = sorted(self.pending_dir.glob("*.json"))
        if limit is not None:
            paths = paths[:limit]
        return [self._read_message(path) for path in paths]

    def ack(self, event_id: str) -> OpenClawQueueMessage:
        return self._transition(event_id=event_id, target_state=OpenClawMessageState.ACKED)

    def fail(self, event_id: str, reason: str) -> OpenClawQueueMessage:
        return self._transition(
            event_id=event_id,
            target_state=OpenClawMessageState.FAILED,
            last_error=reason,
        )

    def retry(self, event_id: str, reason: str) -> OpenClawQueueMessage:
        path = self.pending_dir / f"{event_id}.json"
        if not path.exists():
            raise FileNotFoundError(f"Pending event not found: {event_id}")
        message = self._read_message(path)
        updated = OpenClawQueueMessage(
            event=message.event,
            state=OpenClawMessageState.PENDING,
            delivery_attempts=message.delivery_attempts + 1,
            updated_at=_utc_now(),
            last_error=reason,
        )
        path.write_text(json.dumps(updated.to_dict(), sort_keys=True), encoding="utf-8")
        return updated

    def pending_count(self) -> int:
        self._ensure_dirs()
        return len(list(self.pending_dir.glob("*.json")))

    @staticmethod
    def new_event_id(prefix: str = "openclaw") -> str:
        return new_trace_id(prefix)

    def _transition(
        self,
        *,
        event_id: str,
        target_state: OpenClawMessageState,
        last_error: str | None = None,
    ) -> OpenClawQueueMessage:
        self._ensure_dirs()
        source_path = self.pending_dir / f"{event_id}.json"
        if not source_path.exists():
            raise FileNotFoundError(f"Pending event not found: {event_id}")

        message = self._read_message(source_path)
        updated = OpenClawQueueMessage(
            event=message.event,
            state=target_state,
            delivery_attempts=message.delivery_attempts,
            updated_at=_utc_now(),
            last_error=last_error,
        )
        target_dir = self.acked_dir if target_state == OpenClawMessageState.ACKED else self.failed_dir
        target_path = target_dir / source_path.name
        temp_path = target_path.with_suffix(".json.tmp")
        temp_path.write_text(json.dumps(updated.to_dict(), sort_keys=True), encoding="utf-8")
        temp_path.replace(target_path)
        source_path.unlink(missing_ok=True)
        return updated

    def _find_existing_path(self, event_id: str) -> Path | None:
        self._ensure_dirs()
        for directory in (self.pending_dir, self.acked_dir, self.failed_dir):
            candidate = directory / f"{event_id}.json"
            if candidate.exists():
                return candidate
        return None

    def _read_message(self, path: Path) -> OpenClawQueueMessage:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return OpenClawQueueMessage.from_dict(payload)

    def _ensure_dirs(self) -> None:
        self.pending_dir.mkdir(parents=True, exist_ok=True)
        self.acked_dir.mkdir(parents=True, exist_ok=True)
        self.failed_dir.mkdir(parents=True, exist_ok=True)
