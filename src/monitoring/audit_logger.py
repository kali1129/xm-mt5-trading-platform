"""Append-only JSON audit logging with daily summaries."""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, is_dataclass
from datetime import UTC, date, datetime
from enum import Enum, StrEnum
import json
from pathlib import Path
from typing import Any, Iterable

from common.clock import ensure_utc, utc_now
from common.jsonl import append_jsonl, read_jsonl_records


def _json_default(value: Any) -> Any:
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, datetime):
        return ensure_utc(value).isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"Unsupported audit value: {type(value)!r}")


def _json_safe(value: Any) -> Any:
    if is_dataclass(value):
        return _json_safe(asdict(value))
    if isinstance(value, datetime):
        return ensure_utc(value).isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    return value


class AuditSeverity(StrEnum):
    """Severity values for operational audit entries."""

    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


@dataclass(frozen=True, slots=True)
class AuditLogEntry:
    """One append-only audit record."""

    event_type: str
    trace_id: str
    timestamp: datetime
    severity: AuditSeverity
    payload: dict[str, Any]
    correlation_id: str | None = None
    summary: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", ensure_utc(self.timestamp))

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_type": self.event_type,
            "trace_id": self.trace_id,
            "timestamp": self.timestamp.isoformat(),
            "severity": self.severity.value,
            "correlation_id": self.correlation_id,
            "summary": self.summary,
            "payload": _json_safe(self.payload),
        }


@dataclass(frozen=True, slots=True)
class DailyAuditSummary:
    """Rolling daily summary of audit activity."""

    summary_date: date
    generated_at: datetime
    total_events: int
    counts_by_event_type: dict[str, int]
    counts_by_severity: dict[str, int]
    anomaly_counters: dict[str, int]

    def __post_init__(self) -> None:
        object.__setattr__(self, "generated_at", ensure_utc(self.generated_at))

    def to_dict(self) -> dict[str, Any]:
        return {
            "summary_date": self.summary_date.isoformat(),
            "generated_at": self.generated_at.isoformat(),
            "total_events": self.total_events,
            "counts_by_event_type": dict(self.counts_by_event_type),
            "counts_by_severity": dict(self.counts_by_severity),
            "anomaly_counters": dict(self.anomaly_counters),
        }

    def to_text(self) -> str:
        lines = [
            f"Daily audit summary for {self.summary_date.isoformat()}",
            f"Generated at: {self.generated_at.isoformat()}",
            f"Total events: {self.total_events}",
            "Counts by event type:",
        ]
        for event_type, count in sorted(self.counts_by_event_type.items()):
            lines.append(f"- {event_type}: {count}")
        lines.append("Counts by severity:")
        for severity, count in sorted(self.counts_by_severity.items()):
            lines.append(f"- {severity}: {count}")
        if self.anomaly_counters:
            lines.append("Anomaly counters:")
            for code, count in sorted(self.anomaly_counters.items()):
                lines.append(f"- {code}: {count}")
        return "\n".join(lines)


class AuditLogger:
    """Writes audit logs, JSON summaries, and human-readable daily reports."""

    def __init__(self, path: Path, *, summary_dir: Path | None = None) -> None:
        self.path = path
        self.summary_dir = summary_dir or self.path.parent / "daily_summaries"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.summary_dir.mkdir(parents=True, exist_ok=True)

    def record(
        self,
        *,
        event_type: str,
        trace_id: str,
        payload: dict[str, Any],
        severity: AuditSeverity = AuditSeverity.INFO,
        correlation_id: str | None = None,
        summary: str | None = None,
        timestamp: datetime | None = None,
    ) -> None:
        entry = AuditLogEntry(
            event_type=event_type,
            trace_id=trace_id,
            timestamp=timestamp or utc_now(),
            severity=severity,
            payload=payload,
            correlation_id=correlation_id,
            summary=summary,
        )
        append_jsonl(self.path, entry.to_dict(), default=_json_default)

    def record_signal(self, signal: Any) -> None:
        self.record(
            event_type="signal",
            trace_id=str(getattr(signal, "trace_id", "signal-unknown")),
            payload={"signal": signal},
            summary=f"Signal emitted: {getattr(getattr(signal, 'action', None), 'value', 'unknown')}",
        )

    def record_risk_decision(self, decision: Any) -> None:
        severity = AuditSeverity.INFO if bool(getattr(decision, "approved", False)) else AuditSeverity.WARNING
        self.record(
            event_type="risk_decision",
            trace_id=str(getattr(decision, "trace_id", "risk-unknown")),
            payload={"risk_decision": decision},
            severity=severity,
            summary=f"Risk disposition: {getattr(getattr(decision, 'disposition', None), 'value', 'unknown')}",
        )

    def record_blocked_trade(self, *, trace_id: str, payload: dict[str, Any]) -> None:
        self.record(
            event_type="blocked_trade",
            trace_id=trace_id,
            payload=payload,
            severity=AuditSeverity.WARNING,
            summary="Trade blocked before execution.",
        )

    def record_execution_attempt(self, attempt: Any) -> None:
        self.record(
            event_type="execution_attempt",
            trace_id=str(getattr(attempt, "trace_id", "execution-unknown")),
            payload={"execution_attempt": attempt},
            summary=f"Execution attempt phase: {getattr(attempt, 'phase', 'unknown')}",
        )

    def record_execution_outcome(self, outcome: Any) -> None:
        raw_status = getattr(getattr(outcome, "status", None), "value", "unknown")
        severity = AuditSeverity.WARNING if raw_status in {"rejected", "error"} else AuditSeverity.INFO
        self.record(
            event_type="execution_outcome",
            trace_id=str(getattr(outcome, "trace_id", "execution-unknown")),
            payload={"execution_outcome": outcome},
            severity=severity,
            summary=f"Execution outcome: {raw_status}",
        )

    def record_llm_context_decision(
        self,
        *,
        trace_id: str,
        correlation_id: str | None,
        payload: dict[str, Any],
    ) -> None:
        self.record(
            event_type="llm_context_decision",
            trace_id=trace_id,
            correlation_id=correlation_id,
            payload=payload,
            summary="LLM context decision recorded.",
        )

    def record_failover_event(
        self,
        *,
        trace_id: str,
        correlation_id: str | None,
        payload: dict[str, Any],
    ) -> None:
        self.record(
            event_type="failover_event",
            trace_id=trace_id,
            correlation_id=correlation_id,
            payload=payload,
            severity=AuditSeverity.WARNING,
            summary="Failover event recorded.",
        )

    def record_config_load(
        self,
        *,
        trace_id: str,
        mode: str,
        config_dir: str,
        env_file: str | None,
        loaded_files: Iterable[str],
    ) -> None:
        self.record(
            event_type="config_load",
            trace_id=trace_id,
            payload={
                "mode": mode,
                "config_dir": config_dir,
                "env_file": env_file,
                "loaded_files": list(loaded_files),
            },
            summary=f"Configuration loaded for mode={mode}.",
        )

    def record_manual_override(
        self,
        *,
        trace_id: str,
        override_name: str,
        operator: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        self.record(
            event_type="manual_override",
            trace_id=trace_id,
            payload={
                "override_name": override_name,
                "operator": operator,
                "details": dict(payload or {}),
            },
            severity=AuditSeverity.WARNING,
            summary=f"Manual override applied: {override_name}",
        )

    def iter_records(self) -> list[dict[str, Any]]:
        return read_jsonl_records(self.path)

    def build_daily_summary(self, summary_date: date | None = None) -> DailyAuditSummary:
        target_date = summary_date or utc_now().date()
        relevant = [
            record
            for record in self.iter_records()
            if datetime.fromisoformat(str(record["timestamp"])).date() == target_date
        ]
        counts_by_event_type = Counter(str(record.get("event_type", "unknown")) for record in relevant)
        counts_by_severity = Counter(str(record.get("severity", "INFO")) for record in relevant)
        anomaly_counters = Counter()
        for record in relevant:
            anomaly_counters.update(self._extract_anomalies(record))
        return DailyAuditSummary(
            summary_date=target_date,
            generated_at=utc_now(),
            total_events=len(relevant),
            counts_by_event_type=dict(counts_by_event_type),
            counts_by_severity=dict(counts_by_severity),
            anomaly_counters=dict(anomaly_counters),
        )

    def write_daily_summary(self, summary_date: date | None = None) -> tuple[Path, Path]:
        summary = self.build_daily_summary(summary_date)
        json_path = self.summary_dir / f"audit-summary-{summary.summary_date.isoformat()}.json"
        text_path = self.summary_dir / f"audit-summary-{summary.summary_date.isoformat()}.txt"
        json_path.write_text(json.dumps(summary.to_dict(), sort_keys=True, default=_json_default), encoding="utf-8")
        text_path.write_text(summary.to_text(), encoding="utf-8")
        return json_path, text_path

    def _extract_anomalies(self, payload: Any) -> Counter[str]:
        counter: Counter[str] = Counter()
        if isinstance(payload, dict):
            if "reason_codes" in payload and isinstance(payload["reason_codes"], list):
                counter.update(str(item) for item in payload["reason_codes"])
            for value in payload.values():
                counter.update(self._extract_anomalies(value))
        elif isinstance(payload, list):
            for item in payload:
                counter.update(self._extract_anomalies(item))
        return counter


__all__ = ["AuditLogEntry", "AuditLogger", "AuditSeverity", "DailyAuditSummary"]
