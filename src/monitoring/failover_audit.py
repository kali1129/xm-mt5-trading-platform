"""Dedicated audit records and summaries for failover activity."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
import logging
from pathlib import Path
from typing import Any

from common.clock import ensure_utc, utc_now
from common.jsonl import append_jsonl, read_jsonl_records


def _json_safe(value: Any) -> Any:
    if hasattr(value, "to_dict") and callable(value.to_dict):
        return _json_safe(value.to_dict())
    if isinstance(value, datetime):
        return ensure_utc(value).isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    return value


@dataclass(frozen=True, slots=True)
class FailoverAuditRecord:
    """One append-only failover audit record."""

    event_type: str
    correlation_id: str
    timestamp: datetime
    source: str
    summary: str
    reason_codes: tuple[str, ...] = ()
    mode: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", ensure_utc(self.timestamp))

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_type": self.event_type,
            "correlation_id": self.correlation_id,
            "timestamp": self.timestamp.isoformat(),
            "source": self.source,
            "summary": self.summary,
            "reason_codes": list(self.reason_codes),
            "mode": self.mode,
            "payload": _json_safe(self.payload),
        }


@dataclass(frozen=True, slots=True)
class FailoverAuditSummary:
    """Operator-facing summary of recorded failover activity."""

    generated_at: datetime
    total_records: int
    counts_by_mode: dict[str, int]
    counts_by_reason: dict[str, int]
    latest_record: dict[str, Any] | None
    queue_depth: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(self, "generated_at", ensure_utc(self.generated_at))

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at.isoformat(),
            "total_records": self.total_records,
            "counts_by_mode": dict(self.counts_by_mode),
            "counts_by_reason": dict(self.counts_by_reason),
            "latest_record": _json_safe(self.latest_record),
            "queue_depth": self.queue_depth,
        }


class FailoverAuditLogger:
    """Writes and summarizes failover-specific audit activity."""

    def __init__(self, path: Path, *, logger: logging.Logger | None = None) -> None:
        self.path = path
        self.logger = logger or logging.getLogger("xm_bot.failover_audit")
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def record(
        self,
        *,
        event_type: str,
        correlation_id: str,
        source: str,
        summary: str,
        reason_codes: tuple[str, ...] = (),
        mode: str | None = None,
        payload: dict[str, Any] | None = None,
        timestamp: datetime | None = None,
    ) -> dict[str, Any]:
        record = FailoverAuditRecord(
            event_type=event_type,
            correlation_id=correlation_id,
            timestamp=timestamp or utc_now(),
            source=source,
            summary=summary,
            reason_codes=reason_codes,
            mode=mode,
            payload=payload or {},
        ).to_dict()
        append_jsonl(self.path, record)
        return record

    def iter_records(self) -> list[dict[str, Any]]:
        return read_jsonl_records(self.path)

    def latest_record(self, *, event_type: str | None = None) -> dict[str, Any] | None:
        records = self.iter_records()
        for record in reversed(records):
            if event_type is None or str(record.get("event_type")) == event_type:
                return record
        return None

    def build_summary(
        self,
        *,
        queue_dir: Path | None = None,
        limit: int | None = None,
    ) -> FailoverAuditSummary:
        records = self.iter_records()
        if limit is not None and limit > 0:
            records = records[-limit:]
        counts_by_mode = Counter(
            str(record.get("mode"))
            for record in records
            if record.get("mode")
        )
        counts_by_reason: Counter[str] = Counter()
        for record in records:
            reason_codes = record.get("reason_codes", [])
            if isinstance(reason_codes, list):
                counts_by_reason.update(str(code) for code in reason_codes)
        queue_depth = 0
        if queue_dir is not None and queue_dir.exists():
            queue_depth = len(list(queue_dir.glob("*.json")))
        return FailoverAuditSummary(
            generated_at=utc_now(),
            total_records=len(records),
            counts_by_mode=dict(counts_by_mode),
            counts_by_reason=dict(counts_by_reason),
            latest_record=records[-1] if records else None,
            queue_depth=queue_depth,
        )


__all__ = ["FailoverAuditLogger", "FailoverAuditRecord", "FailoverAuditSummary"]
