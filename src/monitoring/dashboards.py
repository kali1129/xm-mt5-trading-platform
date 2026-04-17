"""Structured dashboard snapshots for operations review."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
import json
from pathlib import Path
from typing import Any, Iterable

from monitoring.alerts import AlertEvent
from monitoring.healthcheck import SystemHealthSnapshot
from monitoring.performance_tracker import PerformanceSnapshot


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class DashboardSnapshot:
    """One dashboard payload for operational review."""

    timestamp: datetime
    mode: str
    health: dict[str, Any]
    performance: dict[str, Any]
    alerts: list[dict[str, Any]] = field(default_factory=list)
    anomaly_counters: dict[str, int] = field(default_factory=dict)
    daily_summaries: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", _ensure_utc(self.timestamp))

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp.isoformat(),
            "mode": self.mode,
            "health": dict(self.health),
            "performance": dict(self.performance),
            "alerts": list(self.alerts),
            "anomaly_counters": dict(self.anomaly_counters),
            "daily_summaries": dict(self.daily_summaries),
        }

    def to_text(self) -> str:
        lines = [
            f"Dashboard snapshot at {self.timestamp.isoformat()}",
            f"Mode: {self.mode}",
            f"Health status: {self.health.get('overall_status', 'unknown')}",
            f"Signals: {self.performance.get('total_signals', 0)}",
            f"Blocked trades: {self.performance.get('blocked_trades', 0)}",
            f"Rejected orders: {self.performance.get('rejected_orders', 0)}",
            f"Alerts: {len(self.alerts)}",
        ]
        if self.anomaly_counters:
            lines.append("Anomaly counters:")
            for code, count in sorted(self.anomaly_counters.items()):
                lines.append(f"- {code}: {count}")
        return "\n".join(lines)


class DashboardBuilder:
    """Combines health, performance, and alerts into operator-facing snapshots."""

    def build(
        self,
        *,
        mode: str,
        health_snapshot: SystemHealthSnapshot,
        performance_snapshot: PerformanceSnapshot,
        alerts: Iterable[AlertEvent] = (),
        daily_summaries: dict[str, Any] | None = None,
    ) -> DashboardSnapshot:
        alert_items = tuple(alerts)
        collected_alerts = [alert.to_dict() for alert in alert_items]
        anomaly_counters = dict(performance_snapshot.anomaly_counters)
        for alert in alert_items:
            anomaly_counters[alert.code] = anomaly_counters.get(alert.code, 0) + 1
        return DashboardSnapshot(
            timestamp=_utc_now(),
            mode=mode,
            health=health_snapshot.to_dict(),
            performance=performance_snapshot.to_dict(),
            alerts=collected_alerts,
            anomaly_counters=anomaly_counters,
            daily_summaries=dict(daily_summaries or {}),
        )

    def write(self, snapshot: DashboardSnapshot, *, output_dir: Path) -> tuple[Path, Path]:
        output_dir.mkdir(parents=True, exist_ok=True)
        timestamp = snapshot.timestamp.strftime("%Y%m%dT%H%M%SZ")
        json_path = output_dir / f"dashboard-{timestamp}.json"
        text_path = output_dir / f"dashboard-{timestamp}.txt"
        json_path.write_text(json.dumps(snapshot.to_dict(), sort_keys=True), encoding="utf-8")
        text_path.write_text(snapshot.to_text(), encoding="utf-8")
        return json_path, text_path
