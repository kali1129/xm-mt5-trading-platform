from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from common.clock import utc_now
from control.local_command_models import (
    LocalAllowedCommandClass,
    LocalCommandApproval,
    LocalCommandCenterConfig,
    LocalCommandName,
    LocalCommandRequest,
    LocalForbiddenCommandClass,
    LocalManagedCommand,
    LocalRuntimeAccountMode,
)
from control.local_policy_guard import LocalPolicyGuard
from monitoring.audit_logger import AuditLogger


def _build_config(tmp_path: Path, *, token: str = "secret-token") -> LocalCommandCenterConfig:
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return LocalCommandCenterConfig(
        enabled=True,
        auth_token_sha256=token_hash,
        auth_required=True,
        allowed_requesters=("ops-supervisor",),
        allowed_channels=("local-gateway",),
        approval_ttl_minutes=15,
        sensitive_commands=(
            LocalCommandName.START_DEMO,
            LocalCommandName.STOP,
            LocalCommandName.PAUSE,
            LocalCommandName.RESUME,
            LocalCommandName.SET_MODE_PAPER,
            LocalCommandName.SET_MODE_DEMO,
            LocalCommandName.SET_MODE_REAL,
            LocalCommandName.APPROVE_RECONCILE,
            LocalCommandName.EXPORT_AUDIT,
        ),
        state_dir=tmp_path / "control",
        process_state_file=tmp_path / "control" / "process_state.json",
        reconciliation_approval_log=tmp_path / "control" / "reconciliation_approvals.jsonl",
        command_audit_log=tmp_path / "logs" / "control_center" / "command_center_audit.jsonl",
        export_dir=tmp_path / "control" / "exports",
        default_baseline_file=tmp_path / "control" / "baseline.json",
        runtime_mode_state_file=tmp_path / "control" / "runtime_mode_state.json",
        recent_decisions_limit=10,
        export_limit=50,
        default_runtime_mode=LocalRuntimeAccountMode.DEMO,
        real_mode_unlock_file=tmp_path / "control" / "real_mode.unlock",
        real_mode_unlock_env="LOCAL_CONTROL_REAL_MODE_UNLOCK",
        start_paper_command=LocalManagedCommand(
            executable="powershell",
            args=("-ExecutionPolicy", "Bypass", "-File", "scripts/run_paper.ps1"),
            working_dir=tmp_path,
            mode_label="PAPER",
            startup_self_check_mode="paper",
            stdout_log_path=tmp_path / "logs" / "control_center" / "managed_paper_runtime.log",
        ),
        start_demo_command=LocalManagedCommand(
            executable="powershell",
            args=("-ExecutionPolicy", "Bypass", "-File", "scripts/run_live.ps1"),
            working_dir=tmp_path,
            mode_label="DEMO",
            startup_self_check_mode="demo",
            stdout_log_path=tmp_path / "logs" / "control_center" / "managed_demo_runtime.log",
        ),
        start_real_command=LocalManagedCommand(
            executable="powershell",
            args=("-ExecutionPolicy", "Bypass", "-File", "scripts/run_live.ps1"),
            working_dir=tmp_path,
            mode_label="REAL",
            startup_self_check_mode="live",
            stdout_log_path=tmp_path / "logs" / "control_center" / "managed_real_runtime.log",
        ),
        workspace=tmp_path.name,
        repo_root=tmp_path,
        local_only=True,
    )


def _request(
    command_text: str,
    *,
    token: str = "secret-token",
    requested_by: str = "ops-supervisor",
    source_channel: str = "local-gateway",
    correlation_id: str = "corr-policy-001",
    approval: LocalCommandApproval | None = None,
) -> LocalCommandRequest:
    return LocalCommandRequest(
        command_text=command_text,
        requested_by=requested_by,
        source_channel=source_channel,
        correlation_id=correlation_id,
        requested_at=datetime(2026, 4, 3, 21, 0, tzinfo=UTC),
        auth_token=token,
        approval=approval,
    )


def _approval(*, ttl_minutes: int = 15) -> LocalCommandApproval:
    approved_at = utc_now() - timedelta(minutes=1)
    return LocalCommandApproval(
        approved=True,
        approved_by="ops-supervisor",
        approval_reason="bounded supervised demo action",
        approved_at=approved_at,
        expires_at=approved_at + timedelta(minutes=ttl_minutes),
    )


def test_policy_allows_status_as_read_status(tmp_path: Path) -> None:
    guard = LocalPolicyGuard(_build_config(tmp_path))

    decision = guard.evaluate(_request("/status"))

    assert decision.allowed is True
    assert decision.allowed_command_class == LocalAllowedCommandClass.READ_STATUS
    assert decision.reason_codes == ("POLICY_ACCEPTED",)


def test_policy_allows_validate_demo_as_validate_system(tmp_path: Path) -> None:
    guard = LocalPolicyGuard(_build_config(tmp_path))

    decision = guard.evaluate(_request("/validate-demo", correlation_id="corr-policy-validate"))

    assert decision.allowed is True
    assert decision.allowed_command_class == LocalAllowedCommandClass.VALIDATE_SYSTEM
    assert decision.requires_approval is False


def test_policy_requires_approval_for_pause_resume_service(tmp_path: Path) -> None:
    guard = LocalPolicyGuard(_build_config(tmp_path))

    decision = guard.evaluate(_request("/pause", correlation_id="corr-policy-pause"))

    assert decision.allowed is False
    assert decision.allowed_command_class == LocalAllowedCommandClass.PAUSE_RESUME_SERVICE
    assert decision.reason_codes == ("APPROVAL_REQUIRED",)


def test_policy_accepts_pause_with_valid_approval(tmp_path: Path) -> None:
    guard = LocalPolicyGuard(_build_config(tmp_path))

    decision = guard.evaluate(
        _request("/pause", correlation_id="corr-policy-pause-ok", approval=_approval())
    )

    assert decision.allowed is True
    assert decision.allowed_command_class == LocalAllowedCommandClass.PAUSE_RESUME_SERVICE
    assert decision.requires_approval is True


def test_policy_rejects_approval_window_exceeding_policy(tmp_path: Path) -> None:
    guard = LocalPolicyGuard(_build_config(tmp_path))
    approved_at = utc_now() - timedelta(minutes=1)
    invalid_approval = LocalCommandApproval(
        approved=True,
        approved_by="ops-supervisor",
        approval_reason="oversized approval window",
        approved_at=approved_at,
        expires_at=approved_at + timedelta(minutes=60),
    )

    decision = guard.evaluate(
        _request("/start-demo", correlation_id="corr-policy-start-ttl", approval=invalid_approval)
    )

    assert decision.allowed is False
    assert decision.reason_codes == ("APPROVAL_WINDOW_EXCEEDS_POLICY",)


def test_policy_accepts_bounded_operational_action_with_approval(tmp_path: Path) -> None:
    guard = LocalPolicyGuard(_build_config(tmp_path))

    decision = guard.evaluate(
        _request("/start-demo", correlation_id="corr-policy-start-ok", approval=_approval())
    )

    assert decision.allowed is True


def test_policy_requires_approval_for_runtime_mode_switch(tmp_path: Path) -> None:
    guard = LocalPolicyGuard(_build_config(tmp_path))

    decision = guard.evaluate(_request("/set-mode-paper", correlation_id="corr-policy-mode-paper"))

    assert decision.allowed is False
    assert decision.allowed_command_class == LocalAllowedCommandClass.APPROVE_BOUNDED_OPERATIONAL_ACTION
    assert decision.reason_codes == ("APPROVAL_REQUIRED",)
    assert (
        decision.allowed_command_class
        == LocalAllowedCommandClass.APPROVE_BOUNDED_OPERATIONAL_ACTION
    )


def test_policy_rejects_direct_trade_placement(tmp_path: Path) -> None:
    guard = LocalPolicyGuard(_build_config(tmp_path))

    decision = guard.evaluate(_request("/buy EURUSD 1.0", correlation_id="corr-policy-buy"))

    assert decision.allowed is False
    assert decision.forbidden_command_class == LocalForbiddenCommandClass.DIRECT_TRADE_PLACEMENT
    assert "PROHIBITED_DIRECT_TRADE_PLACEMENT" in decision.reason_codes


def test_policy_rejects_unbounded_risk_override(tmp_path: Path) -> None:
    guard = LocalPolicyGuard(_build_config(tmp_path))

    decision = guard.evaluate(
        _request("/override_risk max_risk=0.50", correlation_id="corr-policy-risk")
    )

    assert decision.allowed is False
    assert decision.forbidden_command_class == LocalForbiddenCommandClass.RISK_OVERRIDE_UNBOUNDED
    assert "PROHIBITED_RISK_OVERRIDE_UNBOUNDED" in decision.reason_codes


def test_policy_rejects_arbitrary_shell_execution(tmp_path: Path) -> None:
    guard = LocalPolicyGuard(_build_config(tmp_path))

    decision = guard.evaluate(_request("/status && whoami", correlation_id="corr-policy-shell"))

    assert decision.allowed is False
    assert decision.forbidden_command_class == LocalForbiddenCommandClass.ARBITRARY_SHELL_EXECUTION
    assert decision.reason_codes == ("PROHIBITED_ARBITRARY_SHELL_EXECUTION",)


def test_policy_rejects_credential_access(tmp_path: Path) -> None:
    guard = LocalPolicyGuard(_build_config(tmp_path))

    decision = guard.evaluate(_request("/read token", correlation_id="corr-policy-token"))

    assert decision.allowed is False
    assert decision.forbidden_command_class == LocalForbiddenCommandClass.CREDENTIAL_ACCESS
    assert decision.reason_codes == ("PROHIBITED_CREDENTIAL_ACCESS",)


def test_policy_rejects_secret_export(tmp_path: Path) -> None:
    guard = LocalPolicyGuard(_build_config(tmp_path))

    decision = guard.evaluate(_request("/export-secrets", correlation_id="corr-policy-secrets"))

    assert decision.allowed is False
    assert decision.forbidden_command_class == LocalForbiddenCommandClass.SECRET_EXPORT
    assert decision.reason_codes == ("PROHIBITED_SECRET_EXPORT",)


def test_policy_rejects_direct_broker_mutation(tmp_path: Path) -> None:
    guard = LocalPolicyGuard(_build_config(tmp_path))

    decision = guard.evaluate(_request("/close-order 9001", correlation_id="corr-policy-close"))

    assert decision.allowed is False
    assert (
        decision.forbidden_command_class
        == LocalForbiddenCommandClass.DIRECT_BROKER_MUTATION_OUTSIDE_EXECUTION_SERVICE
    )
    assert decision.reason_codes == ("PROHIBITED_DIRECT_BROKER_MUTATION",)


def test_policy_rejects_disallowed_operator_identity(tmp_path: Path) -> None:
    guard = LocalPolicyGuard(_build_config(tmp_path))

    decision = guard.evaluate(
        _request(
            "/status",
            requested_by="unknown-operator",
            correlation_id="corr-policy-requester",
        )
    )

    assert decision.allowed is False
    assert decision.reason_codes == ("REQUESTER_NOT_ALLOWED",)


def test_policy_audits_allowed_and_denied_decisions(tmp_path: Path) -> None:
    config = _build_config(tmp_path)
    audit_logger = AuditLogger(config.command_audit_log)
    guard = LocalPolicyGuard(config, audit_logger=audit_logger)

    guard.evaluate(_request("/status", correlation_id="corr-policy-audit-ok"))
    guard.evaluate(_request("/buy EURUSD", correlation_id="corr-policy-audit-blocked"))

    records = audit_logger.iter_records()

    assert len(records) == 2
    assert {record["event_type"] for record in records} == {"control_center_policy_decision"}
    assert {record["severity"] for record in records} == {"INFO", "WARNING"}
    serialized = config.command_audit_log.read_text(encoding="utf-8")
    assert "secret-token" not in serialized
    assert "***redacted***" in serialized


def test_policy_allows_standalone_mode_without_auth_token_when_not_required(tmp_path: Path) -> None:
    config = replace(_build_config(tmp_path), auth_required=False, auth_token_sha256="")
    guard = LocalPolicyGuard(config)

    request = LocalCommandRequest(
        command_text="/status",
        requested_by="ops-supervisor",
        source_channel="local-gateway",
        correlation_id="corr-policy-no-auth",
        requested_at=datetime(2026, 4, 3, 21, 0, tzinfo=UTC),
        auth_token=None,
    )
    decision = guard.evaluate(request)

    assert decision.allowed is True
    assert decision.reason_codes == ("POLICY_ACCEPTED",)
