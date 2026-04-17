"""Read-only operational views for the local command center."""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import asdict, is_dataclass
from datetime import UTC, datetime
from enum import Enum
import subprocess
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from analysis.agent_launch_registry import AgentLaunchRegistry
from analysis.agent_state_store import AgentStateStore
from common.clock import ensure_utc, utc_now
from common.jsonl import read_jsonl_records, read_jsonl_tail
from control.local_command_models import (
    LocalCommandCenterConfig,
    LocalManagedProcessState,
    LocalManagedProcessStatus,
    LocalRuntimeAccountMode,
    LocalRuntimeModeState,
)
from control.local_runtime import (
    default_local_control_config_path,
    load_local_command_center_config,
    probe_local_control_plane,
)
from decision.decision_contract import StateMessage
from execution.bridge import MT5FileBridge
from execution.reconciliation import BridgeReconciliationStore
from integrations.codex_auth_monitor import CodexAuthMonitor, build_codex_operator_help
from integrations.llm_failover import (
    LLMFailoverController,
    OperationalFailoverSnapshot,
    load_failover_policy,
)
from monitoring.failover_audit import FailoverAuditLogger
from monitoring.healthcheck import HealthCheckResult, HealthChecker, HealthStatus
from monitoring.performance_tracker import DailyPnLManager
from monitoring.telegram_notifier import (
    default_telegram_publisher_lease_path,
    inspect_telegram_publisher_lease,
    process_is_alive,
    read_selected_operator_mode,
    resolve_telegram_runtime_root,
)
from settings.loader import load_settings
from settings.models import AppSettings
from settings.startup_self_check import (
    extract_nonblocking_startup_reason_codes,
    extract_runtime_failover_startup_reason_codes,
    list_runtime_processes,
)


def _json_safe(value: Any) -> Any:
    if is_dataclass(value):
        return _json_safe(asdict(value))
    if isinstance(value, datetime):
        return ensure_utc(value).isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    return value


class ControlCenterViewBuilder:
    """Builds bounded, audit-friendly operational views."""

    def __init__(
        self,
        settings: AppSettings,
        config: LocalCommandCenterConfig,
        *,
        health_checker: HealthChecker | None = None,
    ) -> None:
        self.settings = settings
        self.config = config
        self.health_checker = health_checker or HealthChecker()
        self._runtime_settings_cache: dict[str, AppSettings] = {}
        self.bridge = MT5FileBridge(
            inbound_dir=settings.execution.bridge_inbound_dir,
            outbound_dir=settings.execution.bridge_outbound_dir,
        )

    def _active_process_state(
        self,
        process_state: LocalManagedProcessState | None,
    ) -> LocalManagedProcessState | None:
        if process_state is None:
            return None
        if process_state.status not in {
            LocalManagedProcessStatus.RUNNING,
            LocalManagedProcessStatus.PAUSED,
        }:
            return None
        if process_state.pid is not None and not self._process_exists(process_state.pid):
            return None
        return process_state

    def _current_run_started_at(
        self,
        process_state: LocalManagedProcessState | None,
    ) -> datetime | None:
        active_process = self._active_process_state(process_state)
        if active_process is None:
            return None
        return active_process.started_at

    def _event_not_before(
        self,
        process_state: LocalManagedProcessState | None,
    ) -> datetime | None:
        run_started_at = self._current_run_started_at(process_state)
        if run_started_at is not None:
            return run_started_at
        if process_state is None:
            return None
        if process_state.status == LocalManagedProcessStatus.STOPPED:
            return process_state.updated_at
        return None

    def _selected_runtime_account_mode(
        self,
        process_state: LocalManagedProcessState | None,
    ) -> LocalRuntimeAccountMode:
        active_process = self._active_process_state(process_state)
        if active_process is not None:
            try:
                return LocalRuntimeAccountMode(str(active_process.mode_label).upper())
            except ValueError:
                pass
        runtime_mode_state = self.load_runtime_mode_state()
        if runtime_mode_state is not None:
            return runtime_mode_state.current_mode
        return self.config.default_runtime_mode

    def _managed_command_for_mode(self, mode: LocalRuntimeAccountMode):
        if mode == LocalRuntimeAccountMode.PAPER:
            return self.config.start_paper_command
        if mode == LocalRuntimeAccountMode.REAL:
            return self.config.start_real_command
        return self.config.start_demo_command

    def _resolve_runtime_mode_name(
        self,
        process_state: LocalManagedProcessState | None,
    ) -> str:
        account_mode = self._selected_runtime_account_mode(process_state)
        command = self._managed_command_for_mode(account_mode)
        startup_mode = str(command.startup_self_check_mode or self.settings.app.mode.value).strip().lower()
        return startup_mode or self.settings.app.mode.value

    def _resolve_runtime_logs_dir(self, runtime_mode_name: str) -> Path:
        current_logs_dir = self.settings.monitoring.logs_dir
        root_logs_dir = self.settings.root_path / "logs"
        if (
            current_logs_dir == root_logs_dir
            or current_logs_dir == root_logs_dir / self.settings.app.mode.value
            or current_logs_dir.parent == root_logs_dir
        ):
            return root_logs_dir / runtime_mode_name
        return current_logs_dir

    def _runtime_settings(
        self,
        process_state: LocalManagedProcessState | None,
    ) -> AppSettings:
        runtime_mode_name = self._resolve_runtime_mode_name(process_state)
        active_process = self._active_process_state(process_state)
        if active_process is None or runtime_mode_name == self.settings.app.mode.value:
            return self.settings
        cached = self._runtime_settings_cache.get(runtime_mode_name)
        if cached is not None:
            return cached
        runtime_settings = load_settings(
            mode=runtime_mode_name,
            config_dir=self.settings.root_path / "config",
            env_file=self.settings.root_path / ".env",
        )
        runtime_settings.execution.bridge_inbound_dir = self.settings.execution.bridge_inbound_dir
        runtime_settings.execution.bridge_outbound_dir = self.settings.execution.bridge_outbound_dir
        runtime_settings.monitoring.audit_db_path = self.settings.monitoring.audit_db_path
        runtime_settings.monitoring.logs_dir = self._resolve_runtime_logs_dir(runtime_mode_name)
        runtime_settings.risk.kill_switch_file = self.settings.risk.kill_switch_file
        runtime_settings.risk.daily_pnl_state_file = self.settings.risk.daily_pnl_state_file
        self._runtime_settings_cache[runtime_mode_name] = runtime_settings
        return runtime_settings

    @staticmethod
    def _parse_record_timestamp(raw_value: Any) -> datetime | None:
        if not isinstance(raw_value, str) or not raw_value.strip():
            return None
        normalized = raw_value.strip().replace("Z", "+00:00")
        try:
            return ensure_utc(datetime.fromisoformat(normalized))
        except ValueError:
            return None

    def _record_timestamp(self, record: dict[str, Any]) -> datetime | None:
        for key in ("timestamp", "created_at", "updated_at", "checked_at"):
            parsed = self._parse_record_timestamp(record.get(key))
            if parsed is not None:
                return parsed
        decision = record.get("decision")
        if isinstance(decision, dict):
            parsed = self._parse_record_timestamp(decision.get("timestamp"))
            if parsed is not None:
                return parsed
        payload = record.get("payload")
        if isinstance(payload, dict):
            for key in ("timestamp", "created_at", "updated_at", "checked_at"):
                parsed = self._parse_record_timestamp(payload.get(key))
                if parsed is not None:
                    return parsed
        return None

    def _record_is_current_run(
        self,
        record: dict[str, Any],
        *,
        not_before: datetime | None,
    ) -> bool:
        if not_before is None:
            return True
        record_timestamp = self._record_timestamp(record)
        if record_timestamp is None:
            return True
        return record_timestamp >= ensure_utc(not_before)

    def build_status_view(self) -> dict[str, Any]:
        process_state = self.load_process_state()
        runtime_settings = self._runtime_settings(process_state)
        run_started_at = self._event_not_before(process_state)
        latest_state_raw = self._load_latest_state(
            raw=True,
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        latest_state = self._load_latest_state(
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        watermark = self._load_latest_watermark(
            runtime_settings=runtime_settings,
            latest_state=latest_state_raw,
        )
        unreconciled = self._load_unreconciled(runtime_settings=runtime_settings)
        latest_failover = self._load_latest_audit_event(
            "failover_event",
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        latest_startup = self._load_latest_audit_event(
            "startup_self_check",
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        latest_codex_interaction = self._load_latest_codex_interaction(
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        codex_auth = self._load_codex_auth_status(runtime_settings=runtime_settings)
        latest_news_gate = self._load_latest_news_gate_summary(
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        control_plane = self._control_plane_status()
        local_analysis_agents = self._load_local_analysis_agents_summary()
        telegram_notifications = self._load_telegram_notification_status(runtime_settings=runtime_settings)
        autostart_status = self.load_autostart_status()
        opportunity_state = self._load_opportunity_state()
        daily_pnl_management, blocking_summary, operator_policy_state = self._load_policy_state_context(
            runtime_settings=runtime_settings,
            latest_state=latest_state_raw,
            latest_failover=latest_failover,
            latest_startup=latest_startup,
            latest_codex_interaction=latest_codex_interaction,
            latest_news_gate=latest_news_gate,
        )
        runtime_mode_control = self._load_runtime_mode_control(process_state=process_state)
        return {
            "generated_at": utc_now().isoformat(),
            "command_center": {
                "enabled": self.config.enabled,
                "workspace": self.config.workspace,
                "repo_root": str(self.config.repo_root),
                "local_only": self.config.local_only,
                "auth_required": self.config.auth_required,
                "auth_token_configured": bool(self.config.auth_token_sha256),
                "allowed_requesters": list(self.config.allowed_requesters),
                "allowed_channels": list(self.config.allowed_channels),
                "approval_ttl_minutes": self.config.approval_ttl_minutes,
                "command_audit_log": str(self.config.command_audit_log),
                "gateway_enabled": self.config.gateway_enabled,
                "gateway_heartbeat_file": str(self.config.gateway_heartbeat_file),
                "heartbeat_stale_after_seconds": self.config.heartbeat_stale_after_seconds,
                "degraded_mode": self.config.degraded_mode,
            },
            "telegram_delivery_scope": {
                "coordinator_only": True,
                "agent_direct_messages": False,
            },
            "control_plane_status": control_plane.to_dict(),
            "process_state": process_state.to_dict() if process_state is not None else None,
            "kill_switch": self._kill_switch_view(),
            "terminal_status": self.bridge.read_terminal_status(),
            "latest_state": latest_state,
            "latest_watermark": watermark,
            "latest_failover_event": latest_failover,
            "current_failover_mode": self._extract_failover_mode(latest_failover),
            "latest_codex_interaction": latest_codex_interaction,
            "codex_auth_status": codex_auth.get("codex_auth_status"),
            "codex_auth_mode": codex_auth.get("codex_auth_mode"),
            "codex_limit_status": codex_auth.get("codex_limit_status"),
            "codex_last_error": codex_auth.get("codex_last_error"),
            "codex_auth_monitor": codex_auth,
            "codex_operator_help": codex_auth.get("operator_help"),
            "codex_launcher_paths": codex_auth.get("launcher_paths"),
            "latest_news_gate_decision": latest_news_gate["decision"],
            "latest_analysis_chain": latest_news_gate["analysis_chain"],
            "local_analysis_agents": local_analysis_agents,
            "telegram_notifications": telegram_notifications,
            "autostart_status": autostart_status,
            "opportunity_state": opportunity_state,
            "daily_pnl_management": daily_pnl_management,
            "runtime_mode_control": runtime_mode_control,
            "blocking_summary": blocking_summary,
            "operator_policy_state": operator_policy_state,
            "account_summary": self.build_account_summary_view().get("account_summary"),
            "performance_summary": self.build_performance_summary_view().get("performance_summary"),
            "daily_risk_summary": self.build_daily_risk_summary_view().get("daily_risk_summary"),
            "symbols_summary": self.build_symbols_summary_view().get("symbols_summary"),
            "market_focus": self.build_market_focus_view().get("market_focus"),
            "market_universe": self.build_market_universe_view().get("market_universe"),
            "opportunity_ranking": self.build_opportunity_ranking_view().get("opportunity_ranking"),
            "context_state": self.build_context_state_view().get("context_state"),
            "recent_trades": self.build_recent_trades_view().get("recent_trades"),
            "codex_budget": self.build_codex_budget_view().get("codex_budget"),
            "monitoring_only_state": {
                "active": bool(operator_policy_state.get("monitoring_only", False)),
                "reason": operator_policy_state.get("current_blocker_summary", "Runtime status not available."),
            },
            "unreconciled_count": len(unreconciled),
            "reconciliation_counts": self._load_reconciliation_counts(runtime_settings=runtime_settings),
            "unreconciled_decisions": unreconciled[:5],
        }

    def build_health_view(self) -> dict[str, Any]:
        process_state = self.load_process_state()
        runtime_settings = self._runtime_settings(process_state)
        run_started_at = self._event_not_before(process_state)
        checks: list[HealthCheckResult] = [
            self.health_checker.check_runtime_mode(mode=runtime_settings.app.mode.value)
        ]
        latest_state = self._load_latest_state(
            raw=True,
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        control_plane = self._control_plane_status()
        checks.append(
            self.health_checker.check_control_plane(
                component="local_control_health",
                enabled=control_plane.enabled,
                available=control_plane.available,
                local_only=control_plane.local_only,
                degraded_mode=control_plane.degraded_mode,
                reason_codes=control_plane.reason_codes,
                workspace=control_plane.workspace,
                repo_root=str(control_plane.repo_root),
                heartbeat_age_seconds=control_plane.heartbeat_age_seconds,
                max_heartbeat_age_seconds=self.config.heartbeat_stale_after_seconds,
            )
        )

        if latest_state is None:
            checks.append(
                HealthCheckResult(
                    component="bridge_state",
                    status=HealthStatus.CRITICAL,
                    timestamp=utc_now(),
                    reason_codes=("STATE_FILE_MISSING",),
                    summary="No fresh bridge state is available.",
                )
            )
        else:
            terminal = latest_state.terminal_status
            checks.append(
                self.health_checker.check_mt5_terminal(
                    connected=terminal.connected,
                    trade_allowed=terminal.trade_allowed,
                    expert_enabled=terminal.expert_enabled,
                    quote_age_seconds=terminal.quote_age_seconds,
                    max_quote_age_seconds=max(1, int(runtime_settings.app.loop_interval_seconds) + 15),
                    mode=runtime_settings.app.mode.value,
                )
            )
            checks.append(
                self.health_checker.check_account_connectivity(
                    connected=terminal.connected,
                    balance=latest_state.balance,
                    equity=latest_state.equity,
                    free_margin=latest_state.free_margin,
                )
            )
            checks.append(
                self.health_checker.check_market_data(
                    market_timestamp=latest_state.timestamp,
                    max_stale_seconds=max(30, int(runtime_settings.app.loop_interval_seconds) + 30),
                    spread_points=latest_state.spread,
                    max_spread_points=float(
                        runtime_settings.risk.max_spread_points_by_symbol.get(
                            latest_state.symbol,
                            runtime_settings.risk.max_spread_points_by_symbol.get("default", 9999.0),
                        )
                    ),
                    mode=runtime_settings.app.mode.value,
                )
            )

        if process_state is not None and process_state.status == LocalManagedProcessStatus.FAILED:
            checks.append(
                HealthCheckResult(
                    component="managed_process",
                    status=HealthStatus.WARN,
                    timestamp=utc_now(),
                    reason_codes=("MANAGED_PROCESS_FAILED",),
                    metrics=process_state.to_dict(),
                    summary="Managed process state is FAILED.",
                )
            )

        snapshot = self.health_checker.snapshot(mode=runtime_settings.app.mode.value, checks=checks)
        return snapshot.to_dict()

    def build_watermarks_view(self, *, limit: int = 20) -> dict[str, Any]:
        store = BridgeReconciliationStore(self.settings.monitoring.audit_db_path)
        try:
            rows = store.list_runtime_watermarks(limit=limit)
        finally:
            store.close()
        records = []
        for row in rows:
            metadata = json.loads(str(row["metadata_json"]))
            records.append(
                {
                    "scope": str(row["scope"]),
                    "watermark_timestamp": str(row["watermark_timestamp"]),
                    "updated_at": str(row["updated_at"]),
                    "metadata": metadata,
                }
            )
        return {"generated_at": utc_now().isoformat(), "watermarks": records}

    def build_codex_status_view(self) -> dict[str, Any]:
        process_state = self.load_process_state()
        runtime_settings = self._runtime_settings(process_state)
        codex_auth = self._load_codex_auth_status(runtime_settings=runtime_settings)
        return {
            "generated_at": utc_now().isoformat(),
            "codex_auth_status": codex_auth.get("codex_auth_status"),
            "codex_auth_mode": codex_auth.get("codex_auth_mode"),
            "codex_limit_status": codex_auth.get("codex_limit_status"),
            "codex_last_error": codex_auth.get("codex_last_error"),
            "codex_model": codex_auth.get("codex_model"),
            "codex_budget_state": codex_auth.get("codex_budget_state"),
            "codex_tokens_remaining": codex_auth.get("codex_tokens_remaining"),
            "codex_budget_source": codex_auth.get("codex_budget_source"),
            "codex_budget_summary": codex_auth.get("codex_budget_summary"),
            "last_transition_state": codex_auth.get("last_transition_state"),
            "last_transition_at": codex_auth.get("last_transition_at"),
            "codex_auth_monitor": codex_auth,
            "codex_operator_help": codex_auth.get("operator_help"),
            "codex_launcher_paths": codex_auth.get("launcher_paths"),
        }

    def build_codex_login_help_view(self) -> dict[str, Any]:
        payload = self.build_codex_status_view()
        payload["codex_login_help"] = payload.get("codex_operator_help")
        return payload

    def build_codex_slots_view(self) -> dict[str, Any]:
        """Return per-function Codex slot pool status for Telegram display."""
        from integrations.codex_function_slots import (
            CodexFunctionSlotStore,
            default_function_slot_store_path,
            CODEX_FUNCTION_LABELS,
        )
        store = CodexFunctionSlotStore(
            default_function_slot_store_path(self.settings.root_path),
        )
        status = store.slot_status()
        # Build operator-friendly launcher hints
        launcher_hints = {
            "news": "scripts/codex_login_news.cmd",
            "live_analysis": "scripts/codex_login_analysis.cmd",
            "market_decision": "scripts/codex_login_decision.cmd",
        }
        for fn_key in status.get("functions", {}):
            fn_data = status["functions"][fn_key]
            fn_data["launcher_hint"] = launcher_hints.get(fn_key, "")
            fn_data["env_var_prefix"] = {
                "news": "CODEX_NEWS_KEY_",
                "live_analysis": "CODEX_ANALYSIS_KEY_",
                "market_decision": "CODEX_DECISION_KEY_",
            }.get(fn_key, f"CODEX_{fn_key.upper()}_KEY_")
        return {
            "generated_at": status.get("generated_at"),
            "codex_function_slots": status.get("functions", {}),
            "set_slot_command": "/codex-set-slot-key <funcion> <n> <ENV_VAR>",
            "valid_functions": [f.value for f in __import__("integrations.codex_function_slots", fromlist=["CodexFunction"]).CodexFunction],
        }

    def build_account_summary_view(self) -> dict[str, Any]:
        process_state = self.load_process_state()
        runtime_settings = self._runtime_settings(process_state)
        run_started_at = self._event_not_before(process_state)
        runtime_mode_control = self._load_runtime_mode_control(process_state=process_state)
        latest_state = self._load_latest_state(
            raw=True,
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        latest_failover = self._load_latest_audit_event(
            "failover_event",
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        latest_startup = self._load_latest_audit_event(
            "startup_self_check",
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        latest_codex_interaction = self._load_latest_codex_interaction(
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        latest_news_gate = self._load_latest_news_gate_summary(
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        daily_pnl_management, blocking_summary, operator_policy_state = self._load_policy_state_context(
            runtime_settings=runtime_settings,
            latest_state=latest_state,
            latest_failover=latest_failover,
            latest_startup=latest_startup,
            latest_codex_interaction=latest_codex_interaction,
            latest_news_gate=latest_news_gate,
        )
        opportunity_state = self._load_opportunity_state() or {}
        selection = opportunity_state.get("selection", {}) if isinstance(opportunity_state, dict) else {}
        open_positions = list(latest_state.open_positions) if latest_state is not None else []
        open_position_symbols = sorted({str(position.symbol).upper() for position in open_positions})
        active_symbols = sorted(
            {
                *open_position_symbols,
                *(
                    [str(latest_state.symbol).upper()]
                    if latest_state is not None and str(latest_state.symbol).strip()
                    else []
                ),
            }
        )
        floating_pnl = (
            round(sum(float(position.profit) for position in open_positions), 2)
            if latest_state is not None
            else None
        )
        return {
            "generated_at": utc_now().isoformat(),
            "daily_pnl_management": daily_pnl_management,
            "blocking_summary": blocking_summary,
            "operator_policy_state": operator_policy_state,
            "account_summary": {
                "balance": None if latest_state is None else round(float(latest_state.balance), 2),
                "equity": None if latest_state is None else round(float(latest_state.equity), 2),
                "free_margin": None if latest_state is None else round(float(latest_state.free_margin), 2),
                "strategy_capital_usd": runtime_settings.risk.strategy_capital_usd,
                "current_mode": runtime_mode_control.get("active_mode") or runtime_mode_control.get("current_mode"),
                "active_symbols": active_symbols,
                "open_positions_count": len(open_positions),
                "open_position_symbols": open_position_symbols,
                "trading_enabled_today": bool(operator_policy_state.get("trading_enabled_today", True)),
                "daily_stop_policy_enabled": bool(operator_policy_state.get("daily_stop_policy_enabled", False)),
                "daily_stop_triggered": bool(operator_policy_state.get("daily_stop_triggered", False)),
                "daily_stop_state": operator_policy_state.get("daily_stop_state"),
                "close_only_after_stop": bool(operator_policy_state.get("close_only_after_stop", False)),
                "close_only_active": bool(operator_policy_state.get("close_only_active", False)),
                "monitoring_only": bool(operator_policy_state.get("monitoring_only", False)),
                "new_entries_allowed": bool(operator_policy_state.get("new_entries_allowed", False)),
                "current_blocker_summary": operator_policy_state.get("current_blocker_summary"),
                "hard_block_active": bool(operator_policy_state.get("hard_block_active", False)),
                "hard_block_source": operator_policy_state.get("hard_block_source"),
                "hard_block_summary": operator_policy_state.get("hard_block_summary"),
                "soft_context_active": bool(operator_policy_state.get("soft_context_active", False)),
                "soft_context_summary": operator_policy_state.get("soft_context_summary"),
                "informational_warning_codes": list(operator_policy_state.get("informational_warning_codes", [])),
                "operator_action": operator_policy_state.get("operator_action"),
                "floating_pnl": floating_pnl,
                "current_chart_symbol": None if latest_state is None else latest_state.symbol,
                "current_chart_timeframe": None if latest_state is None else latest_state.timeframe,
                "primary_focus_symbol": selection.get("primary_focus_symbol"),
                "secondary_watch_symbols": list(selection.get("secondary_watch_symbols", []))
                if isinstance(selection, dict)
                else [],
                "focus_reason": selection.get("reason"),
                "focus_limitation": selection.get("limiting_summary"),
                "operational_blocker": blocking_summary.get("operational_blocker"),
                "contextual_blocker": blocking_summary.get("contextual_blocker"),
                "data_source_mode": str(runtime_settings.app.mode.value).upper(),
            },
        }

    def build_performance_summary_view(self) -> dict[str, Any]:
        process_state = self.load_process_state()
        runtime_settings = self._runtime_settings(process_state)
        run_started_at = self._event_not_before(process_state)
        daily_pnl_management = self._load_daily_pnl_management(runtime_settings=runtime_settings)
        latest_state = self._load_latest_state(
            raw=True,
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        today_trades = self._load_closed_trade_records_for_current_day(
            daily_pnl_management,
            runtime_settings=runtime_settings,
            not_before=run_started_at,
            limit=200,
        )
        recent_trades = self._load_closed_trade_records(
            runtime_settings=runtime_settings,
            not_before=run_started_at,
            limit=25,
        )
        wins = sum(1 for item in today_trades if float(item.get("pnl") or 0.0) > 0.0)
        losses = sum(1 for item in today_trades if float(item.get("pnl") or 0.0) < 0.0)
        closed_count = len(today_trades)
        floating_pnl = (
            round(sum(float(position.profit) for position in latest_state.open_positions), 2)
            if latest_state is not None
            else None
        )
        best_trade = max(today_trades, key=lambda item: float(item.get("pnl") or 0.0), default=None)
        worst_trade = min(today_trades, key=lambda item: float(item.get("pnl") or 0.0), default=None)
        last_closed_trade = recent_trades[0] if recent_trades else None
        realized_pnl_today = (
            round(float(daily_pnl_management.get("today_pnl_realized_usd", 0.0)), 2)
            if isinstance(daily_pnl_management, dict)
            else round(sum(float(item.get("pnl") or 0.0) for item in today_trades), 2)
        )
        return {
            "generated_at": utc_now().isoformat(),
            "performance_summary": {
                "trades_closed_today": closed_count,
                "wins": wins,
                "losses": losses,
                "win_rate": 0.0 if closed_count == 0 else round(wins / closed_count, 4),
                "realized_pnl_today": realized_pnl_today,
                "floating_pnl": floating_pnl,
                "best_trade_today": self._trade_summary_card(best_trade),
                "worst_trade_today": self._trade_summary_card(worst_trade),
                "last_closed_trade": self._trade_summary_card(last_closed_trade),
                "data_source_mode": str(runtime_settings.app.mode.value).upper(),
            },
        }

    def build_daily_risk_summary_view(self) -> dict[str, Any]:
        process_state = self.load_process_state()
        runtime_settings = self._runtime_settings(process_state)
        run_started_at = self._event_not_before(process_state)
        latest_state = self._load_latest_state(
            raw=True,
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        latest_failover = self._load_latest_audit_event(
            "failover_event",
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        latest_startup = self._load_latest_audit_event(
            "startup_self_check",
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        latest_codex_interaction = self._load_latest_codex_interaction(
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        latest_news_gate = self._load_latest_news_gate_summary(
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        daily_pnl_management, blocking_summary, operator_policy_state = self._load_policy_state_context(
            runtime_settings=runtime_settings,
            latest_state=latest_state,
            latest_failover=latest_failover,
            latest_startup=latest_startup,
            latest_codex_interaction=latest_codex_interaction,
            latest_news_gate=latest_news_gate,
        )
        opportunity_state = self._load_opportunity_state() or {}
        selection = opportunity_state.get("selection", {}) if isinstance(opportunity_state, dict) else {}
        if not isinstance(daily_pnl_management, dict):
            return {
                "generated_at": utc_now().isoformat(),
                "daily_pnl_management": daily_pnl_management,
                "blocking_summary": blocking_summary,
                "operator_policy_state": operator_policy_state,
                "daily_risk_summary": {
                    "available": False,
                    "message": "UNAVAILABLE",
                },
            }
        today_pnl = round(float(daily_pnl_management.get("today_pnl_realized_usd", 0.0)), 2)
        target = round(float(daily_pnl_management.get("daily_profit_target_usd", 0.0)), 2)
        loss_limit = round(float(daily_pnl_management.get("daily_loss_limit_usd", 0.0)), 2)
        stop_reason = daily_pnl_management.get("stop_reason_code")
        return {
            "generated_at": utc_now().isoformat(),
            "daily_pnl_management": daily_pnl_management,
            "blocking_summary": blocking_summary,
            "operator_policy_state": operator_policy_state,
            "daily_risk_summary": {
                "daily_profit_target_usd": target,
                "daily_loss_limit_usd": loss_limit,
                "today_pnl_realized_usd": today_pnl,
                "daily_stop_policy_enabled": bool(operator_policy_state.get("daily_stop_policy_enabled", False)),
                "daily_stop_triggered": bool(operator_policy_state.get("daily_stop_triggered", False)),
                "daily_stop_state": operator_policy_state.get("daily_stop_state"),
                "target_reached": bool(stop_reason == "DAILY_PROFIT_TARGET_REACHED" or today_pnl >= target),
                "loss_limit_reached": bool(stop_reason == "DAILY_LOSS_LIMIT_REACHED" or today_pnl <= -loss_limit),
                "remaining_distance_to_target_usd": round(
                    float(daily_pnl_management.get("remaining_profit_to_target_usd", max(target - today_pnl, 0.0))),
                    2,
                ),
                "remaining_distance_to_loss_limit_usd": round(
                    float(daily_pnl_management.get("remaining_loss_capacity_usd", max(loss_limit + min(0.0, today_pnl), 0.0))),
                    2,
                ),
                "trading_enabled_today": bool(operator_policy_state.get("trading_enabled_today", True)),
                "monitoring_only": bool(operator_policy_state.get("monitoring_only", False)),
                "new_entries_allowed": bool(operator_policy_state.get("new_entries_allowed", False)),
                "close_only_after_stop": bool(operator_policy_state.get("close_only_after_stop", False)),
                "close_only_active": bool(operator_policy_state.get("close_only_active", False)),
                "current_blocker_summary": operator_policy_state.get("current_blocker_summary"),
                "hard_block_active": bool(operator_policy_state.get("hard_block_active", False)),
                "hard_block_source": operator_policy_state.get("hard_block_source"),
                "hard_block_summary": operator_policy_state.get("hard_block_summary"),
                "soft_context_active": bool(operator_policy_state.get("soft_context_active", False)),
                "soft_context_summary": operator_policy_state.get("soft_context_summary"),
                "informational_warning_codes": list(operator_policy_state.get("informational_warning_codes", [])),
                "operator_action": operator_policy_state.get("operator_action"),
                "stop_reason_code": stop_reason,
                "close_only_mode": bool(daily_pnl_management.get("close_only_mode", False)),
                "resume_on_next_day": bool(daily_pnl_management.get("resume_on_next_day", True)),
                "trading_day": daily_pnl_management.get("trading_day"),
                "primary_focus_symbol": selection.get("primary_focus_symbol"),
                "focus_reason": selection.get("reason"),
                "focus_limitation": selection.get("limiting_summary"),
                "operational_blocker": blocking_summary.get("operational_blocker"),
                "contextual_blocker": blocking_summary.get("contextual_blocker"),
                "data_source_mode": str(runtime_settings.app.mode.value).upper(),
            },
        }

    def _load_policy_state_context(
        self,
        *,
        runtime_settings: AppSettings,
        latest_state: StateMessage | dict[str, Any] | None,
        latest_failover: dict[str, Any] | None,
        latest_startup: dict[str, Any] | None,
        latest_codex_interaction: dict[str, Any] | None,
        latest_news_gate: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, dict[str, Any], dict[str, Any]]:
        daily_pnl_management = self._load_daily_pnl_management(runtime_settings=runtime_settings)
        blocking_summary = self._build_blocking_summary(
            latest_failover=latest_failover,
            latest_startup=latest_startup,
            latest_news_gate=latest_news_gate,
            latest_codex_interaction=latest_codex_interaction,
            daily_pnl_management=daily_pnl_management,
            latest_state=latest_state,
            runtime_settings=runtime_settings,
        )
        operator_policy_state = self._build_operator_policy_state(
            blocking_summary=blocking_summary,
            daily_pnl_management=daily_pnl_management,
        )
        return daily_pnl_management, blocking_summary, operator_policy_state

    def build_symbols_summary_view(self) -> dict[str, Any]:
        process_state = self.load_process_state()
        runtime_settings = self._runtime_settings(process_state)
        run_started_at = self._event_not_before(process_state)
        latest_state = self._load_latest_state(
            raw=True,
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        daily_pnl_management = self._load_daily_pnl_management(runtime_settings=runtime_settings)
        latest_failover = self._load_latest_audit_event(
            "failover_event",
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        latest_startup = self._load_latest_audit_event(
            "startup_self_check",
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        latest_codex_interaction = self._load_latest_codex_interaction(
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        latest_news_gate = self._load_latest_news_gate_summary(
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        blocking_summary = self._build_blocking_summary(
            latest_failover=latest_failover,
            latest_startup=latest_startup,
            latest_news_gate=latest_news_gate,
            latest_codex_interaction=latest_codex_interaction,
            daily_pnl_management=daily_pnl_management,
            latest_state=latest_state,
            runtime_settings=runtime_settings,
        )
        opportunity_state = self._load_opportunity_state() or {}
        selection = opportunity_state.get("selection", {}) if isinstance(opportunity_state, dict) else {}
        rankings = opportunity_state.get("rankings", []) if isinstance(opportunity_state, dict) else []
        open_positions = list(latest_state.open_positions) if latest_state is not None else []
        current_symbol = (
            str(latest_state.symbol).upper()
            if latest_state is not None and str(latest_state.symbol).strip()
            else str(runtime_settings.broker.symbol).upper()
        )
        current_timeframe = (
            str(latest_state.timeframe)
            if latest_state is not None and str(latest_state.timeframe).strip()
            else str(runtime_settings.broker.timeframe)
        )
        monitored_symbols = [current_symbol] if current_symbol else []
        open_position_symbols = sorted({str(position.symbol).upper() for position in open_positions})
        return {
            "generated_at": utc_now().isoformat(),
            "symbols_summary": {
                "allowed_symbols_today": (
                    list(daily_pnl_management.get("allowed_symbols_today", []))
                    if isinstance(daily_pnl_management, dict)
                    else list(runtime_settings.risk.allowed_symbols)
                ),
                "currently_monitored_symbols": monitored_symbols,
                "current_chart_symbol": current_symbol or None,
                "current_chart_timeframe": current_timeframe or None,
                "open_position_symbols": open_position_symbols,
                "current_symbol_eligible_today": bool(blocking_summary.get("symbol_allowed_today", True)),
                "configured_market_universe": list(opportunity_state.get("configured_universe", []))
                if isinstance(opportunity_state, dict)
                else list(runtime_settings.risk.allowed_symbols),
                "active_watchlist": list(opportunity_state.get("active_watchlist", []))
                if isinstance(opportunity_state, dict)
                else list(runtime_settings.risk.allowed_symbols),
                "primary_focus_symbol": selection.get("primary_focus_symbol"),
                "secondary_watch_symbols": list(selection.get("secondary_watch_symbols", []))
                if isinstance(selection, dict)
                else [],
                "selection_action": selection.get("action"),
                "selection_reason": selection.get("reason"),
                "selection_limitation": selection.get("limiting_summary"),
                "top_ranked_symbols": list(rankings[:5]) if isinstance(rankings, list) else [],
                "current_context_summary": opportunity_state.get("current_context_summary")
                if isinstance(opportunity_state, dict)
                else None,
                "current_execution_summary": opportunity_state.get("current_execution_summary")
                if isinstance(opportunity_state, dict)
                else None,
                "data_source_mode": str(runtime_settings.app.mode.value).upper(),
            },
        }

    def build_market_universe_view(self) -> dict[str, Any]:
        process_state = self.load_process_state()
        runtime_settings = self._runtime_settings(process_state)
        opportunity_state = self._load_opportunity_state() or {}
        symbols_summary = self.build_symbols_summary_view().get("symbols_summary", {})
        return {
            "generated_at": utc_now().isoformat(),
            "market_universe": {
                "configured_universe": list(opportunity_state.get("configured_universe", []))
                if isinstance(opportunity_state, dict)
                else list(runtime_settings.risk.allowed_symbols),
                "active_watchlist": list(opportunity_state.get("active_watchlist", []))
                if isinstance(opportunity_state, dict)
                else list(runtime_settings.risk.allowed_symbols),
                "disabled_symbols_today": list(opportunity_state.get("disabled_symbols_today", []))
                if isinstance(opportunity_state, dict)
                else [],
                "primary_focus_symbol": symbols_summary.get("primary_focus_symbol"),
                "secondary_watch_symbols": symbols_summary.get("secondary_watch_symbols"),
                "data_source_mode": str(runtime_settings.app.mode.value).upper(),
            },
        }

    def build_market_focus_view(self) -> dict[str, Any]:
        process_state = self.load_process_state()
        runtime_settings = self._runtime_settings(process_state)
        opportunity_state = self._load_opportunity_state() or {}
        selection = opportunity_state.get("selection", {}) if isinstance(opportunity_state, dict) else {}
        return {
            "generated_at": utc_now().isoformat(),
            "market_focus": {
                "primary_focus_symbol": selection.get("primary_focus_symbol"),
                "secondary_watch_symbols": list(selection.get("secondary_watch_symbols", []))
                if isinstance(selection, dict)
                else [],
                "selection_action": selection.get("action"),
                "reason": selection.get("reason"),
                "limiting_summary": selection.get("limiting_summary"),
                "changed": bool(selection.get("changed", False)) if isinstance(selection, dict) else False,
                "changed_from_symbol": selection.get("changed_from_symbol"),
                "selected_score": selection.get("selected_score"),
                "data_source_mode": str(runtime_settings.app.mode.value).upper(),
            },
        }

    def build_opportunity_ranking_view(self) -> dict[str, Any]:
        process_state = self.load_process_state()
        runtime_settings = self._runtime_settings(process_state)
        opportunity_state = self._load_opportunity_state() or {}
        rankings = opportunity_state.get("rankings", []) if isinstance(opportunity_state, dict) else []
        return {
            "generated_at": utc_now().isoformat(),
            "opportunity_ranking": {
                "count": len(rankings) if isinstance(rankings, list) else 0,
                "rankings": list(rankings[:5]) if isinstance(rankings, list) else [],
                "data_source_mode": str(runtime_settings.app.mode.value).upper(),
            },
        }

    def build_market_rotation_view(self) -> dict[str, Any]:
        process_state = self.load_process_state()
        runtime_settings = self._runtime_settings(process_state)
        opportunity_state = self._load_opportunity_state() or {}
        selection = opportunity_state.get("selection", {}) if isinstance(opportunity_state, dict) else {}
        return {
            "generated_at": utc_now().isoformat(),
            "market_rotation": {
                "last_rotation_reason": opportunity_state.get("last_rotation_reason")
                if isinstance(opportunity_state, dict)
                else None,
                "last_rotation_at": opportunity_state.get("last_rotation_at")
                if isinstance(opportunity_state, dict)
                else None,
                "selection_action": selection.get("action"),
                "changed": bool(selection.get("changed", False)) if isinstance(selection, dict) else False,
                "changed_from_symbol": selection.get("changed_from_symbol"),
                "current_focus_symbol": selection.get("primary_focus_symbol"),
                "reason": selection.get("reason"),
                "data_source_mode": str(runtime_settings.app.mode.value).upper(),
            },
        }

    def build_context_state_view(self) -> dict[str, Any]:
        process_state = self.load_process_state()
        runtime_settings = self._runtime_settings(process_state)
        opportunity_state = self._load_opportunity_state() or {}
        rankings = opportunity_state.get("rankings", []) if isinstance(opportunity_state, dict) else []
        top = rankings[0] if isinstance(rankings, list) and rankings else {}
        return {
            "generated_at": utc_now().isoformat(),
            "context_state": {
                "current_context_summary": opportunity_state.get("current_context_summary")
                if isinstance(opportunity_state, dict)
                else None,
                "current_execution_summary": opportunity_state.get("current_execution_summary")
                if isinstance(opportunity_state, dict)
                else None,
                "news_context_quality": top.get("news_context_quality") if isinstance(top, dict) else None,
                "execution_feasibility": top.get("execution_feasibility") if isinstance(top, dict) else None,
                "risk_context_quality": top.get("risk_context_quality") if isinstance(top, dict) else None,
                "spread_penalty": top.get("spread_penalty") if isinstance(top, dict) else None,
                "data_source_mode": str(runtime_settings.app.mode.value).upper(),
            },
        }

    def build_recent_trades_view(self, *, limit: int = 5) -> dict[str, Any]:
        process_state = self.load_process_state()
        runtime_settings = self._runtime_settings(process_state)
        run_started_at = self._event_not_before(process_state)
        recent_trades = self._load_closed_trade_records(
            runtime_settings=runtime_settings,
            not_before=run_started_at,
            limit=limit,
        )
        return {
            "generated_at": utc_now().isoformat(),
            "recent_trades": {
                "count": len(recent_trades),
                "trades": recent_trades,
                "data_source_mode": str(runtime_settings.app.mode.value).upper(),
            },
        }

    def build_codex_budget_view(self) -> dict[str, Any]:
        process_state = self.load_process_state()
        runtime_settings = self._runtime_settings(process_state)
        codex_auth = self._load_codex_auth_status(runtime_settings=runtime_settings)
        operator_help = codex_auth.get("operator_help")
        launchers = codex_auth.get("launcher_paths")
        return {
            "generated_at": utc_now().isoformat(),
            "codex_budget": {
                "codex_auth_status": codex_auth.get("codex_auth_status"),
                "codex_auth_mode": codex_auth.get("codex_auth_mode"),
                "codex_limit_status": codex_auth.get("codex_limit_status"),
                "codex_last_error": codex_auth.get("codex_last_error"),
                "codex_model": codex_auth.get("codex_model"),
                "codex_budget_state": codex_auth.get("codex_budget_state", "UNKNOWN"),
                "codex_tokens_remaining": codex_auth.get("codex_tokens_remaining"),
                "codex_budget_source": codex_auth.get("codex_budget_source"),
                "codex_budget_summary": codex_auth.get("codex_budget_summary"),
                "last_transition_state": codex_auth.get("last_transition_state"),
                "last_transition_at": codex_auth.get("last_transition_at"),
                "operator_help": operator_help,
                "launcher_paths": launchers,
            },
        }

    def build_recent_decisions_view(self, *, limit: int | None = None) -> dict[str, Any]:
        effective_limit = limit or self.config.recent_decisions_limit
        connection = sqlite3.connect(self.settings.monitoring.audit_db_path)
        connection.row_factory = sqlite3.Row
        try:
            rows = connection.execute(
                """
                SELECT created_at, trace_id, event_type, level, payload_json
                FROM audit_events
                WHERE event_type IN ('signal', 'risk_decision', 'blocked_trade', 'execution_report', 'trade_intent')
                ORDER BY id DESC
                LIMIT ?
                """,
                (effective_limit,),
            ).fetchall()
        finally:
            connection.close()
        records = []
        for row in rows:
            payload = json.loads(str(row["payload_json"]))
            records.append(
                {
                    "created_at": str(row["created_at"]),
                    "trace_id": str(row["trace_id"]),
                    "event_type": str(row["event_type"]),
                    "level": str(row["level"]),
                    "payload": payload,
                }
            )
        return {"generated_at": utc_now().isoformat(), "records": records}

    def build_failover_state_view(self) -> dict[str, Any]:
        process_state = self.load_process_state()
        runtime_settings = self._runtime_settings(process_state)
        run_started_at = self._event_not_before(process_state)
        policy = load_failover_policy(
            runtime_settings.integrations.failover_policy_file,
            root_path=runtime_settings.root_path,
        )
        audit_logger = FailoverAuditLogger(policy.audit_log_path)
        queue_dir = policy.queue_dir
        queue_entries = sorted(queue_dir.glob("*.json"))
        latest_event = self._load_latest_audit_event(
            "failover_event",
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        latest_startup = self._load_latest_audit_event(
            "startup_self_check",
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        latest_codex_interaction = self._load_latest_codex_interaction(
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        reconciliation_counts = self._load_reconciliation_counts(runtime_settings=runtime_settings)
        control_plane = self._control_plane_status()
        latest_state = self._load_latest_state(
            raw=True,
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        controller = LLMFailoverController(policy)
        current_assessment = None
        if (
            latest_state is not None
            or (latest_startup is not None and latest_startup.get("payload"))
            or self.settings.integrations.local_control_enabled
        ):
            startup_payload = latest_startup.get("payload", {}) if latest_startup is not None else {}
            startup_runtime_reason_codes = extract_runtime_failover_startup_reason_codes(startup_payload)
            startup_nonblocking_reason_codes = extract_nonblocking_startup_reason_codes(startup_payload)
            startup_degraded = bool(startup_runtime_reason_codes)
            runtime_processes = list_runtime_processes(self.settings.root_path)
            snapshot = OperationalFailoverSnapshot(
                correlation_id="control-center-failover-view",
                timestamp=utc_now(),
                symbol=(
                    latest_state.symbol
                    if latest_state is not None and str(latest_state.symbol).strip()
                    else runtime_settings.broker.symbol
                ),
                requested_new_trade=True,
                has_open_positions=False,
                mt5_connected=None if latest_state is None else bool(latest_state.terminal_status.connected),
                bridge_message_age_seconds=(
                    None
                    if latest_state is None
                    else max(0.0, (utc_now() - latest_state.timestamp).total_seconds())
                ),
                max_bridge_message_age_seconds=max(30, int(runtime_settings.app.loop_interval_seconds) + 30),
                reconciliation_pending_count=reconciliation_counts["pending_count"],
                reconciliation_deferred_count=reconciliation_counts["deferred_count"],
                telegram_control_available=self._telegram_control_available(),
                startup_degraded=startup_degraded,
                startup_reason_codes=startup_runtime_reason_codes,
                duplicate_runtime_processes=len(runtime_processes),
                local_control_plane_available=(
                    control_plane.available if self.settings.integrations.local_control_enabled else None
                ),
                local_control_auth_configured=(
                    control_plane.auth_token_configured
                    if self.settings.integrations.local_control_enabled
                    and (control_plane.auth_required or control_plane.gateway_enabled)
                    else None
                ),
                metadata={
                    "startup_payload": startup_payload,
                    "startup_runtime_reason_codes": list(startup_runtime_reason_codes),
                    "startup_nonblocking_reason_codes": list(startup_nonblocking_reason_codes),
                    "runtime_process_count": len(runtime_processes),
                    "runtime_processes": runtime_processes[:5],
                },
            )
            decision = controller.evaluate_operational_snapshot(snapshot)
            current_assessment = None if decision is None else decision.to_dict()
        audit_summary = audit_logger.build_summary(queue_dir=queue_dir, limit=50)
        return {
            "generated_at": utc_now().isoformat(),
            "policy": {
                "default_mode": policy.default_mode.value,
                "stale_request_after_seconds": policy.stale_request_after_seconds,
                "critical_context_required_for_new_entries": policy.critical_context_required_for_new_entries,
                "reconciliation_pending_threshold": policy.reconciliation_pending_threshold,
                "reconciliation_deferred_threshold": policy.reconciliation_deferred_threshold,
                "duplicate_runtime_process_threshold": policy.duplicate_runtime_process_threshold,
                "queue_dir": str(queue_dir),
                "audit_log_path": str(policy.audit_log_path),
                "reason_mode_matrix": {
                    key: value.value for key, value in sorted(policy.reason_modes.items())
                },
            },
            "queue_depth": len(queue_entries),
            "latest_failover_event": latest_event,
            "latest_codex_interaction": latest_codex_interaction,
            "latest_startup_self_check": latest_startup,
            "audit_summary": audit_summary.to_dict(),
            "current_runtime_assessment": current_assessment,
            "control_plane_status": control_plane.to_dict(),
            "reconciliation_counts": reconciliation_counts,
        }

    def build_news_gate_view(self, *, limit: int = 5) -> dict[str, Any]:
        process_state = self.load_process_state()
        runtime_settings = self._runtime_settings(process_state)
        run_started_at = self._current_run_started_at(process_state)
        path = runtime_settings.monitoring.logs_dir / "news_gate_audit.jsonl"
        records = read_jsonl_tail(path, max_lines=200)
        latest = self._load_latest_news_gate_summary(
            runtime_settings=runtime_settings,
            not_before=run_started_at,
        )
        return {
            "generated_at": utc_now().isoformat(),
            "latest_decision": latest["decision"],
            "latest_analysis_chain": latest["analysis_chain"],
            "records": [
                record
                for record in records[-limit:]
                if not isinstance(record, dict) or self._record_is_current_run(record, not_before=run_started_at)
            ],
        }

    def build_reconciliation_view(self, *, limit: int = 10) -> dict[str, Any]:
        store = BridgeReconciliationStore(self.settings.monitoring.audit_db_path)
        try:
            recent = store.list_recent_reconciliation_results(limit=limit)
            pending = store.list_unreconciled_decisions()
        finally:
            store.close()
        approvals = self._load_reconciliation_approvals(limit=limit)
        return {
            "generated_at": utc_now().isoformat(),
            "recent_results": [
                {
                    "decision_id": str(row["decision_id"]),
                    "symbol": str(row["symbol"]),
                    "status": str(row["status"]),
                    "created_at": str(row["created_at"]),
                    "payload": json.loads(str(row["payload_json"])),
                }
                for row in recent
            ],
            "pending_results": [
                {
                    "decision_id": str(row["decision_id"]),
                    "symbol": str(row["symbol"]),
                    "action": str(row["action"]),
                    "created_at": str(row["created_at"]),
                    "valid_until": str(row["valid_until"]),
                }
                for row in pending[:limit]
            ],
            "operator_approvals": approvals,
        }

    def export_audit_bundle(self, *, limit: int | None = None) -> tuple[Path, dict[str, Any]]:
        effective_limit = max(1, min(limit or self.config.export_limit, self.config.export_limit))
        audit_records = read_jsonl_records(self.settings.monitoring.logs_dir / "audit_events.jsonl")[-effective_limit:]
        payload = {
            "generated_at": utc_now().isoformat(),
            "status": self.build_status_view(),
            "health": self.build_health_view(),
            "watermarks": self.build_watermarks_view(limit=effective_limit),
            "recent_decisions": self.build_recent_decisions_view(limit=effective_limit),
            "failover_state": self.build_failover_state_view(),
            "news_gate": self.build_news_gate_view(limit=min(10, effective_limit)),
            "reconciliation": self.build_reconciliation_view(limit=min(10, effective_limit)),
            "audit_records": audit_records,
        }
        timestamp = utc_now().strftime("%Y%m%dT%H%M%SZ")
        target = self.config.export_dir / f"control-center-audit-export-{timestamp}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(_json_safe(payload), indent=2, sort_keys=True), encoding="utf-8")
        return target, payload

    def load_process_state(self) -> LocalManagedProcessState | None:
        path = self.config.process_state_file
        if not path.exists():
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            return None
        state = LocalManagedProcessState.from_dict(payload)
        if state.pid is None or state.status == LocalManagedProcessStatus.STOPPED:
            return state
        if self._process_exists(state.pid):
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
        path.write_text(json.dumps(normalized.to_dict(), indent=2, sort_keys=True), encoding="utf-8")
        return normalized

    def load_runtime_mode_state(self) -> LocalRuntimeModeState | None:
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

    def load_autostart_status(self) -> dict[str, Any] | None:
        path = self.config.autostart_state_file
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return payload if isinstance(payload, dict) else None

    def _opportunity_state_path(self) -> Path:
        return self.settings.root_path / "data" / "control_center" / "opportunity_state.json"

    def _load_opportunity_state(self) -> dict[str, Any] | None:
        path = self._opportunity_state_path()
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return payload if isinstance(payload, dict) else None

    def _kill_switch_view(self) -> dict[str, Any]:
        path = self.settings.risk.kill_switch_file
        if not path.exists():
            return {"engaged": False, "path": str(path), "operator_note": ""}
        try:
            note = path.read_text(encoding="utf-8").strip()
        except OSError:
            note = ""
        return {"engaged": True, "path": str(path), "operator_note": note}

    def _load_latest_state(
        self,
        *,
        raw: bool = False,
        runtime_settings: AppSettings | None = None,
        not_before: datetime | None = None,
    ) -> dict[str, Any] | StateMessage | None:
        settings = runtime_settings or self.settings
        candidates = sorted(
            settings.execution.bridge_outbound_dir.glob("state_*.json"),
            key=lambda item: item.stat().st_mtime,
        )
        if not candidates:
            return None
        threshold = ensure_utc(not_before) if not_before is not None else None
        for latest in reversed(candidates):
            try:
                state = StateMessage.from_json(latest.read_text(encoding="utf-8"))
            except (OSError, ValueError, json.JSONDecodeError):
                continue
            if threshold is not None and ensure_utc(state.timestamp) < threshold:
                continue
            if raw:
                return state
            latest_bar_timestamp = state.recent_bars[-1].timestamp.isoformat() if state.recent_bars else None
            return {
                "path": str(latest),
                "message_id": state.message_id,
                "symbol": state.symbol,
                "timeframe": state.timeframe,
                "timestamp": state.timestamp.isoformat(),
                "latest_bar_timestamp": latest_bar_timestamp,
                "quote_age_seconds": state.terminal_status.quote_age_seconds,
                "connected": state.terminal_status.connected,
                "trade_allowed": state.terminal_status.trade_allowed,
            }
        return None

    def _load_latest_watermark(
        self,
        *,
        runtime_settings: AppSettings | None = None,
        latest_state: StateMessage | dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        settings = runtime_settings or self.settings
        store = BridgeReconciliationStore(settings.monitoring.audit_db_path)
        try:
            if isinstance(latest_state, StateMessage):
                symbol = str(latest_state.symbol)
                timeframe = str(latest_state.timeframe)
            elif isinstance(latest_state, dict):
                symbol = str(latest_state.get("symbol") or settings.broker.symbol)
                timeframe = str(latest_state.get("timeframe") or settings.broker.timeframe)
            else:
                symbol = str(settings.broker.symbol)
                timeframe = str(settings.broker.timeframe)
            watermark = store.get_bar_watermark(symbol, timeframe)
        finally:
            store.close()
        if watermark is None:
            return None
        timestamp, metadata = watermark
        return {
            "symbol": symbol,
            "timeframe": timeframe,
            "timestamp": timestamp.isoformat(),
            "metadata": metadata,
        }

    def _load_unreconciled(
        self,
        *,
        runtime_settings: AppSettings | None = None,
    ) -> list[dict[str, Any]]:
        settings = runtime_settings or self.settings
        store = BridgeReconciliationStore(settings.monitoring.audit_db_path)
        try:
            rows = store.list_unreconciled_decisions()
        finally:
            store.close()
        return [
            {
                "decision_id": str(row["decision_id"]),
                "symbol": str(row["symbol"]),
                "action": str(row["action"]),
                "created_at": str(row["created_at"]),
                "valid_until": str(row["valid_until"]),
            }
            for row in rows
        ]

    def _load_latest_audit_event(
        self,
        event_type: str,
        *,
        runtime_settings: AppSettings | None = None,
        not_before: datetime | None = None,
    ) -> dict[str, Any] | None:
        settings = runtime_settings or self.settings
        path = settings.monitoring.logs_dir / "audit_events.jsonl"
        records = read_jsonl_tail(path, max_lines=500)
        for record in reversed(records):
            if str(record.get("event_type")) == event_type and self._record_is_current_run(record, not_before=not_before):
                return record
        return None

    def _load_latest_codex_interaction(
        self,
        *,
        runtime_settings: AppSettings | None = None,
        not_before: datetime | None = None,
    ) -> dict[str, Any] | None:
        settings = runtime_settings or self.settings
        path = settings.monitoring.logs_dir / "codex_interactions.jsonl"
        records = read_jsonl_tail(path, max_lines=200)
        for record in reversed(records):
            if not isinstance(record, dict):
                continue
            if not self._record_is_current_run(record, not_before=not_before):
                continue
            return {
                "timestamp": record.get("timestamp"),
                "correlation_id": record.get("correlation_id"),
                "task_type": record.get("task_type"),
                "status": record.get("status"),
                "attempt": record.get("attempt"),
                "duration_ms": record.get("duration_ms"),
                "request_summary": record.get("request_summary"),
                "result_summary": record.get("result_summary"),
                "error": record.get("error"),
            }
        return None

    def _load_codex_auth_status(
        self,
        *,
        runtime_settings: AppSettings | None = None,
    ) -> dict[str, Any]:
        settings = runtime_settings or self.settings
        monitor = CodexAuthMonitor(
            state_path=settings.monitoring.logs_dir / "codex_auth_state.json",
            interaction_log_path=settings.monitoring.logs_dir / "codex_interactions.jsonl",
        )
        snapshot = monitor.cached_snapshot()
        if snapshot is None:
            payload = {
                "checked_at": None,
                "codex_auth_status": "UNKNOWN",
                "codex_auth_mode": "UNKNOWN",
                "codex_limit_status": "UNKNOWN",
                "codex_last_error": "Codex auth status has not been observed yet.",
                "codex_model": None,
                "codex_budget_state": "UNKNOWN",
                "codex_tokens_remaining": None,
                "codex_budget_source": "status_not_observed",
                "codex_budget_summary": "UNKNOWN: Codex budget has not been observed yet.",
                "last_transition_state": None,
                "last_transition_at": None,
            }
        else:
            payload = snapshot.to_dict()
        if payload.get("codex_model") in {None, ""} and settings.integrations.codex_model_name:
            payload["codex_model"] = settings.integrations.codex_model_name
        operator_help = build_codex_operator_help(
            auth_status=str(payload.get("codex_auth_status", "UNKNOWN")),
            limit_status=str(payload.get("codex_limit_status", "UNKNOWN")),
            last_error=(
                str(payload["codex_last_error"])
                if payload.get("codex_last_error") not in {None, ""}
                else None
            ),
            repo_root=settings.root_path,
        )
        payload["operator_help"] = operator_help
        payload["launcher_paths"] = operator_help.get("launchers")
        return payload

    def _load_reconciliation_approvals(self, *, limit: int) -> list[dict[str, Any]]:
        records = read_jsonl_records(self.config.reconciliation_approval_log)
        return records[-limit:]

    def _load_reconciliation_counts(
        self,
        *,
        runtime_settings: AppSettings | None = None,
    ) -> dict[str, int]:
        settings = runtime_settings or self.settings
        store = BridgeReconciliationStore(settings.monitoring.audit_db_path)
        try:
            return {
                "pending_count": store.count_unreconciled_decisions(),
                "deferred_count": store.count_reconciliation_results_by_status("RECONCILIATION_DEFERRED"),
            }
        finally:
            store.close()

    def _telegram_control_available(self) -> bool | None:
        enabled = os.getenv("TELEGRAM_CONTROL_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
        if not enabled:
            return None
        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        operator_ids = os.getenv("TELEGRAM_OPERATOR_CHAT_IDS", "").strip()
        fallback_chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
        values = [token, operator_ids or fallback_chat_id]
        try:
            control_config = load_local_command_center_config(
                default_local_control_config_path(self.settings.root_path),
                root_path=self.settings.root_path,
            )
        except Exception:
            return False
        if control_config.auth_required:
            control_token = os.getenv("LOCAL_CONTROL_TOKEN", "").strip() or os.getenv(
                "LOCAL_CONTROL_TOKEN_SHA256",
                "",
            ).strip()
            values.append(control_token)
        if not all(values):
            return False
        if any("<" in value or ">" in value for value in values):
            return False
        pid_path = self.settings.root_path / "logs" / "control_center" / "telegram_control_bot.pid"
        if not pid_path.exists():
            return False
        try:
            pid = int(pid_path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return False
        return process_is_alive(pid)

    def _load_latest_news_gate_summary(
        self,
        *,
        runtime_settings: AppSettings | None = None,
        not_before: datetime | None = None,
    ) -> dict[str, Any]:
        settings = runtime_settings or self.settings
        path = settings.monitoring.logs_dir / "news_gate_audit.jsonl"
        records = read_jsonl_tail(path, max_lines=200)
        for record in reversed(records):
            if not isinstance(record, dict):
                continue
            if not self._record_is_current_run(record, not_before=not_before):
                continue
            decision = record.get("decision")
            if not isinstance(decision, dict):
                continue
            analysis_chain = record.get("analysis_chain")
            if not isinstance(analysis_chain, dict):
                analysis_chain = decision.get("analysis_chain") if isinstance(decision.get("analysis_chain"), dict) else None
            decision_summary = {
                "timestamp": decision.get("timestamp"),
                "decision_gate": decision.get("decision_gate"),
                "impact_level": decision.get("impact_level"),
                "reasons": decision.get("reasons"),
                "valid_for_minutes": decision.get("valid_for_minutes"),
            }
            analysis_summary = None
            if isinstance(analysis_chain, dict):
                analysis_summary = {
                    "decision_gate": analysis_chain.get("decision_gate"),
                    "impact_level": analysis_chain.get("impact_level"),
                    "summary": analysis_chain.get("summary"),
                    "reason_codes": analysis_chain.get("reason_codes"),
                    "executed_profiles": analysis_chain.get("executed_profiles"),
                    "completed_profiles": analysis_chain.get("completed_profiles"),
                    "timed_out_profiles": analysis_chain.get("timed_out_profiles"),
                    "fallback_profiles": analysis_chain.get("fallback_profiles"),
                    "timing_window": analysis_chain.get("timing_window"),
                }
            return {"decision": decision_summary, "analysis_chain": analysis_summary}
        return {"decision": None, "analysis_chain": None}

    def _load_daily_pnl_management(
        self,
        *,
        runtime_settings: AppSettings | None = None,
    ) -> dict[str, Any] | None:
        settings = runtime_settings or self.settings
        manager = DailyPnLManager.from_settings(settings)
        return manager.snapshot().to_dict()

    def _load_closed_trade_records(
        self,
        *,
        runtime_settings: AppSettings | None = None,
        not_before: datetime | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        settings = runtime_settings or self.settings
        path = settings.monitoring.logs_dir / "audit_events.jsonl"
        records = read_jsonl_tail(path, max_lines=1000)
        trades: list[dict[str, Any]] = []
        seen_deal_ids: set[str] = set()
        for record in reversed(records):
            if not isinstance(record, dict) or str(record.get("event_type", "")).strip() != "closed_trade":
                continue
            if not self._record_is_current_run(record, not_before=not_before):
                continue
            payload = record.get("payload")
            if not isinstance(payload, dict):
                continue
            trade_payload = payload.get("closed_trade")
            if not isinstance(trade_payload, dict):
                continue
            deal_id = str(trade_payload.get("deal_id", "")).strip()
            if not deal_id or deal_id in seen_deal_ids:
                continue
            seen_deal_ids.add(deal_id)
            closed_at = str(
                trade_payload.get("closed_at")
                or record.get("timestamp")
                or record.get("created_at")
                or ""
            ).strip()
            trades.append(
                {
                    "deal_id": deal_id,
                    "timestamp": closed_at or None,
                    "symbol": str(trade_payload.get("symbol", "")).upper() or None,
                    "side": str(trade_payload.get("side", "")).upper() or None,
                    "entry_price": trade_payload.get("entry_price"),
                    "exit_price": trade_payload.get("exit_price"),
                    "pnl": (
                        round(float(trade_payload.get("net_pnl", 0.0)), 2)
                        if trade_payload.get("net_pnl") is not None
                        else None
                    ),
                    "close_reason": trade_payload.get("reason"),
                    "execution_mode": payload.get("execution_mode") or str(settings.app.mode.value).upper(),
                    "timeframe": trade_payload.get("timeframe"),
                }
            )
            if limit is not None and len(trades) >= limit:
                break
        return trades

    def _load_closed_trade_records_for_current_day(
        self,
        daily_pnl_management: dict[str, Any] | None,
        *,
        runtime_settings: AppSettings | None = None,
        not_before: datetime | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        if not isinstance(daily_pnl_management, dict):
            return []
        trading_day = str(daily_pnl_management.get("trading_day", "")).strip()
        settings = runtime_settings or self.settings
        timezone_name = str(daily_pnl_management.get("timezone", settings.app.timezone))
        if not trading_day:
            return []
        trades = self._load_closed_trade_records(
            runtime_settings=settings,
            not_before=not_before,
            limit=limit,
        )
        return [
            trade
            for trade in trades
            if self._trade_matches_trading_day(
                timestamp_raw=trade.get("timestamp"),
                trading_day=trading_day,
                timezone_name=timezone_name,
            )
        ]

    @staticmethod
    def _timezone_from_name(name: str) -> ZoneInfo:
        try:
            return ZoneInfo(name)
        except ZoneInfoNotFoundError:
            return ZoneInfo("UTC")

    def _trade_matches_trading_day(
        self,
        *,
        timestamp_raw: Any,
        trading_day: str,
        timezone_name: str,
    ) -> bool:
        timestamp = self._parse_timestamp(timestamp_raw)
        if timestamp is None:
            return False
        localized = ensure_utc(timestamp).astimezone(self._timezone_from_name(timezone_name))
        return localized.date().isoformat() == trading_day

    @staticmethod
    def _parse_timestamp(raw_value: Any) -> datetime | None:
        if not isinstance(raw_value, str) or not raw_value.strip():
            return None
        normalized = raw_value.strip().replace("Z", "+00:00")
        try:
            return ensure_utc(datetime.fromisoformat(normalized))
        except ValueError:
            return None

    @staticmethod
    def _trade_summary_card(trade: dict[str, Any] | None) -> dict[str, Any] | None:
        if not isinstance(trade, dict):
            return None
        return {
            "timestamp": trade.get("timestamp"),
            "symbol": trade.get("symbol"),
            "side": trade.get("side"),
            "entry_price": trade.get("entry_price"),
            "exit_price": trade.get("exit_price"),
            "pnl": trade.get("pnl"),
            "close_reason": trade.get("close_reason"),
            "execution_mode": trade.get("execution_mode"),
            "timeframe": trade.get("timeframe"),
            "deal_id": trade.get("deal_id"),
        }

    def _load_runtime_mode_control(
        self,
        *,
        process_state: LocalManagedProcessState | None = None,
    ) -> dict[str, Any]:
        mode_state = self.load_runtime_mode_state()
        if mode_state is None:
            mode_state = LocalRuntimeModeState(
                current_mode=self.config.default_runtime_mode,
                requested_mode=self.config.default_runtime_mode,
                changed_by="system",
                source_channel="local-control",
                last_action="DEFAULT_RUNTIME_MODE",
            )
        env_name = self.config.real_mode_unlock_env.strip()
        env_unlocked = env_name and os.getenv(env_name, "").strip().lower() in {"1", "true", "yes", "on", "unlock"}
        file_unlocked = self.config.real_mode_unlock_file.exists()
        real_locked = not (env_unlocked or file_unlocked)
        if file_unlocked:
            unlock_reason = f"REAL unlock file present at {self.config.real_mode_unlock_file}"
        elif env_unlocked:
            unlock_reason = f"REAL unlock env {env_name} enabled"
        else:
            parts = []
            if env_name:
                parts.append(f"env {env_name} not enabled")
            parts.append(f"unlock file missing at {self.config.real_mode_unlock_file}")
            unlock_reason = "; ".join(parts)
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
            "default_mode": self.config.default_runtime_mode.value,
            "real_mode_locked": real_locked,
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

    def _load_local_analysis_agents_summary(self) -> dict[str, Any]:
        registry = AgentLaunchRegistry.from_yaml(
            self.settings.root_path / "config" / "analysis-profiles.yaml",
            root_path=self.settings.root_path,
        )
        store = AgentStateStore(
            registry.runtime.state_dir,
            registry.runtime.control_dir,
            process_exists_fn=self._process_exists,
        )
        return {
            **store.summarize(registry),
            "event_bus_path": str(registry.runtime.event_bus_path),
        }

    def _load_telegram_notification_status(
        self,
        *,
        runtime_settings: AppSettings | None = None,
    ) -> dict[str, Any] | None:
        settings = runtime_settings or self.settings
        telegram_runtime_root = resolve_telegram_runtime_root(
            root_path=settings.root_path,
            logs_dir=settings.monitoring.logs_dir,
        )
        local_path = settings.monitoring.logs_dir / "telegram_notification_state.json"
        if local_path.exists():
            try:
                payload = json.loads(local_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                payload = None
        else:
            payload = None
        selected_mode = read_selected_operator_mode(self.config.runtime_mode_state_file)
        lease_path = default_telegram_publisher_lease_path(telegram_runtime_root)
        lease_status = inspect_telegram_publisher_lease(
            lease_path=lease_path,
            reference=utc_now(),
            selected_mode=selected_mode,
            current_chat_id=settings.integrations.telegram_chat_id,
        )
        if not isinstance(payload, dict) and lease_status is None:
            return None
        if not isinstance(payload, dict):
            payload = {}
        publisher = None
        if lease_status is not None:
            publisher = {
                "runtime_mode": lease_status.get("runtime_mode"),
                "pid": lease_status.get("pid"),
                "last_seen_at": lease_status.get("last_seen_at"),
                "lease_seconds": lease_status.get("lease_seconds"),
                "publisher_active": lease_status.get("publisher_active"),
                "owner_process_alive": lease_status.get("owner_process_alive"),
                "owner_mode_selected": lease_status.get("owner_mode_selected"),
                "selected_operator_mode": lease_status.get("selected_operator_mode"),
                "selected_runtime_mode": lease_status.get("selected_runtime_mode"),
                "stale_reason": lease_status.get("stale_reason"),
            }
        return {
            "notification_mode": payload.get("notification_mode"),
            "suppressed_notifications_count": payload.get("suppressed_notifications_count", 0),
            "suppressed_since_last_digest": payload.get("suppressed_since_last_digest", 0),
            "suppressed_by_class_since_digest": payload.get("suppressed_by_class_since_digest", {}),
            "messages_last_hour": payload.get("messages_last_hour", 0),
            "max_messages_per_hour_per_chat": payload.get("max_messages_per_hour_per_chat", 0),
            "last_notification_reason": payload.get("last_notification_reason"),
            "last_notification_at": payload.get("last_notification_at"),
            "publisher": publisher,
        }

    @staticmethod
    def _extract_failover_mode(record: dict[str, Any] | None) -> str | None:
        if not isinstance(record, dict):
            return None
        payload = record.get("payload")
        if not isinstance(payload, dict):
            return None
        raw_mode = payload.get("mode")
        return str(raw_mode) if raw_mode else None

    def _build_blocking_summary(
        self,
        *,
        latest_failover: dict[str, Any] | None,
        latest_startup: dict[str, Any] | None,
        latest_news_gate: dict[str, Any],
        latest_codex_interaction: dict[str, Any] | None,
        daily_pnl_management: dict[str, Any] | None,
        latest_state: StateMessage | dict[str, Any] | None,
        runtime_settings: AppSettings | None = None,
    ) -> dict[str, Any]:
        settings = runtime_settings or self.settings
        failover_payload = (
            latest_failover.get("payload")
            if isinstance(latest_failover, dict) and isinstance(latest_failover.get("payload"), dict)
            else {}
        )
        startup_payload = (
            latest_startup.get("payload")
            if isinstance(latest_startup, dict) and isinstance(latest_startup.get("payload"), dict)
            else {}
        )
        startup_runtime_reason_codes = extract_runtime_failover_startup_reason_codes(startup_payload)
        startup_nonblocking_reason_codes = extract_nonblocking_startup_reason_codes(startup_payload)
        failover_mode = str(failover_payload.get("mode") or "")
        failover_reasons = tuple(str(item) for item in failover_payload.get("reason_codes", []) if str(item))
        failover_allows_new_trades = bool(failover_payload.get("allow_new_trades", True))
        telegram_control_available_now = self._telegram_control_available()
        if telegram_control_available_now is True and failover_reasons:
            failover_reasons = tuple(
                reason for reason in failover_reasons if reason != "TELEGRAM_CONTROL_UNAVAILABLE"
            )
            if not failover_reasons and str(failover_payload.get("reason_code") or "").upper() == "TELEGRAM_CONTROL_UNAVAILABLE":
                failover_mode = ""
                failover_allows_new_trades = True
        news_decision = latest_news_gate.get("decision")
        analysis_chain = latest_news_gate.get("analysis_chain")
        contextual_gate = (
            str(news_decision.get("decision_gate"))
            if isinstance(news_decision, dict) and news_decision.get("decision_gate")
            else None
        )
        contextual_reasons = (
            tuple(str(item) for item in news_decision.get("reasons", []) if str(item))
            if isinstance(news_decision, dict)
            else ()
        )
        analysis_reasons = (
            tuple(str(item) for item in analysis_chain.get("reason_codes", []) if str(item))
            if isinstance(analysis_chain, dict)
            else ()
        )
        effective_contextual_gate = contextual_gate or (
            str(analysis_chain.get("decision_gate"))
            if isinstance(analysis_chain, dict) and analysis_chain.get("decision_gate")
            else None
        )
        latest_codex_error = (
            dict(latest_codex_interaction.get("error", {}))
            if isinstance(latest_codex_interaction, dict)
            and isinstance(latest_codex_interaction.get("error"), dict)
            else {}
        )
        context_incomplete_detected = any(
            reason in {
                "CONTEXT_INCOMPLETE",
                "CONTEXT_SIGNALS_EMPTY",
                "MISSING_CONTEXT_TIMESTAMP",
                "CONTEXT_TIMESTAMP_STALE",
                "NEWS_SOURCE_STALE",
                "NEWS_SOURCE_UNAVAILABLE",
                "NEWS_SOURCE_NOT_POPULATED",
            }
            for reason in (
                *failover_reasons,
                *contextual_reasons,
                *analysis_reasons,
                str(latest_codex_error.get("reason_code", "")),
            )
        )
        stale_bridge_detected = any(
            reason in {"STALE_BRIDGE_MESSAGES", "BRIDGE_STALE"}
            for reason in (*failover_reasons, *contextual_reasons, *analysis_reasons)
        )
        mt5_disconnected_detected = any(
            reason == "MT5_DISCONNECTED"
            for reason in (*failover_reasons, *contextual_reasons, *analysis_reasons)
        )
        duplicate_runtime_processes_detected = any(
            reason == "DUPLICATE_RUNTIME_PROCESSES"
            for reason in (*failover_reasons, *contextual_reasons, *analysis_reasons)
        )
        timing_window_recommendation = (
            dict(analysis_chain.get("timing_window", {}))
            if isinstance(analysis_chain, dict) and isinstance(analysis_chain.get("timing_window"), dict)
            else None
        )
        spread_blocked = any(
            reason in {
                "MARKET_SPREAD_EXTREME",
                "SPREAD_BLOCK_THRESHOLD_EXCEEDED",
                "MARKET_SPREAD_ELEVATED",
                "SPREAD_REDUCE_THRESHOLD_EXCEEDED",
            }
            for reason in (*contextual_reasons, *analysis_reasons)
        )
        daily_stop_active = bool(
            isinstance(daily_pnl_management, dict) and daily_pnl_management.get("trading_stopped_for_day")
        )
        close_only_after_stop = bool(
            isinstance(daily_pnl_management, dict) and daily_pnl_management.get("close_only_mode", False)
        )
        daily_trading_enabled = bool(
            not isinstance(daily_pnl_management, dict) or daily_pnl_management.get("daily_trading_enabled", True)
        )
        allowed_symbols_today = (
            [str(item) for item in daily_pnl_management.get("allowed_symbols_today", [])]
            if isinstance(daily_pnl_management, dict)
            else []
        )
        current_symbol = str(settings.broker.symbol).upper()
        current_timeframe = str(settings.broker.timeframe)
        spread_points = None
        if isinstance(latest_state, StateMessage):
            current_symbol = str(latest_state.symbol).upper() or current_symbol
            current_timeframe = str(latest_state.timeframe) or current_timeframe
            spread_points = float(latest_state.spread)
        elif isinstance(latest_state, dict):
            current_symbol = str(latest_state.get("symbol") or current_symbol).upper()
            current_timeframe = str(latest_state.get("timeframe") or current_timeframe)
            try:
                spread_points = (
                    None if latest_state.get("spread") in {None, ""} else float(latest_state.get("spread"))
                )
            except (TypeError, ValueError):
                spread_points = None
        symbol_allowed_today = not allowed_symbols_today or current_symbol in {
            str(item).upper() for item in allowed_symbols_today
        }
        daily_stop_policy_enabled = bool(
            isinstance(daily_pnl_management, dict)
            and (
                float(daily_pnl_management.get("daily_profit_target_usd", 0.0) or 0.0) > 0.0
                or float(daily_pnl_management.get("daily_loss_limit_usd", 0.0) or 0.0) > 0.0
            )
        )
        spread_block_threshold_points = float(
            settings.risk.max_spread_points_by_symbol.get(
                current_symbol,
                settings.risk.max_spread_points_by_symbol.get("default", 9999.0),
            )
        )
        spread_reduce_threshold_points = max(
            1.0,
            min(spread_block_threshold_points - 1.0, spread_block_threshold_points * 0.8),
        )
        policy_reason_codes: list[str] = []
        if not daily_trading_enabled:
            policy_reason_codes.append("DAILY_TRADING_DISABLED")
        if not symbol_allowed_today:
            policy_reason_codes.append("SYMBOL_NOT_ALLOWED_TODAY")
        if daily_stop_active:
            stop_reason = (
                str(daily_pnl_management.get("stop_reason_code")).strip()
                if isinstance(daily_pnl_management, dict) and daily_pnl_management.get("stop_reason_code")
                else "DAILY_STOP_ACTIVE"
            )
            policy_reason_codes.append(stop_reason)
        operational_block_active = bool(failover_mode and not failover_allows_new_trades)
        if not operational_block_active and startup_runtime_reason_codes:
            operational_block_active = True
            failover_mode = failover_mode or "REVIEW_REQUIRED"
            failover_reasons = tuple(startup_runtime_reason_codes)
        contextual_hard_block_active = effective_contextual_gate in {"BLOCK", "REVIEW"}
        contextual_soft_active = effective_contextual_gate == "REDUCE_RISK"
        monitoring_only = (
            bool(policy_reason_codes)
            or operational_block_active
            or contextual_hard_block_active
        )
        new_entries_allowed = not monitoring_only
        if policy_reason_codes:
            primary_source = "POLICY"
            primary_reasons = tuple(policy_reason_codes)
        elif operational_block_active:
            primary_source = "OPERATIONAL"
            primary_reasons = failover_reasons
        elif contextual_hard_block_active:
            primary_source = "CONTEXTUAL"
            primary_reasons = tuple(contextual_reasons) or tuple(analysis_reasons)
        else:
            primary_source = "NONE"
            primary_reasons = ()

        def _reason_summary(reason_codes: tuple[str, ...] | list[str]) -> str:
            return ", ".join(str(item) for item in reason_codes if str(item)) or "N/A"

        def _operator_action() -> str:
            reason_set = {str(item) for item in (*policy_reason_codes, *failover_reasons, *contextual_reasons, *analysis_reasons)}
            if "DAILY_TRADING_DISABLED" in reason_set:
                return "Habilita 'trading hoy' desde Telegram o control local."
            if "SYMBOL_NOT_ALLOWED_TODAY" in reason_set:
                return f"Agrega {current_symbol} a 'Set symbols' o cambia el allowlist del dia."
            if "DAILY_PROFIT_TARGET_REACHED" in reason_set or "DAILY_LOSS_LIMIT_REACHED" in reason_set:
                return "Espera al proximo trading day o ajusta los limites diarios con cuidado."
            if "CODEX_UNAVAILABLE" in reason_set:
                return "Configura el transporte Codex live o deja la revision Codex fuera del path activo."
            if "STALE_BRIDGE_MESSAGES" in reason_set or "BRIDGE_STALE" in reason_set:
                return "Espera un state_*.json fresco del EA o revisa el bridge/backlog."
            if "MT5_DISCONNECTED" in reason_set:
                return "Reconecta la terminal MT5 demo y verifica el bridge."
            if "DUPLICATE_RUNTIME_PROCESSES" in reason_set:
                return "Deja un solo runtime activo para el modo seleccionado."
            if contextual_soft_active and spread_blocked:
                return f"Espera a que el spread de {current_symbol} baje por debajo de {spread_reduce_threshold_points:.0f} pts."
            if contextual_soft_active and "EMPTY_NEWS_FALLBACK" in reason_set:
                return "Opcional: carga headlines locales si quieres mas contexto; no es un bloqueo duro."
            if contextual_soft_active and "NO_ACTIVE_MACRO_WINDOW" in reason_set:
                return "No requiere accion inmediata; la ventana macro actual no aumenta conviccion."
            if startup_nonblocking_reason_codes:
                return "No requiere accion operativa inmediata; warning informativo."
            return "Sin accion requerida."

        if primary_source == "POLICY":
            if "DAILY_TRADING_DISABLED" in policy_reason_codes:
                headline = "Trading disabled for the current trading day by operator policy."
            elif "SYMBOL_NOT_ALLOWED_TODAY" in policy_reason_codes:
                headline = f"{current_symbol} is not allowed for the current trading day."
            else:
                stop_code = next(
                    (code for code in policy_reason_codes if code not in {"DAILY_TRADING_DISABLED", "SYMBOL_NOT_ALLOWED_TODAY"}),
                    "DAILY_STOP_ACTIVE",
                )
                headline = f"Daily stop triggered for the current trading day ({stop_code})."
        elif primary_source == "OPERATIONAL":
            headline = (
                f"Operational hard block active: {failover_mode or 'UNKNOWN'}"
                f" ({_reason_summary(failover_reasons)})."
            )
        elif primary_source == "CONTEXTUAL":
            headline = (
                f"Context gate is blocking new entries: {effective_contextual_gate or 'UNKNOWN'}"
                f" ({_reason_summary(tuple(contextual_reasons) or tuple(analysis_reasons))})."
            )
        elif contextual_soft_active:
            headline = (
                f"Reduced-risk context active: {effective_contextual_gate or 'REDUCE_RISK'}"
                f" ({_reason_summary(tuple(contextual_reasons) or tuple(analysis_reasons))})."
            )
        elif startup_nonblocking_reason_codes:
            headline = (
                "Runtime can evaluate new entries; informational startup warnings remain "
                f"({', '.join(startup_nonblocking_reason_codes)})."
            )
        else:
            headline = "Runtime can evaluate new entries normally."
        blocker_category = primary_source
        return {
            "headline": headline,
            "monitoring_only": monitoring_only,
            "new_entries_allowed": new_entries_allowed,
            "blocker_category": blocker_category,
            "hard_block_active": monitoring_only,
            "hard_block_source": primary_source,
            "hard_block_reason_codes": list(primary_reasons),
            "hard_block_summary": headline if monitoring_only else None,
            "soft_context_active": contextual_soft_active and not monitoring_only,
            "soft_context_summary": (
                None
                if not contextual_soft_active
                else f"{effective_contextual_gate or 'REDUCE_RISK'} ({_reason_summary(tuple(contextual_reasons) or tuple(analysis_reasons))})"
            ),
            "informational_warning_codes": list(startup_nonblocking_reason_codes),
            "operator_action": _operator_action(),
            "operational_blocker": {
                "mode": failover_mode or None,
                "reason_codes": list(failover_reasons),
                "hard_block": operational_block_active,
            }
            if failover_mode or failover_reasons
            else None,
            "contextual_blocker": {
                "decision_gate": effective_contextual_gate,
                "reason_codes": list(contextual_reasons),
                "hard_block": contextual_hard_block_active,
                "soft_block": contextual_soft_active and not contextual_hard_block_active,
            }
            if effective_contextual_gate
            else None,
            "analysis_blocker": {
                "decision_gate": analysis_chain.get("decision_gate"),
                "reason_codes": list(analysis_reasons),
            }
            if isinstance(analysis_chain, dict) and analysis_chain
            else None,
            "context_incomplete_detected": context_incomplete_detected,
            "stale_bridge_detected": stale_bridge_detected,
            "mt5_disconnected_detected": mt5_disconnected_detected,
            "duplicate_runtime_processes_detected": duplicate_runtime_processes_detected,
            "time_window_recommendation": timing_window_recommendation,
            "spread_block_detected": spread_blocked,
            "spread_points": spread_points,
            "spread_reduce_threshold_points": round(spread_reduce_threshold_points, 2),
            "spread_block_threshold_points": round(spread_block_threshold_points, 2),
            "daily_trading_enabled": daily_trading_enabled,
            "daily_stop_policy_enabled": daily_stop_policy_enabled,
            "allowed_symbols_today": allowed_symbols_today,
            "symbol_allowed_today": symbol_allowed_today,
            "daily_stop_active": daily_stop_active,
            "close_only_after_stop": close_only_after_stop,
            "startup_runtime_reason_codes": list(startup_runtime_reason_codes),
            "startup_nonblocking_reason_codes": list(startup_nonblocking_reason_codes),
            "current_symbol": current_symbol,
            "current_timeframe": current_timeframe,
            "daily_stop_reason_code": (
                None
                if not isinstance(daily_pnl_management, dict)
                else daily_pnl_management.get("stop_reason_code")
            ),
        }

    def _build_operator_policy_state(
        self,
        *,
        blocking_summary: dict[str, Any],
        daily_pnl_management: dict[str, Any] | None,
    ) -> dict[str, Any]:
        daily_stop_policy_enabled = bool(blocking_summary.get("daily_stop_policy_enabled", False))
        daily_stop_triggered = bool(blocking_summary.get("daily_stop_active", False))
        close_only_after_stop = bool(blocking_summary.get("close_only_after_stop", False))
        close_only_active = daily_stop_triggered and close_only_after_stop
        trading_enabled_today = bool(blocking_summary.get("daily_trading_enabled", True))
        monitoring_only = bool(blocking_summary.get("monitoring_only", False))
        new_entries_allowed = bool(blocking_summary.get("new_entries_allowed", not monitoring_only))
        current_blocker_summary = str(blocking_summary.get("headline") or "Runtime status not available.")
        if not daily_stop_policy_enabled:
            daily_stop_state = "DISABLED"
        elif daily_stop_triggered:
            daily_stop_state = "TRIGGERED"
        else:
            daily_stop_state = "ARMED"
        return {
            "daily_stop_policy_enabled": daily_stop_policy_enabled,
            "daily_stop_triggered": daily_stop_triggered,
            "daily_stop_state": daily_stop_state,
            "close_only_after_stop": close_only_after_stop,
            "close_only_active": close_only_active,
            "trading_enabled_today": trading_enabled_today,
            "monitoring_only": monitoring_only,
            "new_entries_allowed": new_entries_allowed,
            "current_blocker_summary": current_blocker_summary,
            "hard_block_active": bool(blocking_summary.get("hard_block_active", False)),
            "hard_block_source": blocking_summary.get("hard_block_source"),
            "hard_block_summary": blocking_summary.get("hard_block_summary"),
            "soft_context_active": bool(blocking_summary.get("soft_context_active", False)),
            "soft_context_summary": blocking_summary.get("soft_context_summary"),
            "informational_warning_codes": list(blocking_summary.get("informational_warning_codes", [])),
            "operator_action": blocking_summary.get("operator_action"),
            "stop_reason_code": (
                None
                if not isinstance(daily_pnl_management, dict)
                else daily_pnl_management.get("stop_reason_code")
            ),
        }

    def _control_plane_status(self):
        return probe_local_control_plane(
            default_local_control_config_path(self.settings.root_path),
            root_path=self.settings.root_path,
            enabled=self.settings.integrations.local_control_enabled,
        )

    @staticmethod
    def _process_exists(pid: int | None) -> bool:
        if pid is None or pid <= 0:
            return False
        # Use os.kill(pid, 0) — zero signal just tests existence without killing.
        # Falls back to a cheap tasklist check if the signal call is unavailable.
        import os
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
        except AttributeError:
            # os.kill may not support signal 0 on all Windows builds; use tasklist
            result = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            return str(pid) in (result.stdout or b"").decode("utf-8", errors="replace")


__all__ = ["ControlCenterViewBuilder"]
