from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path

from decision.decision_contract import BridgeAction, ConfidenceInfo, DecisionMessage
from execution.reconciliation import BridgeReconciliationStore
from control.local_command_center import LocalCommandCenter
from control.local_command_models import (
    LocalCommandApproval,
    LocalCommandCenterConfig,
    LocalCommandName,
    LocalCommandRequest,
    LocalCommandStatus,
    LocalManagedCommand,
    LocalManagedProcessState,
    LocalManagedProcessStatus,
    LocalRuntimeAccountMode,
)
from control.local_command_router import LocalCommandRouter
from monitoring.audit_logger import AuditLogger
from monitoring.control_center_views import ControlCenterViewBuilder
from settings.loader import load_settings


def _build_settings(tmp_path: Path):
    repo_root = Path(__file__).resolve().parents[1]
    settings = load_settings(
        mode="demo",
        config_dir=repo_root / "config",
        env_file=repo_root / ".env",
    )
    settings.monitoring.logs_dir = tmp_path / "logs"
    settings.monitoring.logs_dir.mkdir(parents=True, exist_ok=True)
    settings.monitoring.audit_db_path = tmp_path / "audit.sqlite3"
    settings.execution.bridge_inbound_dir = tmp_path / "mql5" / "inbound"
    settings.execution.bridge_outbound_dir = tmp_path / "mql5" / "outbound"
    settings.execution.bridge_inbound_dir.mkdir(parents=True, exist_ok=True)
    settings.execution.bridge_outbound_dir.mkdir(parents=True, exist_ok=True)
    settings.risk.kill_switch_file = tmp_path / "kill_switch.flag"
    settings.risk.daily_pnl_state_file = tmp_path / "data" / "daily_pnl_state.json"
    settings.risk.daily_pnl_state_file.parent.mkdir(parents=True, exist_ok=True)
    settings.risk.strategy_capital_usd = 1500.0
    return settings


def _build_config(tmp_path: Path, *, token: str, startup_mode: str = "demo") -> LocalCommandCenterConfig:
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
        ),
        state_dir=tmp_path / "control",
        process_state_file=tmp_path / "control" / "process_state.json",
        reconciliation_approval_log=tmp_path / "control" / "reconciliation_approvals.jsonl",
        command_audit_log=tmp_path / "logs" / "control_center" / "command_center_audit.jsonl",
        export_dir=tmp_path / "control" / "exports",
        default_baseline_file=tmp_path / "control" / "baseline.json",
        runtime_mode_state_file=tmp_path / "control" / "runtime_mode_state.json",
        autostart_state_file=tmp_path / "control" / "autostart_status.json",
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
            startup_self_check_mode=startup_mode,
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
        gateway_enabled=False,
        gateway_heartbeat_file=tmp_path / "data" / "control_center" / "gateway_heartbeat.json",
        heartbeat_stale_after_seconds=120,
        degraded_mode="LOCAL_RUNTIME_ONLY",
    )


def _approval() -> LocalCommandApproval:
    return LocalCommandApproval.approved_now(
        approved_by="ops-supervisor",
        approval_reason="supervised demo control",
        ttl_minutes=15,
    )


def _request(
    command_text: str,
    *,
    token: str,
    approval: LocalCommandApproval | None = None,
) -> LocalCommandRequest:
    return LocalCommandRequest(
        command_text=command_text,
        requested_by="ops-supervisor",
        source_channel="local-gateway",
        correlation_id=f"corr-{command_text.strip('/').replace(' ', '-')}",
        requested_at=datetime(2026, 4, 3, 20, 5, tzinfo=UTC),
        auth_token=token,
        approval=approval,
    )


def _build_center(tmp_path: Path, *, token: str, startup_mode: str = "demo") -> LocalCommandCenter:
    settings = _build_settings(tmp_path)
    config = _build_config(tmp_path, token=token, startup_mode=startup_mode)
    views = ControlCenterViewBuilder(settings, config)
    views._process_exists = lambda pid: pid in {4242, os.getpid()}  # type: ignore[attr-defined]
    router = LocalCommandRouter(
        settings,
        config,
        views,
        runtime_audit_logger=AuditLogger(settings.monitoring.logs_dir / "audit_events.jsonl"),
        settings_loader=lambda _mode: settings,
        process_launcher=lambda _command: 4242,
        process_probe=lambda pid: pid == 4242,
        process_terminator=lambda pid: pid == 4242,
    )
    return LocalCommandCenter(settings, config, views=views, router=router)


def test_status_command_is_allowed_with_valid_auth(tmp_path: Path) -> None:
    center = _build_center(tmp_path, token="secret-token")
    center.views._load_local_analysis_agents_summary = lambda: {
        "active_count": 2,
        "stale_count": 1,
        "stop_requested_count": 0,
        "total_agents": 10,
        "agents": [
            {"agent_name": "market_watch", "active": True, "last_decision_gate": "ALLOW"},
            {"agent_name": "spread_watch", "active": True, "last_decision_gate": "REDUCE_RISK"},
        ],
        "event_bus_path": str(tmp_path / "data" / "analysis_agents" / "agent_events.jsonl"),
    }
    (center.settings.monitoring.logs_dir / "codex_interactions.jsonl").write_text(
        json.dumps(
            {
                "timestamp": "2026-04-05T12:00:00+00:00",
                "correlation_id": "cid-status",
                "task_type": "live_context_review",
                "status": "fallback",
                "attempt": 1,
                "duration_ms": 17,
                "request_summary": {"context_complete": False},
                "result_summary": {"decision_gate": "REVIEW", "degraded": True},
                "error": {"reason_code": "CONTEXT_INCOMPLETE"},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (center.settings.monitoring.logs_dir / "news_gate_audit.jsonl").write_text(
        json.dumps(
            {
                "decision": {
                    "timestamp": "2026-04-05T12:05:00+00:00",
                    "decision_gate": "REDUCE_RISK",
                    "impact_level": "medium",
                    "reasons": ["FRESH_RELEVANT_HEADLINES", "SPREAD_MONITOR"],
                    "valid_for_minutes": 10,
                },
                "analysis_chain": {
                    "decision_gate": "REVIEW",
                    "impact_level": "medium",
                    "summary": "Profiles flagged spread and pretrade ambiguity.",
                    "reason_codes": ["SPREAD_WATCH_REVIEW", "PRETRADE_CONTEXT_REVIEW"],
                    "executed_profiles": 3,
                    "completed_profiles": 2,
                    "timed_out_profiles": 0,
                    "fallback_profiles": 1,
                    "timing_window": {
                        "min_holding_minutes": 5,
                        "max_holding_minutes": 30,
                        "preferred_holding_window_minutes": 15,
                    },
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (center.settings.monitoring.logs_dir / "telegram_notification_state.json").write_text(
        json.dumps(
            {
                "notification_mode": "NORMAL",
                "suppressed_notifications_count": 7,
                "suppressed_since_last_digest": 2,
                "suppressed_by_class_since_digest": {"failover": 1, "blocked_trade": 1},
                "messages_last_hour": 4,
                "max_messages_per_hour_per_chat": 24,
                "last_notification_reason": "DUPLICATE_NOTIFICATION_COOLDOWN",
                "last_notification_at": "2026-04-05T12:06:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    try:
        response = center.handle_request(_request("/status", token="secret-token"))
    finally:
        center.close()

    assert response.allowed is True
    assert response.status.value == "COMPLETED"
    assert response.action_taken == "READ_STATUS"
    assert "command_center" in response.payload
    assert response.payload["latest_codex_interaction"]["correlation_id"] == "cid-status"
    assert response.payload["latest_news_gate_decision"]["decision_gate"] == "REDUCE_RISK"
    assert response.payload["latest_analysis_chain"]["decision_gate"] == "REVIEW"
    assert response.payload["local_analysis_agents"]["active_count"] == 2
    assert response.payload["telegram_notifications"]["suppressed_notifications_count"] == 7
    assert response.payload["blocking_summary"]["contextual_blocker"]["decision_gate"] == "REDUCE_RISK"
    assert response.payload["blocking_summary"]["context_incomplete_detected"] is True
    assert response.payload["blocking_summary"]["stale_bridge_detected"] is False
    assert response.payload["blocking_summary"]["time_window_recommendation"]["preferred_holding_window_minutes"] == 15
    assert response.payload["monitoring_only_state"]["active"] is False
    assert response.payload["account_summary"]["strategy_capital_usd"] == 1500.0
    assert response.payload["codex_operator_help"]["launchers"]["manual_login"]["name"] == "Codex Manual Login.cmd"


def test_blocking_summary_clears_stale_telegram_unavailable_when_control_is_live(tmp_path: Path) -> None:
    settings = _build_settings(tmp_path)
    config = _build_config(tmp_path, token="secret-token")
    builder = ControlCenterViewBuilder(settings, config)
    builder._telegram_control_available = lambda: True  # type: ignore[attr-defined]

    summary = builder._build_blocking_summary(  # type: ignore[attr-defined]
        latest_failover={
            "payload": {
                "mode": "REVIEW_REQUIRED",
                "reason_code": "TELEGRAM_CONTROL_UNAVAILABLE",
                "reason_codes": ["TELEGRAM_CONTROL_UNAVAILABLE"],
                "allow_new_trades": False,
            }
        },
        latest_startup={
            "payload": {
                "items": [
                    {
                        "name": "publication_hygiene",
                        "ok": False,
                        "severity": "WARNING",
                        "message": "warning",
                    }
                ]
            }
        },
        latest_news_gate={
            "decision": {
                "decision_gate": "REDUCE_RISK",
                "reasons": [
                    "EMPTY_NEWS_FALLBACK",
                    "MARKET_SPREAD_ELEVATED",
                    "NO_ACTIVE_MACRO_WINDOW",
                ],
            },
            "analysis_chain": {
                "decision_gate": "REDUCE_RISK",
                "reason_codes": [
                    "EMPTY_NEWS_FALLBACK",
                    "MARKET_SPREAD_ELEVATED",
                    "NO_ACTIVE_MACRO_WINDOW",
                ],
            },
        },
        latest_codex_interaction=None,
        daily_pnl_management={
            "daily_trading_enabled": True,
            "close_only_mode": True,
            "allowed_symbols_today": ["BTCUSD"],
            "daily_profit_target_usd": 25.0,
            "daily_loss_limit_usd": 25.0,
            "trading_stopped_for_day": False,
        },
        latest_state={"symbol": "BTCUSD", "timeframe": "M5", "spread": 5000},
        runtime_settings=settings,
    )

    assert summary["monitoring_only"] is False
    assert summary["new_entries_allowed"] is True
    assert summary["hard_block_active"] is False
    assert summary["hard_block_source"] == "NONE"
    assert summary["operational_blocker"] is None
    assert summary["contextual_blocker"]["decision_gate"] == "REDUCE_RISK"


def test_status_command_uses_active_runtime_logs_for_demo_process_running_live_startup_mode(tmp_path: Path) -> None:
    center = _build_center(tmp_path, token="secret-token", startup_mode="live")
    live_logs_dir = tmp_path / "logs" / "live"
    demo_logs_dir = tmp_path / "logs" / "demo"
    live_logs_dir.mkdir(parents=True, exist_ok=True)
    demo_logs_dir.mkdir(parents=True, exist_ok=True)
    center.views._resolve_runtime_logs_dir = lambda runtime_mode_name: tmp_path / "logs" / runtime_mode_name.lower()
    center.views._runtime_settings_cache.clear()
    center.config.process_state_file.parent.mkdir(parents=True, exist_ok=True)
    process_state = LocalManagedProcessState(
        status=LocalManagedProcessStatus.RUNNING,
        pid=os.getpid(),
        mode_label="DEMO",
        command_line=("powershell", "-ExecutionPolicy", "Bypass", "-File", "scripts/run_live.ps1"),
        started_at=datetime(2026, 4, 7, 1, 7, 31, tzinfo=UTC),
        updated_at=datetime(2026, 4, 7, 1, 7, 31, tzinfo=UTC),
        requested_by="ops-supervisor",
        correlation_id="corr-live-demo",
        last_action="START_DEMO",
    )
    center.config.process_state_file.write_text(
        json.dumps(process_state.to_dict()),
        encoding="utf-8",
    )
    (demo_logs_dir / "audit_events.jsonl").write_text(
        json.dumps(
            {
                "timestamp": "2026-04-06T23:55:00+00:00",
                "event_type": "failover_event",
                "payload": {
                    "mode": "NO_NEW_TRADES",
                    "reason_codes": ["CODEX_UNAVAILABLE"],
                    "allow_new_trades": False,
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (live_logs_dir / "audit_events.jsonl").write_text(
        json.dumps(
            {
                "timestamp": "2026-04-07T01:07:32+00:00",
                "event_type": "startup_self_check",
                "payload": {
                    "mode": "live",
                    "has_errors": False,
                    "has_warnings": True,
                    "items": [
                        {
                            "name": "publication_hygiene",
                            "ok": False,
                            "severity": "WARNING",
                            "message": "Repo-local artifacts are present.",
                        }
                    ],
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (live_logs_dir / "news_gate_audit.jsonl").write_text(
        json.dumps(
            {
                "decision": {
                    "timestamp": "2026-04-07T04:05:00+00:00",
                    "decision_gate": "REDUCE_RISK",
                    "impact_level": "medium",
                    "reasons": ["EMPTY_NEWS_FALLBACK", "MARKET_SPREAD_ELEVATED"],
                    "valid_for_minutes": 10,
                },
                "analysis_chain": {
                    "decision_gate": "REDUCE_RISK",
                    "impact_level": "medium",
                    "summary": "Reduced-risk context active.",
                    "reason_codes": ["EMPTY_NEWS_FALLBACK", "MARKET_SPREAD_ELEVATED"],
                    "timing_window": {
                        "min_holding_minutes": 10,
                        "max_holding_minutes": 30,
                        "preferred_holding_window_minutes": 20,
                    },
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    try:
        response = center.handle_request(_request("/status", token="secret-token"))
    finally:
        center.close()

    assert response.allowed is True
    assert response.payload["runtime_mode_control"]["active_mode"] == "DEMO"
    assert response.payload["account_summary"]["data_source_mode"] == "LIVE"
    assert response.payload["blocking_summary"]["operational_blocker"] is None
    assert response.payload["blocking_summary"]["hard_block_active"] is False
    assert response.payload["blocking_summary"]["soft_context_active"] is True
    assert response.payload["blocking_summary"]["informational_warning_codes"] == ["PUBLICATION_HYGIENE"]
    assert response.payload["operator_policy_state"]["new_entries_allowed"] is True


def test_codex_login_help_command_returns_launcher_paths(tmp_path: Path) -> None:
    center = _build_center(tmp_path, token="secret-token")
    try:
        response = center.handle_request(_request("/show-codex-login-help", token="secret-token"))
    finally:
        center.close()

    assert response.allowed is True
    assert response.action_taken == "READ_CODEX_LOGIN_HELP"
    assert response.payload["codex_operator_help"]["launchers"]["manual_login"]["name"] == "Codex Manual Login.cmd"
    assert response.payload["codex_operator_help"]["launchers"]["switch_account"]["name"] == "Codex Switch Account.cmd"
    assert response.payload["codex_operator_help"]["launchers"]["login_status"]["name"] == "Codex Login Status.cmd"


def test_dashboard_commands_return_structured_view_payloads(tmp_path: Path) -> None:
    center = _build_center(tmp_path, token="secret-token")
    center.views.build_account_summary_view = lambda: {"generated_at": "2026-04-06T00:00:00+00:00", "account_summary": {"balance": 1000.0}}
    center.views.build_performance_summary_view = (
        lambda: {"generated_at": "2026-04-06T00:00:00+00:00", "performance_summary": {"wins": 2}}
    )
    center.views.build_daily_risk_summary_view = (
        lambda: {"generated_at": "2026-04-06T00:00:00+00:00", "daily_risk_summary": {"daily_profit_target_usd": 25.0}}
    )
    center.views.build_symbols_summary_view = (
        lambda: {"generated_at": "2026-04-06T00:00:00+00:00", "symbols_summary": {"allowed_symbols_today": ["BTCUSD"]}}
    )
    center.views.build_recent_trades_view = (
        lambda limit=5: {"generated_at": "2026-04-06T00:00:00+00:00", "recent_trades": {"count": 1, "trades": []}}
    )
    center.views.build_codex_budget_view = (
        lambda: {"generated_at": "2026-04-06T00:00:00+00:00", "codex_budget": {"codex_budget_state": "UNKNOWN"}}
    )
    try:
        account = center.handle_request(_request("/show-account", token="secret-token"))
        performance = center.handle_request(_request("/show-performance", token="secret-token"))
        risk = center.handle_request(_request("/show-risk", token="secret-token"))
        symbols = center.handle_request(_request("/show-symbols", token="secret-token"))
        recent = center.handle_request(_request("/show-recent-trades", token="secret-token"))
        codex_budget = center.handle_request(_request("/show-codex-budget", token="secret-token"))
    finally:
        center.close()

    assert account.allowed is True
    assert account.payload["account_summary"]["balance"] == 1000.0
    assert performance.payload["performance_summary"]["wins"] == 2
    assert risk.payload["daily_risk_summary"]["daily_profit_target_usd"] == 25.0
    assert symbols.payload["symbols_summary"]["allowed_symbols_today"] == ["BTCUSD"]
    assert recent.payload["recent_trades"]["count"] == 1
    assert codex_budget.payload["codex_budget"]["codex_budget_state"] == "UNKNOWN"


def test_command_center_blocks_direct_trade_request(tmp_path: Path) -> None:
    center = _build_center(tmp_path, token="secret-token")
    try:
        response = center.handle_request(_request("/open_long EURUSD", token="secret-token"))
    finally:
        center.close()

    assert response.allowed is False
    assert "PROHIBITED_TRADE_REQUEST" in response.reason_codes


def test_command_center_blocks_risk_bypass_request(tmp_path: Path) -> None:
    center = _build_center(tmp_path, token="secret-token")
    try:
        response = center.handle_request(_request("/override_risk max_risk=0.5", token="secret-token"))
    finally:
        center.close()

    assert response.allowed is False
    assert "PROHIBITED_TRADE_REQUEST" in response.reason_codes


def test_status_command_requires_valid_auth_token(tmp_path: Path) -> None:
    center = _build_center(tmp_path, token="secret-token")
    try:
        response = center.handle_request(_request("/status", token="wrong-token"))
    finally:
        center.close()

    assert response.allowed is False
    assert response.reason_codes == ("AUTH_TOKEN_INVALID",)


def test_status_command_rejects_unexpected_arguments(tmp_path: Path) -> None:
    center = _build_center(tmp_path, token="secret-token")
    try:
        response = center.handle_request(_request("/status extra", token="secret-token"))
    finally:
        center.close()

    assert response.allowed is False
    assert response.reason_codes == ("UNEXPECTED_COMMAND_ARGUMENTS",)


def test_status_command_rejects_disallowed_channel(tmp_path: Path) -> None:
    center = _build_center(tmp_path, token="secret-token")
    request = LocalCommandRequest(
        command_text="/status",
        requested_by="ops-supervisor",
        source_channel="unknown-channel",
        correlation_id="corr-status-channel",
        requested_at=datetime(2026, 4, 3, 20, 5, tzinfo=UTC),
        auth_token="secret-token",
    )
    try:
        response = center.handle_request(request)
    finally:
        center.close()

    assert response.allowed is False
    assert response.reason_codes == ("SOURCE_CHANNEL_NOT_ALLOWED",)


def test_pause_requires_explicit_approval(tmp_path: Path) -> None:
    center = _build_center(tmp_path, token="secret-token")
    try:
        response = center.handle_request(_request("/pause", token="secret-token"))
    finally:
        center.close()

    assert response.allowed is False
    assert response.reason_codes == ("APPROVAL_REQUIRED",)


def test_pause_with_approval_engages_kill_switch(tmp_path: Path) -> None:
    center = _build_center(tmp_path, token="secret-token")
    try:
        response = center.handle_request(_request("/pause", token="secret-token", approval=_approval()))
        kill_switch_note = center.settings.risk.kill_switch_file.read_text(encoding="utf-8")
        control_flags = (center.settings.execution.bridge_inbound_dir / "control_flags.txt").read_text(encoding="utf-8")
    finally:
        center.close()

    assert response.allowed is True
    assert response.status.value == "PAUSED"
    assert "correlation_id=" in kill_switch_note
    assert "allow_new_entries=false" in control_flags
    assert "kill_switch=true" in control_flags


def test_start_demo_records_managed_process_state(tmp_path: Path) -> None:
    center = _build_center(tmp_path, token="secret-token", startup_mode="demo")
    try:
        response = center.handle_request(_request("/start-demo", token="secret-token", approval=_approval()))
        process_state = json.loads(center.config.process_state_file.read_text(encoding="utf-8"))
    finally:
        center.close()

    assert response.allowed is True
    assert response.status.value == "STARTED"
    assert "managed_command" in response.payload
    assert process_state["pid"] == 4242
    assert process_state["status"] == "RUNNING"


def test_validate_demo_is_read_only_and_allowed_without_approval(tmp_path: Path) -> None:
    center = _build_center(tmp_path, token="secret-token", startup_mode="demo")
    try:
        response = center.handle_request(_request("/validate-demo", token="secret-token"))
    finally:
        center.close()

    assert response.allowed is True
    assert response.status == LocalCommandStatus.COMPLETED
    assert response.action_taken == "VALIDATED_DEMO_OPERATION"


def test_daily_target_command_requires_approval_and_persists_state(tmp_path: Path) -> None:
    center = _build_center(tmp_path, token="secret-token")
    try:
        rejected = center.handle_request(_request("/set-daily-target 30", token="secret-token"))
        approved = center.handle_request(
            _request("/set-daily-target 30", token="secret-token", approval=_approval())
        )
        show = center.handle_request(_request("/show-daily-target", token="secret-token"))
    finally:
        center.close()

    assert rejected.allowed is False
    assert rejected.reason_codes == ("APPROVAL_REQUIRED",)
    assert approved.allowed is True
    assert approved.payload["daily_pnl_management"]["daily_profit_target_usd"] == 30.0
    assert show.payload["daily_pnl_management"]["daily_profit_target_usd"] == 30.0
    assert Path(str(center.settings.risk.daily_pnl_state_file)).exists()


def test_daily_loss_limit_command_rejects_invalid_amount(tmp_path: Path) -> None:
    center = _build_center(tmp_path, token="secret-token")
    try:
        response = center.handle_request(
            _request("/set-daily-loss-limit -5", token="secret-token", approval=_approval())
        )
    finally:
        center.close()

    assert response.allowed is False
    assert response.reason_codes == ("USD_AMOUNT_INVALID",)


def test_trading_today_enable_disable_and_allowed_symbols_persist(tmp_path: Path) -> None:
    center = _build_center(tmp_path, token="secret-token")
    try:
        disabled = center.handle_request(
            _request("/disable-trading-today", token="secret-token", approval=_approval())
        )
        symbols = center.handle_request(
            _request(
                "/set-allowed-symbols-today EURUSD XAUUSD",
                token="secret-token",
                approval=_approval(),
            )
        )
        enabled = center.handle_request(
            _request("/enable-trading-today", token="secret-token", approval=_approval())
        )
        shown = center.handle_request(_request("/show-allowed-symbols-today", token="secret-token"))
    finally:
        center.close()

    assert disabled.allowed is True
    assert disabled.payload["daily_pnl_management"]["daily_trading_enabled"] is False
    assert symbols.allowed is True
    assert symbols.payload["daily_pnl_management"]["allowed_symbols_today"] == ["EURUSD", "XAUUSD"]
    assert enabled.allowed is True
    assert enabled.payload["daily_pnl_management"]["daily_trading_enabled"] is True
    assert shown.payload["daily_pnl_management"]["allowed_symbols_today"] == ["EURUSD", "XAUUSD"]


def test_allowed_symbols_today_rejects_out_of_bounds_symbol(tmp_path: Path) -> None:
    center = _build_center(tmp_path, token="secret-token")
    try:
        response = center.handle_request(
            _request(
                "/set-allowed-symbols-today GBPUSD",
                token="secret-token",
                approval=_approval(),
            )
        )
    finally:
        center.close()

    assert response.allowed is False
    assert response.reason_codes == ("ALLOWED_SYMBOLS_OUT_OF_BOUNDS",)


def test_show_current_mode_defaults_to_demo(tmp_path: Path) -> None:
    center = _build_center(tmp_path, token="secret-token")
    try:
        response = center.handle_request(_request("/show-current-mode", token="secret-token"))
    finally:
        center.close()

    assert response.allowed is True
    assert response.payload["runtime_mode_control"]["current_mode"] == "DEMO"
    assert response.payload["runtime_mode_control"]["requested_mode"] == "DEMO"


def test_show_current_mode_exposes_autostart_status_when_present(tmp_path: Path) -> None:
    center = _build_center(tmp_path, token="secret-token")
    center.config.autostart_state_file.parent.mkdir(parents=True, exist_ok=True)
    center.config.autostart_state_file.write_text(
        json.dumps(
            {
                "runtime": {
                    "status": "BLOCKED_REAL_LOCKED",
                    "message": "REAL autostart is blocked.",
                    "selected_mode": "REAL",
                },
                "telegram": {
                    "status": "STARTED",
                    "message": "Telegram control bot started successfully.",
                },
            }
        ),
        encoding="utf-8",
    )
    try:
        response = center.handle_request(_request("/show-current-mode", token="secret-token"))
    finally:
        center.close()

    assert response.allowed is True
    assert response.payload["autostart_status"]["runtime"]["status"] == "BLOCKED_REAL_LOCKED"
    assert response.payload["autostart_status"]["telegram"]["status"] == "STARTED"


def test_set_mode_paper_persists_and_start_uses_paper_command(tmp_path: Path) -> None:
    center = _build_center(tmp_path, token="secret-token", startup_mode="demo")
    try:
        mode_response = center.handle_request(
            _request("/set-mode-paper", token="secret-token", approval=_approval())
        )
        start_response = center.handle_request(
            _request("/start-demo", token="secret-token", approval=_approval())
        )
        mode_state = json.loads(center.config.runtime_mode_state_file.read_text(encoding="utf-8"))
    finally:
        center.close()

    assert mode_response.allowed is True
    assert mode_state["current_mode"] == "PAPER"
    assert start_response.allowed is True
    assert start_response.payload["managed_command"]["mode_label"] == "PAPER"
    assert start_response.payload["runtime_mode_control"]["current_mode"] == "PAPER"


def test_set_mode_real_is_rejected_without_local_unlock(tmp_path: Path) -> None:
    center = _build_center(tmp_path, token="secret-token")
    try:
        response = center.handle_request(
            _request("/set-mode-real", token="secret-token", approval=_approval())
        )
        show = center.handle_request(_request("/show-real-mode", token="secret-token"))
    finally:
        center.close()

    assert response.allowed is False
    assert response.reason_codes == ("REAL_LOCKED",)
    assert response.payload["runtime_mode_control"]["current_mode"] == "DEMO"
    assert response.payload["runtime_mode_control"]["requested_mode"] == "REAL"
    assert show.payload["runtime_mode_control"]["real_mode_locked"] is True


def test_runtime_mode_selection_persists_across_restart(tmp_path: Path) -> None:
    center = _build_center(tmp_path, token="secret-token")
    try:
        response = center.handle_request(
            _request("/set-mode-paper", token="secret-token", approval=_approval())
        )
    finally:
        center.close()

    restarted = _build_center(tmp_path, token="secret-token")
    try:
        status = restarted.handle_request(_request("/show-current-mode", token="secret-token"))
    finally:
        restarted.close()

    assert response.allowed is True
    assert status.payload["runtime_mode_control"]["current_mode"] == "PAPER"


def test_export_audit_requires_approval_and_writes_bundle(tmp_path: Path) -> None:
    center = _build_center(tmp_path, token="secret-token")
    try:
        rejected = center.handle_request(_request("/export-audit", token="secret-token"))
        approved = center.handle_request(
            _request("/export-audit", token="secret-token", approval=_approval())
        )
    finally:
        center.close()

    assert rejected.allowed is False
    assert rejected.reason_codes == ("APPROVAL_REQUIRED",)
    assert approved.allowed is True
    assert approved.status == LocalCommandStatus.EXPORTED
    export_path = Path(str(approved.payload["export_path"]))
    assert export_path.exists()


def test_approve_reconcile_records_operator_approval(tmp_path: Path) -> None:
    center = _build_center(tmp_path, token="secret-token")
    decision_id = "decision-001"
    store = BridgeReconciliationStore(center.settings.monitoring.audit_db_path)
    try:
        store.record_decision(
            DecisionMessage(
                decision_id=decision_id,
                symbol="EURUSD",
                timeframe="M5",
                action=BridgeAction.BLOCK,
                stop_loss=None,
                take_profit=None,
                risk_pct=0.0,
                reason_codes=["REVIEW"],
                confidence_info=ConfidenceInfo(score=0.0, source="unit-test", notes=[]),
                valid_for_seconds=60,
                created_at=datetime(2026, 4, 3, 20, 5, tzinfo=UTC),
                message_id="decision-message-001",
            )
        )
        response = center.handle_request(
            _request(
                f"/approve-reconcile {decision_id}",
                token="secret-token",
                approval=_approval(),
            )
        )
    finally:
        store.close()
        center.close()

    assert response.allowed is True
    assert response.status == LocalCommandStatus.COMPLETED
    assert center.config.reconciliation_approval_log.exists()


def test_failover_view_exposes_policy_matrix_and_summary(tmp_path: Path) -> None:
    center = _build_center(tmp_path, token="secret-token")
    try:
        view = center.views.build_failover_state_view()
    finally:
        center.close()

    assert "policy" in view
    assert "reason_mode_matrix" in view["policy"]
    assert "MT5_DISCONNECTED" in view["policy"]["reason_mode_matrix"]
    assert "audit_summary" in view


def test_failover_view_reflects_startup_and_duplicate_process_degradation(tmp_path: Path, monkeypatch) -> None:
    center = _build_center(tmp_path, token="secret-token")
    center.settings.integrations.local_control_enabled = True
    center.router.runtime_audit_logger.record(
        event_type="startup_self_check",
        trace_id="startup-live",
        payload={
            "mode": "live",
            "has_errors": False,
            "has_warnings": True,
            "items": [
                {
                    "name": "telegram_control",
                    "ok": False,
                    "severity": "WARNING",
                    "message": "Telegram control is enabled but not fully configured.",
                }
            ],
        },
        summary="Startup self-check warnings recorded for control-center validation.",
    )
    monkeypatch.setattr(
        "monitoring.control_center_views.list_runtime_processes",
        lambda _root: [
            {"ProcessId": 111, "Name": "python.exe", "CommandLine": "decision.coordinator"},
            {"ProcessId": 222, "Name": "powershell.exe", "CommandLine": "scripts/run_live.ps1"},
        ],
    )
    try:
        view = center.views.build_failover_state_view()
    finally:
        center.close()

    assessment = view["current_runtime_assessment"]
    assert assessment is not None
    assert assessment["mode"] == "PAUSE_SERVICE"
    assert "DUPLICATE_RUNTIME_PROCESSES" in assessment["reason_codes"]
    assert "STARTUP_SELF_CHECK_DEGRADED" not in assessment["reason_codes"]
    assert (
        "TELEGRAM_CONTROL"
        in view["current_runtime_assessment"]["reason_details"]
        or "startup_nonblocking_reason_codes" in view["current_runtime_assessment"]["reason_details"]
    )
    assert "current_runtime_assessment" in view
