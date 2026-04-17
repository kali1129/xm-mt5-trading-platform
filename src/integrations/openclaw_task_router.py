"""Legacy OpenClaw task routing retained for historical reference only."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from integrations.openclaw_event_bus import (
    OpenClawBoundedCommand,
    OpenClawEvent,
    OpenClawEventType,
)


PROHIBITED_DIRECTIVE_MARKERS = {
    "open_long",
    "open_short",
    "place_trade",
    "submit_order",
    "modify_risk",
    "override_risk",
    "bypass_risk",
    "close_position",
    "force_execution",
}


@dataclass(frozen=True, slots=True)
class OpenClawRouteDecision:
    """Resolved route for one OpenClaw event."""

    event_id: str
    correlation_id: str
    route_name: str
    queue_name: str
    handler_name: str
    primary_command: OpenClawBoundedCommand | None
    allowed: bool
    reason_codes: tuple[str, ...] = field(default_factory=tuple)
    external_channel: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "correlation_id": self.correlation_id,
            "route_name": self.route_name,
            "queue_name": self.queue_name,
            "handler_name": self.handler_name,
            "primary_command": self.primary_command.value if self.primary_command else None,
            "allowed": self.allowed,
            "reason_codes": list(self.reason_codes),
            "external_channel": self.external_channel,
        }


class OpenClawTaskRouter:
    """Routes bounded operational events while blocking trading directives."""

    def __init__(self) -> None:
        self._route_table: dict[
            OpenClawEventType,
            tuple[str, str, OpenClawBoundedCommand],
        ] = {
            OpenClawEventType.INCIDENT_SUMMARY: (
                "incident_summary",
                "ops_incident_queue",
                OpenClawBoundedCommand.SUMMARIZE_INCIDENT,
            ),
            OpenClawEventType.NEWS_PACKAGE: (
                "news_package",
                "ops_news_queue",
                OpenClawBoundedCommand.AGGREGATE_NEWS,
            ),
            OpenClawEventType.DASHBOARD_SNAPSHOT: (
                "dashboard_snapshot",
                "ops_dashboard_queue",
                OpenClawBoundedCommand.UPDATE_DASHBOARD,
            ),
            OpenClawEventType.TASK_ROUTE: (
                "task_route",
                "ops_task_queue",
                OpenClawBoundedCommand.ROUTE_NON_CRITICAL_TASK,
            ),
            OpenClawEventType.CONTEXT_REVIEW_REQUEST: (
                "context_review",
                "ops_context_review_queue",
                OpenClawBoundedCommand.QUEUE_CONTEXT_REVIEW,
            ),
            OpenClawEventType.ALERT_FORWARD: (
                "alert_forward",
                "ops_alert_queue",
                OpenClawBoundedCommand.FORWARD_ALERT,
            ),
        }

    def route_event(self, event: OpenClawEvent) -> OpenClawRouteDecision:
        primary_command = event.bounded_commands[0] if event.bounded_commands else None
        mapping = self._route_table.get(event.event_type)
        if mapping is None:
            return OpenClawRouteDecision(
                event_id=event.event_id,
                correlation_id=event.correlation_id,
                route_name="blocked",
                queue_name="blocked_queue",
                handler_name="none",
                primary_command=primary_command,
                allowed=False,
                reason_codes=("UNKNOWN_EVENT_TYPE",),
            )

        route_name, queue_name, expected_command = mapping
        if primary_command != expected_command:
            return OpenClawRouteDecision(
                event_id=event.event_id,
                correlation_id=event.correlation_id,
                route_name="blocked",
                queue_name="blocked_queue",
                handler_name="none",
                primary_command=primary_command,
                allowed=False,
                reason_codes=("UNSUPPORTED_BOUNDED_COMMAND",),
            )

        if self._contains_prohibited_directive(event.summary) or self._contains_prohibited_directive(
            event.payload
        ):
            return OpenClawRouteDecision(
                event_id=event.event_id,
                correlation_id=event.correlation_id,
                route_name="blocked",
                queue_name="blocked_queue",
                handler_name="none",
                primary_command=primary_command,
                allowed=False,
                reason_codes=("PROHIBITED_TRADING_DIRECTIVE",),
            )

        handler_name = f"openclaw.handlers.{route_name}"
        external_channel = None
        if event.event_type == OpenClawEventType.ALERT_FORWARD:
            raw_channel = event.payload.get("channel")
            external_channel = str(raw_channel) if raw_channel is not None else None

        return OpenClawRouteDecision(
            event_id=event.event_id,
            correlation_id=event.correlation_id,
            route_name=route_name,
            queue_name=queue_name,
            handler_name=handler_name,
            primary_command=primary_command,
            allowed=True,
            reason_codes=("ROUTE_ACCEPTED",),
            external_channel=external_channel,
        )

    def _contains_prohibited_directive(self, value: Any) -> bool:
        if isinstance(value, dict):
            return any(
                self._contains_prohibited_directive(key)
                or self._contains_prohibited_directive(item)
                for key, item in value.items()
            )
        if isinstance(value, (list, tuple, set)):
            return any(self._contains_prohibited_directive(item) for item in value)
        if isinstance(value, str):
            lowered = value.lower()
            return any(marker in lowered for marker in PROHIBITED_DIRECTIVE_MARKERS)
        return False
