"""Operational alerts and incident reporting."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
import json
from pathlib import Path
from typing import Any, Iterable

from common.clock import ensure_utc, utc_now
from common.jsonl import append_jsonl
from monitoring.audit_logger import AuditLogger, AuditSeverity
from monitoring.healthcheck import HealthCheckResult, HealthStatus, SystemHealthSnapshot


class AlertSeverity(StrEnum):
    """Alert severities for monitoring outputs."""

    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


@dataclass(frozen=True, slots=True)
class AlertEvent:
    """One operational alert."""

    code: str
    severity: AlertSeverity
    timestamp: datetime
    message: str
    correlation_id: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", ensure_utc(self.timestamp))

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity.value,
            "timestamp": self.timestamp.isoformat(),
            "message": self.message,
            "correlation_id": self.correlation_id,
            "details": dict(self.details),
        }


@dataclass(frozen=True, slots=True)
class IncidentReport:
    """Structured incident report assembled from alerts."""

    incident_id: str
    created_at: datetime
    title: str
    severity: AlertSeverity
    alerts: tuple[AlertEvent, ...]
    anomaly_counters: dict[str, int]
    summary: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "created_at", ensure_utc(self.created_at))

    def to_dict(self) -> dict[str, Any]:
        return {
            "incident_id": self.incident_id,
            "created_at": self.created_at.isoformat(),
            "title": self.title,
            "severity": self.severity.value,
            "alerts": [alert.to_dict() for alert in self.alerts],
            "anomaly_counters": dict(self.anomaly_counters),
            "summary": self.summary,
        }

    def to_text(self) -> str:
        lines = [
            f"Incident: {self.title}",
            f"Incident ID: {self.incident_id}",
            f"Created at: {self.created_at.isoformat()}",
            f"Severity: {self.severity.value}",
            f"Summary: {self.summary}",
            "Alerts:",
        ]
        for alert in self.alerts:
            lines.append(f"- {alert.timestamp.isoformat()} {alert.severity.value} {alert.code}: {alert.message}")
        if self.anomaly_counters:
            lines.append("Anomaly counters:")
            for code, count in sorted(self.anomaly_counters.items()):
                lines.append(f"- {code}: {count}")
        return "\n".join(lines)


class AlertManager:
    """Writes alerts, tracks anomaly counters, and assembles incident reports."""

    def __init__(
        self,
        path: Path,
        *,
        incident_dir: Path | None = None,
        audit_logger: AuditLogger | None = None,
    ) -> None:
        self.path = path
        self.incident_dir = incident_dir or self.path.parent / "incidents"
        self.audit_logger = audit_logger
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.incident_dir.mkdir(parents=True, exist_ok=True)
        self._counters: Counter[str] = Counter()

    def emit(self, alert: AlertEvent) -> None:
        append_jsonl(self.path, alert.to_dict())
        self._counters.update([alert.code])
        if self.audit_logger is not None:
            severity = AuditSeverity.CRITICAL if alert.severity == AlertSeverity.CRITICAL else (
                AuditSeverity.WARNING if alert.severity == AlertSeverity.WARNING else AuditSeverity.INFO
            )
            self.audit_logger.record(
                event_type="alert",
                trace_id=alert.correlation_id or alert.code,
                correlation_id=alert.correlation_id,
                severity=severity,
                payload={"alert": alert.to_dict()},
                summary=alert.message,
            )

    def from_health_snapshot(self, snapshot: SystemHealthSnapshot) -> list[AlertEvent]:
        alerts: list[AlertEvent] = []
        for check in snapshot.checks:
            if check.status == HealthStatus.OK:
                continue
            severity = AlertSeverity.CRITICAL if check.status == HealthStatus.CRITICAL else AlertSeverity.WARNING
            alerts.append(
                AlertEvent(
                    code=f"HEALTH_{check.component.upper()}",
                    severity=severity,
                    timestamp=check.timestamp,
                    message=check.summary or f"{check.component} health degraded",
                    details=check.to_dict(),
                )
            )
        return alerts

    def spread_anomaly(
        self,
        *,
        symbol: str,
        spread_points: float,
        max_spread_points: float,
        correlation_id: str | None = None,
    ) -> AlertEvent:
        return AlertEvent(
            code="SPREAD_ANOMALY",
            severity=AlertSeverity.WARNING,
            timestamp=utc_now(),
            message=f"Spread anomaly detected for {symbol}: {spread_points} > {max_spread_points}",
            correlation_id=correlation_id,
            details={
                "symbol": symbol,
                "spread_points": spread_points,
                "max_spread_points": max_spread_points,
            },
        )

    def rejected_order(
        self,
        *,
        trace_id: str,
        symbol: str,
        message: str,
        reason_codes: Iterable[str],
    ) -> AlertEvent:
        return AlertEvent(
            code="REJECTED_ORDER",
            severity=AlertSeverity.WARNING,
            timestamp=utc_now(),
            message=f"Rejected order for {symbol}: {message}",
            correlation_id=trace_id,
            details={"symbol": symbol, "reason_codes": list(reason_codes)},
        )

    def failover_mode(
        self,
        *,
        correlation_id: str,
        mode: str,
        reason_code: str,
        review_required: bool,
    ) -> AlertEvent:
        severity = AlertSeverity.CRITICAL if review_required else AlertSeverity.WARNING
        return AlertEvent(
            code="FAILOVER_MODE_ACTIVE",
            severity=severity,
            timestamp=utc_now(),
            message=f"LLM failover mode active: {mode} ({reason_code})",
            correlation_id=correlation_id,
            details={
                "mode": mode,
                "reason_code": reason_code,
                "review_required": review_required,
            },
        )

    def daily_risk_breach(
        self,
        *,
        trace_id: str,
        current_loss_pct: float,
        max_daily_loss_pct: float,
    ) -> AlertEvent:
        return AlertEvent(
            code="DAILY_RISK_BREACH",
            severity=AlertSeverity.CRITICAL,
            timestamp=utc_now(),
            message=f"Daily risk breach: loss={current_loss_pct:.4f} limit={max_daily_loss_pct:.4f}",
            correlation_id=trace_id,
            details={
                "current_loss_pct": current_loss_pct,
                "max_daily_loss_pct": max_daily_loss_pct,
            },
        )

    def news_gate_block(
        self,
        *,
        symbol: str,
        decision_gate: str,
        reasons: Iterable[str],
        correlation_id: str | None = None,
    ) -> AlertEvent:
        return AlertEvent(
            code="NEWS_GATE_BLOCK",
            severity=AlertSeverity.WARNING,
            timestamp=utc_now(),
            message=f"News gate {decision_gate} for {symbol}",
            correlation_id=correlation_id,
            details={
                "symbol": symbol,
                "decision_gate": decision_gate,
                "reasons": list(reasons),
            },
        )

    def reconciliation_drift(
        self,
        *,
        symbol: str,
        internal_positions: int | None,
        broker_positions: int | None,
        correlation_id: str | None = None,
    ) -> AlertEvent:
        return AlertEvent(
            code="RECONCILIATION_DRIFT",
            severity=AlertSeverity.WARNING,
            timestamp=utc_now(),
            message=f"State drift detected for {symbol}: internal={internal_positions} broker={broker_positions}",
            correlation_id=correlation_id,
            details={
                "symbol": symbol,
                "internal_positions": internal_positions,
                "broker_positions": broker_positions,
            },
        )

    def mode_status(self, *, mode: str) -> AlertEvent:
        return AlertEvent(
            code="MODE_STATUS",
            severity=AlertSeverity.INFO,
            timestamp=utc_now(),
            message=f"Runtime mode status: {mode}",
            details={"mode": mode},
        )

    def anomaly_counters(self) -> dict[str, int]:
        return dict(self._counters)

    def build_incident_report(self, *, title: str, alerts: Iterable[AlertEvent]) -> IncidentReport:
        collected = tuple(alerts)
        severity = AlertSeverity.INFO
        if any(alert.severity == AlertSeverity.CRITICAL for alert in collected):
            severity = AlertSeverity.CRITICAL
        elif any(alert.severity == AlertSeverity.WARNING for alert in collected):
            severity = AlertSeverity.WARNING
        counters = Counter(alert.code for alert in collected)
        summary = "No incident details." if not collected else f"{len(collected)} alert(s) captured."
        created_at = utc_now()
        report = IncidentReport(
            incident_id=f"incident-{int(created_at.timestamp())}",
            created_at=created_at,
            title=title,
            severity=severity,
            alerts=collected,
            anomaly_counters=dict(counters),
            summary=summary,
        )
        json_path = self.incident_dir / f"{report.incident_id}.json"
        text_path = self.incident_dir / f"{report.incident_id}.txt"
        json_path.write_text(json.dumps(report.to_dict(), sort_keys=True), encoding="utf-8")
        text_path.write_text(report.to_text(), encoding="utf-8")
        return report
