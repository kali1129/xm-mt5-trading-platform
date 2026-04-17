"""Validation helpers for stop-loss and take-profit placement."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from common.enums import SignalAction
from execution.signals import ApprovedExecutionDecision, ExecutionReasonCode


@dataclass(slots=True)
class SLTPValidationResult:
    """Validated execution levels resolved against the latest quote."""

    allowed: bool
    entry_price: float
    stop_loss: float
    take_profit: float
    reason_codes: list[str] = field(default_factory=list)
    audit_payload: dict[str, Any] = field(default_factory=dict)


class SLTPManager:
    """Validates protective levels before any broker order is sent."""

    def validate(
        self,
        decision: ApprovedExecutionDecision,
        *,
        bid: float | None = None,
        ask: float | None = None,
    ) -> SLTPValidationResult:
        entry_price = decision.entry_price
        if decision.action == SignalAction.BUY and ask is not None and ask > 0.0:
            entry_price = ask
        elif decision.action == SignalAction.SELL and bid is not None and bid > 0.0:
            entry_price = bid

        stop_loss = decision.stop_loss
        take_profit = decision.take_profit
        valid = True
        reason_codes: list[str] = []

        if decision.action == SignalAction.BUY:
            if not (stop_loss < entry_price < take_profit):
                valid = False
        elif decision.action == SignalAction.SELL:
            if not (take_profit < entry_price < stop_loss):
                valid = False
        else:
            valid = False

        if not valid:
            reason_codes.append(ExecutionReasonCode.SLTP_INVALID.value)

        return SLTPValidationResult(
            allowed=valid,
            entry_price=entry_price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            reason_codes=reason_codes,
            audit_payload={
                "decision_entry_price": decision.entry_price,
                "resolved_entry_price": entry_price,
                "bid": bid,
                "ask": ask,
                "stop_loss": stop_loss,
                "take_profit": take_profit,
            },
        )
