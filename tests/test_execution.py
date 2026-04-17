from __future__ import annotations

from datetime import datetime
import logging
from pathlib import Path

import pytest

from brokers.base import Broker
from common.clock import utc_now
from common.enums import OrderStatus, RiskDisposition, SignalAction
from common.models import AccountSnapshot, ExecutionReport, RiskDecision, TradeIntent
from decision.decision_contract import ContractValidationError, DecisionMessage, StateMessage
from decision.decision_contract import (
    PositionSnapshot,
    RecentBar,
    TerminalStatus,
    build_message_id,
)
from execution.order_router import OrderRouter
from execution.reconciliation import BridgeReconciliationStore


class StaticExecutionBroker(Broker):
    def __init__(
        self,
        *,
        state: StateMessage | None,
        report_status: OrderStatus = OrderStatus.FILLED,
        report_message: str = "Filled",
    ) -> None:
        self.state = state
        self.report_status = report_status
        self.report_message = report_message
        self.orders: list[TradeIntent] = []

    def connect(self) -> None:
        return None

    def shutdown(self) -> None:
        return None

    def receive_latest_state(self, **_: object) -> StateMessage:
        if self.state is None:
            raise RuntimeError("state unavailable")
        return self.state

    def get_account_snapshot(self, symbol: str, mark_price: float | None = None) -> AccountSnapshot:
        del symbol, mark_price
        return AccountSnapshot(
            balance=10_000.0,
            equity=10_000.0,
            free_margin=10_000.0,
            day_start_equity=10_000.0,
            open_positions=len(self.orders),
        )

    def place_order(self, intent: TradeIntent) -> ExecutionReport:
        self.orders.append(intent)
        return ExecutionReport(
            status=self.report_status,
            trace_id=intent.trace_id,
            timestamp=utc_now(),
            message=self.report_message,
            broker_order_id=f"broker-{intent.decision_id}",
            fill_price=intent.entry_price,
        )


def make_state(
    *,
    age_seconds: int = 0,
    quote_age_seconds: int = 0,
    connected: bool = True,
    trade_allowed: bool = True,
    expert_enabled: bool = True,
    symbol: str = "EURUSD",
) -> StateMessage:
    now = utc_now()
    timestamp = now if age_seconds == 0 else datetime.fromtimestamp(now.timestamp() - age_seconds, tz=now.tzinfo)
    return StateMessage(
        message_id=build_message_id("state", when=now),
        symbol=symbol,
        timeframe="M5",
        timestamp=timestamp,
        bid=1.1000,
        ask=1.1002,
        spread=20.0,
        recent_bars=[
            RecentBar(
                timestamp=timestamp,
                open=1.0998,
                high=1.1004,
                low=1.0995,
                close=1.1000,
                volume=1000.0,
            )
        ],
        open_positions=[
            PositionSnapshot(
                ticket=123,
                symbol=symbol,
                direction="BUY",
                volume=0.01,
                open_price=1.1000,
                stop_loss=1.0990,
                take_profit=1.1015,
                profit=0.0,
            )
        ],
        balance=10_000.0,
        equity=10_000.0,
        free_margin=9_500.0,
        terminal_status=TerminalStatus(
            connected=connected,
            trade_allowed=trade_allowed,
            expert_enabled=expert_enabled,
            dlls_allowed=False,
            trade_context_busy=False,
            quote_age_seconds=quote_age_seconds,
            session_status="CONNECTED",
            server="XM-Demo",
            company="MetaQuotes",
            ping_ms=20,
        ),
    )


def make_decision(*, created_at_missing: bool = False) -> RiskDecision:
    return RiskDecision(
        approved=True,
        action=SignalAction.BUY,
        symbol="EURUSD",
        timeframe="M5",
        units=1000,
        entry_price=1.1000,
        stop_loss=1.0990,
        take_profit=1.1015,
        reason="approved",
        trace_id="trace-001",
        decision_id="decision-001",
        created_at=None if created_at_missing else utc_now(),
        disposition=RiskDisposition.ALLOW,
        reason_codes=["RISK_OK"],
        applied_risk_pct=0.005,
        lots=0.01,
    )


def build_router(tmp_path: Path, *, broker: StaticExecutionBroker, max_age: int = 10) -> tuple[OrderRouter, BridgeReconciliationStore]:
    reconciliation = BridgeReconciliationStore(tmp_path / "execution.sqlite3")
    router = OrderRouter(
        broker=broker,
        reconciliation=reconciliation,
        logger=logging.getLogger("test.execution"),
        comment_prefix="TEST",
        max_state_age_seconds=max_age,
        max_quote_age_seconds=max_age,
    )
    return router, reconciliation


def test_state_message_schema_rejects_reversed_quotes() -> None:
    payload = make_state().to_dict()
    payload["bid"] = 1.1003
    payload["ask"] = 1.1001

    with pytest.raises(ContractValidationError):
        StateMessage.from_dict(payload)


def test_decision_message_schema_rejects_missing_reason_codes() -> None:
    decision_payload = {
        "schema_version": "1.0",
        "message_type": "decision",
        "message_id": "decision-1",
        "decision_id": "decision-1",
        "state_message_id": "state-1",
        "created_at": "2024-01-02T10:00:00Z",
        "symbol": "EURUSD",
        "timeframe": "M5",
        "action": "OPEN_LONG",
        "stop_loss": 1.0990,
        "take_profit": 1.1010,
        "risk_pct": 0.005,
        "confidence_info": {"score": 0.5, "source": "test", "notes": []},
        "valid_for_seconds": 15,
    }

    with pytest.raises(ContractValidationError):
        DecisionMessage.from_dict(decision_payload)


def test_execution_router_duplicate_decision_is_retry_safe(tmp_path) -> None:
    broker = StaticExecutionBroker(state=make_state())
    router, _store = build_router(tmp_path, broker=broker)
    decision = make_decision()

    first = router.route(decision)
    second = router.route(decision)

    assert first.status == OrderStatus.FILLED
    assert second.status == OrderStatus.REJECTED
    assert "DUPLICATE_DECISION_ID" in second.reason_codes
    assert len(broker.orders) == 1


def test_execution_router_rejects_stale_market_state(tmp_path) -> None:
    broker = StaticExecutionBroker(state=make_state(age_seconds=25, quote_age_seconds=25))
    router, _store = build_router(tmp_path, broker=broker, max_age=5)

    outcome = router.route(make_decision())

    assert outcome.status == OrderStatus.REJECTED
    assert any(code in outcome.reason_codes for code in ["STATE_STALE", "QUOTE_STALE"])
    assert broker.orders == []
