"""Operational monitoring, alerting, and JSON audit hooks."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from common.clock import ensure_utc, utc_now
from common.enums import GateState, RiskDisposition
from common.models import (
    ClosedTradeEvent,
    ExecutionReport,
    FeatureSnapshot,
    MarketBar,
    NewsGateDecision,
    RiskDecision,
    Signal,
    TradePerformanceSummary,
)
from integrations.codex_auth_monitor import build_codex_operator_help
from monitoring.alerts import AlertEvent, AlertManager
from monitoring.audit_logger import AuditLogger, AuditSeverity
from monitoring.dashboards import DashboardBuilder, DashboardSnapshot
from monitoring.healthcheck import HealthChecker, HealthCheckResult
from monitoring.news_audit_log import NewsAuditLogger
from monitoring.notification_governor import (
    NotificationGovernorConfig,
    NotificationMode,
    TelegramNotificationGovernor,
)
from monitoring.performance_tracker import DailyPnLEvent, DailyPnLManager, DailyPnLStatus, PerformanceTracker
from monitoring.telegram_notifier import TelegramNotifier, TelegramSendResult, parse_telegram_datetime
from monitoring.telegram_operator_output import (
    DEFAULT_OPERATOR_MESSAGE_MODE,
    TelegramOperatorStateStore,
    operator_status_emoji,
    select_operator_message_text,
    simplify_reason_text,
    summarize_reason_codes,
)
from persistence.sqlite_store import SQLiteAuditStore


class MonitoringService:
    """Coordinates audit logs, performance counters, health checks, and alerts."""

    def __init__(
        self,
        audit_store: SQLiteAuditStore,
        logger: logging.Logger,
        *,
        audit_logger: AuditLogger | None = None,
        alert_manager: AlertManager | None = None,
        performance_tracker: PerformanceTracker | None = None,
        health_checker: HealthChecker | None = None,
        dashboard_builder: DashboardBuilder | None = None,
        max_spread_points: float | None = None,
        max_spread_points_by_symbol: dict[str, float] | None = None,
        max_daily_loss_pct: float | None = None,
        dashboard_dir: Path | None = None,
        news_audit_logger: NewsAuditLogger | None = None,
        telegram_notifier: TelegramNotifier | None = None,
        notification_governor: TelegramNotificationGovernor | None = None,
        daily_pnl_manager: DailyPnLManager | None = None,
        runtime_mode: str = "unknown",
    ) -> None:
        self.audit_store = audit_store
        self.logger = logger
        self.audit_logger = audit_logger
        self.alert_manager = alert_manager
        self.performance_tracker = performance_tracker or PerformanceTracker()
        self.health_checker = health_checker or HealthChecker()
        self.dashboard_builder = dashboard_builder or DashboardBuilder()
        self.max_spread_points = max_spread_points
        self.max_spread_points_by_symbol = (
            {str(key): float(value) for key, value in max_spread_points_by_symbol.items()}
            if max_spread_points_by_symbol is not None
            else None
        )
        self.max_daily_loss_pct = max_daily_loss_pct
        self.dashboard_dir = dashboard_dir
        self.news_audit_logger = news_audit_logger
        self.telegram_notifier = telegram_notifier
        self.daily_pnl_manager = daily_pnl_manager
        self.runtime_mode = str(runtime_mode or "unknown").lower()
        self._recent_alerts: list[AlertEvent] = []
        self._latest_trade_performance: TradePerformanceSummary | None = None
        self._latest_failover_payload: dict[str, Any] | None = None
        self._latest_blocked_trade_payload: dict[str, Any] | None = None
        # Idempotency guards for once-per-day events (in-process deduplication)
        self._daily_summary_emitted_for: set[str] = set()  # "YYYY-MM-DD:MODE"
        self._latest_daily_pnl_status: DailyPnLStatus | None = (
            None if self.daily_pnl_manager is None else self.daily_pnl_manager.load_persisted_status()
        )
        self.telegram_governor = notification_governor or self._build_notification_governor()
        self.telegram_operator_state = self._build_operator_state_store()

    @staticmethod
    def _reason_text(values: list[str] | tuple[str, ...] | set[str] | None) -> str:
        if not values:
            return "N/A"
        normalized = [str(value).strip() for value in values if str(value).strip()]
        return ", ".join(normalized) if normalized else "N/A"

    @staticmethod
    def _blocked_reason_summary(payload: dict[str, Any]) -> str:
        """One-line human-readable summary of WHY a trade was blocked.

        Uses simplify_reason_text so contextual codes map to the same friendly
        Spanish text used in all other Telegram notifications.
        """
        reason_codes = [str(c) for c in (payload.get("reason_codes") or [])]
        contextual = [str(c) for c in (payload.get("contextual_reason_codes") or [])]
        gate_state = str(payload.get("gate_state") or "").upper()
        daily_stop = bool(payload.get("daily_stop_active", False))
        trading_enabled = bool(payload.get("daily_trading_enabled", True))
        symbol_allowed = bool(payload.get("symbol_allowed_today", True))
        gate_reason = str(payload.get("gate_reason") or "").split(";")[0].strip()

        if "NO_ENTRY_SIGNAL" in reason_codes:
            return "sin señal"
        if "KILL_SWITCH_ENGAGED" in reason_codes:
            return "kill switch activo"
        if daily_stop:
            rc = str(payload.get("daily_stop_reason_code") or "DAILY_STOP")
            return simplify_reason_text(rc) or f"stop diario ({rc})"
        if not trading_enabled:
            return "trading deshabilitado hoy"
        if not symbol_allowed:
            return "símbolo no permitido hoy"
        # Use gate_reason first — it's the most specific contextual signal
        # Fall back to contextual_reason_codes if gate_reason is absent
        for code in ([gate_reason] if gate_reason else contextual):
            if code:
                return simplify_reason_text(code) or code.lower().replace("_", " ")
        if "NEWS_GATE_BLOCKED" in reason_codes or gate_state == "BLOCK_NEW_ENTRIES":
            return "news gate bloqueado"
        if "MANUAL_REVIEW_REQUIRED" in reason_codes or gate_state == "REVIEW_REQUIRED":
            return "revisión manual requerida"
        if "FILTER_SESSION_BLOCKED" in reason_codes:
            return "fuera de sesión"
        if reason_codes:
            return simplify_reason_text(reason_codes[0]) or reason_codes[0].lower().replace("_", " ")
        return "bloqueado"

    @staticmethod
    def _normalize_reason_codes(values: Any) -> list[str]:
        if values is None:
            return []
        if isinstance(values, str):
            candidates = values.split(";")
        elif isinstance(values, (list, tuple, set)):
            candidates = list(values)
        else:
            candidates = [values]
        normalized = sorted({str(item).strip().upper() for item in candidates if str(item).strip()})
        return normalized

    def _resolve_max_spread_points(self, symbol: str | None) -> float | None:
        normalized_symbol = str(symbol or "").strip()
        if self.max_spread_points_by_symbol:
            if normalized_symbol and normalized_symbol in self.max_spread_points_by_symbol:
                return float(self.max_spread_points_by_symbol[normalized_symbol])
            if "default" in self.max_spread_points_by_symbol:
                return float(self.max_spread_points_by_symbol["default"])
        if self.max_spread_points is None:
            return None
        return float(self.max_spread_points)

    @staticmethod
    def _summary_event_class(mode: str) -> str:
        normalized_mode = str(mode or "unknown").strip().lower()
        if normalized_mode in {"live", "demo", "paper"}:
            return f"{normalized_mode}_summary"
        return "summary"

    @staticmethod
    def _reason_flags(*reason_groups: list[str] | tuple[str, ...] | set[str] | None) -> dict[str, bool]:
        reason_codes = {
            str(item).strip().upper()
            for group in reason_groups
            if group
            for item in group
            if str(item).strip()
        }
        return {
            "stale_bridge_detected": bool({"STALE_BRIDGE_MESSAGES", "BRIDGE_STALE"} & reason_codes),
            "mt5_disconnected_detected": "MT5_DISCONNECTED" in reason_codes,
            "duplicate_runtime_processes_detected": "DUPLICATE_RUNTIME_PROCESSES" in reason_codes,
        }

    def _notify_telegram(
        self,
        *,
        event_type: str,
        correlation_id: str | None,
        lines: list[str] | None = None,
        simple_lines: list[str] | None = None,
        normal_lines: list[str] | None = None,
        technical_lines: list[str] | None = None,
        dedupe_key: str | None = None,
        cooldown_seconds: float | None = None,
        occurred_at: datetime | None = None,
        event_class: str | None = None,
        severity: str = "INFO",
        priority: bool = False,
        digest_event: bool = False,
    ) -> None:
        if self.telegram_notifier is None:
            return
        reference = ensure_utc(occurred_at or utc_now())
        resolved_simple_lines = [line for line in (simple_lines or lines or technical_lines or []) if line]
        resolved_normal_lines = [line for line in (normal_lines or resolved_simple_lines) if line]
        resolved_technical_lines = [line for line in (technical_lines or lines or resolved_simple_lines) if line]
        fingerprint = dedupe_key or self._fingerprint(
            {
                "event_type": event_type,
                "correlation_id": correlation_id,
                "lines": resolved_technical_lines,
            }
        )
        resolved_event_class = event_class or event_type
        if self.telegram_governor is not None:
            decision = self.telegram_governor.evaluate(
                event_class=resolved_event_class,
                fingerprint=fingerprint,
                severity=severity,
                reference=reference,
                cooldown_seconds=cooldown_seconds,
                priority=priority,
            )
        else:
            decision = None
        if decision is not None and not decision.should_send:
            self._record_telegram_result(
                TelegramSendResult(
                    event_type=event_type,
                    correlation_id=correlation_id,
                    attempted_at=reference,
                    delivered=False,
                    suppressed=True,
                    chat_id=self.telegram_notifier.config.chat_id,
                    error=decision.reason_code,
                    response_payload={
                        "event_class": resolved_event_class,
                        "suppressed_count": decision.suppressed_count,
                        "notification_mode": self.telegram_governor.config.mode.value,
                    },
                )
            )
            return

        effective_simple_lines = list(resolved_simple_lines)
        effective_normal_lines = list(resolved_normal_lines)
        effective_technical_lines = list(resolved_technical_lines)
        if decision is not None and decision.suppressed_count > 0:
            suppression_line = f"🔕 Similares omitidas: {decision.suppressed_count}"
            effective_simple_lines.append(suppression_line)
            effective_normal_lines.append(suppression_line)
            effective_technical_lines.append(f"Notificaciones similares suprimidas: {decision.suppressed_count}")
        message_mode = self._operator_message_mode()
        simple_text = "\n".join(effective_simple_lines)
        normal_text = "\n".join(effective_normal_lines)
        technical_text = "\n".join(effective_technical_lines)
        text = select_operator_message_text(
            mode=message_mode,
            simple_text=simple_text,
            normal_text=normal_text,
            technical_text=technical_text,
        )
        result = self.telegram_notifier.send_event(
            event_type=event_type,
            correlation_id=correlation_id,
            text=text,
            occurred_at=reference,
            event_class=resolved_event_class,
            source_runtime_mode=self.runtime_mode,
        )
        if result.delivered and self.telegram_governor is not None:
            self.telegram_governor.mark_sent(
                event_class=resolved_event_class,
                fingerprint=fingerprint,
                severity=severity,
                sent_at=reference,
                digest_event=digest_event,
            )
        elif result.suppressed and self.telegram_governor is not None:
            self.telegram_governor.record_suppression(
                event_class=resolved_event_class,
                reason_code=str(result.error or "SUPPRESSED_AFTER_GOVERNOR"),
            )
        if result.delivered:
            title = resolved_simple_lines[0] if resolved_simple_lines else event_type
            self._store_last_telegram_detail(
                simple_text=simple_text,
                normal_text=normal_text,
                technical_text=technical_text,
                title=title,
                source=event_type,
                correlation_id=correlation_id,
            )
        self._record_telegram_result(result)

    def _record_telegram_result(self, result: TelegramSendResult) -> None:
        if self.audit_logger is None:
            return
        self.audit_logger.record(
            event_type="telegram_notification",
            trace_id=result.correlation_id or result.event_type,
            correlation_id=result.correlation_id,
            payload=result.to_dict(),
            summary=f"Telegram notification result for {result.event_type}",
        )

    def _build_notification_governor(self) -> TelegramNotificationGovernor | None:
        if self.telegram_notifier is None:
            return None
        raw_mode = str(self.telegram_notifier.config.notification_mode or "NORMAL").upper()
        try:
            mode = NotificationMode(raw_mode)
        except ValueError:
            mode = NotificationMode.NORMAL
        state_path = self.telegram_notifier.config.governor_state_path
        if state_path is None and self.audit_logger is not None:
            state_path = self.audit_logger.path.parent / "telegram_notification_state.json"
        return TelegramNotificationGovernor(
            NotificationGovernorConfig(
                mode=mode,
                max_messages_per_hour_per_chat=self.telegram_notifier.config.max_messages_per_hour_per_chat,
                summary_event_classes=("live_summary",),
                cooldown_seconds_by_class={
                    "failover": self.telegram_notifier.config.failover_cooldown_seconds,
                    "blocked_trade": self.telegram_notifier.config.blocked_trade_cooldown_seconds,
                    "live_summary": (
                        self.telegram_notifier.config.live_summary_cooldown_seconds
                        or self.telegram_notifier.config.summary_cooldown_seconds
                    ),
                    "demo_summary": (
                        self.telegram_notifier.config.demo_summary_cooldown_seconds
                        or self.telegram_notifier.config.summary_cooldown_seconds
                    ),
                    "paper_summary": (
                        self.telegram_notifier.config.paper_summary_cooldown_seconds
                        or self.telegram_notifier.config.summary_cooldown_seconds
                    ),
                    "summary": self.telegram_notifier.config.summary_cooldown_seconds,
                    "panel_refresh": self.telegram_notifier.config.panel_refresh_cooldown_seconds,
                    "reconciliation": self.telegram_notifier.config.reconciliation_cooldown_seconds,
                    "codex_auth": 60,
                    "market_focus": 300,
                    # Once-per-day event — suppress duplicate new-day notifications for 24 h
                    "daily_pnl_state": 86400,
                },
                state_path=state_path,
            )
        )

    def _build_operator_state_store(self) -> TelegramOperatorStateStore | None:
        if self.telegram_notifier is None:
            return None
        runtime_mode_state_path = self.telegram_notifier.config.runtime_mode_state_path
        if runtime_mode_state_path is not None:
            return TelegramOperatorStateStore(runtime_mode_state_path.parent)
        if self.audit_logger is not None:
            return TelegramOperatorStateStore(self.audit_logger.path.parent / "telegram_operator_state")
        return None

    def _operator_message_mode(self) -> str:
        if self.telegram_notifier is None or self.telegram_operator_state is None:
            return DEFAULT_OPERATOR_MESSAGE_MODE
        return self.telegram_operator_state.read_mode(self.telegram_notifier.config.chat_id)

    def _store_last_telegram_detail(
        self,
        *,
        simple_text: str,
        technical_text: str,
        normal_text: str | None,
        title: str,
        source: str,
        correlation_id: str | None,
    ) -> None:
        if self.telegram_notifier is None or self.telegram_operator_state is None:
            return
        self.telegram_operator_state.write_last_detail(
            self.telegram_notifier.config.chat_id,
            simple_text=simple_text,
            normal_text=normal_text,
            technical_text=technical_text,
            title=title,
            source=source,
            command=source,
            correlation_id=correlation_id,
        )

    def telegram_notification_status(self) -> dict[str, Any] | None:
        if self.telegram_governor is None:
            return None
        payload = self.telegram_governor.status()
        if self.telegram_notifier is not None:
            payload["publisher"] = self.telegram_notifier.publisher_status()
        return payload

    def current_daily_pnl_status(self, *, reference_time: datetime | None = None) -> DailyPnLStatus | None:
        if self.daily_pnl_manager is None:
            return None
        status, events = self.daily_pnl_manager.ensure_current_day(reference_time=reference_time)
        self._latest_daily_pnl_status = status
        self._record_daily_pnl_events(events)
        return status

    def load_persisted_daily_pnl_status(self) -> DailyPnLStatus | None:
        if self.daily_pnl_manager is None:
            return None
        status = self.daily_pnl_manager.load_persisted_status()
        self._latest_daily_pnl_status = status
        return status

    def sync_daily_pnl(
        self,
        *,
        today_pnl_realized_usd: float | None = None,
        reference_time: datetime | None = None,
        changed_by: str = "runtime",
        source_channel: str = "runtime",
    ) -> DailyPnLStatus | None:
        if self.daily_pnl_manager is None:
            return None
        if today_pnl_realized_usd is None:
            status, events = self.daily_pnl_manager.ensure_current_day(reference_time=reference_time)
        else:
            status, events = self.daily_pnl_manager.sync_realized_pnl(
                today_pnl_realized_usd=today_pnl_realized_usd,
                reference_time=reference_time,
                changed_by=changed_by,
                source_channel=source_channel,
            )
        self._latest_daily_pnl_status = status
        self._record_daily_pnl_events(events)
        return status

    def _record_daily_pnl_events(self, events: list[DailyPnLEvent]) -> None:
        for event in events:
            if self.audit_logger is not None:
                self.audit_logger.record(
                    event_type="daily_pnl_state",
                    trace_id=f"daily-pnl:{event.trading_day}:{event.reason_code}",
                    correlation_id=f"daily-pnl:{event.trading_day}:{event.reason_code}",
                    payload=event.to_dict(),
                    severity=(
                        AuditSeverity.WARNING
                        if event.reason_code in {"DAILY_PROFIT_TARGET_REACHED", "DAILY_LOSS_LIMIT_REACHED"}
                        else AuditSeverity.INFO
                    ),
                    summary=event.summary,
                    timestamp=event.timestamp,
                )
            if self.telegram_notifier is None:
                continue
            simple_headline = (
                "🎯 Objetivo diario alcanzado"
                if event.reason_code == "DAILY_PROFIT_TARGET_REACHED"
                else "🛑 Limite diario alcanzado"
                if event.reason_code == "DAILY_LOSS_LIMIT_REACHED"
                else "🌅 Nuevo dia de trading"
                if event.reason_code == "TRADING_DAY_RESET"
                else "📅 Estado diario"
            )
            self._notify_telegram(
                event_type="daily_pnl_state",
                correlation_id=f"daily-pnl:{event.trading_day}:{event.reason_code}",
                simple_lines=[
                    simple_headline,
                    f"Dia: {event.trading_day}",
                    "Situacion: " + simplify_reason_text(event.reason_code),
                    "Ahora: " + event.summary,
                    *self._technical_hint_lines(),
                ],
                technical_lines=[
                    "XM BOT | ESTADO DIARIO",
                    f"Dia trading: {event.trading_day}",
                    f"Evento: {event.reason_code}",
                    event.summary,
                ],
                dedupe_key=self._fingerprint(
                    {
                        "event_type": "daily_pnl_state",
                        "trading_day": event.trading_day,
                        "reason_code": event.reason_code,
                    }
                ),
                event_class="daily_pnl_state",
                severity=(
                    "WARNING"
                    if event.reason_code in {"DAILY_PROFIT_TARGET_REACHED", "DAILY_LOSS_LIMIT_REACHED"}
                    else "INFO"
                ),
                priority=True,
                occurred_at=event.timestamp,
            )

    @staticmethod
    def _bool_text(value: bool) -> str:
        return "SI" if value else "NO"

    @staticmethod
    def _display_text(value: Any) -> str:
        if value in {None, ""}:
            return "UNAVAILABLE"
        return str(value)

    @staticmethod
    def _signed_pnl_text(value: Any) -> str:
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            return "UNAVAILABLE"
        prefix = "+" if numeric > 0 else ""
        return f"{prefix}{numeric:.2f} USD"

    @classmethod
    def _status_line(
        cls,
        *,
        hard_block_active: bool,
        new_entries_allowed: bool,
        monitoring_only: bool,
        soft_context_active: bool,
    ) -> str:
        emoji = operator_status_emoji(
            hard_block_active=hard_block_active,
            new_entries_allowed=new_entries_allowed,
            monitoring_only=monitoring_only,
            soft_context_active=soft_context_active,
        )
        label = "bloqueado" if emoji == "🔴" else "con limites" if emoji == "🟡" else "operando"
        return f"{emoji} Estado: {label}"

    @staticmethod
    def _simple_retry_text(status: str) -> str:
        if status in {"ERROR", "REJECTED"}:
            return "Si aparece una nueva senal valida, volvera a intentarlo."
        return "Seguira gestionando la posicion normalmente."

    @staticmethod
    def _simple_side_text(side: str) -> str:
        normalized = str(side or "").strip().upper()
        if normalized == "BUY":
            return "Compra"
        if normalized == "SELL":
            return "Venta"
        return normalized or "UNAVAILABLE"

    @classmethod
    def _simple_closed_trade_reason(cls, reason: str | None) -> str:
        return simplify_reason_text(reason or "CLOSED")

    @classmethod
    def _simple_limit_text(
        cls,
        *,
        operational_reasons: list[str] | None = None,
        contextual_reasons: list[str] | None = None,
        daily_stop_reason: str | None = None,
        monitoring_only: bool = False,
        allow_new_trades: bool = True,
    ) -> str:
        if daily_stop_reason:
            return simplify_reason_text(daily_stop_reason)
        if operational_reasons:
            return summarize_reason_codes(operational_reasons, fallback="la operacion sigue en revision")
        if contextual_reasons:
            return summarize_reason_codes(contextual_reasons, fallback="el bot esta en modo conservador")
        if monitoring_only or not allow_new_trades:
            return "el bot esta en modo conservador"
        return "sin limitaciones importantes"

    @classmethod
    def _technical_hint_lines(cls, command_hint: str = "/debug") -> list[str]:
        return [f"🔎 Detalle tecnico: {command_hint}"]

    @staticmethod
    def _side_emoji(side: str) -> str:
        return "📈" if str(side).upper() in {"BUY", "LONG"} else "📉"

    @staticmethod
    def _fingerprint(payload: dict[str, Any]) -> str:
        return json.dumps(payload, sort_keys=True, ensure_ascii=True)

    @staticmethod
    def _payload_timestamp(payload: dict[str, Any]) -> datetime | None:
        for key in ("timestamp", "event_timestamp", "bar_timestamp", "occurred_at", "created_at"):
            parsed = parse_telegram_datetime(payload.get(key))
            if parsed is not None:
                return parsed
        return None

    def notify_execution_decision(
        self,
        *,
        mode: str,
        bar: MarketBar,
        snapshot: FeatureSnapshot,
        signal: Signal,
        gate: NewsGateDecision,
        risk_decision: RiskDecision,
        report: ExecutionReport,
        reconciliation_payload: dict[str, Any] | None = None,
        conviction_label: str = "MEDIUM",
        size_label: str = "estándar",
        setup_history_note: str = "",
    ) -> None:
        status = report.status.value.upper()
        title = "OPERACION ABIERTA" if report.status.value in {"filled", "simulated"} else "OPERACION RECHAZADA"
        lines = [
            f"XM BOT {mode.upper()} | {title}",
            f"Activo: {bar.symbol} {bar.timeframe}",
            f"Hora UTC: {bar.timestamp.isoformat()}",
            f"Sesion: {snapshot.labels.get('session', 'UNKNOWN')}",
            f"Decision: {signal.action.value.upper()}",
            f"Estado ejecucion: {status}",
            f"Precio entrada: {bar.close:.5f}",
            f"SL/TP: {risk_decision.stop_loss or 0.0:.5f} / {risk_decision.take_profit or 0.0:.5f}",
            f"Riesgo aplicado: {risk_decision.applied_risk_pct:.4%}",
            f"Lotes / unidades: {risk_decision.lots or 0.0:.2f} / {risk_decision.units}",
            f"Motivo estrategia: {signal.reason or 'N/A'}",
            f"Motivos riesgo: {self._reason_text(risk_decision.reason_codes)}",
            f"News gate: {gate.state.value} ({gate.reason})",
        ]
        if report.broker_order_id:
            lines.append(f"Orden broker: {report.broker_order_id}")
        if report.fill_price is not None:
            lines.append(f"Fill: {report.fill_price:.5f}")
        if reconciliation_payload is not None:
            lines.append(
                "Reconciliacion: "
                f"{reconciliation_payload.get('status', reconciliation_payload.get('reconciliation_status', 'N/A'))}"
            )
        lines.append(f"Decision ID: {risk_decision.decision_id or risk_decision.trace_id}")
        risk_note = (
            "riesgo reducido"
            if risk_decision.disposition == RiskDisposition.REDUCE_RISK
            or gate.state == GateState.REDUCE_SIZE
            else "riesgo normal"
        )
        simple_reason = simplify_reason_text(report.message or report.status.value)
        if report.status.value in {"filled", "simulated"}:
            _side = signal.action.value.upper()
            _driver = (signal.reason or "estrategia").split(";")[0][:45].strip()
            _spread_info = f"spread {bar.spread_points}pts" if bar.spread_points else ""
            _risk_info = f"{risk_decision.lots or 0.0:.2f}L"
            _conviction_emoji = {"HIGH": "🟢", "MEDIUM": "🟡", "LOW": "🟠", "BLOCKED": "🔴"}.get(
                conviction_label.upper(), "⚪"
            )
            simple_lines = [
                f"{self._side_emoji(_side)} {bar.symbol} {_side} @ {bar.close:.2f}",
                f"SL {risk_decision.stop_loss:.2f} | TP {risk_decision.take_profit:.2f} | {_risk_info}",
                f"Conviccion: {_conviction_emoji} {conviction_label} ({size_label})",
                f"↳ {_driver}" + (f" | {_spread_info}" if _spread_info else ""),
            ]
            if setup_history_note:
                simple_lines.append(f"📊 {setup_history_note}")
        else:
            _deny_codes = list(risk_decision.reason_codes)
            _deny_why = _deny_codes[0].lower().replace("_", " ") if _deny_codes else "sin detalle"
            simple_lines = [
                f"❌ {bar.symbol} — orden rechazada",
                f"Motivo: {_deny_why}",
            ]
        self._notify_telegram(
            event_type="execution_decision",
            correlation_id=risk_decision.decision_id or risk_decision.trace_id,
            simple_lines=simple_lines,
            technical_lines=lines,
            dedupe_key=self._fingerprint(
                {
                    "event_type": "execution_decision",
                    "decision_id": risk_decision.decision_id or risk_decision.trace_id,
                    "status": report.status.value,
                    "symbol": bar.symbol,
                    "timeframe": bar.timeframe,
                }
            ),
            event_class="trade",
            severity="INFO" if report.status.value in {"filled", "simulated"} else "WARNING",
            priority=True,
            occurred_at=bar.timestamp,
        )

    def emit_heartbeat(
        self,
        mode: str,
        bar: MarketBar,
        gate: NewsGateDecision,
        report: ExecutionReport,
    ) -> None:
        max_spread_points = self._resolve_max_spread_points(bar.symbol)
        payload = {
            "mode": mode,
            "symbol": bar.symbol,
            "timestamp": bar.timestamp.isoformat(),
            "close": bar.close,
            "spread_points": bar.spread_points,
            "gate_state": gate.state.value,
            "execution_status": report.status.value,
        }
        self.audit_store.record_payload("heartbeat", report.trace_id, payload)
        if self.audit_logger is not None:
            self.audit_logger.record(
                event_type="heartbeat",
                trace_id=report.trace_id,
                payload=payload,
                summary=f"Heartbeat mode={mode} symbol={bar.symbol}",
            )
        self.performance_tracker.record_news_gate(gate)

        if max_spread_points is not None and float(bar.spread_points) > float(max_spread_points):
            self._emit_alert(
                self.alert_manager.spread_anomaly(
                    symbol=bar.symbol,
                    spread_points=float(bar.spread_points),
                    max_spread_points=float(max_spread_points),
                    correlation_id=report.trace_id,
                )
                if self.alert_manager is not None
                else None
            )

        if gate.state in {GateState.BLOCK_NEW_ENTRIES, GateState.REVIEW_REQUIRED} and self.alert_manager is not None:
            self._emit_alert(
                self.alert_manager.news_gate_block(
                    symbol=bar.symbol,
                    decision_gate=gate.state.value,
                    reasons=[gate.reason],
                    correlation_id=report.trace_id,
                )
            )

        log_method = self.logger.warning if report.status.value in {"rejected", "error"} else self.logger.info
        log_method(
            "heartbeat mode=%s symbol=%s gate=%s status=%s close=%.5f",
            mode,
            bar.symbol,
            gate.state.value,
            report.status.value,
            bar.close,
        )
        if self.telegram_notifier is not None and self.telegram_notifier.should_emit_heartbeat(now=bar.timestamp):
            performance = self.performance_tracker.snapshot(mode=mode)
            daily_pnl_status = self.current_daily_pnl_status(reference_time=bar.timestamp)
            governor_snapshot = (
                self.telegram_governor.build_digest_snapshot()
                if self.telegram_governor is not None
                else None
            )
            closed_trades = performance.closed_trades
            winning_trades = performance.winning_trades
            realized_pnl = performance.realized_pnl
            win_rate = performance.win_rate
            if self._latest_trade_performance is not None:
                closed_trades = self._latest_trade_performance.closed_trades
                winning_trades = self._latest_trade_performance.wins
                realized_pnl = self._latest_trade_performance.realized_pnl
                win_rate = self._latest_trade_performance.win_rate
            latest_failover_payload = dict(self._latest_failover_payload or {})
            latest_blocked_payload = dict(self._latest_blocked_trade_payload or {})
            operational_reasons = self._normalize_reason_codes(latest_failover_payload.get("reason_codes"))
            contextual_reasons = self._normalize_reason_codes(
                latest_blocked_payload.get("contextual_reason_codes") or gate.reason
            )
            flags = self._reason_flags(operational_reasons, contextual_reasons)
            monitoring_only = bool(latest_blocked_payload.get("monitoring_only", False)) or (
                gate.state in {GateState.BLOCK_NEW_ENTRIES, GateState.REVIEW_REQUIRED}
            )
            operational_mode = str(latest_failover_payload.get("mode") or "NINGUNO")
            contextual_blocker = str(
                latest_blocked_payload.get("gate_reason")
                or latest_blocked_payload.get("reason")
                or gate.reason
                or "NINGUNO"
            )
            daily_pnl_lines: list[str] = []
            if daily_pnl_status is not None:
                daily_pnl_lines.extend(
                    [
                        "PnL diario: "
                        f"{daily_pnl_status.today_pnl_realized_usd:.2f} USD | "
                        f"meta={daily_pnl_status.daily_profit_target_usd:.2f} | "
                        f"loss={daily_pnl_status.daily_loss_limit_usd:.2f}",
                        "Trading habilitado hoy: "
                        f"{self._bool_text(daily_pnl_status.daily_trading_enabled)}",
                        "Symbols hoy: "
                        + (
                            ", ".join(daily_pnl_status.allowed_symbols_today)
                            if daily_pnl_status.allowed_symbols_today
                            else "configurados"
                        ),
                        "Stop diario activo: "
                        f"{self._bool_text(daily_pnl_status.trading_stopped_for_day)}"
                        + (
                            f" ({daily_pnl_status.stop_reason_code})"
                            if daily_pnl_status.stop_reason_code
                            else ""
                        ),
                    ]
                )
            digest_lines: list[str] = []
            if governor_snapshot is not None:
                digest_lines.extend(
                    [
                        "Telegram: "
                        f"{governor_snapshot.get('notification_mode', 'NORMAL')} | "
                        f"Suprimidas: {governor_snapshot.get('suppressed_since_last_digest', 0)}",
                        f"Ultimo motivo Telegram: {governor_snapshot.get('last_notification_reason', 'N/A')}",
                    ]
                )
                suppressed_breakdown = dict(
                    governor_snapshot.get("suppressed_by_class_since_digest", {})
                )
                if suppressed_breakdown:
                    digest_lines.append(
                        "Supresion por clase: "
                        + ", ".join(
                            f"{key}={suppressed_breakdown[key]}"
                            for key in sorted(suppressed_breakdown)
                        )
                    )
            _hb_status = "🟢 operando" if not monitoring_only else "🔴 bloqueado"
            _signed_pnl = f"+{realized_pnl:.2f}" if realized_pnl >= 0 else f"{realized_pnl:.2f}"
            self._notify_telegram(
                event_type="heartbeat",
                correlation_id=report.trace_id,
                simple_lines=[
                    f"💓 {bar.symbol} {bar.timeframe} | {_hb_status}",
                    f"PnL {_signed_pnl} USD | {closed_trades} ops | /debug",
                ],
                technical_lines=[
                    f"XM BOT {mode.upper()} | RESUMEN",
                    f"Activo: {bar.symbol} {bar.timeframe}",
                    f"Hora UTC: {bar.timestamp.isoformat()}",
                    f"Sesion: close={bar.close:.5f} spread={bar.spread_points}",
                    f"Gate / ejecucion: {gate.state.value} / {report.status.value}",
                    f"Bloqueo operativo: {operational_mode}",
                    f"Motivos operativos: {self._reason_text(operational_reasons)}",
                    f"Bloqueo contextual: {contextual_blocker}",
                    f"Motivos contextuales: {self._reason_text(contextual_reasons)}",
                    f"Monitoreo seguro solamente: {self._bool_text(monitoring_only)}",
                    f"Bridge stale: {self._bool_text(flags['stale_bridge_detected'])}",
                    f"MT5 desconectado: {self._bool_text(flags['mt5_disconnected_detected'])}",
                    "Runtimes duplicados: "
                    f"{self._bool_text(flags['duplicate_runtime_processes_detected'])}",
                    *daily_pnl_lines,
                    f"Operaciones cerradas: {closed_trades}",
                    f"Aciertos: {winning_trades} | Win rate: {win_rate:.2%}",
                    f"PnL realizado: {realized_pnl:.2f}",
                    f"Bloqueos / failover: {performance.blocked_trades} / {performance.failover_events}",
                    *digest_lines,
                ],
                dedupe_key=self._fingerprint(
                    {
                        "event_type": "summary",
                        "mode": mode,
                        "symbol": bar.symbol,
                        "timeframe": bar.timeframe,
                        "gate_state": gate.state.value,
                        "execution_status": report.status.value,
                        "monitoring_only": monitoring_only,
                        "operational_mode": operational_mode,
                        "operational_reason_codes": operational_reasons,
                        "contextual_blocker": contextual_blocker,
                        "contextual_reason_codes": contextual_reasons,
                        "bridge_stale": flags["stale_bridge_detected"],
                        "mt5_disconnected": flags["mt5_disconnected_detected"],
                        "duplicate_runtime_processes": flags["duplicate_runtime_processes_detected"],
                        "daily_stop_active": (
                            None if daily_pnl_status is None else daily_pnl_status.trading_stopped_for_day
                        ),
                        "daily_stop_reason_code": (
                            None if daily_pnl_status is None else daily_pnl_status.stop_reason_code
                        ),
                        "daily_trading_enabled": (
                            None if daily_pnl_status is None else daily_pnl_status.daily_trading_enabled
                        ),
                        "allowed_symbols_today": (
                            None if daily_pnl_status is None else list(daily_pnl_status.allowed_symbols_today)
                        ),
                        "daily_trading_day": (
                            None if daily_pnl_status is None else daily_pnl_status.trading_day
                        ),
                    }
                ),
                event_class=self._summary_event_class(mode),
                severity="INFO",
                digest_event=True,
                occurred_at=bar.timestamp,
            )
            self.telegram_notifier.mark_heartbeat_sent(now=bar.timestamp)

    def record_signal(self, signal: Any) -> None:
        if self.audit_logger is not None:
            self.audit_logger.record_signal(signal)
        self.performance_tracker.record_signal(signal)

    def record_risk_decision(self, decision: Any) -> None:
        if self.audit_logger is not None:
            self.audit_logger.record_risk_decision(decision)
        self.performance_tracker.record_risk_decision(decision)
        if self.alert_manager is None:
            return
        reason_codes = set(str(code) for code in getattr(decision, "reason_codes", []))
        audit_payload = getattr(decision, "audit_payload", {})
        if "MAX_DAILY_LOSS_REACHED" in reason_codes:
            daily_loss_pct = float(audit_payload.get("drawdown", {}).get("daily_loss_pct", 0.0))
            self._emit_alert(
                self.alert_manager.daily_risk_breach(
                    trace_id=str(getattr(decision, "trace_id", "risk-unknown")),
                    current_loss_pct=daily_loss_pct,
                    max_daily_loss_pct=float(self.max_daily_loss_pct or 0.0),
                )
            )

    def record_blocked_trade(self, *, trace_id: str, payload: dict[str, Any]) -> None:
        if self.audit_logger is not None:
            self.audit_logger.record_blocked_trade(trace_id=trace_id, payload=payload)
        normalized_payload = dict(payload)
        normalized_payload["operational_reason_codes"] = self._normalize_reason_codes(
            payload.get("operational_reason_codes")
        )
        normalized_payload["contextual_reason_codes"] = self._normalize_reason_codes(
            payload.get("contextual_reason_codes")
        )
        normalized_payload["reason_codes"] = self._normalize_reason_codes(payload.get("reason_codes"))
        self._latest_blocked_trade_payload = normalized_payload
        flags = self._reason_flags(
            normalized_payload["operational_reason_codes"],
            normalized_payload["contextual_reason_codes"],
        )
        contextual_candidates = list(normalized_payload["contextual_reason_codes"])
        if payload.get("gate_reason"):
            contextual_candidates.append(str(payload.get("gate_reason")))
        if payload.get("reason"):
            contextual_candidates.append(str(payload.get("reason")))
        dedupe_key = self._fingerprint(
            {
                "mode": self.runtime_mode,
                "symbol": payload.get("symbol"),
                "timeframe": payload.get("timeframe"),
                "gate_state": payload.get("gate_state"),
                "reason": payload.get("reason"),
                "gate_reason": payload.get("gate_reason"),
                "failover_mode": payload.get("failover_mode"),
                "operational_reason_codes": normalized_payload["operational_reason_codes"],
                "contextual_reason_codes": normalized_payload["contextual_reason_codes"],
            }
        )
        _blocked_why = self._blocked_reason_summary(normalized_payload)
        self._notify_telegram(
            event_type="blocked_trade",
            correlation_id=trace_id,
            simple_lines=[
                f"⏸ {payload.get('symbol', 'UNKNOWN')} — {_blocked_why}",
            ],
            technical_lines=[
                "XM BOT | OPERACION BLOQUEADA",
                f"Activo: {payload.get('symbol', 'UNKNOWN')} {payload.get('timeframe', '')}".strip(),
                f"Gate: {payload.get('gate_state', 'unknown')}",
                f"Motivo final: {payload.get('reason', 'N/A')}",
                f"Bloqueo operativo: {payload.get('failover_mode') or 'NINGUNO'}",
                f"Motivos operativos: {self._reason_text(normalized_payload['operational_reason_codes'])}",
                f"Bloqueo contextual: {payload.get('gate_reason', 'N/A')}",
                f"Motivos contextuales: {self._reason_text(normalized_payload['contextual_reason_codes'])}",
                f"Spread actual: {payload.get('spread_points', 'N/A')}",
                "Monitoreo seguro solamente: "
                f"{self._bool_text(bool(payload.get('monitoring_only', False)))}",
                "Stop diario activo: "
                f"{self._bool_text(bool(payload.get('daily_stop_active', False)))}"
                + (
                    f" ({payload.get('daily_stop_reason_code')})"
                    if payload.get("daily_stop_reason_code")
                    else ""
                ),
                "Trading habilitado hoy: "
                f"{self._bool_text(bool(payload.get('daily_trading_enabled', True)))}",
                "Simbolo permitido hoy: "
                f"{self._bool_text(bool(payload.get('symbol_allowed_today', True)))}",
                "Symbols hoy: "
                + (
                    ", ".join(str(item) for item in payload.get("allowed_symbols_today", []))
                    if payload.get("allowed_symbols_today")
                    else "configurados"
                ),
                f"Bridge stale: {self._bool_text(flags['stale_bridge_detected'])}",
                f"MT5 desconectado: {self._bool_text(flags['mt5_disconnected_detected'])}",
                "Runtimes duplicados: "
                f"{self._bool_text(flags['duplicate_runtime_processes_detected'])}",
                f"Reason codes riesgo: {self._reason_text(normalized_payload['reason_codes'])}",
                f"Trace ID: {trace_id}",
            ],
            dedupe_key=dedupe_key,
            event_class="blocked_trade",
            severity="WARNING",
            occurred_at=self._payload_timestamp(normalized_payload),
        )

    def record_market_focus_change(
        self,
        *,
        selection: dict[str, Any],
        rankings: list[dict[str, Any]],
        occurred_at: datetime | None = None,
    ) -> None:
        primary = str(selection.get("primary_focus_symbol") or "").strip().upper() or "SIN MERCADO"
        action = str(selection.get("action") or "SELECT_SYMBOL").strip().upper()
        alternatives = [str(item.get("symbol", "")).upper() for item in rankings if str(item.get("symbol", "")).strip()]
        alt_preview = ", ".join(alternatives[1:3]) if len(alternatives) > 1 else "sin alternativas fuertes"
        reason = str(selection.get("reason") or "cambio de calidad relativo entre mercados").strip()
        limiting_summary = str(selection.get("limiting_summary") or "vigila el contexto actual").strip()
        simple_lines = [
            "🎯 Mercado elegido ahora" if primary != "SIN MERCADO" else "⏸️ Sin mercado elegido",
            f"Activo: {primary}",
            "Alternativas: " + alt_preview,
            "Por que: " + simplify_reason_text(reason),
            "Que limita la entrada: " + simplify_reason_text(limiting_summary),
            *self._technical_hint_lines(),
        ]
        technical_lines = [
            "XM BOT | FOCO DE MERCADO",
            f"Accion: {action}",
            f"Mercado elegido: {primary}",
            "Alternativas vigentes: " + (", ".join(alternatives[1:]) if len(alternatives) > 1 else "N/A"),
            f"Motivo de seleccion: {reason}",
            f"Limite actual: {limiting_summary}",
        ]
        for item in rankings[:5]:
            technical_lines.append(
                "Ranking: "
                f"{item.get('symbol', 'UNKNOWN')} score={item.get('opportunity_score', 'N/A')} "
                f"directive={item.get('directive', 'N/A')} "
                f"summary={item.get('operator_summary', 'N/A')}"
            )
        self._notify_telegram(
            event_type="market_focus_change",
            correlation_id=str(selection.get("primary_focus_symbol") or "no-focus"),
            simple_lines=simple_lines,
            technical_lines=technical_lines,
            dedupe_key=self._fingerprint(
                {
                    "event_type": "market_focus_change",
                    "primary_focus_symbol": selection.get("primary_focus_symbol"),
                    "action": action,
                    "reason": reason,
                    "top_rankings": [
                        {
                            "symbol": item.get("symbol"),
                            "score": item.get("opportunity_score"),
                            "directive": item.get("directive"),
                        }
                        for item in rankings[:3]
                    ],
                }
            ),
            cooldown_seconds=300,
            event_class="market_focus",
            severity="INFO",
            occurred_at=occurred_at or utc_now(),
        )

    def record_llm_context_decision(
        self,
        *,
        trace_id: str,
        correlation_id: str | None,
        payload: dict[str, Any],
    ) -> None:
        if self.audit_logger is not None:
            self.audit_logger.record_llm_context_decision(
                trace_id=trace_id,
                correlation_id=correlation_id,
                payload=payload,
            )

    def record_codex_auth_state(
        self,
        *,
        payload: dict[str, Any],
        notification_state: str | None = None,
    ) -> None:
        checked_at_raw = payload.get("checked_at")
        correlation_id = (
            f"codex-auth:{checked_at_raw}"
            if isinstance(checked_at_raw, str) and checked_at_raw
            else "codex-auth:unknown"
        )
        if self.audit_logger is not None:
            self.audit_logger.record(
                event_type="codex_auth_state",
                trace_id=correlation_id,
                correlation_id=correlation_id,
                payload=payload,
                summary=(
                    "Codex auth monitor observed "
                    f"{payload.get('codex_auth_status', 'UNKNOWN')}/{payload.get('codex_limit_status', 'UNKNOWN')}"
                ),
            )
        if notification_state is None:
            return
        auth_status = str(payload.get("codex_auth_status", "UNKNOWN"))
        auth_mode = str(payload.get("codex_auth_mode", "UNKNOWN"))
        limit_status = str(payload.get("codex_limit_status", "UNKNOWN"))
        last_error = str(payload.get("codex_last_error", "") or "N/A")
        operator_help = build_codex_operator_help(
            auth_status=auth_status,
            limit_status=limit_status,
            last_error=None if last_error == "N/A" else last_error,
        )
        launchers = operator_help.get("launchers", {})
        severity = "INFO" if notification_state == "RECOVERED" else "WARNING"
        self._notify_telegram(
            event_type="codex_auth_state",
            correlation_id=correlation_id,
            simple_lines=[
                "🤖 Codex: reconectado ✅"
                if notification_state == "RECOVERED"
                else "🤖 Codex: sin conexión — /debug",
            ],
            technical_lines=[
                "XM BOT | ESTADO CODEX",
                f"Transicion: {notification_state}",
                f"Auth: {auth_status}",
                f"Modo auth: {auth_mode}",
                f"Limite: {limit_status}",
                f"Ultimo error: {last_error}",
                f"Recuperacion: {operator_help.get('recommended_action')}",
                f"Launcher login: {launchers.get('manual_login', {}).get('name', 'Codex Manual Login.cmd')}",
                f"Ruta login: {launchers.get('manual_login', {}).get('path', '')}",
                f"Launcher switch: {launchers.get('switch_account', {}).get('name', 'Codex Switch Account.cmd')}",
                f"Ruta switch: {launchers.get('switch_account', {}).get('path', '')}",
                f"Launcher status: {launchers.get('login_status', {}).get('name', 'Codex Login Status.cmd')}",
                f"Ruta status: {launchers.get('login_status', {}).get('path', '')}",
            ],
            dedupe_key=self._fingerprint(
                {
                    "notification_state": notification_state,
                    "codex_auth_status": auth_status,
                    "codex_auth_mode": auth_mode,
                    "codex_limit_status": limit_status,
                    "codex_last_error": last_error,
                }
            ),
            event_class="codex_auth",
            severity=severity,
            occurred_at=(
                datetime.fromisoformat(checked_at_raw)
                if isinstance(checked_at_raw, str) and checked_at_raw
                else utc_now()
            ),
        )

    def record_failover_event(
        self,
        *,
        trace_id: str,
        correlation_id: str | None,
        payload: dict[str, Any],
    ) -> None:
        if self.audit_logger is not None:
            self.audit_logger.record_failover_event(
                trace_id=trace_id,
                correlation_id=correlation_id,
                payload=payload,
            )
        self.performance_tracker.record_failover(type("FailoverRecord", (), payload)())
        if self.alert_manager is not None:
            self._emit_alert(
                self.alert_manager.failover_mode(
                    correlation_id=correlation_id or trace_id,
                    mode=str(payload.get("mode", "UNKNOWN")),
                    reason_code=str(payload.get("reason_code", "UNKNOWN_ERROR")),
                    review_required=bool(payload.get("review_required", False)),
                )
            )
        normalized_payload = dict(payload)
        normalized_payload["reason_codes"] = self._normalize_reason_codes(payload.get("reason_codes"))
        self._latest_failover_payload = normalized_payload
        allow_new_trades = bool(payload.get("allow_new_trades", True))
        allow_manage_open_positions = bool(payload.get("allow_manage_open_positions", False))
        manage_open_positions_only = bool(payload.get("manage_open_positions_only", False))
        monitoring_only = (not allow_new_trades) and allow_manage_open_positions
        flags = self._reason_flags(normalized_payload["reason_codes"])
        dedupe_key = self._fingerprint(
            {
                "mode_name": self.runtime_mode,
                "mode": payload.get("mode"),
                "reason_code": payload.get("reason_code"),
                "reason_codes": normalized_payload["reason_codes"],
                "allow_new_trades": allow_new_trades,
                "allow_manage_open_positions": allow_manage_open_positions,
                "manage_open_positions_only": manage_open_positions_only,
                "pause_service": bool(payload.get("pause_service", False)),
                "review_required": bool(payload.get("review_required", False)),
            }
        )
        self._notify_telegram(
            event_type="failover_event",
            correlation_id=correlation_id or trace_id,
            simple_lines=[
                "⚠️ Modo revisión activo — /debug para detalles",
            ],
            technical_lines=[
                "XM BOT | FAILOVER ACTIVO",
                f"Modo: {payload.get('mode', 'UNKNOWN')}",
                f"Motivo principal: {payload.get('reason_code', 'UNKNOWN_ERROR')}",
                f"Reasons: {self._reason_text(normalized_payload['reason_codes'])}",
                f"Nuevas entradas: {self._bool_text(allow_new_trades)}",
                f"Gestion de abiertas permitida: {self._bool_text(allow_manage_open_positions)}",
                f"Modo solo gestionar abiertas: {self._bool_text(manage_open_positions_only)}",
                f"Monitoreo / defensa solamente: {self._bool_text(monitoring_only)}",
                f"Bridge stale: {self._bool_text(flags['stale_bridge_detected'])}",
                f"MT5 desconectado: {self._bool_text(flags['mt5_disconnected_detected'])}",
                "Runtimes duplicados: "
                f"{self._bool_text(flags['duplicate_runtime_processes_detected'])}",
                f"Pausar servicio: {self._bool_text(bool(payload.get('pause_service', False)))}",
                f"Revision humana: {self._bool_text(bool(payload.get('review_required', False)))}",
                f"Resumen: {payload.get('operator_summary', 'N/A')}",
                f"Correlacion: {correlation_id or trace_id}",
            ],
            dedupe_key=dedupe_key,
            event_class="failover",
            severity=str(payload.get("notification_severity", "WARNING")),
            occurred_at=self._payload_timestamp(normalized_payload),
        )

    def record_config_load(
        self,
        *,
        trace_id: str,
        mode: str,
        config_dir: str,
        env_file: str | None,
        loaded_files: list[str],
    ) -> None:
        if self.audit_logger is not None:
            self.audit_logger.record_config_load(
                trace_id=trace_id,
                mode=mode,
                config_dir=config_dir,
                env_file=env_file,
                loaded_files=loaded_files,
            )

    def record_manual_override(
        self,
        *,
        trace_id: str,
        override_name: str,
        operator: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        if self.audit_logger is not None:
            self.audit_logger.record_manual_override(
                trace_id=trace_id,
                override_name=override_name,
                operator=operator,
                payload=payload,
            )

    def emit_daily_summary(self, *, mode: str) -> None:
        """Send daily P&L summary via Telegram. Idempotent: emits at most once per trading day."""
        tracker = self.performance_tracker
        status = self._latest_daily_pnl_status
        mode_label = str(mode or self.runtime_mode).upper()
        trading_day = status.trading_day if status is not None else utc_now().date().isoformat()

        # ── Idempotency guard (in-process) ──────────────────────────────────
        _summary_key = f"{trading_day}:{mode_label}"
        if _summary_key in self._daily_summary_emitted_for:
            self.logger.debug("emit_daily_summary: already emitted for %s, skipping", _summary_key)
            return
        self._daily_summary_emitted_for.add(_summary_key)

        closed = tracker.closed_trades
        wins = tracker.winning_trades
        win_rate = wins / closed if closed else 0.0
        pnl = tracker.realized_pnl
        pnl_text = self._signed_pnl_text(pnl)
        # Daily P&L limits from status if available
        target_text = f"{status.daily_profit_target_usd:.2f}" if status else "N/A"
        limit_text = f"{status.daily_loss_limit_usd:.2f}" if status else "N/A"
        stop_text = "SÍ ⛔" if (status and status.trading_stopped_for_day) else "no"
        max_loss = getattr(tracker, "max_single_loss", None)
        max_loss_text = f"{max_loss:.2f}" if max_loss is not None else "N/A"
        simple_lines = [
            f"📊 Resumen diario {mode_label}",
            f"{closed} ops | {wins} wins ({win_rate:.0%}) | PnL {pnl_text}",
            f"Meta: {target_text} | Límite: {limit_text} | Stop: {stop_text}",
        ]
        technical_lines = [
            f"XM BOT {mode_label} | RESUMEN DIARIO",
            f"Dia: {trading_day}",
            f"Operaciones cerradas: {closed}",
            f"Aciertos: {wins} | Win rate: {win_rate:.2%}",
            f"PnL realizado: {pnl:.2f} USD",
            f"Max pérdida única: {max_loss_text}",
            f"Meta diaria: {target_text} USD | Límite pérdida: {limit_text} USD",
            f"Stop diario activo: {stop_text}",
        ]
        # ── Stable dedupe key (date + mode) + 24-hour cooldown override ────
        # Prevents cross-restart duplicates even if PnL content changes between runs.
        # Uses the mode-specific event_class ("live_summary" etc.) so NORMAL-mode
        # governor allows it through; the 24h override prevents same-day repeats.
        _stable_dedupe = self._fingerprint({
            "event_type": "daily_summary",
            "trading_day": trading_day,
            "mode": mode_label,
        })
        self._notify_telegram(
            event_type="daily_summary",
            correlation_id=f"daily-summary:{trading_day}:{mode_label}",
            simple_lines=simple_lines,
            technical_lines=technical_lines,
            event_class=self._summary_event_class(mode),  # "live_summary" / "demo_summary" etc.
            severity="INFO",
            priority=False,
            dedupe_key=_stable_dedupe,
            cooldown_seconds=86400,  # 24 h — at most one per trading day
        )

    def record_closed_trade(
        self,
        *,
        mode: str,
        event: ClosedTradeEvent,
        summary: TradePerformanceSummary | None = None,
    ) -> None:
        daily_pnl_status = None
        if self.daily_pnl_manager is not None:
            daily_pnl_status, daily_events = self.daily_pnl_manager.record_closed_trade(
                event,
                changed_by="runtime",
                source_channel="runtime",
            )
            self._latest_daily_pnl_status = daily_pnl_status
            self._record_daily_pnl_events(daily_events)
        self.performance_tracker.record_closed_trade(event)
        if summary is not None:
            self._latest_trade_performance = summary
        if self.audit_logger is not None:
            self.audit_logger.record(
                event_type="closed_trade",
                trace_id=event.deal_id,
                payload={
                    "execution_mode": str(mode).upper(),
                    "closed_trade": event.to_dict(),
                    "performance_summary": None if summary is None else summary.to_dict(),
                },
                summary=f"Closed trade detected for {event.symbol}",
            )
        effective_summary = summary or self._latest_trade_performance
        closed_trades = effective_summary.closed_trades if effective_summary is not None else self.performance_tracker.closed_trades
        wins = effective_summary.wins if effective_summary is not None else self.performance_tracker.winning_trades
        win_rate = effective_summary.win_rate if effective_summary is not None else (
            self.performance_tracker.winning_trades / self.performance_tracker.closed_trades
            if self.performance_tracker.closed_trades
            else 0.0
        )
        realized_pnl = effective_summary.realized_pnl if effective_summary is not None else self.performance_tracker.realized_pnl
        outcome_label = "GANANCIA" if event.net_pnl > 0 else "PERDIDA" if event.net_pnl < 0 else "CERRADA"
        _close_reason = str(event.reason or "").strip()
        _close_driver = _close_reason.split(";")[0][:40].strip() if _close_reason else None
        self._notify_telegram(
            event_type="closed_trade",
            correlation_id=event.deal_id,
            simple_lines=[
                f"{'🏆' if event.net_pnl > 0 else '💸' if event.net_pnl < 0 else '🏁'} {event.symbol} {event.side or ''} {self._signed_pnl_text(event.net_pnl)} @ {event.exit_price:.2f}".strip(),
                f"{closed_trades} ops | {wins} wins ({win_rate:.0%}) | PnL acum {realized_pnl:.2f}",
                *(
                    [f"↳ {_close_driver}"]
                    if _close_driver else []
                ),
            ],
            technical_lines=[
                f"XM BOT {mode.upper()} | OPERACION CERRADA",
                f"Activo: {event.symbol} {event.timeframe or ''}".strip(),
                f"Hora UTC: {event.closed_at.isoformat()}",
                f"Resultado: {outcome_label}",
                f"Lado: {event.side} | Volumen: {event.volume}",
                f"Precio cierre: {event.exit_price:.5f}",
                f"PnL neto: {event.net_pnl:.2f}",
                f"Motivo cierre: {event.reason or 'N/A'}",
                f"Operaciones cerradas: {closed_trades}",
                f"Aciertos: {wins} | Win rate: {win_rate:.2%}",
                f"PnL realizado: {realized_pnl:.2f}",
                *(
                    [
                        "PnL diario: "
                        f"{daily_pnl_status.today_pnl_realized_usd:.2f} USD | "
                        f"meta={daily_pnl_status.daily_profit_target_usd:.2f} | "
                        f"loss={daily_pnl_status.daily_loss_limit_usd:.2f}",
                        "Stop diario activo: "
                        f"{self._bool_text(daily_pnl_status.trading_stopped_for_day)}",
                    ]
                    if daily_pnl_status is not None
                    else []
                ),
            ],
            dedupe_key=self._fingerprint(
                {
                    "event_type": "closed_trade",
                    "deal_id": event.deal_id,
                    "symbol": event.symbol,
                    "timeframe": event.timeframe,
                    "closed_at": event.closed_at.isoformat(),
                }
            ),
            event_class="trade",
            severity="INFO",
            priority=True,
            occurred_at=event.closed_at,
        )

    def build_dashboard(
        self,
        *,
        mode: str,
        health_checks: list[HealthCheckResult],
    ) -> DashboardSnapshot:
        health_snapshot = self.health_checker.snapshot(mode=mode, checks=health_checks)
        dashboard = self.dashboard_builder.build(
            mode=mode,
            health_snapshot=health_snapshot,
            performance_snapshot=self.performance_tracker.snapshot(mode=mode),
            alerts=self._recent_alerts[-25:],
        )
        if self.dashboard_dir is not None:
            self.dashboard_builder.write(dashboard, output_dir=self.dashboard_dir)
        return dashboard

    def write_daily_artifacts(
        self,
        *,
        mode: str,
        health_checks: list[HealthCheckResult] | None = None,
        send_daily_summary: bool = True,
    ) -> dict[str, list[str]]:
        outputs: dict[str, list[str]] = {}
        if send_daily_summary:
            self.emit_daily_summary(mode=mode)
        if self.audit_logger is not None:
            audit_json, audit_text = self.audit_logger.write_daily_summary()
            outputs["audit_summaries"] = [str(audit_json), str(audit_text)]
        if self.news_audit_logger is not None:
            news_json, news_text = self.news_audit_logger.write_daily_summary()
            outputs["news_summaries"] = [str(news_json), str(news_text)]
        if health_checks is not None:
            dashboard = self.build_dashboard(mode=mode, health_checks=health_checks)
            if self.dashboard_dir is not None:
                timestamp = dashboard.timestamp.strftime("%Y%m%dT%H%M%SZ")
                outputs["dashboards"] = [
                    str(self.dashboard_dir / f"dashboard-{timestamp}.json"),
                    str(self.dashboard_dir / f"dashboard-{timestamp}.txt"),
                ]
        return outputs

    def _emit_alert(self, alert: AlertEvent | None) -> None:
        if alert is None or self.alert_manager is None:
            return
        self.alert_manager.emit(alert)
        self._recent_alerts.append(alert)
        self._recent_alerts = self._recent_alerts[-100:]
