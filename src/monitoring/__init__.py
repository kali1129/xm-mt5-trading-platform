"""Monitoring, alerting, and audit helpers with lazy exports."""

from __future__ import annotations

from importlib import import_module
from typing import Any


_EXPORTS = {
    "AlertEvent": ("monitoring.alerts", "AlertEvent"),
    "AlertManager": ("monitoring.alerts", "AlertManager"),
    "AlertSeverity": ("monitoring.alerts", "AlertSeverity"),
    "AuditLogEntry": ("monitoring.audit_logger", "AuditLogEntry"),
    "AuditLogger": ("monitoring.audit_logger", "AuditLogger"),
    "AuditSeverity": ("monitoring.audit_logger", "AuditSeverity"),
    "ControlCenterViewBuilder": ("monitoring.control_center_views", "ControlCenterViewBuilder"),
    "DailyAuditSummary": ("monitoring.audit_logger", "DailyAuditSummary"),
    "DashboardBuilder": ("monitoring.dashboards", "DashboardBuilder"),
    "DashboardSnapshot": ("monitoring.dashboards", "DashboardSnapshot"),
    "DemoValidationBaseline": ("monitoring.demo_validation", "DemoValidationBaseline"),
    "DemoValidationItem": ("monitoring.demo_validation", "DemoValidationItem"),
    "DemoValidationReport": ("monitoring.demo_validation", "DemoValidationReport"),
    "FailoverAuditLogger": ("monitoring.failover_audit", "FailoverAuditLogger"),
    "FailoverAuditRecord": ("monitoring.failover_audit", "FailoverAuditRecord"),
    "FailoverAuditSummary": ("monitoring.failover_audit", "FailoverAuditSummary"),
    "HealthCheckResult": ("monitoring.healthcheck", "HealthCheckResult"),
    "HealthChecker": ("monitoring.healthcheck", "HealthChecker"),
    "HealthStatus": ("monitoring.healthcheck", "HealthStatus"),
    "IncidentReport": ("monitoring.alerts", "IncidentReport"),
    "MonitoringService": ("monitoring.service", "MonitoringService"),
    "NewsAuditLogger": ("monitoring.news_audit_log", "NewsAuditLogger"),
    "NewsAuditSummary": ("monitoring.news_audit_log", "NewsAuditSummary"),
    "PerformanceSnapshot": ("monitoring.performance_tracker", "PerformanceSnapshot"),
    "PerformanceTracker": ("monitoring.performance_tracker", "PerformanceTracker"),
    "SystemHealthSnapshot": ("monitoring.healthcheck", "SystemHealthSnapshot"),
    "TelegramNotificationConfig": ("monitoring.telegram_notifier", "TelegramNotificationConfig"),
    "TelegramNotifier": ("monitoring.telegram_notifier", "TelegramNotifier"),
    "TelegramSendResult": ("monitoring.telegram_notifier", "TelegramSendResult"),
    "capture_demo_validation_baseline": ("monitoring.demo_validation", "capture_demo_validation_baseline"),
    "validate_supervised_demo": ("monitoring.demo_validation", "validate_supervised_demo"),
}

__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = _EXPORTS[name]
    module = import_module(module_name)
    value = getattr(module, attr_name)
    globals()[name] = value
    return value
