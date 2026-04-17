"""Legacy approval validation for the removed OpenClaw runtime path."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from common.clock import utc_now
from integrations.openclaw_command_models import (
    OpenClawCommandCenterConfig,
    OpenClawCommandRequest,
    OpenClawParsedCommand,
)


@dataclass(frozen=True, slots=True)
class OpenClawApprovalDecision:
    """Validation result for sensitive command approvals."""

    required: bool
    satisfied: bool
    reason_codes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, bool | list[str]]:
        return {
            "required": self.required,
            "satisfied": self.satisfied,
            "reason_codes": list(self.reason_codes),
        }


class OpenClawApprovalFlow:
    """Validates explicit approvals for bounded operational actions."""

    def __init__(self, config: OpenClawCommandCenterConfig) -> None:
        self.config = config

    def evaluate(
        self,
        request: OpenClawCommandRequest,
        parsed_command: OpenClawParsedCommand,
    ) -> OpenClawApprovalDecision:
        if parsed_command.name not in set(self.config.sensitive_commands):
            return OpenClawApprovalDecision(required=False, satisfied=True, reason_codes=())

        approval = request.approval
        if approval is None:
            return OpenClawApprovalDecision(
                required=True,
                satisfied=False,
                reason_codes=("APPROVAL_REQUIRED",),
            )
        if approval.expires_at is None:
            return OpenClawApprovalDecision(
                required=True,
                satisfied=False,
                reason_codes=("APPROVAL_EXPIRY_REQUIRED",),
            )

        reference_time = utc_now()
        if approval.approved_at > reference_time:
            return OpenClawApprovalDecision(
                required=True,
                satisfied=False,
                reason_codes=("APPROVAL_TIMESTAMP_IN_FUTURE",),
            )
        if approval.expires_at <= approval.approved_at:
            return OpenClawApprovalDecision(
                required=True,
                satisfied=False,
                reason_codes=("APPROVAL_INVALID_OR_EXPIRED",),
            )

        allowed_window = timedelta(minutes=max(1, self.config.approval_ttl_minutes))
        if approval.expires_at - approval.approved_at > allowed_window:
            return OpenClawApprovalDecision(
                required=True,
                satisfied=False,
                reason_codes=("APPROVAL_WINDOW_EXCEEDS_POLICY",),
            )

        if not approval.is_valid(as_of=reference_time):
            return OpenClawApprovalDecision(
                required=True,
                satisfied=False,
                reason_codes=("APPROVAL_INVALID_OR_EXPIRED",),
            )

        return OpenClawApprovalDecision(
            required=True,
            satisfied=True,
            reason_codes=("APPROVAL_VALID",),
        )


__all__ = ["OpenClawApprovalDecision", "OpenClawApprovalFlow"]
