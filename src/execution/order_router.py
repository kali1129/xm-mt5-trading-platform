"""Conservative execution router with strict preflight checks."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import logging
import time
from typing import Any

from brokers.base import Broker
from common.clock import utc_now
from common.enums import OrderStatus
from common.models import ExecutionReport, RiskDecision
from decision.decision_contract import StateMessage
from execution.reconciliation import BridgeReconciliationStore
from execution.signals import (
    ApprovedExecutionDecision,
    ExecutionAttempt,
    ExecutionContractError,
    ExecutionOutcome,
    ExecutionReasonCode,
)
from execution.sl_tp_manager import SLTPManager
from monitoring.audit_logger import AuditLogger
from monitoring.performance_tracker import PerformanceTracker


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Safe retry policy limited to pre-submit state reads."""

    max_state_read_retries: int = 1
    retry_delay_seconds: float = 0.1


class OrderRouter:
    """Routes approved decisions to the broker only after strict validation."""

    def __init__(
        self,
        *,
        broker: Broker,
        reconciliation: BridgeReconciliationStore,
        logger: logging.Logger,
        comment_prefix: str,
        max_state_age_seconds: int = 15,
        max_quote_age_seconds: int = 10,
        reconciliation_grace_seconds: float = 5.0,
        retry_policy: RetryPolicy | None = None,
        sl_tp_manager: SLTPManager | None = None,
        audit_logger: AuditLogger | None = None,
        performance_tracker: PerformanceTracker | None = None,
    ) -> None:
        self.broker = broker
        self.reconciliation = reconciliation
        self.logger = logger
        self.comment_prefix = comment_prefix
        self.max_state_age_seconds = max_state_age_seconds
        self.max_quote_age_seconds = max_quote_age_seconds
        self.reconciliation_grace_seconds = max(float(reconciliation_grace_seconds), 0.0)
        self.retry_policy = retry_policy or RetryPolicy()
        self.sl_tp_manager = sl_tp_manager or SLTPManager()
        self.audit_logger = audit_logger
        self.performance_tracker = performance_tracker

    def _record_attempt(
        self,
        *,
        decision_id: str,
        trace_id: str,
        symbol: str,
        action: str,
        phase: str,
        reason_codes: list[str],
        payload: dict[str, Any],
        now: datetime | None = None,
    ) -> None:
        created_at = now or utc_now()
        attempt = ExecutionAttempt(
            attempt_id=f"{decision_id}:{phase}:{int(created_at.timestamp() * 1000)}",
            decision_id=decision_id,
            trace_id=trace_id,
            symbol=symbol,
            action=action,
            phase=phase,
            created_at=created_at,
            reason_codes=reason_codes,
            payload=payload,
        )
        self.reconciliation.record_execution_attempt(
            attempt_id=attempt.attempt_id,
            decision_id=attempt.decision_id,
            trace_id=attempt.trace_id,
            symbol=attempt.symbol,
            action=attempt.action,
            phase=attempt.phase,
            created_at=attempt.created_at.isoformat(),
            payload=attempt.to_dict(),
        )
        if self.audit_logger is not None:
            self.audit_logger.record_execution_attempt(attempt)
        if self.performance_tracker is not None:
            self.performance_tracker.record_execution_attempt(attempt)

    def _record_outcome(self, outcome: ExecutionOutcome) -> None:
        self.reconciliation.record_execution_outcome(
            decision_id=outcome.decision_id,
            trace_id=outcome.trace_id,
            symbol=outcome.symbol,
            status=outcome.status.value,
            created_at=outcome.created_at.isoformat(),
            payload=outcome.to_dict(),
        )
        if self.audit_logger is not None:
            self.audit_logger.record_execution_outcome(outcome)
        if self.performance_tracker is not None:
            self.performance_tracker.record_execution_outcome(outcome)

    def _latest_state(self) -> StateMessage | None:
        receiver = getattr(self.broker, "receive_latest_state", None)
        if not callable(receiver):
            return None

        attempts = self.retry_policy.max_state_read_retries + 1
        last_error: Exception | None = None
        for attempt in range(attempts):
            try:
                return receiver(accept_processed=True, max_age_seconds=self.max_state_age_seconds)
            except Exception as exc:  # pragma: no cover - integration path
                last_error = exc
                if attempt >= attempts - 1:
                    break
                time.sleep(self.retry_policy.retry_delay_seconds)
        if last_error is not None:
            raise last_error
        return None

    def _preflight_state_check(
        self,
        decision: ApprovedExecutionDecision,
        state: StateMessage | None,
    ) -> tuple[bool, list[str], dict[str, Any]]:
        if state is None:
            return True, [], {"state_available": False}

        reason_codes: list[str] = []
        payload: dict[str, Any] = {
            "state_message_id": state.message_id,
            "state_timestamp": state.timestamp.isoformat(),
            "quote_age_seconds": state.terminal_status.quote_age_seconds,
            "session_status": state.terminal_status.session_status,
        }

        if state.symbol != decision.symbol:
            reason_codes.append(ExecutionReasonCode.SYMBOL_MISMATCH.value)
        if state.is_stale(self.max_state_age_seconds):
            reason_codes.append(ExecutionReasonCode.STATE_STALE.value)
        if state.terminal_status.quote_age_seconds > self.max_quote_age_seconds:
            reason_codes.append(ExecutionReasonCode.QUOTE_STALE.value)
        if not state.terminal_status.connected:
            reason_codes.append(ExecutionReasonCode.TERMINAL_DISCONNECTED.value)
        if not state.terminal_status.trade_allowed:
            reason_codes.append(ExecutionReasonCode.TERMINAL_TRADE_DISABLED.value)
        if not state.terminal_status.expert_enabled:
            reason_codes.append(ExecutionReasonCode.TERMINAL_EXPERT_DISABLED.value)
        if state.terminal_status.trade_context_busy:
            reason_codes.append(ExecutionReasonCode.TRADE_CONTEXT_BUSY.value)
        if state.balance <= 0.0 or state.equity <= 0.0 or state.free_margin <= 0.0:
            reason_codes.append(ExecutionReasonCode.ACCOUNT_HEALTH_BAD.value)

        return not reason_codes, reason_codes, payload

    def _broker_report_to_outcome(
        self,
        *,
        decision: ApprovedExecutionDecision,
        report: ExecutionReport,
        attempt_count: int,
        audit_payload: dict[str, Any],
    ) -> ExecutionOutcome:
        if report.status == OrderStatus.FILLED:
            reason_codes = [ExecutionReasonCode.ORDER_FILLED.value]
        elif report.status == OrderStatus.SIMULATED:
            reason_codes = [ExecutionReasonCode.ORDER_SIMULATED.value]
        elif report.status == OrderStatus.REJECTED:
            reason_codes = [ExecutionReasonCode.ORDER_REJECTED.value]
        else:
            reason_codes = [ExecutionReasonCode.ORDER_ERROR.value]

        return ExecutionOutcome(
            decision_id=decision.decision_id,
            trace_id=decision.trace_id,
            symbol=decision.symbol,
            status=report.status,
            created_at=report.timestamp,
            message=report.message,
            reason_codes=reason_codes,
            broker_order_id=report.broker_order_id,
            fill_price=report.fill_price,
            attempt_count=attempt_count,
            retryable=False,
            audit_payload=audit_payload,
        )

    def _copy_outcome(self, outcome: ExecutionOutcome, **updates: object) -> ExecutionOutcome:
        payload = outcome.to_dict()
        payload.update(updates)
        payload.pop("status", None)
        payload.pop("created_at", None)
        return ExecutionOutcome(
            decision_id=str(payload["decision_id"]),
            trace_id=str(payload["trace_id"]),
            symbol=str(payload["symbol"]),
            status=outcome.status,
            created_at=outcome.created_at,
            message=str(payload["message"]),
            reason_codes=list(payload["reason_codes"]),
            broker_order_id=payload.get("broker_order_id"),
            fill_price=payload.get("fill_price"),
            attempt_count=int(payload["attempt_count"]),
            retryable=bool(payload["retryable"]),
            reconciliation_status=payload.get("reconciliation_status"),
            audit_payload=dict(payload["audit_payload"]),
        )

    @staticmethod
    def _position_snapshot(state: StateMessage | None, symbol: str) -> tuple[set[int], float]:
        if state is None:
            return set(), 0.0
        positions = [position for position in state.open_positions if position.symbol == symbol]
        tickets = {int(position.ticket) for position in positions}
        total_volume = sum(float(position.volume) for position in positions)
        return tickets, total_volume

    def _reconciliation_snapshot(
        self,
        *,
        decision: ApprovedExecutionDecision,
        outcome: ExecutionOutcome,
        pre_state: StateMessage | None,
        post_state: StateMessage,
    ) -> tuple[bool, dict[str, Any]]:
        pre_tickets, pre_volume = self._position_snapshot(pre_state, decision.symbol)
        post_tickets, post_volume = self._position_snapshot(post_state, decision.symbol)
        new_tickets = sorted(post_tickets - pre_tickets)
        broker_order_match = False
        if outcome.broker_order_id is not None and outcome.broker_order_id.isdigit():
            broker_order_match = int(outcome.broker_order_id) in post_tickets
        volume_delta = round(post_volume - pre_volume, 8)
        matched = broker_order_match or bool(new_tickets) or volume_delta > 0.0
        payload = {
            "pre_state_message_id": pre_state.message_id if pre_state is not None else None,
            "post_state_message_id": post_state.message_id,
            "broker_order_id": outcome.broker_order_id,
            "broker_order_match": broker_order_match,
            "pre_symbol_tickets": sorted(pre_tickets),
            "post_symbol_tickets": sorted(post_tickets),
            "new_symbol_tickets": new_tickets,
            "pre_symbol_volume": pre_volume,
            "post_symbol_volume": post_volume,
            "symbol_volume_delta": volume_delta,
        }
        if matched:
            payload["matched_state_message_id"] = post_state.message_id
        return matched, payload

    def _reconcile_after_submit(
        self,
        *,
        decision: ApprovedExecutionDecision,
        outcome: ExecutionOutcome,
        pre_state: StateMessage | None,
    ) -> ExecutionOutcome:
        if outcome.status not in {OrderStatus.FILLED, OrderStatus.SIMULATED}:
            return outcome

        receiver = getattr(self.broker, "receive_latest_state", None)
        if not callable(receiver):
            updated = self._copy_outcome(
                outcome,
                reconciliation_status=ExecutionReasonCode.RECONCILIATION_DEFERRED.value,
            )
            updated.reason_codes.append(ExecutionReasonCode.RECONCILIATION_DEFERRED.value)
            self.reconciliation.record_reconciliation_result(
                decision_id=decision.decision_id,
                symbol=decision.symbol,
                status=updated.reconciliation_status or ExecutionReasonCode.RECONCILIATION_DEFERRED.value,
                created_at=updated.created_at.isoformat(),
                payload={
                    "pre_state_message_id": pre_state.message_id if pre_state is not None else None,
                    "reason": "broker_does_not_expose_state_receiver",
                },
            )
            return updated

        try:
            post_state = receiver(accept_processed=True, max_age_seconds=self.max_state_age_seconds)
        except Exception:
            updated = self._copy_outcome(
                outcome,
                reconciliation_status=ExecutionReasonCode.RECONCILIATION_DEFERRED.value,
            )
            updated.reason_codes.append(ExecutionReasonCode.RECONCILIATION_DEFERRED.value)
            self.reconciliation.record_reconciliation_result(
                decision_id=decision.decision_id,
                symbol=decision.symbol,
                status=updated.reconciliation_status or ExecutionReasonCode.RECONCILIATION_DEFERRED.value,
                created_at=updated.created_at.isoformat(),
                payload={
                    "pre_state_message_id": pre_state.message_id if pre_state is not None else None,
                    "reason": "post_submit_state_unavailable",
                },
            )
            return updated

        final_state = post_state
        matched, payload = self._reconciliation_snapshot(
            decision=decision,
            outcome=outcome,
            pre_state=pre_state,
            post_state=final_state,
        )
        deadline = time.monotonic() + self.reconciliation_grace_seconds
        while not matched and time.monotonic() < deadline:
            time.sleep(self.retry_policy.retry_delay_seconds)
            try:
                candidate_state = receiver(
                    accept_processed=True,
                    max_age_seconds=self.max_state_age_seconds,
                )
            except Exception:
                break
            if candidate_state.message_id == final_state.message_id:
                continue
            final_state = candidate_state
            matched, payload = self._reconciliation_snapshot(
                decision=decision,
                outcome=outcome,
                pre_state=pre_state,
                post_state=final_state,
            )

        if not matched and pre_state is not None and final_state.message_id == pre_state.message_id:
            status = ExecutionReasonCode.RECONCILIATION_DEFERRED.value
            payload = {
                "pre_state_message_id": pre_state.message_id,
                "post_state_message_id": final_state.message_id,
                "reason": "post_submit_state_not_advanced",
            }
            updated = self._copy_outcome(outcome, reconciliation_status=status)
            updated.reason_codes.append(status)
            self.reconciliation.record_reconciliation_result(
                decision_id=decision.decision_id,
                symbol=decision.symbol,
                status=status,
                created_at=updated.created_at.isoformat(),
                payload=payload,
            )
            return updated

        status = (
            ExecutionReasonCode.RECONCILIATION_CONFIRMED.value
            if matched
            else ExecutionReasonCode.RECONCILIATION_MISMATCH.value
        )
        updated = self._copy_outcome(outcome, reconciliation_status=status)
        updated.reason_codes.append(status)
        self.reconciliation.record_reconciliation_result(
            decision_id=decision.decision_id,
            symbol=decision.symbol,
            status=status,
            created_at=updated.created_at.isoformat(),
            payload=payload,
        )
        return updated

    def route(self, risk_decision: RiskDecision) -> ExecutionOutcome:
        now = utc_now()
        decision_id = risk_decision.decision_id or risk_decision.trace_id
        symbol = risk_decision.symbol or "UNKNOWN"
        action = risk_decision.action.value

        try:
            decision = ApprovedExecutionDecision.from_risk_decision(risk_decision)
        except ExecutionContractError as exc:
            code = str(exc)
            self._record_attempt(
                decision_id=decision_id,
                trace_id=risk_decision.trace_id,
                symbol=symbol,
                action=action,
                phase="validation_failed",
                reason_codes=[code],
                payload={"reason": code},
                now=now,
            )
            outcome = ExecutionOutcome(
                decision_id=decision_id,
                trace_id=risk_decision.trace_id,
                symbol=symbol,
                status=OrderStatus.REJECTED,
                created_at=now,
                message="Execution contract validation failed.",
                reason_codes=[code],
                audit_payload={"reason": code},
            )
            self._record_outcome(outcome)
            return outcome

        if self.reconciliation.has_execution_decision(decision.decision_id):
            code = ExecutionReasonCode.DUPLICATE_DECISION_ID.value
            self._record_attempt(
                decision_id=decision.decision_id,
                trace_id=decision.trace_id,
                symbol=decision.symbol,
                action=decision.action.value,
                phase="duplicate_blocked",
                reason_codes=[code],
                payload={"decision_id": decision.decision_id},
                now=now,
            )
            outcome = ExecutionOutcome(
                decision_id=decision.decision_id,
                trace_id=decision.trace_id,
                symbol=decision.symbol,
                status=OrderStatus.REJECTED,
                created_at=now,
                message="Duplicate decision_id detected.",
                reason_codes=[code],
                audit_payload={"decision_id": decision.decision_id},
            )
            self._record_outcome(outcome)
            return outcome

        self._record_attempt(
            decision_id=decision.decision_id,
            trace_id=decision.trace_id,
            symbol=decision.symbol,
            action=decision.action.value,
            phase="preflight_started",
            reason_codes=[],
            payload={"decision_created_at": decision.created_at.isoformat()},
            now=now,
        )

        try:
            state = self._latest_state()
        except Exception as exc:
            code = ExecutionReasonCode.STATE_UNAVAILABLE.value
            outcome = ExecutionOutcome(
                decision_id=decision.decision_id,
                trace_id=decision.trace_id,
                symbol=decision.symbol,
                status=OrderStatus.ERROR,
                created_at=utc_now(),
                message=str(exc),
                reason_codes=[code],
                audit_payload={"exception": str(exc)},
            )
            self._record_outcome(outcome)
            return outcome

        state_ok, state_reason_codes, state_payload = self._preflight_state_check(decision, state)
        if not state_ok:
            self._record_attempt(
                decision_id=decision.decision_id,
                trace_id=decision.trace_id,
                symbol=decision.symbol,
                action=decision.action.value,
                phase="preflight_blocked",
                reason_codes=state_reason_codes,
                payload=state_payload,
                now=utc_now(),
            )
            outcome = ExecutionOutcome(
                decision_id=decision.decision_id,
                trace_id=decision.trace_id,
                symbol=decision.symbol,
                status=OrderStatus.REJECTED,
                created_at=utc_now(),
                message="Execution preflight failed.",
                reason_codes=state_reason_codes,
                audit_payload=state_payload,
            )
            self._record_outcome(outcome)
            return outcome

        bid = state.bid if state is not None else None
        ask = state.ask if state is not None else None
        sltp = self.sl_tp_manager.validate(decision, bid=bid, ask=ask)
        if not sltp.allowed:
            outcome = ExecutionOutcome(
                decision_id=decision.decision_id,
                trace_id=decision.trace_id,
                symbol=decision.symbol,
                status=OrderStatus.REJECTED,
                created_at=utc_now(),
                message="SL/TP validation failed.",
                reason_codes=sltp.reason_codes,
                audit_payload=sltp.audit_payload,
            )
            self._record_outcome(outcome)
            return outcome

        intent = decision.to_trade_intent(
            comment_prefix=self.comment_prefix,
            routed_entry_price=sltp.entry_price,
            routed_stop_loss=sltp.stop_loss,
            routed_take_profit=sltp.take_profit,
            timestamp=utc_now(),
        )
        self._record_attempt(
            decision_id=decision.decision_id,
            trace_id=decision.trace_id,
            symbol=decision.symbol,
            action=decision.action.value,
            phase="broker_submit",
            reason_codes=[ExecutionReasonCode.ORDER_SUBMITTED.value],
            payload={
                "entry_price": intent.entry_price,
                "stop_loss": intent.stop_loss,
                "take_profit": intent.take_profit,
                "lots": intent.lots,
            },
            now=intent.timestamp,
        )

        report = self.broker.place_order(intent)
        outcome = self._broker_report_to_outcome(
            decision=decision,
            report=report,
            attempt_count=self.reconciliation.count_execution_attempts(decision.decision_id),
            audit_payload={
                "preflight": state_payload,
                "sltp": sltp.audit_payload,
            },
        )
        outcome = self._reconcile_after_submit(decision=decision, outcome=outcome, pre_state=state)
        self._record_outcome(outcome)
        self.logger.info(
            "order_router decision=%s status=%s reasons=%s",
            outcome.decision_id,
            outcome.status.value,
            ",".join(outcome.reason_codes),
        )
        return outcome
