"""Structured local event bus for bounded analysis agents."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from common.clock import ensure_utc, utc_now
from common.jsonl import append_jsonl, read_jsonl_records


class AgentEventType(StrEnum):
    """Event types emitted by local bounded analysis agents."""

    AGENT_STARTED = "AGENT_STARTED"
    AGENT_RESULT = "AGENT_RESULT"
    CHAIN_RESULT = "CHAIN_RESULT"
    AGENT_STOP_REQUESTED = "AGENT_STOP_REQUESTED"
    AGENT_STOPPED = "AGENT_STOPPED"
    AGENT_ERROR = "AGENT_ERROR"


@dataclass(frozen=True, slots=True)
class AgentEventRecord:
    """One structured local-agent event."""

    event_type: AgentEventType
    agent_name: str
    profile_name: str
    correlation_id: str
    timestamp: datetime
    payload: dict[str, Any]

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", ensure_utc(self.timestamp))

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_type": self.event_type.value,
            "agent_name": self.agent_name,
            "profile_name": self.profile_name,
            "correlation_id": self.correlation_id,
            "timestamp": self.timestamp.isoformat(),
            "payload": self.payload,
        }


class AgentEventBus:
    """Append-only local exchange surface for bounded agent outputs."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def publish(
        self,
        *,
        event_type: AgentEventType,
        agent_name: str,
        profile_name: str,
        correlation_id: str,
        payload: dict[str, Any],
        timestamp: datetime | None = None,
    ) -> AgentEventRecord:
        record = AgentEventRecord(
            event_type=event_type,
            agent_name=agent_name,
            profile_name=profile_name,
            correlation_id=correlation_id,
            timestamp=timestamp or utc_now(),
            payload=payload,
        )
        append_jsonl(self.path, record.to_dict(), default=self._json_default)
        return record

    def recent_events(self, *, limit: int = 50, agent_name: str | None = None) -> list[dict[str, Any]]:
        records = read_jsonl_records(self.path)
        if agent_name is not None:
            records = [record for record in records if str(record.get("agent_name")) == agent_name]
        return records[-limit:]

    @staticmethod
    def _json_default(value: Any) -> Any:
        if isinstance(value, datetime):
            return ensure_utc(value).isoformat()
        if hasattr(value, "to_dict") and callable(value.to_dict):
            return value.to_dict()
        if hasattr(value, "__dataclass_fields__"):
            return asdict(value)
        if isinstance(value, Path):
            return str(value)
        raise TypeError(f"Unsupported local agent event value: {type(value)!r}")


__all__ = ["AgentEventBus", "AgentEventRecord", "AgentEventType"]
