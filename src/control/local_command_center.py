"""Local-first command center for supervised XM demo operation."""

from __future__ import annotations

from typing import Any

from common.clock import utc_now
from control.local_command_models import (
    LocalCommandAuditRecord,
    LocalCommandCenterConfig,
    LocalCommandRequest,
    LocalCommandResponse,
    LocalCommandStatus,
    LocalPolicyDecision,
)
from control.local_command_router import LocalCommandRouter
from control.local_policy_guard import LocalPolicyGuard
from control.local_runtime import load_local_command_center_config
from monitoring.audit_logger import AuditLogger, AuditSeverity
from monitoring.control_center_views import ControlCenterViewBuilder
from persistence.sqlite_store import SQLiteAuditStore
from settings.models import AppSettings


class LocalCommandCenter:
    """Bounded control plane facade for local gateway and Telegram requests."""

    def __init__(
        self,
        settings: AppSettings,
        config: LocalCommandCenterConfig,
        *,
        views: ControlCenterViewBuilder | None = None,
        router: LocalCommandRouter | None = None,
        policy_guard: LocalPolicyGuard | None = None,
    ) -> None:
        self.settings = settings
        self.config = config
        self.views = views or ControlCenterViewBuilder(settings, config)
        self.runtime_audit_logger = AuditLogger(settings.monitoring.logs_dir / "audit_events.jsonl")
        self.command_audit_logger = AuditLogger(config.command_audit_log)
        self.audit_store = SQLiteAuditStore(settings.monitoring.audit_db_path)
        self.router = router or LocalCommandRouter(
            settings,
            config,
            self.views,
            runtime_audit_logger=self.runtime_audit_logger,
        )
        self.policy_guard = policy_guard or LocalPolicyGuard(
            config,
            audit_logger=self.command_audit_logger,
        )

    def handle_request(self, request: LocalCommandRequest) -> LocalCommandResponse:
        policy = self.policy_guard.evaluate(request)
        if not policy.allowed or policy.parsed_command is None:
            response = LocalCommandResponse(
                command=request.command_text.strip().split(" ", maxsplit=1)[0] if request.command_text.strip() else "",
                correlation_id=request.correlation_id,
                requested_by=request.requested_by,
                source_channel=request.source_channel,
                timestamp=utc_now(),
                allowed=False,
                status=LocalCommandStatus.REJECTED,
                action_taken="COMMAND_REJECTED_BY_POLICY",
                message="Command rejected by local control policy.",
                reason_codes=policy.reason_codes,
                payload={"policy": policy.to_dict()},
            )
            self._record_audit(request=request, response=response, policy=policy)
            return response

        try:
            response = self.router.execute(request, policy.parsed_command)
        except Exception as exc:
            response = LocalCommandResponse(
                command=policy.parsed_command.name.value,
                correlation_id=request.correlation_id,
                requested_by=request.requested_by,
                source_channel=request.source_channel,
                timestamp=utc_now(),
                allowed=True,
                status=LocalCommandStatus.FAILED,
                action_taken="COMMAND_EXECUTION_FAILED",
                message="Command execution failed after policy acceptance.",
                reason_codes=("COMMAND_EXECUTION_FAILED", type(exc).__name__),
                payload={
                    "error_type": type(exc).__name__,
                    "error_message": str(exc),
                    "policy": policy.to_dict(),
                },
            )
        self._record_audit(request=request, response=response, policy=policy)
        return response

    def handle_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            request = LocalCommandRequest.from_dict(payload)
        except Exception as exc:
            response = self._invalid_payload_response(payload, exc)
            self._record_invalid_payload(payload=payload, response=response, error=exc)
            return response.to_dict()
        return self.handle_request(request).to_dict()

    def close(self) -> None:
        self.audit_store.close()

    def _record_audit(
        self,
        *,
        request: LocalCommandRequest,
        response: LocalCommandResponse,
        policy: LocalPolicyDecision,
    ) -> None:
        record = LocalCommandAuditRecord(
            correlation_id=request.correlation_id,
            requested_by=request.requested_by,
            source_channel=request.source_channel,
            timestamp=utc_now(),
            command_text=request.command_text,
            action_taken=response.action_taken,
            allowed=response.allowed,
            status=response.status.value,
            reason_codes=response.reason_codes,
            payload={
                "response_status": response.status.value,
                "response_message": response.message,
            },
        )
        severity = AuditSeverity.INFO
        if response.status == LocalCommandStatus.REJECTED:
            severity = AuditSeverity.WARNING
        if response.status == LocalCommandStatus.FAILED:
            severity = AuditSeverity.ERROR
        payload = {
            "request": request.to_dict(),
            "response": response.to_dict(),
            "policy": policy.to_dict(),
            "command_audit_record": record.to_dict(),
        }
        self.command_audit_logger.record(
            event_type="control_center_command",
            trace_id=request.correlation_id,
            correlation_id=request.correlation_id,
            payload=payload,
            severity=severity,
            summary=f"Local control command handled: {request.command_text}",
        )
        self.audit_store.record_payload(
            "control_center_command",
            request.correlation_id,
            {"request": request.to_dict(), "response": response.to_dict(), "policy": policy.to_dict()},
        )

    def _invalid_payload_response(
        self,
        payload: dict[str, Any],
        error: Exception,
    ) -> LocalCommandResponse:
        correlation_id = str(payload.get("correlation_id") or f"invalid-{utc_now().strftime('%Y%m%dT%H%M%SZ')}")
        raw_command = str(payload.get("command_text") or "").strip()
        command = raw_command.split(" ", maxsplit=1)[0] if raw_command else ""
        reason_code = str(error) if str(error) else "INVALID_REQUEST_PAYLOAD"
        return LocalCommandResponse(
            command=command,
            correlation_id=correlation_id,
            requested_by=str(payload.get("requested_by") or "unknown"),
            source_channel=str(payload.get("source_channel") or "unknown"),
            timestamp=utc_now(),
            allowed=False,
            status=LocalCommandStatus.REJECTED,
            action_taken="INVALID_PAYLOAD_REJECTED",
            message="Payload rejected before policy evaluation.",
            reason_codes=(reason_code,),
            payload={
                "error_type": type(error).__name__,
                "error_message": str(error),
                "payload_keys": sorted(str(key) for key in payload.keys()),
            },
        )

    def _record_invalid_payload(
        self,
        *,
        payload: dict[str, Any],
        response: LocalCommandResponse,
        error: Exception,
    ) -> None:
        redacted_payload = dict(payload)
        if "auth_token" in redacted_payload:
            redacted_payload["auth_token"] = "***redacted***"
        audit_payload = {
            "raw_payload": redacted_payload,
            "response": response.to_dict(),
            "error_type": type(error).__name__,
            "error_message": str(error),
        }
        self.command_audit_logger.record(
            event_type="control_center_invalid_payload",
            trace_id=response.correlation_id,
            correlation_id=response.correlation_id,
            payload=audit_payload,
            severity=AuditSeverity.WARNING,
            summary="Local control payload rejected before command routing.",
        )
        self.audit_store.record_payload(
            "control_center_invalid_payload",
            response.correlation_id,
            audit_payload,
        )


__all__ = ["LocalCommandCenter", "load_local_command_center_config"]
