"""Runtime helpers for local control-plane configuration and availability."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from common.clock import ensure_utc, utc_now
from control.local_command_models import (
    LocalCommandCenterConfig,
    LocalCommandName,
    LocalControlPlaneStatus,
    LocalManagedCommand,
    LocalRuntimeAccountMode,
)


def _read_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def _resolve_repo_relative(root_path: Path, value: str) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path
    return (root_path / path).resolve()


def _resolve_token_hash(token_env_name: str) -> str:
    token_hash = os.getenv(token_env_name, "")
    if token_hash:
        return token_hash
    raw_token = os.getenv("LOCAL_CONTROL_TOKEN", "")
    if raw_token:
        return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    return ""


def load_local_command_center_config(
    path: str | Path,
    *,
    root_path: Path,
) -> LocalCommandCenterConfig:
    """Load the local command-center config from YAML."""

    config_path = Path(path).resolve()
    raw_root = _read_yaml(config_path)
    raw = raw_root.get("local_control", {})
    auth_raw = dict(raw.get("auth", {}))
    policy_raw = dict(raw.get("policy", {}))
    state_raw = dict(raw.get("state", {}))
    audit_raw = dict(raw.get("audit", {}))
    process_raw = dict(raw.get("process", {}))
    deployment_raw = dict(raw.get("deployment", {}))
    connectivity_raw = dict(raw.get("connectivity", {}))
    runtime_raw = dict(raw.get("runtime_modes", {}))
    unlock_raw = dict(raw.get("real_mode_unlock", {}))
    start_paper_raw = dict(process_raw.get("start_paper", {}))
    start_demo_raw = dict(process_raw.get("start_demo", {}))
    start_real_raw = dict(process_raw.get("start_real", {}))

    sensitive_commands = tuple(
        LocalCommandName(str(item))
        for item in policy_raw.get(
            "sensitive_commands",
            [
                "/start-demo",
                "/stop",
                "/pause",
                "/resume",
                "/set-daily-target",
                "/set-daily-loss-limit",
                "/enable-trading-today",
                "/disable-trading-today",
                "/set-allowed-symbols-today",
                "/set-mode-paper",
                "/set-mode-demo",
                "/set-mode-real",
                "/approve-reconcile",
                "/export-audit",
            ],
        )
    )

    token_env = str(auth_raw.get("token_sha256_env", "LOCAL_CONTROL_TOKEN_SHA256"))
    start_paper_command = LocalManagedCommand(
        executable=str(start_paper_raw.get("executable", "powershell")),
        args=tuple(
            str(item)
            for item in start_paper_raw.get(
                "args",
                ["-ExecutionPolicy", "Bypass", "-File", "scripts/run_paper.ps1"],
            )
        ),
        working_dir=_resolve_repo_relative(root_path, str(start_paper_raw.get("working_dir", "."))),
        mode_label=str(start_paper_raw.get("mode_label", "PAPER")),
        startup_self_check_mode=str(start_paper_raw.get("startup_self_check_mode", "paper")),
        stdout_log_path=_resolve_repo_relative(
            root_path,
            str(start_paper_raw.get("stdout_log_path", "logs/control_center/managed_paper_runtime.log")),
        ),
    )
    start_demo_command = LocalManagedCommand(
        executable=str(start_demo_raw.get("executable", "powershell")),
        args=tuple(
            str(item)
            for item in start_demo_raw.get(
                "args",
                ["-ExecutionPolicy", "Bypass", "-File", "scripts/run_live.ps1"],
            )
        ),
        working_dir=_resolve_repo_relative(root_path, str(start_demo_raw.get("working_dir", "."))),
        mode_label=str(start_demo_raw.get("mode_label", "live_demo")),
        startup_self_check_mode=str(start_demo_raw.get("startup_self_check_mode", "live")),
        stdout_log_path=_resolve_repo_relative(
            root_path,
            str(start_demo_raw.get("stdout_log_path", "logs/control_center/managed_demo_runtime.log")),
        ),
    )
    start_real_command = LocalManagedCommand(
        executable=str(start_real_raw.get("executable", "powershell")),
        args=tuple(
            str(item)
            for item in start_real_raw.get(
                "args",
                ["-ExecutionPolicy", "Bypass", "-File", "scripts/run_live.ps1"],
            )
        ),
        working_dir=_resolve_repo_relative(root_path, str(start_real_raw.get("working_dir", "."))),
        mode_label=str(start_real_raw.get("mode_label", "REAL")),
        startup_self_check_mode=str(start_real_raw.get("startup_self_check_mode", "live")),
        stdout_log_path=_resolve_repo_relative(
            root_path,
            str(start_real_raw.get("stdout_log_path", "logs/control_center/managed_real_runtime.log")),
        ),
    )

    return LocalCommandCenterConfig(
        enabled=bool(raw.get("enabled", True)),
        auth_token_sha256=_resolve_token_hash(token_env),
        auth_required=bool(auth_raw.get("required", False)),
        allowed_requesters=tuple(str(item) for item in auth_raw.get("allowed_requesters", [])),
        allowed_channels=tuple(str(item) for item in auth_raw.get("allowed_channels", [])),
        approval_ttl_minutes=int(policy_raw.get("approval_ttl_minutes", 15)),
        sensitive_commands=sensitive_commands,
        state_dir=_resolve_repo_relative(root_path, str(state_raw.get("state_dir", "data/control_center"))),
        process_state_file=_resolve_repo_relative(
            root_path,
            str(state_raw.get("process_state_file", "data/control_center/process_state.json")),
        ),
        reconciliation_approval_log=_resolve_repo_relative(
            root_path,
            str(state_raw.get("reconciliation_approval_log", "data/control_center/reconciliation_approvals.jsonl")),
        ),
        command_audit_log=_resolve_repo_relative(
            root_path,
            str(audit_raw.get("command_audit_log", "logs/control_center/command_center_audit.jsonl")),
        ),
        export_dir=_resolve_repo_relative(
            root_path,
            str(audit_raw.get("export_dir", "data/control_center/exports")),
        ),
        default_baseline_file=_resolve_repo_relative(
            root_path,
            str(state_raw.get("default_baseline_file", "data/demo_validation/restart_baseline.json")),
        ),
        runtime_mode_state_file=_resolve_repo_relative(
            root_path,
            str(state_raw.get("runtime_mode_state_file", "data/control_center/runtime_mode_state.json")),
        ),
        autostart_state_file=_resolve_repo_relative(
            root_path,
            str(state_raw.get("autostart_state_file", "data/control_center/autostart_status.json")),
        ),
        recent_decisions_limit=int(policy_raw.get("recent_decisions_limit", 10)),
        export_limit=int(policy_raw.get("export_limit", 200)),
        default_runtime_mode=LocalRuntimeAccountMode(
            str(runtime_raw.get("default_mode", "DEMO")).upper()
        ),
        real_mode_unlock_file=_resolve_repo_relative(
            root_path,
            str(unlock_raw.get("unlock_file", "data/control_center/real_mode.unlock")),
        ),
        real_mode_unlock_env=str(unlock_raw.get("unlock_env", "LOCAL_CONTROL_REAL_MODE_UNLOCK")),
        start_paper_command=start_paper_command,
        start_demo_command=start_demo_command,
        start_real_command=start_real_command,
        workspace=str(deployment_raw.get("workspace", root_path.name)),
        repo_root=_resolve_repo_relative(root_path, str(deployment_raw.get("repo_root", "."))),
        local_only=bool(deployment_raw.get("local_only", True)),
        gateway_enabled=bool(connectivity_raw.get("gateway_enabled", False)),
        gateway_heartbeat_file=_resolve_repo_relative(
            root_path,
            str(connectivity_raw.get("heartbeat_file", "data/control_center/gateway_heartbeat.json")),
        ),
        heartbeat_stale_after_seconds=int(connectivity_raw.get("heartbeat_stale_after_seconds", 120)),
        degraded_mode=str(connectivity_raw.get("degraded_mode", "LOCAL_RUNTIME_ONLY")),
    )


def default_local_control_config_path(root_path: Path) -> Path:
    """Return the expected local control config path for the repo."""

    return (root_path / "config" / "control-center.yaml").resolve()


def probe_local_control_plane(
    config_path: str | Path,
    *,
    root_path: Path,
    enabled: bool = True,
) -> LocalControlPlaneStatus:
    """Probe whether the local control plane is configured and available."""

    resolved_config_path = Path(config_path).resolve()
    repo_root = root_path.resolve()
    default_status = LocalControlPlaneStatus(
        enabled=enabled,
        config_loaded=False,
        available=False,
        workspace=repo_root.name,
        repo_root=repo_root,
        local_only=True,
        auth_token_configured=False,
        auth_required=False,
        gateway_enabled=False,
        allowed_channels=(),
        degraded_mode="LOCAL_RUNTIME_ONLY",
        config_path=resolved_config_path,
        heartbeat_file=None,
        reason_codes=("LOCAL_CONTROL_DISABLED",) if not enabled else ("LOCAL_CONTROL_NOT_PROBED",),
    )
    if not enabled:
        return default_status
    if not resolved_config_path.exists():
        return LocalControlPlaneStatus(
            enabled=True,
            config_loaded=False,
            available=False,
            workspace=repo_root.name,
            repo_root=repo_root,
            local_only=True,
            auth_token_configured=False,
            auth_required=False,
            gateway_enabled=False,
            allowed_channels=(),
            degraded_mode="LOCAL_RUNTIME_ONLY",
            config_path=resolved_config_path,
            heartbeat_file=None,
            reason_codes=("LOCAL_CONTROL_CONFIG_MISSING",),
        )

    try:
        config = load_local_command_center_config(resolved_config_path, root_path=repo_root)
    except Exception as exc:
        return LocalControlPlaneStatus(
            enabled=True,
            config_loaded=False,
            available=False,
            workspace=repo_root.name,
            repo_root=repo_root,
            local_only=True,
            auth_token_configured=False,
            auth_required=False,
            gateway_enabled=False,
            allowed_channels=(),
            degraded_mode="LOCAL_RUNTIME_ONLY",
            config_path=resolved_config_path,
            heartbeat_file=None,
            reason_codes=("LOCAL_CONTROL_CONFIG_INVALID", type(exc).__name__),
        )

    reason_codes: list[str] = []
    available = True
    if config.workspace.strip() != repo_root.name:
        available = False
        reason_codes.append("LOCAL_CONTROL_WORKSPACE_MISMATCH")
    if config.repo_root.resolve() != repo_root:
        available = False
        reason_codes.append("LOCAL_CONTROL_REPO_ROOT_MISMATCH")
    if not config.local_only:
        available = False
        reason_codes.append("LOCAL_CONTROL_LOCAL_ONLY_REQUIRED")
    if config.auth_required and not config.auth_token_sha256:
        available = False
        reason_codes.append("LOCAL_CONTROL_AUTH_TOKEN_NOT_CONFIGURED")

    heartbeat_file = config.gateway_heartbeat_file
    gateway_seen_at = None
    heartbeat_age_seconds = None
    if config.gateway_enabled and not heartbeat_file.exists():
        available = False
        reason_codes.append("LOCAL_CONTROL_GATEWAY_HEARTBEAT_MISSING")
    elif config.gateway_enabled:
        try:
            heartbeat_payload = json.loads(heartbeat_file.read_text(encoding="utf-8"))
            updated_raw = heartbeat_payload["updatedAt"]
            gateway_seen_at = ensure_utc(datetime.fromisoformat(str(updated_raw).replace("Z", "+00:00")))
            heartbeat_age_seconds = max(0.0, (utc_now() - gateway_seen_at).total_seconds())
            if heartbeat_payload.get("workspace") not in {None, "", config.workspace}:
                available = False
                reason_codes.append("LOCAL_CONTROL_GATEWAY_WORKSPACE_MISMATCH")
            repo_root_value = heartbeat_payload.get("repoRoot")
            if repo_root_value is not None and Path(str(repo_root_value)).resolve() != repo_root:
                available = False
                reason_codes.append("LOCAL_CONTROL_GATEWAY_REPO_ROOT_MISMATCH")
            if heartbeat_age_seconds > float(config.heartbeat_stale_after_seconds):
                available = False
                reason_codes.append("LOCAL_CONTROL_GATEWAY_HEARTBEAT_STALE")
        except Exception as exc:
            available = False
            reason_codes.append("LOCAL_CONTROL_GATEWAY_HEARTBEAT_INVALID")
            reason_codes.append(type(exc).__name__)

    if available and not reason_codes:
        reason_codes.append(
            "LOCAL_CONTROL_GATEWAY_READY" if config.gateway_enabled else "LOCAL_CONTROL_STANDALONE_READY"
        )

    return LocalControlPlaneStatus(
        enabled=True,
        config_loaded=True,
        available=available,
        workspace=config.workspace,
        repo_root=config.repo_root.resolve(),
        local_only=config.local_only,
        auth_token_configured=bool(config.auth_token_sha256),
        auth_required=config.auth_required,
        gateway_enabled=config.gateway_enabled,
        allowed_channels=config.allowed_channels,
        degraded_mode=config.degraded_mode,
        config_path=resolved_config_path,
        heartbeat_file=heartbeat_file,
        heartbeat_age_seconds=heartbeat_age_seconds,
        gateway_seen_at=gateway_seen_at,
        reason_codes=tuple(reason_codes),
    )


__all__ = [
    "default_local_control_config_path",
    "load_local_command_center_config",
    "probe_local_control_plane",
]
