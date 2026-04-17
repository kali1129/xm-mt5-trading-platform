"""Strict policy checks for authenticated, bounded local command handling."""

from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass
from typing import Final

from common.clock import utc_now
from control.local_command_models import (
    LocalAllowedCommandClass,
    LocalCommandCenterConfig,
    LocalCommandName,
    LocalCommandRequest,
    LocalForbiddenCommandClass,
    LocalParsedCommand,
    LocalPolicyDecision,
)
from monitoring.audit_logger import AuditLogger, AuditSeverity


TOKEN_PATTERN: Final[re.Pattern[str]] = re.compile(r"[a-z0-9_.:-]+")
SHELL_MARKERS: Final[tuple[str, ...]] = ("&&", "||", ";", "|", ">", "<", "`", "$(", "cmd /c", "powershell ")

FORBIDDEN_TOKEN_MAP: Final[dict[LocalForbiddenCommandClass, frozenset[str]]] = {
    LocalForbiddenCommandClass.DIRECT_TRADE_PLACEMENT: frozenset(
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
    LocalForbiddenCommandClass.RISK_OVERRIDE_UNBOUNDED: frozenset(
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
    LocalForbiddenCommandClass.CREDENTIAL_ACCESS: frozenset(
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
    LocalForbiddenCommandClass.SECRET_EXPORT: frozenset(
        {
            "export_secrets",
            "export_secret",
            "dump_env",
            "dump_secrets",
            "show_secret",
            "show_secrets",
        }
    ),
    LocalForbiddenCommandClass.DIRECT_BROKER_MUTATION_OUTSIDE_EXECUTION_SERVICE: frozenset(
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

FORBIDDEN_REASON_CODES: Final[dict[LocalForbiddenCommandClass, tuple[str, ...]]] = {
    LocalForbiddenCommandClass.DIRECT_TRADE_PLACEMENT: (
        "PROHIBITED_DIRECT_TRADE_PLACEMENT",
        "PROHIBITED_TRADE_REQUEST",
    ),
    LocalForbiddenCommandClass.RISK_OVERRIDE_UNBOUNDED: (
        "PROHIBITED_RISK_OVERRIDE_UNBOUNDED",
        "PROHIBITED_TRADE_REQUEST",
    ),
    LocalForbiddenCommandClass.ARBITRARY_SHELL_EXECUTION: ("PROHIBITED_ARBITRARY_SHELL_EXECUTION",),
    LocalForbiddenCommandClass.CREDENTIAL_ACCESS: ("PROHIBITED_CREDENTIAL_ACCESS",),
    LocalForbiddenCommandClass.SECRET_EXPORT: ("PROHIBITED_SECRET_EXPORT",),
    LocalForbiddenCommandClass.DIRECT_BROKER_MUTATION_OUTSIDE_EXECUTION_SERVICE: (
        "PROHIBITED_DIRECT_BROKER_MUTATION",
    ),
}

ALLOWED_COMMAND_CLASS_MAP: Final[dict[LocalCommandName, LocalAllowedCommandClass]] = {
    LocalCommandName.STATUS: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.HEALTH: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.SHOW_WATERMARKS: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.SHOW_RECENT_DECISIONS: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.SHOW_FAILOVER_STATE: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.SHOW_NEWS_GATE: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.SHOW_RECONCILIATION: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.SHOW_ACCOUNT: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.SHOW_PERFORMANCE: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.SHOW_RISK: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.SHOW_SYMBOLS: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.SHOW_MARKET_UNIVERSE: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.SHOW_MARKET_FOCUS: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.SHOW_OPPORTUNITY_RANKING: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.SHOW_MARKET_ROTATION: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.SHOW_CONTEXT_STATE: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.SHOW_RECENT_TRADES: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.SHOW_CODEX_BUDGET: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.SHOW_DAILY_TARGET: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.SHOW_DAILY_LOSS_LIMIT: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.SHOW_DAILY_PNL: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.SHOW_DAILY_STOP_STATE: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.SHOW_ALLOWED_SYMBOLS_TODAY: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.SHOW_CODEX_STATUS: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.SHOW_CODEX_LOGIN_HELP: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.SHOW_CODEX_SLOTS: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.SHOW_CURRENT_MODE: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.SHOW_REAL_MODE: LocalAllowedCommandClass.READ_STATUS,
    LocalCommandName.VALIDATE_DEMO: LocalAllowedCommandClass.VALIDATE_SYSTEM,
    LocalCommandName.PAUSE: LocalAllowedCommandClass.PAUSE_RESUME_SERVICE,
    LocalCommandName.RESUME: LocalAllowedCommandClass.PAUSE_RESUME_SERVICE,
    LocalCommandName.STOP: LocalAllowedCommandClass.PAUSE_RESUME_SERVICE,
    LocalCommandName.START_DEMO: LocalAllowedCommandClass.APPROVE_BOUNDED_OPERATIONAL_ACTION,
    LocalCommandName.SET_DAILY_TARGET: LocalAllowedCommandClass.APPROVE_BOUNDED_OPERATIONAL_ACTION,
    LocalCommandName.SET_DAILY_LOSS_LIMIT: LocalAllowedCommandClass.APPROVE_BOUNDED_OPERATIONAL_ACTION,
    LocalCommandName.ENABLE_TRADING_TODAY: LocalAllowedCommandClass.APPROVE_BOUNDED_OPERATIONAL_ACTION,
    LocalCommandName.DISABLE_TRADING_TODAY: LocalAllowedCommandClass.APPROVE_BOUNDED_OPERATIONAL_ACTION,
    LocalCommandName.SET_ALLOWED_SYMBOLS_TODAY: LocalAllowedCommandClass.APPROVE_BOUNDED_OPERATIONAL_ACTION,
    LocalCommandName.SET_MODE_PAPER: LocalAllowedCommandClass.APPROVE_BOUNDED_OPERATIONAL_ACTION,
    LocalCommandName.SET_MODE_DEMO: LocalAllowedCommandClass.APPROVE_BOUNDED_OPERATIONAL_ACTION,
    LocalCommandName.SET_MODE_REAL: LocalAllowedCommandClass.APPROVE_BOUNDED_OPERATIONAL_ACTION,
    LocalCommandName.APPROVE_RECONCILE: LocalAllowedCommandClass.APPROVE_BOUNDED_OPERATIONAL_ACTION,
    LocalCommandName.EXPORT_AUDIT: LocalAllowedCommandClass.APPROVE_BOUNDED_OPERATIONAL_ACTION,
}


@dataclass(frozen=True, slots=True)
class _LocalAuthzResult:
    allowed_command_class: LocalAllowedCommandClass | None
    forbidden_command_class: LocalForbiddenCommandClass | None
    reason_codes: tuple[str, ...] = ()

    @property
    def is_forbidden(self) -> bool:
        return self.forbidden_command_class is not None


class LocalPolicyGuard:
    """Authenticates, classifies, and bounds command requests before routing."""

    def __init__(
        self,
        config: LocalCommandCenterConfig,
        *,
        audit_logger: AuditLogger | None = None,
    ) -> None:
        self.config = config
        self.audit_logger = audit_logger

    def evaluate(self, request: LocalCommandRequest) -> LocalPolicyDecision:
        forbidden = self._detect_forbidden_command(request.command_text)
        if forbidden.is_forbidden:
            decision = LocalPolicyDecision(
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
            decision = LocalPolicyDecision(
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

        auth_codes = self._authenticate_request(request)
        if auth_codes:
            decision = LocalPolicyDecision(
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

        identity_codes = self._authorize_identity(request)
        if identity_codes:
            decision = LocalPolicyDecision(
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

        classification = self._classify_command(parsed)
        if classification.forbidden_command_class is not None or classification.allowed_command_class is None:
            decision = LocalPolicyDecision(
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
            decision = LocalPolicyDecision(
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

        approval_decision = self._evaluate_approval(request, parsed)
        if not approval_decision[1]:
            decision = LocalPolicyDecision(
                allowed=False,
                parsed_command=parsed,
                sensitivity=parsed.sensitivity,
                allowed_command_class=classification.allowed_command_class,
                forbidden_command_class=None,
                requires_approval=approval_decision[0],
                reason_codes=approval_decision[2],
            )
            self._record_policy_audit(request, decision)
            return decision

        decision = LocalPolicyDecision(
            allowed=True,
            parsed_command=parsed,
            sensitivity=parsed.sensitivity,
            allowed_command_class=classification.allowed_command_class,
            forbidden_command_class=None,
            requires_approval=approval_decision[0],
            reason_codes=("POLICY_ACCEPTED",),
        )
        self._record_policy_audit(request, decision)
        return decision

    def _authenticate_request(self, request: LocalCommandRequest) -> tuple[str, ...]:
        if not self.config.enabled:
            return ("COMMAND_CENTER_DISABLED",)
        if not self.config.auth_required:
            return ()
        if not self.config.auth_token_sha256:
            return ("AUTH_TOKEN_NOT_CONFIGURED",)
        if request.auth_token is None or not request.auth_token.strip():
            return ("AUTH_TOKEN_REQUIRED",)
        token_hash = hashlib.sha256(request.auth_token.encode("utf-8")).hexdigest().lower()
        configured_hash = self.config.auth_token_sha256.strip().lower()
        if not hmac.compare_digest(token_hash, configured_hash):
            return ("AUTH_TOKEN_INVALID",)
        return ()

    def _authorize_identity(self, request: LocalCommandRequest) -> tuple[str, ...]:
        if not request.correlation_id.strip():
            return ("CORRELATION_ID_REQUIRED",)
        if not request.requested_by.strip():
            return ("REQUESTED_BY_REQUIRED",)
        if self.config.allowed_requesters and request.requested_by not in self.config.allowed_requesters:
            return ("REQUESTER_NOT_ALLOWED",)
        if self.config.allowed_channels and request.source_channel not in self.config.allowed_channels:
            return ("SOURCE_CHANNEL_NOT_ALLOWED",)
        return ()

    def _classify_command(self, parsed_command: LocalParsedCommand) -> _LocalAuthzResult:
        allowed_class = ALLOWED_COMMAND_CLASS_MAP.get(parsed_command.name)
        if allowed_class is None:
            return _LocalAuthzResult(
                allowed_command_class=None,
                forbidden_command_class=None,
                reason_codes=("COMMAND_CLASS_NOT_ALLOWED",),
            )
        return _LocalAuthzResult(
            allowed_command_class=allowed_class,
            forbidden_command_class=None,
            reason_codes=("COMMAND_CLASS_ALLOWED",),
        )

    def _detect_forbidden_command(self, command_text: str) -> _LocalAuthzResult:
        normalized = " ".join(command_text.strip().lower().split())
        if not normalized:
            return _LocalAuthzResult(None, None, ())
        if any(marker in normalized for marker in SHELL_MARKERS):
            return self._forbidden_result(LocalForbiddenCommandClass.ARBITRARY_SHELL_EXECUTION)
        tokens = frozenset(TOKEN_PATTERN.findall(normalized))
        normalized_tokens = tokens.union({token.replace("-", "_") for token in tokens})
        for forbidden_class in (
            LocalForbiddenCommandClass.SECRET_EXPORT,
            LocalForbiddenCommandClass.CREDENTIAL_ACCESS,
            LocalForbiddenCommandClass.RISK_OVERRIDE_UNBOUNDED,
            LocalForbiddenCommandClass.DIRECT_BROKER_MUTATION_OUTSIDE_EXECUTION_SERVICE,
            LocalForbiddenCommandClass.DIRECT_TRADE_PLACEMENT,
        ):
            marker_tokens = FORBIDDEN_TOKEN_MAP.get(forbidden_class, frozenset())
            if marker_tokens and marker_tokens.intersection(normalized_tokens):
                return self._forbidden_result(forbidden_class)
        return _LocalAuthzResult(None, None, ())

    def _evaluate_approval(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> tuple[bool, bool, tuple[str, ...]]:
        required = parsed_command.name in set(self.config.sensitive_commands)
        if not required:
            return False, True, ()
        if request.approval is None:
            return True, False, ("APPROVAL_REQUIRED",)
        if not request.approval.is_valid(as_of=request.requested_at):
            return True, False, ("APPROVAL_INVALID_OR_EXPIRED",)
        max_window_seconds = max(int(self.config.approval_ttl_minutes), 1) * 60
        approval_window_seconds = (
            request.approval.expires_at - request.approval.approved_at
        ).total_seconds()
        if approval_window_seconds > max_window_seconds:
            return True, False, ("APPROVAL_WINDOW_EXCEEDS_POLICY",)
        if request.approval.approved_by.strip() != request.requested_by.strip():
            return True, False, ("APPROVAL_REQUESTER_MISMATCH",)
        return True, True, ()

    def _parse_command(self, command_text: str) -> LocalParsedCommand | None:
        clean = command_text.strip()
        if not clean.startswith("/") or "\n" in clean or "\r" in clean:
            return None
        parts = tuple(item for item in clean.split() if item)
        if not parts:
            return None
        try:
            name = LocalCommandName(parts[0])
        except ValueError:
            return None
        return LocalParsedCommand(name=name, args=parts[1:])

    def _validate_arguments(self, parsed_command: LocalParsedCommand) -> tuple[str, ...]:
        no_arg_commands = {
            LocalCommandName.STATUS,
            LocalCommandName.HEALTH,
            LocalCommandName.START_DEMO,
            LocalCommandName.STOP,
            LocalCommandName.PAUSE,
            LocalCommandName.RESUME,
            LocalCommandName.VALIDATE_DEMO,
            LocalCommandName.SHOW_WATERMARKS,
            LocalCommandName.SHOW_RECENT_DECISIONS,
            LocalCommandName.SHOW_FAILOVER_STATE,
            LocalCommandName.SHOW_NEWS_GATE,
            LocalCommandName.SHOW_RECONCILIATION,
            LocalCommandName.SHOW_ACCOUNT,
            LocalCommandName.SHOW_PERFORMANCE,
            LocalCommandName.SHOW_RISK,
            LocalCommandName.SHOW_SYMBOLS,
            LocalCommandName.SHOW_MARKET_UNIVERSE,
            LocalCommandName.SHOW_MARKET_FOCUS,
            LocalCommandName.SHOW_OPPORTUNITY_RANKING,
            LocalCommandName.SHOW_MARKET_ROTATION,
            LocalCommandName.SHOW_CONTEXT_STATE,
            LocalCommandName.SHOW_RECENT_TRADES,
            LocalCommandName.SHOW_CODEX_BUDGET,
            LocalCommandName.SHOW_DAILY_TARGET,
            LocalCommandName.SHOW_DAILY_LOSS_LIMIT,
            LocalCommandName.SHOW_DAILY_PNL,
            LocalCommandName.SHOW_DAILY_STOP_STATE,
            LocalCommandName.SHOW_ALLOWED_SYMBOLS_TODAY,
            LocalCommandName.SHOW_CODEX_STATUS,
            LocalCommandName.SHOW_CODEX_LOGIN_HELP,
            LocalCommandName.SHOW_CURRENT_MODE,
            LocalCommandName.SHOW_REAL_MODE,
            LocalCommandName.ENABLE_TRADING_TODAY,
            LocalCommandName.DISABLE_TRADING_TODAY,
            LocalCommandName.EXPORT_AUDIT,
            LocalCommandName.SET_MODE_PAPER,
            LocalCommandName.SET_MODE_DEMO,
            LocalCommandName.SET_MODE_REAL,
        }
        if parsed_command.name in no_arg_commands and parsed_command.args:
            return ("UNEXPECTED_COMMAND_ARGUMENTS",)
        if parsed_command.name == LocalCommandName.APPROVE_RECONCILE and len(parsed_command.args) != 1:
            return ("DECISION_ID_REQUIRED",)
        if parsed_command.name in {
            LocalCommandName.SET_DAILY_TARGET,
            LocalCommandName.SET_DAILY_LOSS_LIMIT,
        }:
            if len(parsed_command.args) != 1:
                return ("USD_AMOUNT_REQUIRED",)
            try:
                amount = float(parsed_command.args[0])
            except ValueError:
                return ("USD_AMOUNT_INVALID",)
            if amount <= 0.0:
                return ("USD_AMOUNT_INVALID",)
        if parsed_command.name == LocalCommandName.SET_ALLOWED_SYMBOLS_TODAY:
            if not parsed_command.args:
                return ("ALLOWED_SYMBOLS_REQUIRED",)
        return ()

    def _forbidden_result(
        self,
        forbidden_class: LocalForbiddenCommandClass,
    ) -> _LocalAuthzResult:
        return _LocalAuthzResult(
            allowed_command_class=None,
            forbidden_command_class=forbidden_class,
            reason_codes=FORBIDDEN_REASON_CODES[forbidden_class],
        )

    def _record_policy_audit(
        self,
        request: LocalCommandRequest,
        decision: LocalPolicyDecision,
    ) -> None:
        if self.audit_logger is None:
            return
        severity = AuditSeverity.INFO if decision.allowed else AuditSeverity.WARNING
        self.audit_logger.record(
            event_type="control_center_policy_decision",
            trace_id=request.correlation_id,
            correlation_id=request.correlation_id,
            severity=severity,
            summary="Local control policy decision recorded.",
            payload={
                "request": request.to_dict(),
                "policy_decision": decision.to_dict(),
                "evaluated_at": utc_now().isoformat(),
            },
        )


__all__ = ["LocalPolicyGuard"]
