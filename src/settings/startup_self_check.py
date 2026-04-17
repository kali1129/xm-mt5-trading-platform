"""Startup self-check routines for safer demo, paper, backtest, and live runs."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
import json
import os
import sqlite3
from pathlib import Path
import subprocess
from typing import Any
import yaml

from common.enums import RuntimeMode
from control.local_runtime import (
    default_local_control_config_path,
    load_local_command_center_config,
    probe_local_control_plane,
)
from decision.pretrade_gate import PreTradeGate
from execution.reconciliation import BridgeReconciliationStore
from integrations.codex_adapter import CodexMaintenanceAdapter
from integrations.llm_failover import load_failover_policy
from monitoring.audit_logger import AuditLogger, AuditSeverity
from news.collector import assess_headline_source_health
from settings.models import AppSettings
from settings.validation import ConfigValidationResult, validate_settings


_RUNTIME_FAILOVER_WARNING_REASON_CODES: frozenset[str] = frozenset()


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _read_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def _resolve_config_relative(config_path: Path, raw_value: str) -> Path:
    candidate = Path(raw_value)
    if candidate.is_absolute():
        return candidate
    root_path = config_path.parent.parent if config_path.parent.name == "config" else config_path.parent
    return (root_path / candidate).resolve()


def _normalize_reason_code(value: str) -> str:
    return value.strip().upper()


def _iter_non_ok_items(payload: dict[str, Any]) -> list[dict[str, Any]]:
    items = payload.get("items", [])
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict) and not item.get("ok", True)]


def extract_runtime_failover_startup_reason_codes(payload: dict[str, Any]) -> tuple[str, ...]:
    """Return only startup findings that should affect runtime failover decisions."""

    reason_codes: list[str] = []
    seen: set[str] = set()
    validation = payload.get("validation")
    if isinstance(validation, dict) and bool(validation.get("has_errors")):
        seen.add("CONFIG_VALIDATION_ERROR")
        reason_codes.append("CONFIG_VALIDATION_ERROR")
    for item in _iter_non_ok_items(payload):
        candidate = _normalize_reason_code(str(item.get("name", "")))
        if not candidate or candidate in seen:
            continue
        severity = _normalize_reason_code(str(item.get("severity", "INFO")))
        if severity == "ERROR" or candidate in _RUNTIME_FAILOVER_WARNING_REASON_CODES:
            seen.add(candidate)
            reason_codes.append(candidate)
    return tuple(reason_codes)


def extract_nonblocking_startup_reason_codes(payload: dict[str, Any]) -> tuple[str, ...]:
    """Return startup findings that should stay visible but not block runtime trading."""

    blocking = set(extract_runtime_failover_startup_reason_codes(payload))
    reason_codes: list[str] = []
    seen: set[str] = set()
    validation = payload.get("validation")
    if (
        isinstance(validation, dict)
        and bool(validation.get("has_warnings"))
        and "CONFIG_VALIDATION_WARNING" not in blocking
    ):
        seen.add("CONFIG_VALIDATION_WARNING")
        reason_codes.append("CONFIG_VALIDATION_WARNING")
    for item in _iter_non_ok_items(payload):
        candidate = _normalize_reason_code(str(item.get("name", "")))
        if not candidate or candidate in blocking or candidate in seen:
            continue
        seen.add(candidate)
        reason_codes.append(candidate)
    return tuple(reason_codes)


@dataclass(frozen=True, slots=True)
class StartupCheckItem:
    """One startup self-check result."""

    name: str
    ok: bool
    severity: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "ok": self.ok,
            "severity": self.severity,
            "message": self.message,
            "details": dict(self.details),
        }


@dataclass(slots=True)
class StartupSelfCheckResult:
    """Summary of startup checks and config validation."""

    mode: str
    checked_at: datetime = field(default_factory=_utc_now)
    validation: ConfigValidationResult | None = None
    items: list[StartupCheckItem] = field(default_factory=list)

    @property
    def has_errors(self) -> bool:
        validation_errors = self.validation.has_errors if self.validation is not None else False
        return validation_errors or any(item.severity == "ERROR" and not item.ok for item in self.items)

    @property
    def has_warnings(self) -> bool:
        validation_warnings = self.validation.has_warnings if self.validation is not None else False
        return validation_warnings or any(
            item.severity == "WARNING" and not item.ok for item in self.items
        )

    def add_item(
        self,
        *,
        name: str,
        ok: bool,
        severity: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.items.append(
            StartupCheckItem(
                name=name,
                ok=ok,
                severity=severity,
                message=message,
                details=dict(details or {}),
            )
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "checked_at": self.checked_at.isoformat(),
            "has_errors": self.has_errors,
            "has_warnings": self.has_warnings,
            "validation": None if self.validation is None else self.validation.to_dict(),
            "items": [item.to_dict() for item in self.items],
        }

    def to_text(self) -> str:
        error_count = sum(
            1
            for item in self.items
            if item.severity == "ERROR" and not item.ok
        )
        warning_count = sum(
            1
            for item in self.items
            if item.severity == "WARNING" and not item.ok
        )
        if self.validation is not None:
            error_count += sum(1 for issue in self.validation.issues if issue.severity == "ERROR")
            warning_count += sum(1 for issue in self.validation.issues if issue.severity == "WARNING")
        lines = [
            f"Startup self-check for mode={self.mode}",
            f"Checked at: {self.checked_at.isoformat()}",
            f"Errors: {error_count}",
            f"Warnings: {warning_count}",
        ]
        if self.validation is not None and self.validation.issues:
            lines.append("Configuration findings:")
            for issue in self.validation.issues:
                location = f" ({issue.field_path})" if issue.field_path else ""
                lines.append(f"- {issue.severity} {issue.code}{location}: {issue.message}")
        if self.items:
            lines.append("Runtime checks:")
            for item in self.items:
                prefix = "PASS" if item.ok else item.severity
                lines.append(f"- {prefix} {item.name}: {item.message}")
        return "\n".join(lines)

    def raise_for_errors(self) -> None:
        if self.has_errors:
            raise RuntimeError(self.to_text())


def _ensure_directory(path: Path, *, name: str, result: StartupSelfCheckResult) -> None:
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        result.add_item(
            name=name,
            ok=False,
            severity="ERROR",
            message=f"Failed to create directory {path}: {exc}",
            details={"path": str(path)},
        )
        return
    result.add_item(
        name=name,
        ok=True,
        severity="INFO",
        message=f"Directory ready: {path}",
        details={"path": str(path)},
    )


def _check_sqlite_writable(path: Path, result: StartupSelfCheckResult) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path)
        with connection:
            connection.execute("CREATE TABLE IF NOT EXISTS startup_self_check (id INTEGER PRIMARY KEY)")
        connection.close()
    except sqlite3.Error as exc:
        result.add_item(
            name="sqlite_audit_store",
            ok=False,
            severity="ERROR",
            message=f"SQLite audit store is not writable: {exc}",
            details={"path": str(path)},
        )
        return
    result.add_item(
        name="sqlite_audit_store",
        ok=True,
        severity="INFO",
        message=f"SQLite audit store is writable: {path}",
        details={"path": str(path)},
    )


def _check_failover_queue(settings: AppSettings, result: StartupSelfCheckResult) -> None:
    try:
        policy = load_failover_policy(settings.integrations.failover_policy_file, root_path=settings.root_path)
    except Exception as exc:
        result.add_item(
            name="failover_mode",
            ok=False,
            severity="ERROR",
            message=f"Failover policy could not be loaded: {exc}",
            details={"path": str(settings.integrations.failover_policy_file)},
        )
        return

    _ensure_directory(policy.queue_dir, name="llm_queue_dir", result=result)
    result.add_item(
        name="failover_mode",
        ok=True,
        severity="INFO",
        message=(
            "Failover policy loaded with default mode "
            f"{policy.default_mode.value}."
        ),
        details={
            "path": str(settings.integrations.failover_policy_file),
            "default_mode": policy.default_mode.value,
            "critical_context_required_for_new_entries": policy.critical_context_required_for_new_entries,
            "reconciliation_pending_threshold": policy.reconciliation_pending_threshold,
            "reconciliation_deferred_threshold": policy.reconciliation_deferred_threshold,
            "duplicate_runtime_process_threshold": policy.duplicate_runtime_process_threshold,
        },
    )


def _check_mt5_connectivity(settings: AppSettings, result: StartupSelfCheckResult) -> None:
    if settings.app.mode != RuntimeMode.LIVE:
        result.add_item(
            name="mt5_connectivity",
            ok=True,
            severity="INFO",
            message="MT5 connectivity probe skipped outside live mode.",
            details={"mode": settings.app.mode.value},
        )
        return

    try:
        import MetaTrader5 as mt5  # type: ignore[import-not-found]
    except ImportError as exc:
        result.add_item(
            name="mt5_connectivity",
            ok=False,
            severity="ERROR",
            message=f"MetaTrader5 package is unavailable: {exc}",
        )
        return

    initialized = False
    try:
        initialized = mt5.initialize(path=settings.broker.mt5_path) if settings.broker.mt5_path else mt5.initialize()
        if not initialized:
            result.add_item(
                name="mt5_connectivity",
                ok=False,
                severity="ERROR",
                message=f"MT5 terminal initialization failed: {mt5.last_error()}",
            )
            return
        terminal_info = mt5.terminal_info()
        account_info = mt5.account_info()
        if terminal_info is None or account_info is None:
            result.add_item(
                name="mt5_connectivity",
                ok=False,
                severity="ERROR",
                message="MT5 terminal initialized but terminal/account info is unavailable.",
            )
            return
        account_payload = account_info._asdict() if hasattr(account_info, "_asdict") else {}
        result.add_item(
            name="mt5_connectivity",
            ok=True,
            severity="INFO",
            message="MT5 connectivity probe succeeded.",
            details={
                "login": account_payload.get("login"),
                "server": account_payload.get("server"),
            },
        )
    except Exception as exc:  # pragma: no cover - live environment dependent
        result.add_item(
            name="mt5_connectivity",
            ok=False,
            severity="ERROR",
            message=f"MT5 terminal probe failed: {exc}",
        )
    finally:
        if initialized:
            mt5.shutdown()


def _check_mt5_login_mode(settings: AppSettings, result: StartupSelfCheckResult) -> None:
    if settings.app.mode != RuntimeMode.LIVE:
        result.add_item(
            name="mt5_login_mode",
            ok=True,
            severity="INFO",
            message="MT5 login mode probe skipped outside live mode.",
            details={"mode": settings.app.mode.value},
        )
        return

    has_login = bool(settings.broker.login)
    has_password = bool(settings.broker.password)
    has_server = bool(settings.broker.server)
    configured_count = sum(1 for value in (has_login, has_password, has_server) if value)

    if configured_count == 0:
        result.add_item(
            name="mt5_login_mode",
            ok=True,
            severity="INFO",
            message="Live mode is configured for manual connected-terminal operation.",
            details={
                "mode": "MANUAL_CONNECTED_TERMINAL_MODE",
                "login_configured": False,
                "password_configured": False,
                "server_configured": False,
            },
        )
        return

    if configured_count == 3:
        result.add_item(
            name="mt5_login_mode",
            ok=True,
            severity="INFO",
            message="Live mode is configured for explicit MT5 credential login.",
            details={
                "mode": "EXPLICIT_CREDENTIALS_MODE",
                "login_configured": True,
                "password_configured": True,
                "server_configured": True,
            },
        )
        return

    result.add_item(
        name="mt5_login_mode",
        ok=False,
        severity="WARNING",
        message="Live mode has partial MT5 credentials configured. Complete the explicit login fields or rely on a manually connected terminal session.",
        details={
            "mode": "PARTIAL_CREDENTIALS_MODE",
            "login_configured": has_login,
            "password_configured": has_password,
            "server_configured": has_server,
        },
    )


def _check_local_control_health(settings: AppSettings, result: StartupSelfCheckResult) -> None:
    status = probe_local_control_plane(
        default_local_control_config_path(settings.root_path),
        root_path=settings.root_path,
        enabled=settings.integrations.local_control_enabled,
    )
    if not settings.integrations.local_control_enabled:
        result.add_item(
            name="local_control_health",
            ok=True,
            severity="INFO",
            message="Local control center disabled by runtime settings.",
            details=status.to_dict(),
        )
        return
    if status.available:
        operating_mode = "gateway-backed" if status.gateway_enabled else "standalone"
        result.add_item(
            name="local_control_health",
            ok=True,
            severity="INFO",
            message=f"Local control center ready in {operating_mode} mode.",
            details=status.to_dict(),
        )
        return
    result.add_item(
        name="local_control_health",
        ok=False,
        severity="WARNING",
        message=(
            f"Local control center is degraded. Degraded mode {status.degraded_mode} "
            "keeps runtime control local and bounded."
        ),
        details=status.to_dict(),
    )


def list_runtime_processes(root_path: Path) -> list[dict[str, Any]]:
    if os.name != "nt":
        return []
    escaped_root = str(root_path.resolve()).replace("\\", "\\\\")
    # Fetch matching processes AND their ParentProcessId so we can strip launcher
    # parents.  On Windows, the .venv Python shim creates a parent launcher
    # process and a child interpreter — both share the same CommandLine, so a
    # naïve count sees 2 processes for one coordinator instance.  We keep only
    # leaf processes (those whose ProcessId is NOT the ParentProcessId of any
    # other matching process in the result set).
    command = (
        "$ErrorActionPreference='Stop'; "
        "$pattern1='scripts[\\\\/]run_live\\.ps1'; "
        "$pattern2='decision\\.coordinator'; "
        "$root=[regex]::Escape('" + escaped_root + "'); "
        "$matches=Get-CimInstance Win32_Process | "
        "Where-Object { $_.CommandLine -and (($_.CommandLine -match $pattern1) -or ($_.CommandLine -match $pattern2)) -and ($_.CommandLine -match $root) }; "
        "$parentIds=$matches | ForEach-Object { $_.ParentProcessId }; "
        "$leaves=$matches | Where-Object { $_.ProcessId -notin $parentIds }; "
        "$leaves | Select-Object ProcessId, Name, CommandLine | ConvertTo-Json -Compress"
    )
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-Command", command],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0 or not completed.stdout.strip():
        return []
    try:
        payload = json.loads(completed.stdout)
    except Exception:
        return []
    if isinstance(payload, dict):
        payload = [payload]
    if not isinstance(payload, list):
        return []
    return [item for item in payload if isinstance(item, dict)]


def _check_duplicate_runtime_processes(settings: AppSettings, result: StartupSelfCheckResult) -> None:
    processes = list_runtime_processes(settings.root_path)
    if len(processes) <= 1:
        result.add_item(
            name="duplicate_runtime_processes",
            ok=True,
            severity="INFO",
            message="No duplicate supervised runtime processes were detected.",
            details={"process_count": len(processes)},
        )
        return
    result.add_item(
        name="duplicate_runtime_processes",
        ok=False,
        severity="WARNING",
        message="Duplicate supervised runtime processes were detected.",
        details={
            "process_count": len(processes),
            "sample_processes": processes[:5],
        },
    )


def _check_telegram_notifications(settings: AppSettings, result: StartupSelfCheckResult) -> None:
    if not settings.integrations.telegram_enabled:
        result.add_item(
            name="telegram_notifications",
            ok=True,
            severity="INFO",
            message="Telegram notifications disabled by runtime settings.",
            details={"enabled": False},
        )
        return

    reasons: list[str] = []
    token = settings.integrations.telegram_bot_token or ""
    chat_id = settings.integrations.telegram_chat_id or ""
    if not token.strip():
        reasons.append("TELEGRAM_BOT_TOKEN_MISSING")
    if not chat_id.strip():
        reasons.append("TELEGRAM_CHAT_ID_MISSING")
    if "<" in token or ">" in token:
        reasons.append("TELEGRAM_BOT_TOKEN_PLACEHOLDER")
    if "<" in chat_id or ">" in chat_id:
        reasons.append("TELEGRAM_CHAT_ID_PLACEHOLDER")

    if reasons:
        result.add_item(
            name="telegram_notifications",
            ok=False,
            severity="WARNING",
            message="Telegram notifications are enabled but not fully configured.",
            details={
                "enabled": True,
                "reason_codes": reasons,
                "heartbeat_interval_seconds": settings.integrations.telegram_heartbeat_interval_seconds,
            },
        )
        return

    result.add_item(
        name="telegram_notifications",
        ok=True,
        severity="INFO",
        message="Telegram notifications are enabled and configured.",
        details={
            "enabled": True,
            "chat_id": chat_id,
            "heartbeat_interval_seconds": settings.integrations.telegram_heartbeat_interval_seconds,
        },
    )


def _check_telegram_control(settings: AppSettings, result: StartupSelfCheckResult) -> None:
    enabled = os.getenv("TELEGRAM_CONTROL_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
    if not enabled:
        result.add_item(
            name="telegram_control",
            ok=True,
            severity="INFO",
            message="Telegram control is disabled by environment settings.",
            details={"enabled": False},
        )
        return

    reason_codes: list[str] = []
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    operator_ids_raw = os.getenv("TELEGRAM_OPERATOR_CHAT_IDS", "").strip()
    fallback_chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    operator_ids = [item.strip() for item in operator_ids_raw.split(",") if item.strip()]
    auth_required = False
    if settings.integrations.local_control_enabled:
        try:
            control_config = load_local_command_center_config(
                default_local_control_config_path(settings.root_path),
                root_path=settings.root_path,
            )
            auth_required = control_config.auth_required
        except Exception:
            reason_codes.append("LOCAL_CONTROL_CONFIG_UNAVAILABLE")
            auth_required = True

    if not token:
        reason_codes.append("TELEGRAM_BOT_TOKEN_MISSING")
    if not settings.integrations.local_control_enabled:
        reason_codes.append("LOCAL_CONTROL_DISABLED")
    if "<" in token or ">" in token:
        reason_codes.append("TELEGRAM_BOT_TOKEN_PLACEHOLDER")
    if not operator_ids and not fallback_chat_id:
        reason_codes.append("TELEGRAM_OPERATOR_CHAT_IDS_MISSING")
    if auth_required:
        control_token = os.getenv("LOCAL_CONTROL_TOKEN", "").strip()
        if not control_token:
            reason_codes.append("LOCAL_CONTROL_TOKEN_MISSING")
        if "<" in control_token or ">" in control_token:
            reason_codes.append("LOCAL_CONTROL_TOKEN_PLACEHOLDER")

    if reason_codes:
        result.add_item(
            name="telegram_control",
            ok=False,
            severity="WARNING",
            message="Telegram control is enabled but not fully configured.",
            details={"enabled": True, "reason_codes": reason_codes},
        )
        return

    result.add_item(
        name="telegram_control",
        ok=True,
        severity="INFO",
        message=(
            "Telegram control is enabled and configured."
            if auth_required
            else "Telegram control is enabled and configured for standalone local-control mode."
        ),
        details={
            "enabled": True,
            "auth_required": auth_required,
            "operator_chat_count": len(operator_ids) if operator_ids else 1,
            "requested_by": os.getenv("TELEGRAM_OPERATOR_NAME", "telegram-operator"),
        },
    )


def _check_codex_availability(settings: AppSettings, result: StartupSelfCheckResult) -> None:
    interaction_log_path = settings.monitoring.logs_dir / "codex_interactions.jsonl"
    if not settings.integrations.codex_maintenance_enabled:
        result.add_item(
            name="codex_availability",
            ok=True,
            severity="INFO",
            message="Codex bounded analysis is disabled by runtime settings.",
            details={"enabled": False, "interaction_log_path": str(interaction_log_path)},
        )
        return

    adapter = CodexMaintenanceAdapter(interaction_log_path=interaction_log_path)
    last_status = None
    last_timestamp = None
    if adapter.interaction_log_path.exists():
        try:
            lines = [line for line in adapter.interaction_log_path.read_text(encoding="utf-8").splitlines() if line]
            if lines:
                payload = json.loads(lines[-1])
                if isinstance(payload, dict):
                    last_status = payload.get("status")
                    last_timestamp = payload.get("timestamp")
        except Exception:
            last_status = "UNREADABLE"
            last_timestamp = None

    result.add_item(
        name="codex_availability",
        ok=True,
        severity="INFO",
        message="Codex bounded analysis is enabled; runtime fallback remains active if transport is unavailable.",
        details={
            "enabled": True,
            "interaction_log_path": str(adapter.interaction_log_path),
            "last_status": last_status,
            "last_timestamp": last_timestamp,
        },
    )


def _check_news_collector_status(
    settings: AppSettings,
    result: StartupSelfCheckResult,
    *,
    news_config_path: Path | None,
) -> None:
    if not settings.news.enabled:
        result.add_item(
            name="news_collector_status",
            ok=True,
            severity="INFO",
            message="News gate and collector are disabled by runtime settings.",
            details={"enabled": False},
        )
        return

    if news_config_path is None or not news_config_path.exists():
        result.add_item(
            name="news_collector_status",
            ok=False,
            severity="WARNING",
            message="News collector configuration file is missing.",
            details={"config_path": None if news_config_path is None else str(news_config_path)},
        )
        return

    try:
        gate = PreTradeGate.from_yaml(settings.news, config_path=news_config_path)
        gate.collector.collect_recent(
            as_of=_utc_now(),
            lookback_minutes=gate.config.collector_lookback_minutes,
            per_source_limit=gate.config.collector_per_source_limit,
        )
        collector_status = gate.collector.last_collection_status
    except Exception as exc:
        result.add_item(
            name="news_collector_status",
            ok=False,
            severity="ERROR",
            message=f"News collector could not be initialized: {exc}",
            details={"config_path": str(news_config_path)},
        )
        return

    raw_news = _read_yaml(news_config_path).get("news", {})
    configured_source_names: list[str] = []
    source_health: list[dict[str, Any]] = []
    source_state_counts: dict[str, int] = {}
    for index, item in enumerate(raw_news.get("sources", [])):
        if not isinstance(item, dict):
            continue
        source_name = str(item.get("source_name") or item.get("name") or f"source-{index:03d}")
        configured_source_names.append(source_name)
    for source in gate.collector.sources:
        health = assess_headline_source_health(
            source,
            as_of=_utc_now(),
            stale_after_minutes=gate.config.headline_stale_after_minutes,
        )
        health_payload = health.to_dict()
        if health.state == "REMOTE_UNPROBED" and source.source_name in collector_status.failed_source_names:
            health_payload["state"] = "SOURCE_FAILED"
            health_payload["reason_codes"] = ["HEADLINE_SOURCE_FAILED"]
        source_health.append(health_payload)
        state = str(health_payload["state"])
        source_state_counts[state] = source_state_counts.get(state, 0) + 1

    severity = "INFO"
    ok = True
    if collector_status.fully_unavailable:
        severity = "WARNING"
        ok = False
        message = "News collector is currently unavailable across all configured sources."
    elif collector_status.total_sources <= 0:
        message = "News collector has no external sources configured; calendar-only fallback is active."
    elif source_state_counts.get("SOURCE_NOT_POPULATED", 0) > 0:
        severity = "WARNING"
        ok = False
        message = (
            "News collector sources are configured, but one or more local source files are not populated yet. "
            "Calendar-only and empty-news fallback remain active."
        )
    elif source_state_counts.get("STALE_SOURCE", 0) > 0:
        severity = "WARNING"
        ok = False
        message = "News collector is available, but one or more configured sources are stale."
    elif source_state_counts.get("POPULATED_HEALTHY", 0) > 0:
        message = "News collector configuration loaded successfully with populated healthy sources."
    elif source_state_counts.get("EMPTY_HEALTHY", 0) > 0:
        message = "News collector configuration loaded successfully; sources are healthy but currently empty."
    else:
        message = "News collector configuration loaded successfully."

    result.add_item(
        name="news_collector_status",
        ok=ok,
        severity=severity,
        message=message,
        details={
            "config_path": str(news_config_path),
            "collector_status": collector_status.to_dict(),
            "configured_sources": configured_source_names,
            "source_health": source_health,
            "source_state_counts": source_state_counts,
        },
    )


def _check_reconciliation_health(settings: AppSettings, result: StartupSelfCheckResult) -> None:
    try:
        policy = load_failover_policy(settings.integrations.failover_policy_file, root_path=settings.root_path)
        store = BridgeReconciliationStore(settings.monitoring.audit_db_path)
        try:
            pending_count = store.count_unreconciled_decisions()
            deferred_count = store.count_reconciliation_results_by_status("RECONCILIATION_DEFERRED")
        finally:
            store.close()
    except Exception as exc:
        result.add_item(
            name="reconciliation_health",
            ok=False,
            severity="ERROR",
            message=f"Reconciliation health check failed: {exc}",
            details={"audit_db_path": str(settings.monitoring.audit_db_path)},
        )
        return

    over_pending = pending_count >= policy.reconciliation_pending_threshold
    over_deferred = deferred_count >= policy.reconciliation_deferred_threshold
    if over_pending or over_deferred:
        result.add_item(
            name="reconciliation_health",
            ok=False,
            severity="WARNING",
            message="Reconciliation backlog exceeds the configured failover threshold.",
            details={
                "pending_count": pending_count,
                "deferred_count": deferred_count,
                "pending_threshold": policy.reconciliation_pending_threshold,
                "deferred_threshold": policy.reconciliation_deferred_threshold,
            },
        )
        return

    result.add_item(
        name="reconciliation_health",
        ok=True,
        severity="INFO",
        message="Reconciliation backlog is within configured thresholds.",
        details={
            "pending_count": pending_count,
            "deferred_count": deferred_count,
            "pending_threshold": policy.reconciliation_pending_threshold,
            "deferred_threshold": policy.reconciliation_deferred_threshold,
        },
    )


def _check_publication_hygiene(root_path: Path, result: StartupSelfCheckResult) -> None:
    findings: list[str] = []

    env_file = root_path / ".env"
    if env_file.exists():
        findings.append(".env")

    artifact_dirs = [
        root_path / "data",
        root_path / "logs",
        root_path / "reports",
        root_path / "mql5" / "Files" / "inbound",
        root_path / "mql5" / "Files" / "outbound",
    ]
    for directory in artifact_dirs:
        if not directory.exists():
            continue
        for file_path in directory.rglob("*"):
            if not file_path.is_file():
                continue
            if file_path.name == ".gitkeep":
                continue
            findings.append(str(file_path.relative_to(root_path)))

    egg_info_root = root_path / "src"
    if egg_info_root.exists():
        for egg_info in egg_info_root.rglob("*.egg-info"):
            findings.append(str(egg_info.relative_to(root_path)))

    if not findings:
        result.add_item(
            name="publication_hygiene",
            ok=True,
            severity="INFO",
            message="No repo-local secret or runtime artifacts were detected outside placeholder files.",
        )
        return

    unique_findings = sorted(set(findings))
    result.add_item(
        name="publication_hygiene",
        ok=False,
        severity="WARNING",
        message=(
            "Repo-local secret or runtime artifacts are present. Keep these paths out of version "
            "control before private GitHub publication."
        ),
        details={
            "artifact_count": len(unique_findings),
            "artifacts": unique_findings[:20],
        },
    )


def run_startup_self_check(
    settings: AppSettings,
    *,
    news_config_path: Path | None = None,
    failover_policy_path: Path | None = None,
    write_audit: bool = True,
) -> StartupSelfCheckResult:
    """Run deterministic startup checks for runtime safety and diagnostics."""

    result = StartupSelfCheckResult(mode=settings.app.mode.value)
    result.validation = validate_settings(
        settings,
        news_config_path=news_config_path,
        failover_policy_path=failover_policy_path,
    )

    _ensure_directory(settings.monitoring.logs_dir, name="logs_dir", result=result)
    _ensure_directory(settings.execution.bridge_inbound_dir, name="bridge_inbound_dir", result=result)
    _ensure_directory(settings.execution.bridge_outbound_dir, name="bridge_outbound_dir", result=result)
    _check_sqlite_writable(settings.monitoring.audit_db_path, result)
    _check_failover_queue(settings, result)
    _check_local_control_health(settings, result)
    _check_codex_availability(settings, result)
    _check_news_collector_status(settings, result, news_config_path=news_config_path)
    _check_mt5_login_mode(settings, result)
    _check_telegram_notifications(settings, result)
    _check_telegram_control(settings, result)
    _check_reconciliation_health(settings, result)
    _check_duplicate_runtime_processes(settings, result)
    _check_publication_hygiene(settings.root_path, result)
    _check_mt5_connectivity(settings, result)

    if write_audit:
        severity = AuditSeverity.ERROR if result.has_errors else AuditSeverity.INFO
        if result.has_warnings and not result.has_errors:
            severity = AuditSeverity.WARNING
        AuditLogger(settings.monitoring.logs_dir / "audit_events.jsonl").record(
            event_type="startup_self_check",
            trace_id="startup-self-check",
            payload=result.to_dict(),
            severity=severity,
            summary=f"Startup self-check completed for mode={settings.app.mode.value}",
        )
    return result


__all__ = [
    "StartupCheckItem",
    "StartupSelfCheckResult",
    "extract_nonblocking_startup_reason_codes",
    "extract_runtime_failover_startup_reason_codes",
    "list_runtime_processes",
    "run_startup_self_check",
]
