"""Typed request, response, and config models for the local control layer."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

from common.clock import ensure_utc, utc_now


class LocalCommandName(StrEnum):
    """Supported operator commands."""

    STATUS = "/status"
    HEALTH = "/health"
    START_DEMO = "/start-demo"
    STOP = "/stop"
    PAUSE = "/pause"
    RESUME = "/resume"
    VALIDATE_DEMO = "/validate-demo"
    SHOW_WATERMARKS = "/show-watermarks"
    SHOW_RECENT_DECISIONS = "/show-recent-decisions"
    SHOW_FAILOVER_STATE = "/show-failover-state"
    SHOW_NEWS_GATE = "/show-news-gate"
    SHOW_RECONCILIATION = "/show-reconciliation"
    SHOW_ACCOUNT = "/show-account"
    SHOW_PERFORMANCE = "/show-performance"
    SHOW_RISK = "/show-risk"
    SHOW_SYMBOLS = "/show-symbols"
    SHOW_MARKET_UNIVERSE = "/show-market-universe"
    SHOW_MARKET_FOCUS = "/show-market-focus"
    SHOW_OPPORTUNITY_RANKING = "/show-opportunity-ranking"
    SHOW_MARKET_ROTATION = "/show-market-rotation"
    SHOW_CONTEXT_STATE = "/show-context-state"
    SHOW_RECENT_TRADES = "/show-recent-trades"
    SHOW_CODEX_BUDGET = "/show-codex-budget"
    SHOW_DAILY_TARGET = "/show-daily-target"
    SET_DAILY_TARGET = "/set-daily-target"
    SHOW_DAILY_LOSS_LIMIT = "/show-daily-loss-limit"
    SET_DAILY_LOSS_LIMIT = "/set-daily-loss-limit"
    SHOW_DAILY_PNL = "/show-daily-pnl"
    SHOW_DAILY_STOP_STATE = "/show-daily-stop-state"
    ENABLE_TRADING_TODAY = "/enable-trading-today"
    DISABLE_TRADING_TODAY = "/disable-trading-today"
    SHOW_ALLOWED_SYMBOLS_TODAY = "/show-allowed-symbols-today"
    SET_ALLOWED_SYMBOLS_TODAY = "/set-allowed-symbols-today"
    SHOW_CODEX_STATUS = "/show-codex-status"
    SHOW_CODEX_LOGIN_HELP = "/show-codex-login-help"
    SHOW_CURRENT_MODE = "/show-current-mode"
    SHOW_REAL_MODE = "/show-real-mode"
    SET_MODE_PAPER = "/set-mode-paper"
    SET_MODE_DEMO = "/set-mode-demo"
    SET_MODE_REAL = "/set-mode-real"
    APPROVE_RECONCILE = "/approve-reconcile"
    EXPORT_AUDIT = "/export-audit"
    SHOW_CODEX_SLOTS = "/show-codex-slots"
    CODEX_SET_SLOT_KEY = "/codex-set-slot-key"


class LocalCommandSensitivity(StrEnum):
    """Coarse sensitivity levels used for policy checks."""

    READ_ONLY = "READ_ONLY"
    OPERATIONAL = "OPERATIONAL"
    SENSITIVE = "SENSITIVE"


class LocalAllowedCommandClass(StrEnum):
    """Allowed bounded command classes exposed to local operators."""

    READ_STATUS = "read_status"
    VALIDATE_SYSTEM = "validate_system"
    PAUSE_RESUME_SERVICE = "pause_resume_service"
    ACKNOWLEDGE_ALERT = "acknowledge_alert"
    APPROVE_BOUNDED_OPERATIONAL_ACTION = "approve_bounded_operational_action"


class LocalForbiddenCommandClass(StrEnum):
    """Explicitly forbidden command classes for the control plane."""

    DIRECT_TRADE_PLACEMENT = "direct_trade_placement"
    RISK_OVERRIDE_UNBOUNDED = "risk_override_unbounded"
    ARBITRARY_SHELL_EXECUTION = "arbitrary_shell_execution"
    CREDENTIAL_ACCESS = "credential_access"
    SECRET_EXPORT = "secret_export"
    DIRECT_BROKER_MUTATION_OUTSIDE_EXECUTION_SERVICE = (
        "direct_broker_mutation_outside_execution_service"
    )


class LocalCommandStatus(StrEnum):
    """Normalized command execution statuses."""

    COMPLETED = "COMPLETED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"
    NOOP = "NOOP"
    STARTED = "STARTED"
    STOPPED = "STOPPED"
    PAUSED = "PAUSED"
    RESUMED = "RESUMED"
    EXPORTED = "EXPORTED"


class LocalManagedProcessStatus(StrEnum):
    """Local process states tracked by the command center."""

    STOPPED = "STOPPED"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    FAILED = "FAILED"


class LocalRuntimeAccountMode(StrEnum):
    """Operator-visible runtime account modes."""

    PAPER = "PAPER"
    DEMO = "DEMO"
    REAL = "REAL"


@dataclass(frozen=True, slots=True)
class LocalCommandApproval:
    """Explicit approval metadata for sensitive operational actions."""

    approved: bool
    approved_by: str
    approval_reason: str
    approved_at: datetime
    expires_at: datetime | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "approved_at", ensure_utc(self.approved_at))
        if self.expires_at is not None:
            object.__setattr__(self, "expires_at", ensure_utc(self.expires_at))

    def is_valid(self, *, as_of: datetime | None = None) -> bool:
        if not self.approved or not self.approved_by.strip() or not self.approval_reason.strip():
            return False
        reference = ensure_utc(as_of or utc_now())
        return self.expires_at is None or reference <= self.expires_at

    def to_dict(self) -> dict[str, Any]:
        return {
            "approved": self.approved,
            "approved_by": self.approved_by,
            "approval_reason": self.approval_reason,
            "approved_at": self.approved_at.isoformat(),
            "expires_at": self.expires_at.isoformat() if self.expires_at is not None else None,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "LocalCommandApproval":
        expires_raw = payload.get("expires_at")
        return cls(
            approved=bool(payload.get("approved", False)),
            approved_by=str(payload.get("approved_by", "")),
            approval_reason=str(payload.get("approval_reason", "")),
            approved_at=datetime.fromisoformat(str(payload["approved_at"]).replace("Z", "+00:00")),
            expires_at=(
                datetime.fromisoformat(str(expires_raw).replace("Z", "+00:00"))
                if expires_raw is not None
                else None
            ),
        )

    @classmethod
    def approved_now(
        cls,
        *,
        approved_by: str,
        approval_reason: str,
        ttl_minutes: int,
        now: datetime | None = None,
    ) -> "LocalCommandApproval":
        approved_at = ensure_utc(now or utc_now())
        expires_at = approved_at + timedelta(minutes=max(1, ttl_minutes))
        return cls(
            approved=True,
            approved_by=approved_by,
            approval_reason=approval_reason,
            approved_at=approved_at,
            expires_at=expires_at,
        )


@dataclass(frozen=True, slots=True)
class LocalParsedCommand:
    """Parsed command verb and normalized argument list."""

    name: LocalCommandName
    args: tuple[str, ...] = ()

    @property
    def sensitivity(self) -> LocalCommandSensitivity:
        if self.name in {
            LocalCommandName.STATUS,
            LocalCommandName.HEALTH,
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
            LocalCommandName.SHOW_CODEX_SLOTS,
            LocalCommandName.SHOW_CURRENT_MODE,
            LocalCommandName.SHOW_REAL_MODE,
        }:
            return LocalCommandSensitivity.READ_ONLY
        if self.name in {
            LocalCommandName.START_DEMO,
            LocalCommandName.STOP,
            LocalCommandName.PAUSE,
            LocalCommandName.RESUME,
            LocalCommandName.SET_DAILY_TARGET,
            LocalCommandName.SET_DAILY_LOSS_LIMIT,
            LocalCommandName.ENABLE_TRADING_TODAY,
            LocalCommandName.DISABLE_TRADING_TODAY,
            LocalCommandName.SET_ALLOWED_SYMBOLS_TODAY,
            LocalCommandName.SET_MODE_PAPER,
            LocalCommandName.SET_MODE_DEMO,
            LocalCommandName.SET_MODE_REAL,
            LocalCommandName.APPROVE_RECONCILE,
            LocalCommandName.EXPORT_AUDIT,
            LocalCommandName.CODEX_SET_SLOT_KEY,
        }:
            return LocalCommandSensitivity.SENSITIVE
        return LocalCommandSensitivity.OPERATIONAL

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name.value,
            "args": list(self.args),
            "sensitivity": self.sensitivity.value,
        }


@dataclass(frozen=True, slots=True)
class LocalCommandRequest:
    """Structured operator request forwarded by the local control plane."""

    command_text: str
    requested_by: str
    source_channel: str
    correlation_id: str
    requested_at: datetime
    auth_token: str | None = None
    approval: LocalCommandApproval | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "command_text", self.command_text.strip())
        object.__setattr__(self, "requested_by", self.requested_by.strip())
        object.__setattr__(self, "source_channel", self.source_channel.strip())
        object.__setattr__(self, "correlation_id", self.correlation_id.strip())
        if self.auth_token is not None:
            object.__setattr__(self, "auth_token", self.auth_token.strip())
        object.__setattr__(self, "requested_at", ensure_utc(self.requested_at))
        if not self.command_text:
            raise ValueError("COMMAND_TEXT_REQUIRED")
        if not self.requested_by:
            raise ValueError("REQUESTED_BY_REQUIRED")
        if not self.source_channel:
            raise ValueError("SOURCE_CHANNEL_REQUIRED")
        if not self.correlation_id:
            raise ValueError("CORRELATION_ID_REQUIRED")
        if len(self.command_text) > 256:
            raise ValueError("COMMAND_TEXT_TOO_LONG")
        if len(self.correlation_id) > 128:
            raise ValueError("CORRELATION_ID_TOO_LONG")

    def to_dict(self, *, redact_auth: bool = True) -> dict[str, Any]:
        return {
            "command_text": self.command_text,
            "requested_by": self.requested_by,
            "source_channel": self.source_channel,
            "correlation_id": self.correlation_id,
            "requested_at": self.requested_at.isoformat(),
            "auth_token": "***redacted***" if redact_auth and self.auth_token is not None else self.auth_token,
            "approval": self.approval.to_dict() if self.approval is not None else None,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "LocalCommandRequest":
        requested_at_raw = payload.get("requested_at")
        if requested_at_raw is None:
            raise ValueError("REQUESTED_AT_REQUIRED")
        try:
            requested_at = datetime.fromisoformat(str(requested_at_raw).replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("REQUESTED_AT_INVALID") from exc
        approval_raw = payload.get("approval")
        if approval_raw is not None and not isinstance(approval_raw, dict):
            raise ValueError("APPROVAL_INVALID")
        approval = LocalCommandApproval.from_dict(approval_raw) if isinstance(approval_raw, dict) else None
        return cls(
            command_text=str(payload["command_text"]) if "command_text" in payload else "",
            requested_by=str(payload["requested_by"]) if "requested_by" in payload else "",
            source_channel=str(payload["source_channel"]) if "source_channel" in payload else "",
            correlation_id=str(payload["correlation_id"]) if "correlation_id" in payload else "",
            requested_at=requested_at,
            auth_token=str(payload["auth_token"]) if payload.get("auth_token") is not None else None,
            approval=approval,
            metadata=dict(payload.get("metadata", {})),
        )


@dataclass(frozen=True, slots=True)
class LocalPolicyDecision:
    """Policy outcome for one command request."""

    allowed: bool
    parsed_command: LocalParsedCommand | None
    sensitivity: LocalCommandSensitivity | None
    allowed_command_class: LocalAllowedCommandClass | None
    forbidden_command_class: LocalForbiddenCommandClass | None
    requires_approval: bool
    reason_codes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "parsed_command": self.parsed_command.to_dict() if self.parsed_command is not None else None,
            "sensitivity": self.sensitivity.value if self.sensitivity is not None else None,
            "allowed_command_class": (
                self.allowed_command_class.value if self.allowed_command_class is not None else None
            ),
            "forbidden_command_class": (
                self.forbidden_command_class.value if self.forbidden_command_class is not None else None
            ),
            "requires_approval": self.requires_approval,
            "reason_codes": list(self.reason_codes),
        }


@dataclass(frozen=True, slots=True)
class LocalManagedCommand:
    """Configured local command used for bounded runtime control."""

    executable: str
    args: tuple[str, ...]
    working_dir: Path
    mode_label: str
    startup_self_check_mode: str
    stdout_log_path: Path

    @property
    def executable_args(self) -> tuple[str, ...]:
        return (self.executable, *self.args)

    def to_dict(self) -> dict[str, Any]:
        return {
            "executable": self.executable,
            "args": list(self.args),
            "working_dir": str(self.working_dir),
            "mode_label": self.mode_label,
            "startup_self_check_mode": self.startup_self_check_mode,
            "stdout_log_path": str(self.stdout_log_path),
        }


@dataclass(frozen=True, slots=True)
class LocalManagedProcessState:
    """Persisted local process state for the supervised runtime."""

    status: LocalManagedProcessStatus
    pid: int | None
    mode_label: str
    command_line: tuple[str, ...]
    started_at: datetime | None = None
    updated_at: datetime = field(default_factory=utc_now)
    requested_by: str | None = None
    correlation_id: str | None = None
    last_action: str | None = None
    last_error: str | None = None

    def __post_init__(self) -> None:
        if self.started_at is not None:
            object.__setattr__(self, "started_at", ensure_utc(self.started_at))
        object.__setattr__(self, "updated_at", ensure_utc(self.updated_at))

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "pid": self.pid,
            "mode_label": self.mode_label,
            "command_line": list(self.command_line),
            "started_at": self.started_at.isoformat() if self.started_at is not None else None,
            "updated_at": self.updated_at.isoformat(),
            "requested_by": self.requested_by,
            "correlation_id": self.correlation_id,
            "last_action": self.last_action,
            "last_error": self.last_error,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "LocalManagedProcessState":
        started_at_raw = payload.get("started_at")
        return cls(
            status=LocalManagedProcessStatus(str(payload["status"])),
            pid=int(payload["pid"]) if payload.get("pid") is not None else None,
            mode_label=str(payload["mode_label"]),
            command_line=tuple(str(item) for item in (payload.get("command_line") or [])),
            started_at=(
                datetime.fromisoformat(str(started_at_raw).replace("Z", "+00:00"))
                if started_at_raw is not None
                else None
            ),
            updated_at=(
                datetime.fromisoformat(str(payload["updated_at"]).replace("Z", "+00:00"))
                if payload.get("updated_at") is not None
                else utc_now()
            ),
            requested_by=str(payload["requested_by"]) if payload.get("requested_by") is not None else None,
            correlation_id=(
                str(payload["correlation_id"]) if payload.get("correlation_id") is not None else None
            ),
            last_action=str(payload["last_action"]) if payload.get("last_action") is not None else None,
            last_error=str(payload["last_error"]) if payload.get("last_error") is not None else None,
        )


@dataclass(frozen=True, slots=True)
class LocalRuntimeModeState:
    """Persisted operator-selected runtime account mode state."""

    current_mode: LocalRuntimeAccountMode
    requested_mode: LocalRuntimeAccountMode
    updated_at: datetime = field(default_factory=utc_now)
    changed_by: str | None = None
    source_channel: str | None = None
    correlation_id: str | None = None
    last_action: str | None = None
    last_reason_code: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "updated_at", ensure_utc(self.updated_at))

    def to_dict(self) -> dict[str, Any]:
        return {
            "current_mode": self.current_mode.value,
            "requested_mode": self.requested_mode.value,
            "updated_at": self.updated_at.isoformat(),
            "changed_by": self.changed_by,
            "source_channel": self.source_channel,
            "correlation_id": self.correlation_id,
            "last_action": self.last_action,
            "last_reason_code": self.last_reason_code,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "LocalRuntimeModeState":
        return cls(
            current_mode=LocalRuntimeAccountMode(str(payload["current_mode"]).upper()),
            requested_mode=LocalRuntimeAccountMode(str(payload["requested_mode"]).upper()),
            updated_at=datetime.fromisoformat(str(payload["updated_at"]).replace("Z", "+00:00")),
            changed_by=str(payload["changed_by"]) if payload.get("changed_by") is not None else None,
            source_channel=str(payload["source_channel"]) if payload.get("source_channel") is not None else None,
            correlation_id=str(payload["correlation_id"]) if payload.get("correlation_id") is not None else None,
            last_action=str(payload["last_action"]) if payload.get("last_action") is not None else None,
            last_reason_code=(
                str(payload["last_reason_code"]) if payload.get("last_reason_code") is not None else None
            ),
        )


@dataclass(frozen=True, slots=True)
class LocalCommandCenterConfig:
    """Resolved local-first config for the internal command center."""

    enabled: bool
    auth_token_sha256: str
    auth_required: bool
    allowed_requesters: tuple[str, ...]
    allowed_channels: tuple[str, ...]
    approval_ttl_minutes: int
    sensitive_commands: tuple[LocalCommandName, ...]
    state_dir: Path
    process_state_file: Path
    reconciliation_approval_log: Path
    command_audit_log: Path
    export_dir: Path
    default_baseline_file: Path
    runtime_mode_state_file: Path
    recent_decisions_limit: int
    export_limit: int
    default_runtime_mode: LocalRuntimeAccountMode
    real_mode_unlock_file: Path
    real_mode_unlock_env: str
    start_paper_command: LocalManagedCommand
    start_demo_command: LocalManagedCommand
    start_real_command: LocalManagedCommand
    autostart_state_file: Path = Path("data/control_center/autostart_status.json")
    workspace: str = ""
    repo_root: Path = Path(".")
    local_only: bool = True
    gateway_enabled: bool = False
    gateway_heartbeat_file: Path = Path("data/control_center/gateway_heartbeat.json")
    heartbeat_stale_after_seconds: int = 120
    degraded_mode: str = "LOCAL_RUNTIME_ONLY"

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "auth_token_sha256_configured": bool(self.auth_token_sha256),
            "auth_required": self.auth_required,
            "allowed_requesters": list(self.allowed_requesters),
            "allowed_channels": list(self.allowed_channels),
            "approval_ttl_minutes": self.approval_ttl_minutes,
            "sensitive_commands": [item.value for item in self.sensitive_commands],
            "state_dir": str(self.state_dir),
            "process_state_file": str(self.process_state_file),
            "reconciliation_approval_log": str(self.reconciliation_approval_log),
            "command_audit_log": str(self.command_audit_log),
            "export_dir": str(self.export_dir),
            "default_baseline_file": str(self.default_baseline_file),
            "runtime_mode_state_file": str(self.runtime_mode_state_file),
            "autostart_state_file": str(self.autostart_state_file),
            "recent_decisions_limit": self.recent_decisions_limit,
            "export_limit": self.export_limit,
            "default_runtime_mode": self.default_runtime_mode.value,
            "real_mode_unlock_file": str(self.real_mode_unlock_file),
            "real_mode_unlock_env": self.real_mode_unlock_env,
            "workspace": self.workspace,
            "repo_root": str(self.repo_root),
            "local_only": self.local_only,
            "gateway_enabled": self.gateway_enabled,
            "gateway_heartbeat_file": str(self.gateway_heartbeat_file),
            "heartbeat_stale_after_seconds": self.heartbeat_stale_after_seconds,
            "degraded_mode": self.degraded_mode,
            "start_paper_command": self.start_paper_command.to_dict(),
            "start_demo_command": self.start_demo_command.to_dict(),
            "start_real_command": self.start_real_command.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class LocalControlPlaneStatus:
    """Resolved availability of the local internal control plane."""

    enabled: bool
    config_loaded: bool
    available: bool
    workspace: str
    repo_root: Path
    local_only: bool
    auth_token_configured: bool
    auth_required: bool
    gateway_enabled: bool
    allowed_channels: tuple[str, ...]
    degraded_mode: str
    config_path: Path
    heartbeat_file: Path | None = None
    heartbeat_age_seconds: float | None = None
    gateway_seen_at: datetime | None = None
    reason_codes: tuple[str, ...] = ()
    checked_at: datetime = field(default_factory=utc_now)

    def __post_init__(self) -> None:
        object.__setattr__(self, "checked_at", ensure_utc(self.checked_at))
        if self.gateway_seen_at is not None:
            object.__setattr__(self, "gateway_seen_at", ensure_utc(self.gateway_seen_at))

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "config_loaded": self.config_loaded,
            "available": self.available,
            "workspace": self.workspace,
            "repo_root": str(self.repo_root),
            "local_only": self.local_only,
            "auth_token_configured": self.auth_token_configured,
            "auth_required": self.auth_required,
            "gateway_enabled": self.gateway_enabled,
            "allowed_channels": list(self.allowed_channels),
            "degraded_mode": self.degraded_mode,
            "config_path": str(self.config_path),
            "heartbeat_file": str(self.heartbeat_file) if self.heartbeat_file is not None else None,
            "heartbeat_age_seconds": self.heartbeat_age_seconds,
            "gateway_seen_at": self.gateway_seen_at.isoformat() if self.gateway_seen_at is not None else None,
            "reason_codes": list(self.reason_codes),
            "checked_at": self.checked_at.isoformat(),
        }


@dataclass(frozen=True, slots=True)
class LocalCommandResponse:
    """Bounded command result returned to the local control plane."""

    command: str
    correlation_id: str
    requested_by: str
    source_channel: str
    timestamp: datetime
    allowed: bool
    status: LocalCommandStatus
    action_taken: str
    message: str
    reason_codes: tuple[str, ...] = ()
    payload: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", ensure_utc(self.timestamp))

    def to_dict(self) -> dict[str, Any]:
        return {
            "command": self.command,
            "correlation_id": self.correlation_id,
            "requested_by": self.requested_by,
            "source_channel": self.source_channel,
            "timestamp": self.timestamp.isoformat(),
            "allowed": self.allowed,
            "status": self.status.value,
            "action_taken": self.action_taken,
            "message": self.message,
            "reason_codes": list(self.reason_codes),
            "payload": dict(self.payload),
        }


@dataclass(frozen=True, slots=True)
class LocalCommandAuditRecord:
    """Append-only audit record for one command center request."""

    correlation_id: str
    requested_by: str
    source_channel: str
    timestamp: datetime
    command_text: str
    action_taken: str
    allowed: bool
    status: str
    reason_codes: tuple[str, ...] = ()
    payload: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", ensure_utc(self.timestamp))

    def to_dict(self) -> dict[str, Any]:
        return {
            "correlation_id": self.correlation_id,
            "requested_by": self.requested_by,
            "source_channel": self.source_channel,
            "timestamp": self.timestamp.isoformat(),
            "command_text": self.command_text,
            "action_taken": self.action_taken,
            "allowed": self.allowed,
            "status": self.status,
            "reason_codes": list(self.reason_codes),
            "payload": dict(self.payload),
        }


__all__ = [
    "LocalAllowedCommandClass",
    "LocalCommandApproval",
    "LocalCommandAuditRecord",
    "LocalCommandCenterConfig",
    "LocalCommandName",
    "LocalCommandRequest",
    "LocalCommandResponse",
    "LocalCommandSensitivity",
    "LocalCommandStatus",
    "LocalControlPlaneStatus",
    "LocalForbiddenCommandClass",
    "LocalManagedCommand",
    "LocalManagedProcessState",
    "LocalManagedProcessStatus",
    "LocalRuntimeAccountMode",
    "LocalRuntimeModeState",
    "LocalParsedCommand",
    "LocalPolicyDecision",
]
