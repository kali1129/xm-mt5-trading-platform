"""Legacy policy checks for the removed OpenClaw runtime path."""

from __future__ import annotations

from monitoring.audit_logger import AuditLogger, AuditSeverity
from common.clock import utc_now
from integrations.openclaw_approval_flow import OpenClawApprovalFlow
from integrations.openclaw_authz import OpenClawAuthorizationService
from integrations.openclaw_command_models import (
    OpenClawCommandCenterConfig,
    OpenClawCommandRequest,
    OpenClawPolicyDecision,
)


class OpenClawPolicyGuard:
    """Authenticates, classifies, and bounds command requests before routing."""

    def __init__(
        self,
        config: OpenClawCommandCenterConfig,
        *,
        audit_logger: AuditLogger | None = None,
    ) -> None:
        self.config = config
        self.audit_logger = audit_logger
        self.authz = OpenClawAuthorizationService(config)
        self.approval_flow = OpenClawApprovalFlow(config)

    def evaluate(self, request: OpenClawCommandRequest) -> OpenClawPolicyDecision:
        forbidden = self.authz.detect_forbidden_command(request.command_text)
        if forbidden.is_forbidden:
            decision = OpenClawPolicyDecision(
                allowed=False,
                parsed_command=None,
                sensitivity=None,
                allowed_command_class=None,
                forbidden_command_class=forbidden.forbidden_command_class,
                requires_approval=False,
                reason_codes=forbidden.reason_codes,
            )
            self._record_policy_audit(request, decision)
            return decision

        parsed = self._parse_command(request.command_text)
        if parsed is None:
            decision = OpenClawPolicyDecision(
                allowed=False,
                parsed_command=None,
                sensitivity=None,
                allowed_command_class=None,
                forbidden_command_class=None,
                requires_approval=False,
                reason_codes=("UNKNOWN_COMMAND",),
            )
            self._record_policy_audit(request, decision)
            return decision

        auth_codes = self.authz.authenticate_request(request)
        if auth_codes:
            decision = OpenClawPolicyDecision(
                allowed=False,
                parsed_command=parsed,
                sensitivity=parsed.sensitivity,
                allowed_command_class=None,
                forbidden_command_class=None,
                requires_approval=parsed.name in set(self.config.sensitive_commands),
                reason_codes=auth_codes,
            )
            self._record_policy_audit(request, decision)
            return decision

        identity_codes = self.authz.authorize_identity(request)
        if identity_codes:
            decision = OpenClawPolicyDecision(
                allowed=False,
                parsed_command=parsed,
                sensitivity=parsed.sensitivity,
                allowed_command_class=None,
                forbidden_command_class=None,
                requires_approval=parsed.name in set(self.config.sensitive_commands),
                reason_codes=identity_codes,
            )
            self._record_policy_audit(request, decision)
            return decision

        classification = self.authz.classify_command(parsed)
        if classification.forbidden_command_class is not None or classification.allowed_command_class is None:
            decision = OpenClawPolicyDecision(
                allowed=False,
                parsed_command=parsed,
                sensitivity=parsed.sensitivity,
                allowed_command_class=classification.allowed_command_class,
                forbidden_command_class=classification.forbidden_command_class,
                requires_approval=parsed.name in set(self.config.sensitive_commands),
                reason_codes=classification.reason_codes or ("COMMAND_CLASS_NOT_ALLOWED",),
            )
            self._record_policy_audit(request, decision)
            return decision

        argument_codes = self._validate_arguments(parsed)
        if argument_codes:
            decision = OpenClawPolicyDecision(
                allowed=False,
                parsed_command=parsed,
                sensitivity=parsed.sensitivity,
                allowed_command_class=classification.allowed_command_class,
                forbidden_command_class=None,
                requires_approval=parsed.name in set(self.config.sensitive_commands),
                reason_codes=argument_codes,
            )
            self._record_policy_audit(request, decision)
            return decision

        approval = self.approval_flow.evaluate(request, parsed)
        if not approval.satisfied:
            decision = OpenClawPolicyDecision(
                allowed=False,
                parsed_command=parsed,
                sensitivity=parsed.sensitivity,
                allowed_command_class=classification.allowed_command_class,
                forbidden_command_class=None,
                requires_approval=approval.required,
                reason_codes=approval.reason_codes,
            )
            self._record_policy_audit(request, decision)
            return decision

        decision = OpenClawPolicyDecision(
            allowed=True,
            parsed_command=parsed,
            sensitivity=parsed.sensitivity,
            allowed_command_class=classification.allowed_command_class,
            forbidden_command_class=None,
            requires_approval=approval.required,
            reason_codes=("POLICY_ACCEPTED",),
        )
        self._record_policy_audit(request, decision)
        return decision

    def _parse_command(self, command_text: str):
        clean = command_text.strip()
        if not clean.startswith("/") or "\n" in clean or "\r" in clean:
            return None
        parts = tuple(item for item in clean.split() if item)
        if not parts:
            return None
        try:
            from integrations.openclaw_command_models import OpenClawCommandName, OpenClawParsedCommand

            name = OpenClawCommandName(parts[0])
        except ValueError:
            return None
        return OpenClawParsedCommand(name=name, args=parts[1:])

    def _validate_arguments(self, parsed_command) -> tuple[str, ...]:
        from integrations.openclaw_command_models import OpenClawCommandName

        no_arg_commands = {
            OpenClawCommandName.STATUS,
            OpenClawCommandName.HEALTH,
            OpenClawCommandName.START_DEMO,
            OpenClawCommandName.STOP,
            OpenClawCommandName.PAUSE,
            OpenClawCommandName.RESUME,
            OpenClawCommandName.VALIDATE_DEMO,
            OpenClawCommandName.SHOW_WATERMARKS,
            OpenClawCommandName.SHOW_RECENT_DECISIONS,
            OpenClawCommandName.SHOW_FAILOVER_STATE,
            OpenClawCommandName.SHOW_NEWS_GATE,
            OpenClawCommandName.SHOW_RECONCILIATION,
            OpenClawCommandName.EXPORT_AUDIT,
        }
        if parsed_command.name in no_arg_commands and parsed_command.args:
            return ("UNEXPECTED_COMMAND_ARGUMENTS",)
        if parsed_command.name == OpenClawCommandName.APPROVE_RECONCILE and len(parsed_command.args) != 1:
            return ("DECISION_ID_REQUIRED",)
        return ()

    def _record_policy_audit(
        self,
        request: OpenClawCommandRequest,
        decision: OpenClawPolicyDecision,
    ) -> None:
        if self.audit_logger is None:
            return
        severity = AuditSeverity.INFO if decision.allowed else AuditSeverity.WARNING
        self.audit_logger.record(
            event_type="control_center_policy_decision",
            trace_id=request.correlation_id,
            correlation_id=request.correlation_id,
            severity=severity,
            summary="OpenClaw policy decision recorded.",
            payload={
                "request": request.to_dict(),
                "policy_decision": decision.to_dict(),
                "evaluated_at": utc_now().isoformat(),
            },
        )


__all__ = ["OpenClawPolicyGuard"]
