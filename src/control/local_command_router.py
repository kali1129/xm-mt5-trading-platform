"""Bounded command execution for the local internal command center."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
import json
import os
import subprocess
from typing import Any

from common.clock import utc_now
from common.jsonl import append_jsonl
from control.desired_state import DesiredRuntimeStateManager, desired_state_path
from control.local_command_models import (
    LocalCommandCenterConfig,
    LocalCommandName,
    LocalCommandRequest,
    LocalCommandResponse,
    LocalCommandStatus,
    LocalManagedCommand,
    LocalManagedProcessState,
    LocalManagedProcessStatus,
    LocalParsedCommand,
    LocalRuntimeAccountMode,
    LocalRuntimeModeState,
)
from execution.bridge import MT5FileBridge
from execution.reconciliation import BridgeReconciliationStore
from monitoring.audit_logger import AuditLogger
from monitoring.control_center_views import ControlCenterViewBuilder
from monitoring.performance_tracker import DailyPnLManager
from settings.loader import load_settings
from settings.models import AppSettings
from settings.startup_self_check import run_startup_self_check


SettingsLoader = Callable[[str], AppSettings]
ProcessLauncher = Callable[[LocalManagedCommand], int]
ProcessProbe = Callable[[int], bool]
ProcessTerminator = Callable[[int], bool]


class LocalCommandRouter:
    """Routes authenticated, policy-approved commands to bounded local actions."""

    def __init__(
        self,
        settings: AppSettings,
        config: LocalCommandCenterConfig,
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
        self.daily_pnl_manager = DailyPnLManager.from_settings(settings)
        self._desired_state_mgr = DesiredRuntimeStateManager(
            desired_state_path(settings.root_path)
        )

    def execute(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        handlers: dict[
            LocalCommandName,
            Callable[[LocalCommandRequest, LocalParsedCommand], LocalCommandResponse],
        ] = {
            LocalCommandName.STATUS: self._handle_status,
            LocalCommandName.HEALTH: self._handle_health,
            LocalCommandName.START_DEMO: self._handle_start_demo,
            LocalCommandName.STOP: self._handle_stop,
            LocalCommandName.PAUSE: self._handle_pause,
            LocalCommandName.RESUME: self._handle_resume,
            LocalCommandName.VALIDATE_DEMO: self._handle_validate_demo,
            LocalCommandName.SHOW_WATERMARKS: self._handle_show_watermarks,
            LocalCommandName.SHOW_RECENT_DECISIONS: self._handle_show_recent_decisions,
            LocalCommandName.SHOW_FAILOVER_STATE: self._handle_show_failover_state,
            LocalCommandName.SHOW_NEWS_GATE: self._handle_show_news_gate,
            LocalCommandName.SHOW_RECONCILIATION: self._handle_show_reconciliation,
            LocalCommandName.SHOW_ACCOUNT: self._handle_show_account,
            LocalCommandName.SHOW_PERFORMANCE: self._handle_show_performance,
            LocalCommandName.SHOW_RISK: self._handle_show_risk,
            LocalCommandName.SHOW_SYMBOLS: self._handle_show_symbols,
            LocalCommandName.SHOW_MARKET_UNIVERSE: self._handle_show_market_universe,
            LocalCommandName.SHOW_MARKET_FOCUS: self._handle_show_market_focus,
            LocalCommandName.SHOW_OPPORTUNITY_RANKING: self._handle_show_opportunity_ranking,
            LocalCommandName.SHOW_MARKET_ROTATION: self._handle_show_market_rotation,
            LocalCommandName.SHOW_CONTEXT_STATE: self._handle_show_context_state,
            LocalCommandName.SHOW_RECENT_TRADES: self._handle_show_recent_trades,
            LocalCommandName.SHOW_CODEX_BUDGET: self._handle_show_codex_budget,
            LocalCommandName.SHOW_DAILY_TARGET: self._handle_show_daily_target,
            LocalCommandName.SET_DAILY_TARGET: self._handle_set_daily_target,
            LocalCommandName.SHOW_DAILY_LOSS_LIMIT: self._handle_show_daily_loss_limit,
            LocalCommandName.SET_DAILY_LOSS_LIMIT: self._handle_set_daily_loss_limit,
            LocalCommandName.SHOW_DAILY_PNL: self._handle_show_daily_pnl,
            LocalCommandName.SHOW_DAILY_STOP_STATE: self._handle_show_daily_stop_state,
            LocalCommandName.ENABLE_TRADING_TODAY: self._handle_enable_trading_today,
            LocalCommandName.DISABLE_TRADING_TODAY: self._handle_disable_trading_today,
            LocalCommandName.SHOW_ALLOWED_SYMBOLS_TODAY: self._handle_show_allowed_symbols_today,
            LocalCommandName.SET_ALLOWED_SYMBOLS_TODAY: self._handle_set_allowed_symbols_today,
            LocalCommandName.SHOW_CODEX_STATUS: self._handle_show_codex_status,
            LocalCommandName.SHOW_CODEX_LOGIN_HELP: self._handle_show_codex_login_help,
            LocalCommandName.SHOW_CURRENT_MODE: self._handle_show_current_mode,
            LocalCommandName.SHOW_REAL_MODE: self._handle_show_real_mode,
            LocalCommandName.SET_MODE_PAPER: self._handle_set_mode_paper,
            LocalCommandName.SET_MODE_DEMO: self._handle_set_mode_demo,
            LocalCommandName.SET_MODE_REAL: self._handle_set_mode_real,
            LocalCommandName.APPROVE_RECONCILE: self._handle_approve_reconcile,
            LocalCommandName.EXPORT_AUDIT: self._handle_export_audit,
            LocalCommandName.SHOW_CODEX_SLOTS: self._handle_show_codex_slots,
            LocalCommandName.CODEX_SET_SLOT_KEY: self._handle_codex_set_slot_key,
        }
        return handlers[parsed_command.name](request, parsed_command)

    def _handle_status(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="READ_STATUS",
            message="Status snapshot generated.",
            payload=self.views.build_status_view(),
        )

    def _handle_health(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="READ_HEALTH",
            message="Health snapshot generated.",
            payload=self.views.build_health_view(),
        )

    def _handle_start_demo(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        mode_state = self._normalized_runtime_mode_state()
        selected_mode = mode_state.current_mode
        command = self._managed_command_for_mode(selected_mode)
        real_lock = self._runtime_mode_control_snapshot(mode_state)
        if selected_mode == LocalRuntimeAccountMode.REAL and bool(real_lock.get("real_mode_locked")):
            return self._response(
                request,
                parsed_command,
                status=LocalCommandStatus.REJECTED,
                action_taken="START_RUNTIME_BLOCKED_REAL_LOCKED",
                message="REAL runtime remains locked until the local unlock condition is present.",
                reason_codes=("REAL_LOCKED",),
                payload={"runtime_mode_control": real_lock},
            )
        existing = self._normalized_process_state()
        if existing is not None and existing.status in {
            LocalManagedProcessStatus.RUNNING,
            LocalManagedProcessStatus.PAUSED,
        }:
            return self._response(
                request,
                parsed_command,
                status=LocalCommandStatus.NOOP,
                action_taken="START_DEMO_SKIPPED_ALREADY_RUNNING",
                message=f"Managed {selected_mode.value} runtime is already running.",
                reason_codes=("PROCESS_ALREADY_RUNNING",),
                payload={
                    "process_state": existing.to_dict(),
                    "runtime_mode_control": real_lock,
                },
            )

        runtime_settings = self.settings_loader(command.startup_self_check_mode)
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
                status=LocalCommandStatus.REJECTED,
                action_taken="START_DEMO_BLOCKED_STARTUP_CHECK",
                message=f"{selected_mode.value} start blocked because startup self-check reported errors.",
                reason_codes=("STARTUP_SELF_CHECK_FAILED",),
                payload={
                    "startup_self_check": startup.to_dict(),
                    "runtime_mode_control": real_lock,
                },
            )

        # Persist intent: operator wants the bot running → autostart after reboot.
        self._desired_state_mgr.set_running(
            source=request.source_channel or "local-cli",
            reason=f"/start-demo by {request.requested_by}",
        )
        pid = self.process_launcher(command)
        state = LocalManagedProcessState(
            status=LocalManagedProcessStatus.RUNNING,
            pid=pid,
            mode_label=selected_mode.value,
            command_line=(command.executable, *command.args),
            started_at=utc_now(),
            updated_at=utc_now(),
            requested_by=request.requested_by,
            correlation_id=request.correlation_id,
            last_action=f"START_{selected_mode.value}",
        )
        self._save_process_state(state)
        self.runtime_audit_logger.record(
            event_type="control_center_runtime_command",
            trace_id=request.correlation_id,
            correlation_id=request.correlation_id,
            payload={
                "command": parsed_command.to_dict(),
                "process_state": state.to_dict(),
                "runtime_mode_control": real_lock,
            },
            summary=f"Local command center started the {selected_mode.value} runtime.",
        )
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.STARTED,
            action_taken=f"STARTED_{selected_mode.value}_SERVICE",
            message=f"{selected_mode.value} runtime started.",
            reason_codes=("STARTUP_SELF_CHECK_WARNINGS",) if startup.has_warnings else (),
            payload={
                "pid": pid,
                "stdout_log_path": str(command.stdout_log_path),
                "managed_command": command.to_dict(),
                "startup_self_check": startup.to_dict(),
                "process_state": state.to_dict(),
                "kill_switch_engaged": self.settings.risk.kill_switch_file.exists(),
                "runtime_mode_control": real_lock,
            },
        )

    def _handle_stop(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        # Persist intent: operator wants the bot stopped → do NOT autostart on reboot.
        self._desired_state_mgr.set_stopped(
            source=request.source_channel or "local-cli",
            reason=f"/stop by {request.requested_by}",
        )
        note = self._operator_note("STOP", request)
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

        state = LocalManagedProcessState(
            status=LocalManagedProcessStatus.STOPPED,
            pid=None,
            mode_label=existing.mode_label if existing is not None else self._normalized_runtime_mode_state().current_mode.value,
            command_line=(
                existing.command_line
                if existing is not None
                else self._current_managed_command().executable_args
            ),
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
            override_name="LOCAL_CONTROL_STOP",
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
            status=LocalCommandStatus.STOPPED if stopped else LocalCommandStatus.NOOP,
            action_taken="STOPPED_MANAGED_PROCESS" if stopped else "STOP_REQUEST_APPLIED_NO_PROCESS",
            message="Stop request applied. Kill switch engaged and new entries blocked.",
            reason_codes=() if stopped else ("PROCESS_NOT_RUNNING",),
            payload={
                "process_state": state.to_dict(),
                "kill_switch_file": str(self.settings.risk.kill_switch_file),
            },
        )

    def _handle_pause(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        note = self._operator_note("PAUSE", request)
        self._write_kill_switch(note)
        self.bridge.write_control_flags(
            allow_new_entries=False,
            close_only=False,
            kill_switch=True,
            operator_note=note,
        )
        existing = self._normalized_process_state()
        state = LocalManagedProcessState(
            status=LocalManagedProcessStatus.PAUSED,
            pid=existing.pid if existing is not None else None,
            mode_label=(
                existing.mode_label
                if existing is not None
                else self._normalized_runtime_mode_state().current_mode.value
            ),
            command_line=(
                existing.command_line
                if existing is not None
                else self._current_managed_command().executable_args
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
            override_name="LOCAL_CONTROL_PAUSE",
            operator=request.requested_by,
            payload={"source_channel": request.source_channel, "correlation_id": request.correlation_id},
        )
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.PAUSED,
            action_taken="PAUSED_NEW_ENTRIES",
            message="Pause applied. Kill switch engaged and new entries blocked.",
            payload={"process_state": state.to_dict(), "kill_switch_file": str(self.settings.risk.kill_switch_file)},
        )

    def _handle_resume(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        # Operator resumed → allow autostart on future reboots.
        self._desired_state_mgr.set_running(
            source=request.source_channel or "local-cli",
            reason=f"/resume by {request.requested_by}",
        )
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
            LocalManagedProcessStatus.RUNNING
            if existing is not None and existing.pid is not None and self.process_probe(existing.pid)
            else LocalManagedProcessStatus.STOPPED
        )
        state = LocalManagedProcessState(
            status=current_status,
            pid=existing.pid if current_status == LocalManagedProcessStatus.RUNNING else None,
            mode_label=(
                existing.mode_label
                if existing is not None
                else self._normalized_runtime_mode_state().current_mode.value
            ),
            command_line=(
                existing.command_line
                if existing is not None
                else self._current_managed_command().executable_args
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
            override_name="LOCAL_CONTROL_RESUME",
            operator=request.requested_by,
            payload={"source_channel": request.source_channel, "correlation_id": request.correlation_id},
        )
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.RESUMED,
            action_taken="RESUMED_RUNTIME_CONTROLS",
            message="Resume applied. Kill switch cleared and control flags reset.",
            payload={"process_state": state.to_dict(), "kill_switch_file": str(self.settings.risk.kill_switch_file)},
        )

    def _handle_validate_demo(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        from monitoring.demo_validation import DemoValidationBaseline, validate_supervised_demo

        baseline = None
        if self.config.default_baseline_file.exists():
            baseline = DemoValidationBaseline.load(self.config.default_baseline_file)
        report = validate_supervised_demo(self.settings, baseline=baseline)
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="VALIDATED_DEMO_OPERATION",
            message="Supervised demo validation completed.",
            reason_codes=("VALIDATION_WARNINGS_PRESENT",) if report.has_warnings else (),
            payload=report.to_dict(),
        )

    def _handle_show_watermarks(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="SHOW_WATERMARKS",
            message="Runtime watermarks loaded.",
            payload=self.views.build_watermarks_view(),
        )

    def _handle_show_recent_decisions(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="SHOW_RECENT_DECISIONS",
            message="Recent decision records loaded.",
            payload=self.views.build_recent_decisions_view(),
        )

    def _handle_show_failover_state(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="SHOW_FAILOVER_STATE",
            message="Failover state loaded.",
            payload=self.views.build_failover_state_view(),
        )

    def _handle_show_news_gate(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="SHOW_NEWS_GATE",
            message="News-gate records loaded.",
            payload=self.views.build_news_gate_view(),
        )

    def _handle_show_reconciliation(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="SHOW_RECONCILIATION",
            message="Reconciliation view loaded.",
            payload=self.views.build_reconciliation_view(),
        )

    def _handle_show_account(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="SHOW_ACCOUNT",
            message="Account summary loaded.",
            payload=self.views.build_account_summary_view(),
        )

    def _handle_show_performance(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="SHOW_PERFORMANCE",
            message="Performance summary loaded.",
            payload=self.views.build_performance_summary_view(),
        )

    def _handle_show_risk(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="SHOW_RISK",
            message="Daily risk summary loaded.",
            payload=self.views.build_daily_risk_summary_view(),
        )

    def _handle_show_symbols(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="SHOW_SYMBOLS",
            message="Symbols summary loaded.",
            payload=self.views.build_symbols_summary_view(),
        )

    def _handle_show_market_universe(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="SHOW_MARKET_UNIVERSE",
            message="Market universe loaded.",
            payload=self.views.build_market_universe_view(),
        )

    def _handle_show_market_focus(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="SHOW_MARKET_FOCUS",
            message="Market focus loaded.",
            payload=self.views.build_market_focus_view(),
        )

    def _handle_show_opportunity_ranking(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="SHOW_OPPORTUNITY_RANKING",
            message="Opportunity ranking loaded.",
            payload=self.views.build_opportunity_ranking_view(),
        )

    def _handle_show_market_rotation(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="SHOW_MARKET_ROTATION",
            message="Market rotation summary loaded.",
            payload=self.views.build_market_rotation_view(),
        )

    def _handle_show_context_state(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="SHOW_CONTEXT_STATE",
            message="Context state loaded.",
            payload=self.views.build_context_state_view(),
        )

    def _handle_show_recent_trades(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="SHOW_RECENT_TRADES",
            message="Recent trades loaded.",
            payload=self.views.build_recent_trades_view(),
        )

    def _handle_show_codex_budget(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="SHOW_CODEX_BUDGET",
            message="Codex budget summary loaded.",
            payload=self.views.build_codex_budget_view(),
        )

    def _handle_show_daily_target(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        snapshot = self.daily_pnl_manager.snapshot(reference_time=request.requested_at)
        daily_risk_summary = self.views.build_daily_risk_summary_view().get("daily_risk_summary")
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="SHOW_DAILY_TARGET",
            message="Today's daily profit target loaded.",
            payload={
                "daily_pnl_management": snapshot.to_dict(),
                "daily_risk_summary": daily_risk_summary,
            },
        )

    def _handle_set_daily_target(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        amount_usd = float(parsed_command.args[0])
        snapshot, events = self.daily_pnl_manager.set_daily_profit_target(
            amount_usd=amount_usd,
            changed_by=request.requested_by,
            source_channel=request.source_channel,
            correlation_id=request.correlation_id,
            reference_time=request.requested_at,
        )
        self.runtime_audit_logger.record_manual_override(
            trace_id=request.correlation_id,
            override_name="LOCAL_CONTROL_SET_DAILY_TARGET",
            operator=request.requested_by,
            payload={
                "source_channel": request.source_channel,
                "correlation_id": request.correlation_id,
                "daily_profit_target_usd": snapshot.daily_profit_target_usd,
                "events": [event.to_dict() for event in events],
            },
        )
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="SET_DAILY_TARGET",
            message="Today's daily profit target updated.",
            payload={
                "daily_pnl_management": snapshot.to_dict(),
                "events": [event.to_dict() for event in events],
            },
        )

    def _handle_show_daily_loss_limit(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        snapshot = self.daily_pnl_manager.snapshot(reference_time=request.requested_at)
        daily_risk_summary = self.views.build_daily_risk_summary_view().get("daily_risk_summary")
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="SHOW_DAILY_LOSS_LIMIT",
            message="Today's daily loss limit loaded.",
            payload={
                "daily_pnl_management": snapshot.to_dict(),
                "daily_risk_summary": daily_risk_summary,
            },
        )

    def _handle_set_daily_loss_limit(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        amount_usd = float(parsed_command.args[0])
        snapshot, events = self.daily_pnl_manager.set_daily_loss_limit(
            amount_usd=amount_usd,
            changed_by=request.requested_by,
            source_channel=request.source_channel,
            correlation_id=request.correlation_id,
            reference_time=request.requested_at,
        )
        self.runtime_audit_logger.record_manual_override(
            trace_id=request.correlation_id,
            override_name="LOCAL_CONTROL_SET_DAILY_LOSS_LIMIT",
            operator=request.requested_by,
            payload={
                "source_channel": request.source_channel,
                "correlation_id": request.correlation_id,
                "daily_loss_limit_usd": snapshot.daily_loss_limit_usd,
                "events": [event.to_dict() for event in events],
            },
        )
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="SET_DAILY_LOSS_LIMIT",
            message="Today's daily loss limit updated.",
            payload={
                "daily_pnl_management": snapshot.to_dict(),
                "events": [event.to_dict() for event in events],
            },
        )

    def _handle_show_daily_pnl(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        snapshot = self.daily_pnl_manager.snapshot(reference_time=request.requested_at)
        daily_risk_summary = self.views.build_daily_risk_summary_view().get("daily_risk_summary")
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="SHOW_DAILY_PNL",
            message="Today's realized PnL loaded.",
            payload={
                "daily_pnl_management": snapshot.to_dict(),
                "daily_risk_summary": daily_risk_summary,
            },
        )

    def _handle_show_daily_stop_state(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        snapshot = self.daily_pnl_manager.snapshot(reference_time=request.requested_at)
        daily_risk_summary = self.views.build_daily_risk_summary_view().get("daily_risk_summary")
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="SHOW_DAILY_STOP_STATE",
            message="Today's daily stop state loaded.",
            payload={
                "daily_pnl_management": snapshot.to_dict(),
                "daily_risk_summary": daily_risk_summary,
            },
        )

    def _handle_enable_trading_today(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        snapshot, events = self.daily_pnl_manager.set_daily_trading_enabled(
            enabled=True,
            changed_by=request.requested_by,
            source_channel=request.source_channel,
            correlation_id=request.correlation_id,
            reference_time=request.requested_at,
        )
        self.runtime_audit_logger.record_manual_override(
            trace_id=request.correlation_id,
            override_name="LOCAL_CONTROL_ENABLE_TRADING_TODAY",
            operator=request.requested_by,
            payload={
                "source_channel": request.source_channel,
                "correlation_id": request.correlation_id,
                "daily_trading_enabled": snapshot.daily_trading_enabled,
                "events": [event.to_dict() for event in events],
            },
        )
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="ENABLE_TRADING_TODAY",
            message="Trading enabled for the current trading day.",
            payload={
                "daily_pnl_management": snapshot.to_dict(),
                "events": [event.to_dict() for event in events],
            },
        )

    def _handle_disable_trading_today(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        snapshot, events = self.daily_pnl_manager.set_daily_trading_enabled(
            enabled=False,
            changed_by=request.requested_by,
            source_channel=request.source_channel,
            correlation_id=request.correlation_id,
            reference_time=request.requested_at,
        )
        self.runtime_audit_logger.record_manual_override(
            trace_id=request.correlation_id,
            override_name="LOCAL_CONTROL_DISABLE_TRADING_TODAY",
            operator=request.requested_by,
            payload={
                "source_channel": request.source_channel,
                "correlation_id": request.correlation_id,
                "daily_trading_enabled": snapshot.daily_trading_enabled,
                "events": [event.to_dict() for event in events],
            },
        )
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="DISABLE_TRADING_TODAY",
            message="Trading disabled for the current trading day.",
            payload={
                "daily_pnl_management": snapshot.to_dict(),
                "events": [event.to_dict() for event in events],
            },
        )

    def _handle_show_allowed_symbols_today(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        snapshot = self.daily_pnl_manager.snapshot(reference_time=request.requested_at)
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="SHOW_ALLOWED_SYMBOLS_TODAY",
            message="Today's allowed symbols loaded.",
            payload={"daily_pnl_management": snapshot.to_dict()},
        )

    def _handle_show_codex_status(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="READ_CODEX_STATUS",
            message="Codex status loaded.",
            payload=self.views.build_codex_status_view(),
        )

    def _handle_show_codex_login_help(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="READ_CODEX_LOGIN_HELP",
            message="Codex login help loaded.",
            payload=self.views.build_codex_login_help_view(),
        )

    def _handle_show_codex_slots(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="READ_CODEX_SLOTS",
            message="Codex function slot status loaded.",
            payload=self.views.build_codex_slots_view(),
        )

    def _handle_codex_set_slot_key(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        """Set the env-var name for a specific Codex function slot.

        Usage: /codex-set-slot-key <function> <slot_index> <ENV_VAR_NAME>
        Example: /codex-set-slot-key news 1 CODEX_NEWS_KEY_1
        """
        args = parsed_command.args
        if len(args) < 3:
            return self._response(
                request,
                parsed_command,
                status=LocalCommandStatus.REJECTED,
                action_taken="CODEX_SET_SLOT_KEY_REJECTED",
                message="Uso: /codex-set-slot-key <funcion> <slot_n> <ENV_VAR>",
                reason_codes=("ARGS_REQUIRED",),
            )
        function_raw = str(args[0]).strip().lower()
        slot_index_raw = str(args[1]).strip()
        env_var = str(args[2]).strip()
        try:
            from integrations.codex_function_slots import (
                CodexFunction,
                CodexFunctionSlotStore,
                default_function_slot_store_path,
            )
            function = CodexFunction(function_raw)
        except ValueError:
            valid = ", ".join(f.value for f in __import__("integrations.codex_function_slots", fromlist=["CodexFunction"]).CodexFunction)
            return self._response(
                request,
                parsed_command,
                status=LocalCommandStatus.REJECTED,
                action_taken="CODEX_SET_SLOT_KEY_REJECTED",
                message=f"Funcion desconocida: {function_raw!r}. Validas: {valid}",
                reason_codes=("UNKNOWN_FUNCTION",),
            )
        try:
            slot_index = int(slot_index_raw)
            if slot_index < 0:
                raise ValueError("negative index")
        except (ValueError, TypeError):
            return self._response(
                request,
                parsed_command,
                status=LocalCommandStatus.REJECTED,
                action_taken="CODEX_SET_SLOT_KEY_REJECTED",
                message=f"slot_n debe ser un entero >= 0, recibido: {slot_index_raw!r}",
                reason_codes=("INVALID_SLOT_INDEX",),
            )
        if not env_var or not env_var.replace("_", "").isalnum():
            return self._response(
                request,
                parsed_command,
                status=LocalCommandStatus.REJECTED,
                action_taken="CODEX_SET_SLOT_KEY_REJECTED",
                message=f"ENV_VAR invalido: {env_var!r}. Solo letras, numeros y guion bajo.",
                reason_codes=("INVALID_ENV_VAR",),
            )
        store = CodexFunctionSlotStore(
            default_function_slot_store_path(self.settings.root_path)
        )
        store.set_slot_env_var(function, slot_index, env_var)
        slot_status = store.function_status(function)
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="CODEX_SET_SLOT_KEY",
            message=f"Slot {slot_index} de {function.value} apunta ahora a {env_var}.",
            payload={
                "function": function.value,
                "slot_index": slot_index,
                "api_key_env": env_var,
                "api_key_configured": bool(os.environ.get(env_var)),
                "function_status": slot_status,
            },
        )

    def _handle_set_allowed_symbols_today(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        raw_symbols = " ".join(parsed_command.args)
        symbols = [
            item.strip().upper()
            for item in raw_symbols.replace(",", " ").split()
            if item.strip()
        ]
        try:
            snapshot, events = self.daily_pnl_manager.set_allowed_symbols_today(
                symbols=symbols,
                changed_by=request.requested_by,
                source_channel=request.source_channel,
                correlation_id=request.correlation_id,
                reference_time=request.requested_at,
            )
        except ValueError as exc:
            return self._response(
                request,
                parsed_command,
                status=LocalCommandStatus.REJECTED,
                action_taken="SET_ALLOWED_SYMBOLS_TODAY_REJECTED",
                message="Allowed symbols for today were rejected.",
                reason_codes=(str(exc),),
                payload={
                    "configured_symbols": list(self.settings.risk.allowed_symbols),
                },
            )
        self.runtime_audit_logger.record_manual_override(
            trace_id=request.correlation_id,
            override_name="LOCAL_CONTROL_SET_ALLOWED_SYMBOLS_TODAY",
            operator=request.requested_by,
            payload={
                "source_channel": request.source_channel,
                "correlation_id": request.correlation_id,
                "allowed_symbols_today": list(snapshot.allowed_symbols_today),
                "events": [event.to_dict() for event in events],
            },
        )
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="SET_ALLOWED_SYMBOLS_TODAY",
            message="Allowed symbols for today updated.",
            payload={
                "daily_pnl_management": snapshot.to_dict(),
                "events": [event.to_dict() for event in events],
            },
        )

    def _handle_show_current_mode(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        process_state = self._normalized_process_state()
        daily_risk_summary = self.views.build_daily_risk_summary_view().get("daily_risk_summary")
        blocking_summary = self.views.build_status_view().get("blocking_summary")
        autostart_status = self.views.load_autostart_status()
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="SHOW_CURRENT_MODE",
            message="Current runtime mode loaded.",
            payload={
                "runtime_mode_control": self._runtime_mode_control_snapshot(),
                "daily_risk_summary": daily_risk_summary,
                "blocking_summary": blocking_summary,
                "process_state": process_state.to_dict() if process_state is not None else None,
                "autostart_status": autostart_status,
            },
        )

    def _handle_show_real_mode(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        mode_control = self._runtime_mode_control_snapshot()
        preflight = self._run_real_preflight_check()
        if preflight["all_clear"]:
            message = "REAL mode preflight passed — supervised activation available."
        else:
            message = f"REAL mode preflight FAILED: {', '.join(preflight['blocking'])}"
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="SHOW_REAL_MODE",
            message=message,
            reason_codes=tuple(preflight["blocking"]) if preflight["blocking"] else (),
            payload={"runtime_mode_control": mode_control, "preflight": preflight},
        )

    def _handle_set_mode_paper(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        return self._set_runtime_mode(
            request,
            parsed_command,
            target_mode=LocalRuntimeAccountMode.PAPER,
        )

    def _handle_set_mode_demo(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        return self._set_runtime_mode(
            request,
            parsed_command,
            target_mode=LocalRuntimeAccountMode.DEMO,
        )

    def _handle_set_mode_real(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        preflight = self._run_real_preflight_check()
        # Block on non-unlock-file failures before delegating to the standard mode-switch flow.
        # REAL_UNLOCK_FILE blocking is already handled there (produces a nicer REAL_LOCKED response).
        non_unlock_blocking = [b for b in preflight["blocking"] if b != "REAL_UNLOCK_FILE"]
        if non_unlock_blocking:
            mode_control = self._runtime_mode_control_snapshot()
            return self._response(
                request,
                parsed_command,
                status=LocalCommandStatus.REJECTED,
                action_taken="SET_MODE_REAL_PREFLIGHT_FAILED",
                message=(
                    f"REAL mode activation blocked by preflight check: "
                    f"{', '.join(non_unlock_blocking)}"
                ),
                reason_codes=tuple(non_unlock_blocking),
                payload={
                    "runtime_mode_control": mode_control,
                    "preflight": preflight,
                },
            )
        return self._set_runtime_mode(
            request,
            parsed_command,
            target_mode=LocalRuntimeAccountMode.REAL,
        )

    def _handle_approve_reconcile(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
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
                status=LocalCommandStatus.REJECTED,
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
            override_name="LOCAL_CONTROL_RECONCILIATION_APPROVED",
            operator=request.requested_by,
            payload=approval_payload,
        )
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken="RECORDED_RECONCILIATION_APPROVAL",
            message="Reconciliation approval recorded for operator follow-up.",
            payload=approval_payload,
        )

    def _handle_export_audit(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
    ) -> LocalCommandResponse:
        path, payload = self.views.export_audit_bundle()
        self.runtime_audit_logger.record(
            event_type="control_center_export",
            trace_id=request.correlation_id,
            correlation_id=request.correlation_id,
            payload={"export_path": str(path), "requested_by": request.requested_by},
            summary="Local command center exported an audit bundle.",
        )
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.EXPORTED,
            action_taken="EXPORTED_AUDIT_BUNDLE",
            message="Audit bundle exported.",
            payload={"export_path": str(path), "bundle": payload},
        )

    def _set_runtime_mode(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
        *,
        target_mode: LocalRuntimeAccountMode,
    ) -> LocalCommandResponse:
        current_state = self._normalized_runtime_mode_state()
        running_state = self._normalized_process_state()
        updated_state = replace(
            current_state,
            requested_mode=target_mode,
            updated_at=utc_now(),
            changed_by=request.requested_by,
            source_channel=request.source_channel,
            correlation_id=request.correlation_id,
            last_action=f"REQUEST_MODE_{target_mode.value}",
            last_reason_code=None,
        )
        self._save_runtime_mode_state(updated_state)
        runtime_mode_control = self._runtime_mode_control_snapshot(updated_state)

        if target_mode == LocalRuntimeAccountMode.REAL and bool(runtime_mode_control.get("real_mode_locked")):
            denied_state = replace(
                updated_state,
                last_action="SET_MODE_REAL_DENIED",
                last_reason_code="REAL_LOCKED",
            )
            self._save_runtime_mode_state(denied_state)
            runtime_mode_control = self._runtime_mode_control_snapshot(denied_state)
            self.runtime_audit_logger.record_manual_override(
                trace_id=request.correlation_id,
                override_name="LOCAL_CONTROL_SET_MODE_REAL_DENIED",
                operator=request.requested_by,
                payload=runtime_mode_control,
            )
            return self._response(
                request,
                parsed_command,
                status=LocalCommandStatus.REJECTED,
                action_taken="SET_MODE_REAL_DENIED",
                message="REAL mode remains locked until the local unlock condition is present.",
                reason_codes=("REAL_LOCKED",),
                payload={"runtime_mode_control": runtime_mode_control},
            )

        if (
            running_state is not None
            and running_state.status in {LocalManagedProcessStatus.RUNNING, LocalManagedProcessStatus.PAUSED}
            and str(running_state.mode_label).upper() != target_mode.value
        ):
            rejected_state = replace(
                updated_state,
                last_action=f"SET_MODE_{target_mode.value}_REJECTED",
                last_reason_code="MODE_SWITCH_REQUIRES_STOP",
            )
            self._save_runtime_mode_state(rejected_state)
            runtime_mode_control = self._runtime_mode_control_snapshot(rejected_state)
            return self._response(
                request,
                parsed_command,
                status=LocalCommandStatus.REJECTED,
                action_taken="SET_MODE_REJECTED_RUNTIME_RUNNING",
                message="Stop the currently running mode before switching runtime modes.",
                reason_codes=("MODE_SWITCH_REQUIRES_STOP",),
                payload={
                    "runtime_mode_control": runtime_mode_control,
                    "process_state": running_state.to_dict(),
                },
            )

        if current_state.current_mode == target_mode and current_state.requested_mode == target_mode:
            noop_state = replace(
                updated_state,
                current_mode=target_mode,
                last_action=f"SET_MODE_{target_mode.value}_NOOP",
                last_reason_code="MODE_ALREADY_ACTIVE",
            )
            self._save_runtime_mode_state(noop_state)
            return self._response(
                request,
                parsed_command,
                status=LocalCommandStatus.NOOP,
                action_taken="MODE_ALREADY_ACTIVE",
                message=f"{target_mode.value} is already selected.",
                reason_codes=("MODE_ALREADY_ACTIVE",),
                payload={"runtime_mode_control": self._runtime_mode_control_snapshot(noop_state)},
            )

        committed_state = replace(
            updated_state,
            current_mode=target_mode,
            requested_mode=target_mode,
            last_action=f"SET_MODE_{target_mode.value}",
            last_reason_code=None,
        )
        self._save_runtime_mode_state(committed_state)
        runtime_mode_control = self._runtime_mode_control_snapshot(committed_state)
        self.runtime_audit_logger.record_manual_override(
            trace_id=request.correlation_id,
            override_name=f"LOCAL_CONTROL_SET_MODE_{target_mode.value}",
            operator=request.requested_by,
            payload=runtime_mode_control,
        )
        return self._response(
            request,
            parsed_command,
            status=LocalCommandStatus.COMPLETED,
            action_taken=f"SET_MODE_{target_mode.value}",
            message=f"Runtime mode set to {target_mode.value}.",
            payload={"runtime_mode_control": runtime_mode_control},
        )

    def _response(
        self,
        request: LocalCommandRequest,
        parsed_command: LocalParsedCommand,
        *,
        status: LocalCommandStatus,
        action_taken: str,
        message: str,
        reason_codes: tuple[str, ...] = (),
        payload: dict[str, Any] | None = None,
    ) -> LocalCommandResponse:
        response_payload = dict(payload or {})
        response_payload.setdefault("runtime_mode_control", self._runtime_mode_control_snapshot())
        return LocalCommandResponse(
            command=parsed_command.name.value,
            correlation_id=request.correlation_id,
            requested_by=request.requested_by,
            source_channel=request.source_channel,
            timestamp=utc_now(),
            allowed=status != LocalCommandStatus.REJECTED,
            status=status,
            action_taken=action_taken,
            message=message,
            reason_codes=reason_codes,
            payload=response_payload,
        )

    def _load_runtime_mode_state(self) -> LocalRuntimeModeState | None:
        path = self.config.runtime_mode_state_file
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(payload, dict):
            return None
        try:
            return LocalRuntimeModeState.from_dict(payload)
        except (KeyError, TypeError, ValueError):
            return None

    def _normalized_runtime_mode_state(self) -> LocalRuntimeModeState:
        state = self._load_runtime_mode_state()
        if state is not None:
            return state
        default_state = LocalRuntimeModeState(
            current_mode=self.config.default_runtime_mode,
            requested_mode=self.config.default_runtime_mode,
            updated_at=utc_now(),
            changed_by="system",
            source_channel="local-control",
            last_action="INITIALIZE_DEFAULT_RUNTIME_MODE",
        )
        self._save_runtime_mode_state(default_state)
        return default_state

    def _save_runtime_mode_state(self, state: LocalRuntimeModeState) -> None:
        self.config.runtime_mode_state_file.parent.mkdir(parents=True, exist_ok=True)
        self.config.runtime_mode_state_file.write_text(
            json.dumps(state.to_dict(), indent=2, sort_keys=True),
            encoding="utf-8",
        )

    def _managed_command_for_mode(self, mode: LocalRuntimeAccountMode) -> LocalManagedCommand:
        if mode == LocalRuntimeAccountMode.PAPER:
            return self.config.start_paper_command
        if mode == LocalRuntimeAccountMode.REAL:
            return self.config.start_real_command
        return self.config.start_demo_command

    def _current_managed_command(self) -> LocalManagedCommand:
        return self._managed_command_for_mode(self._normalized_runtime_mode_state().current_mode)

    def _run_real_preflight_check(self) -> dict[str, Any]:
        """Comprehensive preflight validation before REAL mode activation.

        Returns a dict with:
          all_clear: bool — True only if all blocking checks pass
          checks: list of {name, ok, detail, blocking}
          blocking: list of check names that are failing and are blocking
        """
        checks: list[dict[str, Any]] = []

        # 1 — Unlock file / env present
        real_locked, unlock_reason = self._real_mode_lock_status()
        checks.append({
            "name": "REAL_UNLOCK_FILE",
            "ok": not real_locked,
            "detail": unlock_reason,
            "blocking": True,
        })

        # 2 — Kill switch NOT engaged
        kill_switch_path = self.settings.risk.kill_switch_file
        kill_switch_engaged = kill_switch_path.exists()
        checks.append({
            "name": "KILL_SWITCH_CLEAR",
            "ok": not kill_switch_engaged,
            "detail": f"kill_switch_file={kill_switch_path}",
            "blocking": True,
        })

        # 3 — Daily PnL limit not exceeded / trading not stopped for today
        try:
            daily_pnl_status = self.daily_pnl_manager.load_persisted_status()
            daily_stop = bool(daily_pnl_status and daily_pnl_status.trading_stopped_for_day)
            daily_enabled = bool(daily_pnl_status is None or daily_pnl_status.daily_trading_enabled)
            daily_detail = (
                f"stop={daily_stop} enabled={daily_enabled}"
                + (
                    f" reason={daily_pnl_status.stop_reason_code}"
                    if daily_pnl_status and daily_pnl_status.stop_reason_code
                    else ""
                )
            )
        except Exception:
            daily_stop = False
            daily_enabled = True
            daily_detail = "daily_pnl_status unavailable (assuming OK)"
        checks.append({
            "name": "DAILY_LIMIT_OK",
            "ok": not daily_stop and daily_enabled,
            "detail": daily_detail,
            "blocking": True,
        })

        # 4 — Bridge inbound data present (MT5 is writing state files)
        bridge_inbound = self.settings.execution.bridge_inbound_dir
        try:
            bridge_files = list(bridge_inbound.glob("*.json")) if bridge_inbound.exists() else []
            bridge_ok = len(bridge_files) > 0
            bridge_detail = f"{len(bridge_files)} state file(s) in {bridge_inbound}"
        except Exception:
            bridge_ok = False
            bridge_detail = f"could not read bridge dir {bridge_inbound}"
        checks.append({
            "name": "BRIDGE_DATA_PRESENT",
            "ok": bridge_ok,
            "detail": bridge_detail,
            "blocking": False,  # warning — can proceed but user should be aware
        })

        # 5 — Managed process is running (warning only; may not be running yet)
        process_state = self._normalized_process_state()
        process_running = (
            process_state is not None
            and process_state.status in {
                LocalManagedProcessStatus.RUNNING,
                LocalManagedProcessStatus.PAUSED,
            }
        )
        checks.append({
            "name": "PROCESS_RUNNING",
            "ok": process_running,
            "detail": (
                f"status={process_state.status.value} mode={process_state.mode_label}"
                if process_state is not None
                else "no process_state.json"
            ),
            "blocking": False,  # warning — the process will be started after mode switch
        })

        blocking = [c["name"] for c in checks if c["blocking"] and not c["ok"]]
        return {
            "all_clear": len(blocking) == 0,
            "checks": checks,
            "blocking": blocking,
            "generated_at": utc_now().isoformat(),
        }

    def _real_mode_lock_status(self) -> tuple[bool, str]:
        env_name = self.config.real_mode_unlock_env.strip()
        env_unlocked = env_name and os.getenv(env_name, "").strip().lower() in {"1", "true", "yes", "on", "unlock"}
        file_unlocked = self.config.real_mode_unlock_file.exists()
        if env_unlocked or file_unlocked:
            if file_unlocked:
                return False, f"REAL unlock file present at {self.config.real_mode_unlock_file}"
            return False, f"REAL unlock env {env_name} enabled"
        reasons: list[str] = []
        if env_name:
            reasons.append(f"env {env_name} not enabled")
        reasons.append(f"unlock file missing at {self.config.real_mode_unlock_file}")
        return True, "; ".join(reasons)

    def _runtime_mode_control_snapshot(
        self,
        state: LocalRuntimeModeState | None = None,
    ) -> dict[str, Any]:
        mode_state = state or self._normalized_runtime_mode_state()
        real_mode_locked, unlock_reason = self._real_mode_lock_status()
        process_state = self._normalized_process_state()
        active_mode = (
            str(process_state.mode_label).upper()
            if process_state is not None and process_state.status in {
                LocalManagedProcessStatus.RUNNING,
                LocalManagedProcessStatus.PAUSED,
            }
            else mode_state.current_mode.value
        )
        return {
            "current_mode": mode_state.current_mode.value,
            "requested_mode": mode_state.requested_mode.value,
            "active_mode": active_mode,
            "process_running": bool(
                process_state is not None
                and process_state.status in {LocalManagedProcessStatus.RUNNING, LocalManagedProcessStatus.PAUSED}
            ),
            "real_mode_locked": real_mode_locked,
            "real_mode_unlock_reason": unlock_reason,
            "real_mode_unlock_file": str(self.config.real_mode_unlock_file),
            "real_mode_unlock_env": self.config.real_mode_unlock_env,
            "last_action": mode_state.last_action,
            "last_reason_code": mode_state.last_reason_code,
            "updated_at": mode_state.updated_at.isoformat(),
            "changed_by": mode_state.changed_by,
            "source_channel": mode_state.source_channel,
            "correlation_id": mode_state.correlation_id,
        }

    def _normalized_process_state(self) -> LocalManagedProcessState | None:
        state = self.views.load_process_state()
        if state is None:
            return None
        if state.pid is None or state.status == LocalManagedProcessStatus.STOPPED:
            return state
        if self.process_probe(state.pid):
            return state
        normalized = LocalManagedProcessState(
            status=LocalManagedProcessStatus.STOPPED,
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

    def _save_process_state(self, state: LocalManagedProcessState) -> None:
        self.config.process_state_file.parent.mkdir(parents=True, exist_ok=True)
        self.config.process_state_file.write_text(
            json.dumps(state.to_dict(), indent=2, sort_keys=True),
            encoding="utf-8",
        )

    def _write_kill_switch(self, note: str) -> None:
        self.settings.risk.kill_switch_file.parent.mkdir(parents=True, exist_ok=True)
        self.settings.risk.kill_switch_file.write_text(note, encoding="utf-8")

    def _operator_note(self, action: str, request: LocalCommandRequest) -> str:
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

    def _default_process_launcher(self, command: LocalManagedCommand) -> int:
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
        import os
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
        except AttributeError:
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


__all__ = ["LocalCommandRouter"]
