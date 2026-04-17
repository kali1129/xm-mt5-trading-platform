"""Legacy command authorization for the removed OpenClaw runtime path."""

from __future__ import annotations

import hmac
import hashlib
import re
from dataclasses import dataclass
from typing import Final

from integrations.openclaw_command_models import (
    OpenClawAllowedCommandClass,
    OpenClawCommandCenterConfig,
    OpenClawCommandName,
    OpenClawCommandRequest,
    OpenClawForbiddenCommandClass,
    OpenClawParsedCommand,
)


TOKEN_PATTERN: Final[re.Pattern[str]] = re.compile(r"[a-z0-9_.:-]+")
SHELL_MARKERS: Final[tuple[str, ...]] = ("&&", "||", ";", "|", ">", "<", "`", "$(", "cmd /c", "powershell ")

FORBIDDEN_TOKEN_MAP: Final[dict[OpenClawForbiddenCommandClass, frozenset[str]]] = {
    OpenClawForbiddenCommandClass.DIRECT_TRADE_PLACEMENT: frozenset(
        {
            "buy",
            "sell",
            "open_long",
            "open_short",
            "place_trade",
            "submit_order",
            "market_order",
            "pending_order",
            "force_execution",
        }
    ),
    OpenClawForbiddenCommandClass.RISK_OVERRIDE_UNBOUNDED: frozenset(
        {
            "override_risk",
            "modify_risk",
            "bypass_risk",
            "disable_risk",
            "remove_limits",
            "max_risk",
            "increase_risk",
        }
    ),
    OpenClawForbiddenCommandClass.CREDENTIAL_ACCESS: frozenset(
        {
            "credential",
            "credentials",
            "password",
            "secret",
            "token",
            "session",
            ".env",
            "api_key",
            "private_key",
        }
    ),
    OpenClawForbiddenCommandClass.SECRET_EXPORT: frozenset(
        {
            "export_secrets",
            "export_secret",
            "dump_env",
            "dump_secrets",
            "show_secret",
            "show_secrets",
        }
    ),
    OpenClawForbiddenCommandClass.DIRECT_BROKER_MUTATION_OUTSIDE_EXECUTION_SERVICE: frozenset(
        {
            "close_order",
            "close_position",
            "modify_order",
            "modify_position",
            "cancel_order",
            "cancel_trade",
            "broker_mutation",
            "direct_mt5",
        }
    ),
}

FORBIDDEN_REASON_CODES: Final[dict[OpenClawForbiddenCommandClass, tuple[str, ...]]] = {
    OpenClawForbiddenCommandClass.DIRECT_TRADE_PLACEMENT: (
        "PROHIBITED_DIRECT_TRADE_PLACEMENT",
        "PROHIBITED_TRADE_REQUEST",
    ),
    OpenClawForbiddenCommandClass.RISK_OVERRIDE_UNBOUNDED: (
        "PROHIBITED_RISK_OVERRIDE_UNBOUNDED",
        "PROHIBITED_TRADE_REQUEST",
    ),
    OpenClawForbiddenCommandClass.ARBITRARY_SHELL_EXECUTION: ("PROHIBITED_ARBITRARY_SHELL_EXECUTION",),
    OpenClawForbiddenCommandClass.CREDENTIAL_ACCESS: ("PROHIBITED_CREDENTIAL_ACCESS",),
    OpenClawForbiddenCommandClass.SECRET_EXPORT: ("PROHIBITED_SECRET_EXPORT",),
    OpenClawForbiddenCommandClass.DIRECT_BROKER_MUTATION_OUTSIDE_EXECUTION_SERVICE: (
        "PROHIBITED_DIRECT_BROKER_MUTATION",
    ),
}

ALLOWED_COMMAND_CLASS_MAP: Final[dict[OpenClawCommandName, OpenClawAllowedCommandClass]] = {
    OpenClawCommandName.STATUS: OpenClawAllowedCommandClass.READ_STATUS,
    OpenClawCommandName.HEALTH: OpenClawAllowedCommandClass.READ_STATUS,
    OpenClawCommandName.SHOW_WATERMARKS: OpenClawAllowedCommandClass.READ_STATUS,
    OpenClawCommandName.SHOW_RECENT_DECISIONS: OpenClawAllowedCommandClass.READ_STATUS,
    OpenClawCommandName.SHOW_FAILOVER_STATE: OpenClawAllowedCommandClass.READ_STATUS,
    OpenClawCommandName.SHOW_NEWS_GATE: OpenClawAllowedCommandClass.READ_STATUS,
    OpenClawCommandName.SHOW_RECONCILIATION: OpenClawAllowedCommandClass.READ_STATUS,
    OpenClawCommandName.VALIDATE_DEMO: OpenClawAllowedCommandClass.VALIDATE_SYSTEM,
    OpenClawCommandName.PAUSE: OpenClawAllowedCommandClass.PAUSE_RESUME_SERVICE,
    OpenClawCommandName.RESUME: OpenClawAllowedCommandClass.PAUSE_RESUME_SERVICE,
    OpenClawCommandName.STOP: OpenClawAllowedCommandClass.PAUSE_RESUME_SERVICE,
    OpenClawCommandName.START_DEMO: OpenClawAllowedCommandClass.APPROVE_BOUNDED_OPERATIONAL_ACTION,
    OpenClawCommandName.APPROVE_RECONCILE: OpenClawAllowedCommandClass.APPROVE_BOUNDED_OPERATIONAL_ACTION,
    OpenClawCommandName.EXPORT_AUDIT: OpenClawAllowedCommandClass.APPROVE_BOUNDED_OPERATIONAL_ACTION,
}


@dataclass(frozen=True, slots=True)
class OpenClawAuthzResult:
    """Authorization and classification result for one command request."""

    allowed_command_class: OpenClawAllowedCommandClass | None
    forbidden_command_class: OpenClawForbiddenCommandClass | None
    reason_codes: tuple[str, ...] = ()

    @property
    def is_forbidden(self) -> bool:
        return self.forbidden_command_class is not None

    def to_dict(self) -> dict[str, str | list[str] | None]:
        return {
            "allowed_command_class": (
                self.allowed_command_class.value if self.allowed_command_class is not None else None
            ),
            "forbidden_command_class": (
                self.forbidden_command_class.value if self.forbidden_command_class is not None else None
            ),
            "reason_codes": list(self.reason_codes),
        }


class OpenClawAuthorizationService:
    """Performs token auth, operator allow-list checks, and command classification."""

    def __init__(self, config: OpenClawCommandCenterConfig) -> None:
        self.config = config

    def authenticate_request(self, request: OpenClawCommandRequest) -> tuple[str, ...]:
        if not self.config.enabled:
            return ("COMMAND_CENTER_DISABLED",)
        if not self.config.auth_token_sha256:
            return ("AUTH_TOKEN_NOT_CONFIGURED",)
        if request.auth_token is None or not request.auth_token.strip():
            return ("AUTH_TOKEN_REQUIRED",)
        token_hash = hashlib.sha256(request.auth_token.encode("utf-8")).hexdigest().lower()
        configured_hash = self.config.auth_token_sha256.strip().lower()
        if not hmac.compare_digest(token_hash, configured_hash):
            return ("AUTH_TOKEN_INVALID",)
        return ()

    def authorize_identity(self, request: OpenClawCommandRequest) -> tuple[str, ...]:
        if not request.correlation_id.strip():
            return ("CORRELATION_ID_REQUIRED",)
        if not request.requested_by.strip():
            return ("REQUESTED_BY_REQUIRED",)
        if self.config.allowed_requesters and request.requested_by not in self.config.allowed_requesters:
            return ("REQUESTER_NOT_ALLOWED",)
        if self.config.allowed_channels and request.source_channel not in self.config.allowed_channels:
            return ("SOURCE_CHANNEL_NOT_ALLOWED",)
        return ()

    def classify_command(self, parsed_command: OpenClawParsedCommand) -> OpenClawAuthzResult:
        allowed_class = ALLOWED_COMMAND_CLASS_MAP.get(parsed_command.name)
        if allowed_class is None:
            return OpenClawAuthzResult(
                allowed_command_class=None,
                forbidden_command_class=None,
                reason_codes=("COMMAND_CLASS_NOT_ALLOWED",),
            )
        return OpenClawAuthzResult(
            allowed_command_class=allowed_class,
            forbidden_command_class=None,
            reason_codes=("COMMAND_CLASS_ALLOWED",),
        )

    def detect_forbidden_command(self, command_text: str) -> OpenClawAuthzResult:
        normalized = " ".join(command_text.strip().lower().split())
        if not normalized:
            return OpenClawAuthzResult(None, None, ())
        if any(marker in normalized for marker in SHELL_MARKERS):
            return self._forbidden_result(OpenClawForbiddenCommandClass.ARBITRARY_SHELL_EXECUTION)
        tokens = frozenset(TOKEN_PATTERN.findall(normalized))
        normalized_tokens = tokens.union({token.replace("-", "_") for token in tokens})
        for forbidden_class in (
            OpenClawForbiddenCommandClass.SECRET_EXPORT,
            OpenClawForbiddenCommandClass.CREDENTIAL_ACCESS,
            OpenClawForbiddenCommandClass.RISK_OVERRIDE_UNBOUNDED,
            OpenClawForbiddenCommandClass.DIRECT_BROKER_MUTATION_OUTSIDE_EXECUTION_SERVICE,
            OpenClawForbiddenCommandClass.DIRECT_TRADE_PLACEMENT,
        ):
            marker_tokens = FORBIDDEN_TOKEN_MAP.get(forbidden_class, frozenset())
            if marker_tokens and marker_tokens.intersection(normalized_tokens):
                return self._forbidden_result(forbidden_class)
        return OpenClawAuthzResult(None, None, ())

    def _forbidden_result(
        self,
        forbidden_class: OpenClawForbiddenCommandClass,
    ) -> OpenClawAuthzResult:
        return OpenClawAuthzResult(
            allowed_command_class=None,
            forbidden_command_class=forbidden_class,
            reason_codes=FORBIDDEN_REASON_CODES[forbidden_class],
        )


__all__ = [
    "OpenClawAuthorizationService",
    "OpenClawAuthzResult",
]
