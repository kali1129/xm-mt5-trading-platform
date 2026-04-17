"""Legacy OpenClaw orchestration adapter kept for historical reference only."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
import logging
from pathlib import Path
from typing import Any

from common.ids import new_trace_id
from integrations.openclaw_event_bus import (
    OpenClawBoundedCommand,
    OpenClawEvent,
    OpenClawEventBus,
    OpenClawEventType,
    OpenClawPriority,
)
from integrations.openclaw_task_router import OpenClawRouteDecision, OpenClawTaskRouter


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _new_correlation_id(prefix: str) -> str:
    timestamp = _utc_now().strftime("%Y%m%dT%H%M%S%fZ")
    suffix = new_trace_id(prefix).split("-", maxsplit=1)[-1]
    return f"{prefix}-{timestamp}-{suffix}"


@dataclass(frozen=True, slots=True)
class OpenClawDispatchResult:
    """Dispatch outcome for one bounded OpenClaw event."""

    event_id: str
    correlation_id: str
    allowed: bool
    queue_status: str
    route_name: str
    queue_name: str
    handler_name: str
    reason_codes: tuple[str, ...] = field(default_factory=tuple)
    external_channel: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "correlation_id": self.correlation_id,
            "allowed": self.allowed,
            "queue_status": self.queue_status,
            "route_name": self.route_name,
            "queue_name": self.queue_name,
            "handler_name": self.handler_name,
            "reason_codes": list(self.reason_codes),
            "external_channel": self.external_channel,
        }


class OpenClawAdapter:
    """Builds and queues bounded OpenClaw orchestration events."""

    def __init__(
        self,
        *,
        event_bus: OpenClawEventBus | None = None,
        task_router: OpenClawTaskRouter | None = None,
        enabled: bool = True,
        logger: logging.Logger | None = None,
    ) -> None:
        self.event_bus = event_bus or OpenClawEventBus(Path("data") / "openclaw_queue")
        self.task_router = task_router or OpenClawTaskRouter()
        self.enabled = enabled
        self.logger = logger or logging.getLogger(__name__)

    def build_incident_payload(
        self,
        title: str,
        severity: str,
        details: Sequence[str],
    ) -> dict[str, Any]:
        """Compatibility helper retained for coordinator startup logging."""

        correlation_id = _new_correlation_id("openclaw-incident")
        return {
            "title": title,
            "severity": severity,
            "details": list(details),
            "correlation_id": correlation_id,
            "event_type": OpenClawEventType.INCIDENT_SUMMARY.value,
            "action_bounds": [
                "No trade placement",
                "No risk limit expansion",
                "Human review for live changes",
            ],
        }

    def build_incident_event(
        self,
        *,
        title: str,
        severity: str,
        details: Sequence[str],
        source_system: str = "monitoring",
        correlation_id: str | None = None,
    ) -> OpenClawEvent:
        return OpenClawEvent(
            event_id=OpenClawEventBus.new_event_id("openclaw-incident"),
            correlation_id=correlation_id or _new_correlation_id("openclaw-incident"),
            created_at=_utc_now(),
            event_type=OpenClawEventType.INCIDENT_SUMMARY,
            source_system=source_system,
            summary=title,
            priority=self._priority_from_severity(severity),
            payload={
                "severity": severity.upper(),
                "details": list(details),
            },
            bounded_commands=(OpenClawBoundedCommand.SUMMARIZE_INCIDENT,),
            tags=("incident", severity.lower()),
        )

    def build_news_package_event(
        self,
        *,
        symbol: str,
        headlines: Sequence[Mapping[str, Any]],
        macro_themes: Sequence[str],
        impact_level: str,
        source_system: str = "news_gate",
        correlation_id: str | None = None,
    ) -> OpenClawEvent:
        return OpenClawEvent(
            event_id=OpenClawEventBus.new_event_id("openclaw-news"),
            correlation_id=correlation_id or _new_correlation_id("openclaw-news"),
            created_at=_utc_now(),
            event_type=OpenClawEventType.NEWS_PACKAGE,
            source_system=source_system,
            summary=f"News package for {symbol}",
            priority=self._priority_from_severity(impact_level),
            payload={
                "symbol": symbol,
                "impact_level": impact_level.lower(),
                "headlines": [dict(item) for item in headlines],
                "macro_themes": list(macro_themes),
            },
            bounded_commands=(OpenClawBoundedCommand.AGGREGATE_NEWS,),
            tags=("news", symbol.lower()),
        )

    def build_dashboard_snapshot_event(
        self,
        *,
        title: str,
        metrics: Mapping[str, Any],
        source_system: str = "monitoring",
        correlation_id: str | None = None,
    ) -> OpenClawEvent:
        return OpenClawEvent(
            event_id=OpenClawEventBus.new_event_id("openclaw-dashboard"),
            correlation_id=correlation_id or _new_correlation_id("openclaw-dashboard"),
            created_at=_utc_now(),
            event_type=OpenClawEventType.DASHBOARD_SNAPSHOT,
            source_system=source_system,
            summary=title,
            priority=OpenClawPriority.MEDIUM,
            payload={"metrics": dict(metrics)},
            bounded_commands=(OpenClawBoundedCommand.UPDATE_DASHBOARD,),
            tags=("dashboard",),
        )

    def build_task_route_event(
        self,
        *,
        title: str,
        task_name: str,
        task_payload: Mapping[str, Any],
        source_system: str = "automation",
        correlation_id: str | None = None,
    ) -> OpenClawEvent:
        return OpenClawEvent(
            event_id=OpenClawEventBus.new_event_id("openclaw-task"),
            correlation_id=correlation_id or _new_correlation_id("openclaw-task"),
            created_at=_utc_now(),
            event_type=OpenClawEventType.TASK_ROUTE,
            source_system=source_system,
            summary=title,
            priority=OpenClawPriority.MEDIUM,
            payload={
                "task_name": task_name,
                "task_payload": dict(task_payload),
            },
            bounded_commands=(OpenClawBoundedCommand.ROUTE_NON_CRITICAL_TASK,),
            tags=("task", task_name.lower()),
        )

    def build_context_review_event(
        self,
        *,
        symbol: str,
        reasons: Sequence[str],
        evidence: Mapping[str, Any],
        source_system: str = "decision_gate",
        correlation_id: str | None = None,
    ) -> OpenClawEvent:
        return OpenClawEvent(
            event_id=OpenClawEventBus.new_event_id("openclaw-context"),
            correlation_id=correlation_id or _new_correlation_id("openclaw-context"),
            created_at=_utc_now(),
            event_type=OpenClawEventType.CONTEXT_REVIEW_REQUEST,
            source_system=source_system,
            summary=f"Context review requested for {symbol}",
            priority=OpenClawPriority.HIGH,
            payload={
                "symbol": symbol,
                "reasons": list(reasons),
                "evidence": dict(evidence),
            },
            bounded_commands=(OpenClawBoundedCommand.QUEUE_CONTEXT_REVIEW,),
            tags=("context_review", symbol.lower()),
        )

    def build_alert_forward_event(
        self,
        *,
        title: str,
        severity: str,
        details: Sequence[str],
        channel: str,
        source_system: str = "monitoring",
        correlation_id: str | None = None,
    ) -> OpenClawEvent:
        return OpenClawEvent(
            event_id=OpenClawEventBus.new_event_id("openclaw-alert"),
            correlation_id=correlation_id or _new_correlation_id("openclaw-alert"),
            created_at=_utc_now(),
            event_type=OpenClawEventType.ALERT_FORWARD,
            source_system=source_system,
            summary=title,
            priority=self._priority_from_severity(severity),
            payload={
                "severity": severity.upper(),
                "details": list(details),
                "channel": channel,
            },
            bounded_commands=(OpenClawBoundedCommand.FORWARD_ALERT,),
            tags=("alert", channel.lower()),
        )

    def dispatch_event(self, event: OpenClawEvent) -> OpenClawDispatchResult:
        route = self.task_router.route_event(event)
        if not route.allowed:
            self.logger.warning(
                "OpenClaw route blocked event_id=%s reasons=%s",
                event.event_id,
                list(route.reason_codes),
            )
            return self._dispatch_result(route=route, queue_status="BLOCKED")

        if not self.enabled:
            return self._dispatch_result(
                route=route,
                queue_status="DISABLED",
                reason_codes=route.reason_codes + ("OPENCLAW_DISABLED",),
            )

        publish_result = self.event_bus.publish(event)
        self.logger.info(
            "OpenClaw event queued event_id=%s status=%s route=%s",
            event.event_id,
            publish_result.status,
            route.route_name,
        )
        reason_codes = route.reason_codes
        if publish_result.status == "duplicate":
            reason_codes = route.reason_codes + ("DUPLICATE_EVENT_ID",)
        return self._dispatch_result(
            route=route,
            queue_status=publish_result.status.upper(),
            reason_codes=reason_codes,
        )

    def queue_context_review_request(
        self,
        *,
        symbol: str,
        reasons: Sequence[str],
        evidence: Mapping[str, Any],
        source_system: str = "decision_gate",
        correlation_id: str | None = None,
    ) -> OpenClawDispatchResult:
        event = self.build_context_review_event(
            symbol=symbol,
            reasons=reasons,
            evidence=evidence,
            source_system=source_system,
            correlation_id=correlation_id,
        )
        return self.dispatch_event(event)

    def _dispatch_result(
        self,
        *,
        route: OpenClawRouteDecision,
        queue_status: str,
        reason_codes: tuple[str, ...] | None = None,
    ) -> OpenClawDispatchResult:
        return OpenClawDispatchResult(
            event_id=route.event_id,
            correlation_id=route.correlation_id,
            allowed=route.allowed,
            queue_status=queue_status,
            route_name=route.route_name,
            queue_name=route.queue_name,
            handler_name=route.handler_name,
            reason_codes=reason_codes or route.reason_codes,
            external_channel=route.external_channel,
        )

    @staticmethod
    def _priority_from_severity(severity: str) -> OpenClawPriority:
        normalized = severity.strip().lower()
        if normalized in {"critical", "sev0", "sev1"}:
            return OpenClawPriority.CRITICAL
        if normalized in {"high", "error", "warning"}:
            return OpenClawPriority.HIGH
        if normalized in {"medium", "info"}:
            return OpenClawPriority.MEDIUM
        return OpenClawPriority.LOW
