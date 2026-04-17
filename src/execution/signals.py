"""Execution-layer contracts and outcome models."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any

from common.clock import ensure_utc
from common.enums import OrderStatus, SignalAction
from common.models import ExecutionReport, RiskDecision, TradeIntent


class ExecutionContractError(ValueError):
    """Raised when an approved decision cannot be executed safely."""


class ExecutionReasonCode(str, Enum):
    """Clear, auditable execution reason codes."""

    DECISION_NOT_APPROVED = "DECISION_NOT_APPROVED"
    INVALID_ACTION = "INVALID_ACTION"
    MISSING_DECISION_ID = "MISSING_DECISION_ID"
    MISSING_DECISION_TIMESTAMP = "MISSING_DECISION_TIMESTAMP"
    MISSING_SYMBOL = "MISSING_SYMBOL"
    MISSING_TIMEFRAME = "MISSING_TIMEFRAME"
    MISSING_ENTRY_PRICE = "MISSING_ENTRY_PRICE"
    MISSING_STOP_LOSS = "MISSING_STOP_LOSS"
    MISSING_TAKE_PROFIT = "MISSING_TAKE_PROFIT"
    INVALID_ENTRY_PRICE = "INVALID_ENTRY_PRICE"
    INVALID_POSITION_SIZE = "INVALID_POSITION_SIZE"
    INVALID_LOT_SIZE = "INVALID_LOT_SIZE"
    DUPLICATE_DECISION_ID = "DUPLICATE_DECISION_ID"
    STATE_UNAVAILABLE = "STATE_UNAVAILABLE"
    STATE_STALE = "STATE_STALE"
    QUOTE_STALE = "QUOTE_STALE"
    SYMBOL_MISMATCH = "SYMBOL_MISMATCH"
    TERMINAL_DISCONNECTED = "TERMINAL_DISCONNECTED"
    TERMINAL_TRADE_DISABLED = "TERMINAL_TRADE_DISABLED"
    TERMINAL_EXPERT_DISABLED = "TERMINAL_EXPERT_DISABLED"
    TRADE_CONTEXT_BUSY = "TRADE_CONTEXT_BUSY"
    ACCOUNT_HEALTH_BAD = "ACCOUNT_HEALTH_BAD"
    SLTP_INVALID = "SLTP_INVALID"
    ORDER_SUBMITTED = "ORDER_SUBMITTED"
    ORDER_FILLED = "ORDER_FILLED"
    ORDER_SIMULATED = "ORDER_SIMULATED"
    ORDER_REJECTED = "ORDER_REJECTED"
    ORDER_ERROR = "ORDER_ERROR"
    RECONCILIATION_CONFIRMED = "RECONCILIATION_CONFIRMED"
    RECONCILIATION_DEFERRED = "RECONCILIATION_DEFERRED"
    RECONCILIATION_MISMATCH = "RECONCILIATION_MISMATCH"


@dataclass(frozen=True, slots=True)
class ApprovedExecutionDecision:
    """Strict execution contract derived from an approved risk decision."""

    decision_id: str
    trace_id: str
    symbol: str
    timeframe: str
    action: SignalAction
    units: int
    entry_price: float
    stop_loss: float
    take_profit: float
    created_at: datetime
    lots: float | None = None
    risk_pct: float = 0.0
    reason_codes: tuple[str, ...] = ()

    @classmethod
    def from_risk_decision(cls, decision: RiskDecision) -> "ApprovedExecutionDecision":
        if not decision.approved:
            raise ExecutionContractError(ExecutionReasonCode.DECISION_NOT_APPROVED.value)
        if decision.decision_id is None or not decision.decision_id.strip():
            raise ExecutionContractError(ExecutionReasonCode.MISSING_DECISION_ID.value)
        if decision.created_at is None:
            raise ExecutionContractError(ExecutionReasonCode.MISSING_DECISION_TIMESTAMP.value)
        if decision.symbol is None or not decision.symbol.strip():
            raise ExecutionContractError(ExecutionReasonCode.MISSING_SYMBOL.value)
        if decision.timeframe is None or not decision.timeframe.strip():
            raise ExecutionContractError(ExecutionReasonCode.MISSING_TIMEFRAME.value)
        if decision.action not in {SignalAction.BUY, SignalAction.SELL}:
            raise ExecutionContractError(ExecutionReasonCode.INVALID_ACTION.value)
        if decision.entry_price is None:
            raise ExecutionContractError(ExecutionReasonCode.MISSING_ENTRY_PRICE.value)
        if decision.stop_loss is None:
            raise ExecutionContractError(ExecutionReasonCode.MISSING_STOP_LOSS.value)
        if decision.take_profit is None:
            raise ExecutionContractError(ExecutionReasonCode.MISSING_TAKE_PROFIT.value)
        if decision.entry_price <= 0.0:
            raise ExecutionContractError(ExecutionReasonCode.INVALID_ENTRY_PRICE.value)
        if decision.units <= 0:
            raise ExecutionContractError(ExecutionReasonCode.INVALID_POSITION_SIZE.value)
        if decision.lots is not None and decision.lots <= 0.0:
            raise ExecutionContractError(ExecutionReasonCode.INVALID_LOT_SIZE.value)

        return cls(
            decision_id=decision.decision_id,
            trace_id=decision.trace_id,
            symbol=decision.symbol,
            timeframe=decision.timeframe,
            action=decision.action,
            units=decision.units,
            entry_price=decision.entry_price,
            stop_loss=decision.stop_loss,
            take_profit=decision.take_profit,
            created_at=ensure_utc(decision.created_at),
            lots=decision.lots,
            risk_pct=decision.applied_risk_pct,
            reason_codes=tuple(decision.reason_codes),
        )

    def to_trade_intent(
        self,
        *,
        comment_prefix: str,
        routed_entry_price: float | None = None,
        routed_stop_loss: float | None = None,
        routed_take_profit: float | None = None,
        timestamp: datetime | None = None,
    ) -> TradeIntent:
        """Return a broker-ready trade intent."""

        return TradeIntent(
            decision_id=self.decision_id,
            symbol=self.symbol,
            timeframe=self.timeframe,
            action=self.action,
            units=self.units,
            entry_price=routed_entry_price if routed_entry_price is not None else self.entry_price,
            stop_loss=routed_stop_loss if routed_stop_loss is not None else self.stop_loss,
            take_profit=routed_take_profit if routed_take_profit is not None else self.take_profit,
            comment=f"{comment_prefix}:{self.decision_id[:8]}",
            trace_id=self.trace_id,
            timestamp=ensure_utc(timestamp or self.created_at),
            lots=self.lots,
            risk_pct=self.risk_pct,
        )


@dataclass(slots=True)
class ExecutionAttempt:
    """One auditable execution attempt."""

    attempt_id: str
    decision_id: str
    trace_id: str
    symbol: str
    action: str
    phase: str
    created_at: datetime
    reason_codes: list[str] = field(default_factory=list)
    payload: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.created_at = ensure_utc(self.created_at)

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempt_id": self.attempt_id,
            "decision_id": self.decision_id,
            "trace_id": self.trace_id,
            "symbol": self.symbol,
            "action": self.action,
            "phase": self.phase,
            "created_at": self.created_at.isoformat(),
            "reason_codes": list(self.reason_codes),
            "payload": dict(self.payload),
        }


@dataclass(slots=True)
class ExecutionOutcome:
    """Final execution outcome used for audit and service reporting."""

    decision_id: str
    trace_id: str
    symbol: str
    status: OrderStatus
    created_at: datetime
    message: str
    reason_codes: list[str] = field(default_factory=list)
    broker_order_id: str | None = None
    fill_price: float | None = None
    attempt_count: int = 1
    retryable: bool = False
    reconciliation_status: str | None = None
    audit_payload: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.created_at = ensure_utc(self.created_at)

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision_id": self.decision_id,
            "trace_id": self.trace_id,
            "symbol": self.symbol,
            "status": self.status.value,
            "created_at": self.created_at.isoformat(),
            "message": self.message,
            "reason_codes": list(self.reason_codes),
            "broker_order_id": self.broker_order_id,
            "fill_price": self.fill_price,
            "attempt_count": self.attempt_count,
            "retryable": self.retryable,
            "reconciliation_status": self.reconciliation_status,
            "audit_payload": dict(self.audit_payload),
        }

    def to_report(self) -> ExecutionReport:
        """Adapt the richer outcome back to the existing execution report."""

        reason_suffix = ""
        if self.reason_codes:
            reason_suffix = f" [{'|'.join(self.reason_codes)}]"
        return ExecutionReport(
            status=self.status,
            trace_id=self.trace_id,
            timestamp=self.created_at,
            message=f"{self.message}{reason_suffix}",
            broker_order_id=self.broker_order_id,
            fill_price=self.fill_price,
        )


__all__ = [
    "ApprovedExecutionDecision",
    "ExecutionAttempt",
    "ExecutionContractError",
    "ExecutionOutcome",
    "ExecutionReasonCode",
]
