"""Legacy bounded command execution for the removed OpenClaw runtime path."""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import subprocess
from typing import Any

from common.clock import utc_now
from common.jsonl import append_jsonl
from execution.bridge import MT5FileBridge
from execution.reconciliation import BridgeReconciliationStore
from integrations.openclaw_command_models import (
    OpenClawCommandCenterConfig,
    OpenClawCommandName,
    OpenClawCommandRequest,
    OpenClawCommandResponse,
    OpenClawCommandStatus,
    OpenClawManagedCommand,
    OpenClawManagedProcessState,
    OpenClawManagedProcessStatus,
    OpenClawParsedCommand,
)
from monitoring.audit_logger import AuditLogger
from monitoring.control_center_views import ControlCenterViewBuilder
from settings.loader import load_settings
from settings.models import AppSettings
from settings.startup_self_check import run_startup_self_check


SettingsLoader = Callable[[str], AppSettings]
ProcessLauncher = Callable[[OpenClawManagedCommand], int]
ProcessProbe = Callable[[int], bool]
ProcessTerminator = Callable[[int], bool]


class OpenClawCommandRouter:
    """Routes authenticated, policy-approved commands to bounded local actions."""

    def __init__(
        self,
        settings: AppSettings,
        config: OpenClawCommandCenterConfig,
        views: ControlCenterViewBuilder,
        *,
        runtime_audit_logger: AuditLogger,
        settings_loader: SettingsLoader | None = None,
        process_launcher: ProcessLauncher | None = None,
        process_probe: ProcessProbe | None = None,
        process_terminator: ProcessTerminator | None = None,
    ) -> None:
        self.settings = settings
        self.config = config
        self.views = views
        self.runtime_audit_logger = runtime_audit_logger
        self.settings_loader = settings_loader or self._default_settings_loader
        self.process_launcher = process_launcher or self._default_process_launcher
        self.process_probe = process_probe or self._default_process_probe
        self.process_terminator = process_terminator or self._default_process_terminator
        self.bridge = MT5FileBridge(
            inbound_dir=settings.execution.bridge_inbound_dir,
            outbound_dir=settings.execution.bridge_outbound_dir,
        )

    def execute(
        self,
        request: OpenClawCommandRequest,
        parsed_command: OpenClawParsedCommand,
    ) -> OpenClawCommandResponse:
        handlers: dict[OpenClawCommandName, Callable[[OpenClawCommandRequest, OpenClawParsedCommand], OpenClawCommandResponse]] = {
            OpenClawCommandName.STATUS: self._handle_status,
            OpenClawCommandName.HEALTH: self._handle_health,
            OpenClawCommandName.START_DEMO: self._handle_start_demo,
            OpenClawCommandName.STOP: self._handle_stop,
            OpenClawCommandName.PAUSE: self._handle_pause,
            OpenClawCommandName.RESUME: self._handle_resume,
            OpenClawCommandName.VALIDATE_DEMO: self._handle_validate_demo,
            OpenClawCommandName.SHOW_WATERMARKS: self._handle_show_watermarks,
            OpenClawCommandName.SHOW_RECENT_DECISIONS: self._handle_show_recent_decisions,
            OpenClawCommandName.SHOW_FAILOVER_STATE: self._handle_show_failover_state,
            OpenClawCommandName.SHOW_NEWS_GATE: self._handle_show_news_gate,
            OpenClawCommandName.SHOW_RECONCILIATION: self._handle_show_reconciliation,
            OpenClawCommandName.APPROVE_RECONCILE: self._handle_approve_reconcile,
            OpenClawCommandName.EXPORT_AUDIT: self._handle_export_audit,
        }
        return handlers[parsed_command.name](request, parsed_command)

    def _handle_status(
        self,
        request: OpenClawCommandRequest,
        parsed_command: OpenClawParsedCommand,
    ) -> OpenClawCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=OpenClawCommandStatus.COMPLETED,
            action_taken="READ_STATUS",
            message="Status snapshot generated.",
            payload=self.views.build_status_view(),
        )

    def _handle_health(
        self,
        request: OpenClawCommandRequest,
        parsed_command: OpenClawParsedCommand,
    ) -> OpenClawCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=OpenClawCommandStatus.COMPLETED,
            action_taken="READ_HEALTH",
            message="Health snapshot generated.",
            payload=self.views.build_health_view(),
        )

    def _handle_start_demo(
        self,
        request: OpenClawCommandRequest,
        parsed_command: OpenClawParsedCommand,
    ) -> OpenClawCommandResponse:
        existing = self._normalized_process_state()
        if existing is not None and existing.status in {
            OpenClawManagedProcessStatus.RUNNING,
            OpenClawManagedProcessStatus.PAUSED,
        }:
            return self._response(
                request,
                parsed_command,
                status=OpenClawCommandStatus.NOOP,
                action_taken="START_DEMO_SKIPPED_ALREADY_RUNNING",
                message="Managed demo process is already running.",
                reason_codes=("PROCESS_ALREADY_RUNNING",),
                payload={"process_state": existing.to_dict()},
            )

        runtime_settings = self.settings_loader(self.config.start_demo_command.startup_self_check_mode)
        startup = run_startup_self_check(
            runtime_settings,
            news_config_path=runtime_settings.root_path / "config" / "news.yaml",
            failover_policy_path=runtime_settings.integrations.failover_policy_file,
            write_audit=False,
        )
        if startup.has_errors:
            return self._response(
                request,
                parsed_command,
                status=OpenClawCommandStatus.REJECTED,
                action_taken="START_DEMO_BLOCKED_STARTUP_CHECK",
                message="Demo start blocked because startup self-check reported errors.",
                reason_codes=("STARTUP_SELF_CHECK_FAILED",),
                payload={"startup_self_check": startup.to_dict()},
            )

        pid = self.process_launcher(self.config.start_demo_command)
        state = OpenClawManagedProcessState(
            status=OpenClawManagedProcessStatus.RUNNING,
            pid=pid,
            mode_label=self.config.start_demo_command.mode_label,
            command_line=(
                self.config.start_demo_command.executable,
                *self.config.start_demo_command.args,
            ),
            started_at=utc_now(),
            updated_at=utc_now(),
            requested_by=request.requested_by,
            correlation_id=request.correlation_id,
            last_action="START_DEMO",
        )
        self._save_process_state(state)
        self.runtime_audit_logger.record(
            event_type="control_center_runtime_command",
            trace_id=request.correlation_id,
            correlation_id=request.correlation_id,
            payload={"command": parsed_command.to_dict(), "process_state": state.to_dict()},
            summary="OpenClaw started the supervised demo runtime.",
        )
        return self._response(
            request,
            parsed_command,
            status=OpenClawCommandStatus.STARTED,
            action_taken="STARTED_DEMO_SERVICE",
            message="Supervised demo runtime started.",
            reason_codes=("STARTUP_SELF_CHECK_WARNINGS",) if startup.has_warnings else (),
            payload={
                "pid": pid,
                "stdout_log_path": str(self.config.start_demo_command.stdout_log_path),
                "managed_command": self.config.start_demo_command.to_dict(),
                "startup_self_check": startup.to_dict(),
                "process_state": state.to_dict(),
                "kill_switch_engaged": self.settings.risk.kill_switch_file.exists(),
            },
        )

    def _handle_stop(
        self,
        request: OpenClawCommandRequest,
        parsed_command: OpenClawParsedCommand,
    ) -> OpenClawCommandResponse:
        note = self._operator_note("STOP", request)
        self._write_kill_switch(note)
        self.bridge.write_control_flags(
            allow_new_entries=False,
            close_only=True,
            kill_switch=True,
            operator_note=note,
        )

        existing = self._normalized_process_state()
        stopped = False
        if existing is not None and existing.pid is not None and self.process_probe(existing.pid):
            stopped = self.process_terminator(existing.pid)

        state = OpenClawManagedProcessState(
            status=OpenClawManagedProcessStatus.STOPPED,
            pid=None,
            mode_label=self.config.start_demo_command.mode_label,
            command_line=(self.config.start_demo_command.executable, *self.config.start_demo_command.args),
            started_at=existing.started_at if existing is not None else None,
            updated_at=utc_now(),
            requested_by=request.requested_by,
            correlation_id=request.correlation_id,
            last_action="STOP",
            last_error=None if stopped or existing is None else "Process not found during stop request.",
        )
        self._save_process_state(state)
        self.runtime_audit_logger.record_manual_override(
            trace_id=request.correlation_id,
            override_name="OPENCLAW_STOP",
            operator=request.requested_by,
            payload={
                "source_channel": request.source_channel,
                "correlation_id": request.correlation_id,
                "stopped_process": stopped,
            },
        )
        return self._response(
            request,
            parsed_command,
            status=OpenClawCommandStatus.STOPPED if stopped else OpenClawCommandStatus.NOOP,
            action_taken="STOPPED_MANAGED_PROCESS" if stopped else "STOP_REQUEST_APPLIED_NO_PROCESS",
            message="Stop request applied. Kill switch engaged and new entries blocked.",
            reason_codes=() if stopped else ("PROCESS_NOT_RUNNING",),
            payload={"process_state": state.to_dict(), "kill_switch_file": str(self.settings.risk.kill_switch_file)},
        )

    def _handle_pause(
        self,
        request: OpenClawCommandRequest,
        parsed_command: OpenClawParsedCommand,
    ) -> OpenClawCommandResponse:
        note = self._operator_note("PAUSE", request)
        self._write_kill_switch(note)
        self.bridge.write_control_flags(
            allow_new_entries=False,
            close_only=False,
            kill_switch=True,
            operator_note=note,
        )
        existing = self._normalized_process_state()
        state = OpenClawManagedProcessState(
            status=OpenClawManagedProcessStatus.PAUSED,
            pid=existing.pid if existing is not None else None,
            mode_label=self.config.start_demo_command.mode_label,
            command_line=(
                existing.command_line
                if existing is not None
                else (self.config.start_demo_command.executable, *self.config.start_demo_command.args)
            ),
            started_at=existing.started_at if existing is not None else None,
            updated_at=utc_now(),
            requested_by=request.requested_by,
            correlation_id=request.correlation_id,
            last_action="PAUSE",
        )
        self._save_process_state(state)
        self.runtime_audit_logger.record_manual_override(
            trace_id=request.correlation_id,
            override_name="OPENCLAW_PAUSE",
            operator=request.requested_by,
            payload={"source_channel": request.source_channel, "correlation_id": request.correlation_id},
        )
        return self._response(
            request,
            parsed_command,
            status=OpenClawCommandStatus.PAUSED,
            action_taken="PAUSED_NEW_ENTRIES",
            message="Pause applied. Kill switch engaged and new entries blocked.",
            payload={"process_state": state.to_dict(), "kill_switch_file": str(self.settings.risk.kill_switch_file)},
        )

    def _handle_resume(
        self,
        request: OpenClawCommandRequest,
        parsed_command: OpenClawParsedCommand,
    ) -> OpenClawCommandResponse:
        if self.settings.risk.kill_switch_file.exists():
            self.settings.risk.kill_switch_file.unlink(missing_ok=True)
        note = self._operator_note("RESUME", request)
        self.bridge.write_control_flags(
            allow_new_entries=True,
            close_only=False,
            kill_switch=False,
            operator_note=note,
        )
        existing = self._normalized_process_state()
        current_status = (
            OpenClawManagedProcessStatus.RUNNING
            if existing is not None and existing.pid is not None and self.process_probe(existing.pid)
            else OpenClawManagedProcessStatus.STOPPED
        )
        state = OpenClawManagedProcessState(
            status=current_status,
            pid=existing.pid if current_status == OpenClawManagedProcessStatus.RUNNING else None,
            mode_label=self.config.start_demo_command.mode_label,
            command_line=(
                existing.command_line
                if existing is not None
                else (self.config.start_demo_command.executable, *self.config.start_demo_command.args)
            ),
            started_at=existing.started_at if existing is not None else None,
            updated_at=utc_now(),
            requested_by=request.requested_by,
            correlation_id=request.correlation_id,
            last_action="RESUME",
        )
        self._save_process_state(state)
        self.runtime_audit_logger.record_manual_override(
            trace_id=request.correlation_id,
            override_name="OPENCLAW_RESUME",
            operator=request.requested_by,
            payload={"source_channel": request.source_channel, "correlation_id": request.correlation_id},
        )
        return self._response(
            request,
            parsed_command,
            status=OpenClawCommandStatus.RESUMED,
            action_taken="RESUMED_RUNTIME_CONTROLS",
            message="Resume applied. Kill switch cleared and control flags reset.",
            payload={"process_state": state.to_dict(), "kill_switch_file": str(self.settings.risk.kill_switch_file)},
        )

    def _handle_validate_demo(
        self,
        request: OpenClawCommandRequest,
        parsed_command: OpenClawParsedCommand,
    ) -> OpenClawCommandResponse:
        from monitoring.demo_validation import DemoValidationBaseline, validate_supervised_demo

        baseline = None
        if self.config.default_baseline_file.exists():
            baseline = DemoValidationBaseline.load(self.config.default_baseline_file)
        report = validate_supervised_demo(self.settings, baseline=baseline)
        return self._response(
            request,
            parsed_command,
            status=OpenClawCommandStatus.COMPLETED,
            action_taken="VALIDATED_DEMO_OPERATION",
            message="Supervised demo validation completed.",
            reason_codes=("VALIDATION_WARNINGS_PRESENT",) if report.has_warnings else (),
            payload=report.to_dict(),
        )

    def _handle_show_watermarks(
        self,
        request: OpenClawCommandRequest,
        parsed_command: OpenClawParsedCommand,
    ) -> OpenClawCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=OpenClawCommandStatus.COMPLETED,
            action_taken="SHOW_WATERMARKS",
            message="Runtime watermarks loaded.",
            payload=self.views.build_watermarks_view(),
        )

    def _handle_show_recent_decisions(
        self,
        request: OpenClawCommandRequest,
        parsed_command: OpenClawParsedCommand,
    ) -> OpenClawCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=OpenClawCommandStatus.COMPLETED,
            action_taken="SHOW_RECENT_DECISIONS",
            message="Recent decision records loaded.",
            payload=self.views.build_recent_decisions_view(),
        )

    def _handle_show_failover_state(
        self,
        request: OpenClawCommandRequest,
        parsed_command: OpenClawParsedCommand,
    ) -> OpenClawCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=OpenClawCommandStatus.COMPLETED,
            action_taken="SHOW_FAILOVER_STATE",
            message="Failover state loaded.",
            payload=self.views.build_failover_state_view(),
        )

    def _handle_show_news_gate(
        self,
        request: OpenClawCommandRequest,
        parsed_command: OpenClawParsedCommand,
    ) -> OpenClawCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=OpenClawCommandStatus.COMPLETED,
            action_taken="SHOW_NEWS_GATE",
            message="News-gate records loaded.",
            payload=self.views.build_news_gate_view(),
        )

    def _handle_show_reconciliation(
        self,
        request: OpenClawCommandRequest,
        parsed_command: OpenClawParsedCommand,
    ) -> OpenClawCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=OpenClawCommandStatus.COMPLETED,
            action_taken="SHOW_RECONCILIATION",
            message="Reconciliation view loaded.",
            payload=self.views.build_reconciliation_view(),
        )

    def _handle_approve_reconcile(
        self,
        request: OpenClawCommandRequest,
        parsed_command: OpenClawParsedCommand,
    ) -> OpenClawCommandResponse:
        decision_id = parsed_command.args[0]
        store = BridgeReconciliationStore(self.settings.monitoring.audit_db_path)
        try:
            bridge_decision = store.get_bridge_decision(decision_id)
            reconciliation = store.get_latest_reconciliation_result(decision_id)
            execution_outcome = store.get_execution_outcome(decision_id)
        finally:
            store.close()
        if bridge_decision is None and reconciliation is None and execution_outcome is None:
            return self._response(
                request,
                parsed_command,
                status=OpenClawCommandStatus.REJECTED,
                action_taken="RECONCILIATION_APPROVAL_REJECTED",
                message="Decision ID is unknown to reconciliation storage.",
                reason_codes=("UNKNOWN_DECISION_ID",),
                payload={"decision_id": decision_id},
            )

        approval_payload = {
            "decision_id": decision_id,
            "requested_by": request.requested_by,
            "source_channel": request.source_channel,
            "correlation_id": request.correlation_id,
            "approved_at": utc_now().isoformat(),
            "existing_reconciliation": reconciliation,
            "execution_outcome": execution_outcome,
        }
        append_jsonl(self.config.reconciliation_approval_log, approval_payload)
        self.runtime_audit_logger.record_manual_override(
            trace_id=request.correlation_id,
            override_name="OPENCLAW_RECONCILIATION_APPROVED",
            operator=request.requested_by,
            payload=approval_payload,
        )
        return self._response(
            request,
            parsed_command,
            status=OpenClawCommandStatus.COMPLETED,
            action_taken="RECORDED_RECONCILIATION_APPROVAL",
            message="Reconciliation approval recorded for operator follow-up.",
            payload=approval_payload,
        )

    def _handle_export_audit(
        self,
        request: OpenClawCommandRequest,
        parsed_command: OpenClawParsedCommand,
    ) -> OpenClawCommandResponse:
        path, payload = self.views.export_audit_bundle()
        self.runtime_audit_logger.record(
            event_type="control_center_export",
            trace_id=request.correlation_id,
            correlation_id=request.correlation_id,
            payload={"export_path": str(path), "requested_by": request.requested_by},
            summary="OpenClaw exported an audit bundle.",
        )
        return self._response(
            request,
            parsed_command,
            status=OpenClawCommandStatus.EXPORTED,
            action_taken="EXPORTED_AUDIT_BUNDLE",
            message="Audit bundle exported.",
            payload={"export_path": str(path), "bundle": payload},
        )

    def _response(
        self,
        request: OpenClawCommandRequest,
        parsed_command: OpenClawParsedCommand,
        *,
        status: OpenClawCommandStatus,
        action_taken: str,
        message: str,
        reason_codes: tuple[str, ...] = (),
        payload: dict[str, Any] | None = None,
    ) -> OpenClawCommandResponse:
        return OpenClawCommandResponse(
            command=parsed_command.name.value,
            correlation_id=request.correlation_id,
            requested_by=request.requested_by,
            source_channel=request.source_channel,
            timestamp=utc_now(),
            allowed=status != OpenClawCommandStatus.REJECTED,
            status=status,
            action_taken=action_taken,
            message=message,
            reason_codes=reason_codes,
            payload=payload or {},
        )

    def _normalized_process_state(self) -> OpenClawManagedProcessState | None:
        state = self.views.load_process_state()
        if state is None:
            return None
        if state.pid is None or state.status == OpenClawManagedProcessStatus.STOPPED:
            return state
        if self.process_probe(state.pid):
            return state
        normalized = OpenClawManagedProcessState(
            status=OpenClawManagedProcessStatus.STOPPED,
            pid=None,
            mode_label=state.mode_label,
            command_line=state.command_line,
            started_at=state.started_at,
            updated_at=utc_now(),
            requested_by=state.requested_by,
            correlation_id=state.correlation_id,
            last_action=state.last_action,
            last_error="Managed process PID is no longer running.",
        )
        self._save_process_state(normalized)
        return normalized

    def _save_process_state(self, state: OpenClawManagedProcessState) -> None:
        self.config.process_state_file.parent.mkdir(parents=True, exist_ok=True)
        self.config.process_state_file.write_text(
            json.dumps(state.to_dict(), indent=2, sort_keys=True),
            encoding="utf-8",
        )

    def _write_kill_switch(self, note: str) -> None:
        self.settings.risk.kill_switch_file.parent.mkdir(parents=True, exist_ok=True)
        self.settings.risk.kill_switch_file.write_text(note, encoding="utf-8")

    def _operator_note(self, action: str, request: OpenClawCommandRequest) -> str:
        return (
            f"action={action};requested_by={request.requested_by};"
            f"source_channel={request.source_channel};correlation_id={request.correlation_id}"
        )

    def _default_settings_loader(self, mode: str) -> AppSettings:
        return load_settings(
            mode=mode,
            config_dir=self.settings.root_path / "config",
            env_file=self.settings.root_path / ".env",
        )

    def _default_process_launcher(self, command: OpenClawManagedCommand) -> int:
        command.stdout_log_path.parent.mkdir(parents=True, exist_ok=True)
        with command.stdout_log_path.open("ab") as output_handle:
            creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            process = subprocess.Popen(
                [command.executable, *command.args],
                cwd=command.working_dir,
                stdout=output_handle,
                stderr=output_handle,
                creationflags=creationflags,
            )
        return int(process.pid)

    def _default_process_probe(self, pid: int) -> bool:
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            check=False,
        )
        output = result.stdout.strip()
        return bool(output) and "No tasks are running" not in output and "INFO:" not in output

    def _default_process_terminator(self, pid: int) -> bool:
        result = subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            text=True,
            check=False,
        )
        return result.returncode == 0


__all__ = ["OpenClawCommandRouter"]
