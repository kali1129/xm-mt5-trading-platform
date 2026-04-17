"""Execution service for approved intents."""

from __future__ import annotations

import logging

from brokers.base import Broker
from common.clock import utc_now
from common.enums import OrderStatus
from common.models import ExecutionReport, RiskDecision, TradeIntent
from execution.bridge import MT5FileBridge
from execution.order_router import OrderRouter
from execution.reconciliation import BridgeReconciliationStore
from execution.signals import ExecutionReasonCode
from monitoring.alerts import AlertManager
from monitoring.audit_logger import AuditLogger
from monitoring.performance_tracker import PerformanceTracker
from persistence.sqlite_store import SQLiteAuditStore
from settings.models import BrokerSettings, ExecutionSettings


class ExecutionService:
    """Creates intents, routes orders, and records the resulting execution report."""

    def __init__(
        self,
        broker: Broker,
        broker_settings: BrokerSettings,
        execution_settings: ExecutionSettings,
        audit_store: SQLiteAuditStore,
        bridge: MT5FileBridge,
        reconciliation: BridgeReconciliationStore,
        logger: logging.Logger,
        audit_logger: AuditLogger | None = None,
        performance_tracker: PerformanceTracker | None = None,
        alert_manager: AlertManager | None = None,
    ) -> None:
        self.broker = broker
        self.broker_settings = broker_settings
        self.execution_settings = execution_settings
        self.audit_store = audit_store
        self.bridge = bridge
        self.logger = logger
        self.audit_logger = audit_logger
        self.performance_tracker = performance_tracker
        self.alert_manager = alert_manager
        self._last_control_flags: dict[str, object] | None = None
        max_state_age = int(getattr(broker, "state_max_age_seconds", 15))
        self.router = OrderRouter(
            broker=broker,
            reconciliation=reconciliation,
            logger=logger,
            comment_prefix=execution_settings.comment_prefix,
            max_state_age_seconds=max_state_age,
            max_quote_age_seconds=max_state_age,
            audit_logger=audit_logger,
            performance_tracker=performance_tracker,
        )

    def set_control_flags(
        self,
        *,
        allow_new_entries: bool,
        close_only: bool,
        kill_switch: bool,
        operator_note: str,
    ) -> None:
        """Write bridge control flags for the current runtime state."""

        self._last_control_flags = {
            "allow_new_entries": allow_new_entries,
            "close_only": close_only,
            "kill_switch": kill_switch,
            "operator_note": operator_note,
        }
        self.bridge.write_control_flags(
            allow_new_entries=allow_new_entries,
            close_only=close_only,
            kill_switch=kill_switch,
            operator_note=operator_note,
        )

    def refresh_control_flags(self, *, operator_note_suffix: str | None = None) -> bool:
        """Rewrite the latest control flags to keep bridge freshness current."""

        if self._last_control_flags is None:
            return False

        operator_note = str(self._last_control_flags["operator_note"])
        if operator_note_suffix:
            operator_note = f"{operator_note};{operator_note_suffix}"

        self.bridge.write_control_flags(
            allow_new_entries=bool(self._last_control_flags["allow_new_entries"]),
            close_only=bool(self._last_control_flags["close_only"]),
            kill_switch=bool(self._last_control_flags["kill_switch"]),
            operator_note=operator_note,
        )
        return True

    def execute(self, risk_decision: RiskDecision) -> ExecutionReport:
        """Route one approved risk decision and persist the execution outcome."""

        if not risk_decision.approved:
            return self._build_skipped_report(risk_decision)

        outcome = self.router.route(risk_decision)
        report = outcome.to_report()
        self._record_trade_intent_if_executed(risk_decision, outcome_status=outcome.status)
        self.audit_store.record_payload("execution_report", report.trace_id, {"report": report})
        self._emit_execution_alerts(risk_decision, report, reason_codes=outcome.reason_codes, reconciliation_status=outcome.reconciliation_status)
        self._log_execution(report)
        return report

    def _build_skipped_report(self, risk_decision: RiskDecision) -> ExecutionReport:
        return ExecutionReport(
            status=OrderStatus.SKIPPED,
            trace_id=risk_decision.trace_id,
            timestamp=utc_now(),
            message=risk_decision.reason,
        )

    def _record_trade_intent_if_executed(
        self,
        risk_decision: RiskDecision,
        *,
        outcome_status: OrderStatus,
    ) -> None:
        if outcome_status not in {OrderStatus.FILLED, OrderStatus.SIMULATED}:
            return

        intent = self._build_trade_intent(risk_decision)
        self.audit_store.record_payload("trade_intent", intent.trace_id, {"intent": intent})
        if self.audit_logger is not None:
            self.audit_logger.record(
                event_type="trade_intent",
                trace_id=intent.trace_id,
                payload={"intent": intent},
                summary=f"Trade intent created for {intent.symbol}",
            )

    def _build_trade_intent(self, risk_decision: RiskDecision) -> TradeIntent:
        decision_id = risk_decision.decision_id or risk_decision.trace_id
        return TradeIntent(
            decision_id=decision_id,
            symbol=risk_decision.symbol or self.broker_settings.symbol,
            timeframe=risk_decision.timeframe or self.broker_settings.timeframe,
            action=risk_decision.action,
            units=risk_decision.units,
            entry_price=risk_decision.entry_price or 0.0,
            stop_loss=risk_decision.stop_loss or 0.0,
            take_profit=risk_decision.take_profit or 0.0,
            comment=f"{self.execution_settings.comment_prefix}:{decision_id[:8]}",
            trace_id=risk_decision.trace_id,
            timestamp=utc_now(),
            lots=risk_decision.lots,
            risk_pct=risk_decision.applied_risk_pct,
        )

    def _emit_execution_alerts(
        self,
        risk_decision: RiskDecision,
        report: ExecutionReport,
        *,
        reason_codes: list[str],
        reconciliation_status: str | None,
    ) -> None:
        if self.alert_manager is None:
            return

        symbol = risk_decision.symbol or self.broker_settings.symbol
        if report.status in {OrderStatus.REJECTED, OrderStatus.ERROR}:
            self.alert_manager.emit(
                self.alert_manager.rejected_order(
                    trace_id=report.trace_id,
                    symbol=symbol,
                    message=report.message,
                    reason_codes=reason_codes,
                )
            )

        if reconciliation_status == ExecutionReasonCode.RECONCILIATION_MISMATCH.value:
            self.alert_manager.emit(
                self.alert_manager.reconciliation_drift(
                    symbol=symbol,
                    internal_positions=None,
                    broker_positions=None,
                    correlation_id=report.trace_id,
                )
            )

    def _log_execution(self, report: ExecutionReport) -> None:
        self.logger.info(
            "execution trace=%s status=%s message=%s",
            report.trace_id,
            report.status.value,
            report.message,
        )


__all__ = ["ExecutionService"]
