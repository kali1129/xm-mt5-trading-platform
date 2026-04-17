from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path

from brokers.base import Broker
from common.clock import utc_now
from common.enums import OrderStatus, RiskDisposition, SignalAction
from common.models import AccountSnapshot, ExecutionReport, RiskDecision, TradeIntent
from decision.decision_contract import PositionSnapshot, RecentBar, StateMessage, TerminalStatus, build_message_id
from execution.bridge import MT5FileBridge
from execution.order_router import OrderRouter
from execution.reconciliation import BridgeReconciliationStore
from execution.service import ExecutionService
from persistence.sqlite_store import SQLiteAuditStore


class StaticExecutionBroker(Broker):
    def __init__(
        self,
        *,
        state: StateMessage | None,
        post_state: StateMessage | None = None,
        report_status: OrderStatus = OrderStatus.FILLED,
        report_message: str = "Filled",
    ) -> None:
        self.state = state
        self.post_state = post_state or state
        self.report_status = report_status
        self.report_message = report_message
        self.orders: list[TradeIntent] = []
        self._state_reads = 0

    def connect(self) -> None:
        return None

    def shutdown(self) -> None:
        return None

    def receive_latest_state(self, **_: object) -> StateMessage:
        if self.state is None:
            raise RuntimeError("state unavailable")
        self._state_reads += 1
        if self._state_reads == 1:
            return self.state
        return self.post_state or self.state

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


class SequencedExecutionBroker(StaticExecutionBroker):
    def __init__(
        self,
        *,
        states: list[StateMessage],
        report_status: OrderStatus = OrderStatus.FILLED,
        report_message: str = "Filled",
        broker_order_id: str = "456",
    ) -> None:
        super().__init__(state=states[0], report_status=report_status, report_message=report_message)
        self._states = list(states)
        self._last_state = states[-1]
        self._broker_order_id = broker_order_id

    def receive_latest_state(self, **_: object) -> StateMessage:
        if self._states:
            state = self._states.pop(0)
            self._last_state = state
            return state
        return self._last_state

    def place_order(self, intent: TradeIntent) -> ExecutionReport:
        self.orders.append(intent)
        return ExecutionReport(
            status=self.report_status,
            trace_id=intent.trace_id,
            timestamp=utc_now(),
            message=self.report_message,
            broker_order_id=self._broker_order_id,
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
    timestamp = now if age_seconds == 0 else datetime.fromtimestamp(
        now.timestamp() - age_seconds,
        tz=now.tzinfo,
    )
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


def test_router_rejects_invalid_decision_contract(tmp_path: Path) -> None:
    broker = StaticExecutionBroker(state=make_state())
    router, _store = build_router(tmp_path, broker=broker)

    outcome = router.route(make_decision(created_at_missing=True))

    assert outcome.status == OrderStatus.REJECTED
    assert "MISSING_DECISION_TIMESTAMP" in outcome.reason_codes
    assert broker.orders == []


def test_router_blocks_stale_quote_state(tmp_path: Path) -> None:
    broker = StaticExecutionBroker(state=make_state(age_seconds=20, quote_age_seconds=20))
    router, _store = build_router(tmp_path, broker=broker, max_age=5)

    outcome = router.route(make_decision())

    assert outcome.status == OrderStatus.REJECTED
    assert "QUOTE_STALE" in outcome.reason_codes or "STATE_STALE" in outcome.reason_codes
    assert broker.orders == []


def test_router_blocks_unhealthy_terminal(tmp_path: Path) -> None:
    broker = StaticExecutionBroker(state=make_state(connected=False))
    router, _store = build_router(tmp_path, broker=broker)

    outcome = router.route(make_decision())

    assert outcome.status == OrderStatus.REJECTED
    assert "TERMINAL_DISCONNECTED" in outcome.reason_codes
    assert broker.orders == []


def test_router_prevents_duplicate_decision_id(tmp_path: Path) -> None:
    broker = StaticExecutionBroker(state=make_state())
    router, store = build_router(tmp_path, broker=broker)
    decision = make_decision()

    first = router.route(decision)
    second = router.route(decision)

    assert first.status == OrderStatus.FILLED
    assert second.status == OrderStatus.REJECTED
    assert "DUPLICATE_DECISION_ID" in second.reason_codes
    assert len(broker.orders) == 1
    assert store.get_execution_outcome(decision.decision_id or "") is not None


def test_router_reconciliation_detects_unchanged_symbol_state(tmp_path: Path) -> None:
    pre_state = make_state()
    post_state = make_state()
    broker = StaticExecutionBroker(state=pre_state, post_state=post_state)
    router, _store = build_router(tmp_path, broker=broker)

    outcome = router.route(make_decision())

    assert outcome.status == OrderStatus.FILLED
    assert outcome.reconciliation_status == "RECONCILIATION_MISMATCH"


def test_router_reconciliation_confirms_new_ticket_and_volume_delta(tmp_path: Path) -> None:
    pre_state = make_state()
    post_state = make_state()
    post_state.open_positions.append(
        PositionSnapshot(
            ticket=456,
            symbol="EURUSD",
            direction="BUY",
            volume=0.02,
            open_price=1.1001,
            stop_loss=1.0990,
            take_profit=1.1018,
            profit=0.0,
        )
    )
    broker = StaticExecutionBroker(state=pre_state, post_state=post_state)
    router, _store = build_router(tmp_path, broker=broker)

    outcome = router.route(make_decision())

    assert outcome.status == OrderStatus.FILLED
    assert outcome.reconciliation_status == "RECONCILIATION_CONFIRMED"


def test_router_reconciliation_waits_for_followup_state_before_marking_mismatch(tmp_path: Path) -> None:
    pre_state = make_state(symbol="BTCUSD")
    pre_state.open_positions = []
    immediate_state = make_state(symbol="BTCUSD")
    immediate_state.message_id = build_message_id("state")
    immediate_state.open_positions = []
    confirmed_state = make_state(symbol="BTCUSD")
    confirmed_state.message_id = build_message_id("state")
    confirmed_state.open_positions = [
        PositionSnapshot(
            ticket=728282242,
            symbol="BTCUSD",
            direction="SELL",
            volume=0.28,
            open_price=68450.15,
            stop_loss=68622.26,
            take_profit=68191.97,
            profit=0.0,
        )
    ]
    broker = SequencedExecutionBroker(
        states=[pre_state, immediate_state, confirmed_state],
        broker_order_id="728282242",
    )
    router, store = build_router(tmp_path, broker=broker)
    decision = make_decision()
    decision.symbol = "BTCUSD"

    outcome = router.route(decision)
    latest = store.get_latest_reconciliation_result(decision.decision_id or "")

    assert outcome.status == OrderStatus.FILLED
    assert outcome.reconciliation_status == "RECONCILIATION_CONFIRMED"
    assert latest is not None
    assert latest["status"] == "RECONCILIATION_CONFIRMED"
    assert latest["matched_state_message_id"] == confirmed_state.message_id


def test_reconciliation_store_counts_latest_status_and_resolves_late_matches(tmp_path: Path) -> None:
    store = BridgeReconciliationStore(tmp_path / "execution.sqlite3")
    decision_id = "cycle-live-btcusd-m5-20260407T134500Z"
    pre_state = make_state(symbol="BTCUSD")
    pre_state.message_id = "state-pre"
    pre_state.timestamp = datetime(2026, 4, 7, 10, 45, 1, tzinfo=UTC)
    pre_state.open_positions = []
    stale_post_state = make_state(symbol="BTCUSD")
    stale_post_state.message_id = "state-post-stale"
    stale_post_state.timestamp = datetime(2026, 4, 7, 10, 45, 3, tzinfo=UTC)
    stale_post_state.open_positions = []
    confirmed_state = make_state(symbol="BTCUSD")
    confirmed_state.message_id = "state-post-confirmed"
    confirmed_state.timestamp = datetime(2026, 4, 7, 10, 45, 5, tzinfo=UTC)
    confirmed_state.open_positions = [
        PositionSnapshot(
            ticket=728282242,
            symbol="BTCUSD",
            direction="SELL",
            volume=0.28,
            open_price=68450.15,
            stop_loss=68622.26,
            take_profit=68191.97,
            profit=0.0,
        )
    ]
    store.record_state(pre_state)
    store.record_state(stale_post_state)
    store.record_state(confirmed_state)
    store.record_execution_outcome(
        decision_id=decision_id,
        trace_id=decision_id,
        symbol="BTCUSD",
        status="filled",
        created_at="2026-04-07T10:45:03+00:00",
        payload={
            "decision_id": decision_id,
            "trace_id": decision_id,
            "symbol": "BTCUSD",
            "status": "filled",
            "created_at": "2026-04-07T10:45:03+00:00",
            "message": "Request executed",
            "reason_codes": ["ORDER_FILLED", "RECONCILIATION_MISMATCH"],
            "broker_order_id": "728282242",
            "fill_price": 68450.15,
            "attempt_count": 2,
            "retryable": False,
            "reconciliation_status": "RECONCILIATION_MISMATCH",
            "audit_payload": {},
        },
    )
    store.record_reconciliation_result(
        decision_id=decision_id,
        symbol="BTCUSD",
        status="RECONCILIATION_MISMATCH",
        created_at="2026-04-07T10:45:03+00:00",
        payload={
            "pre_state_message_id": pre_state.message_id,
            "post_state_message_id": stale_post_state.message_id,
            "broker_order_id": "728282242",
            "broker_order_match": False,
            "pre_symbol_tickets": [],
            "post_symbol_tickets": [],
            "new_symbol_tickets": [],
            "pre_symbol_volume": 0.0,
            "post_symbol_volume": 0.0,
            "symbol_volume_delta": 0.0,
        },
    )

    resolved = store.resolve_latest_reconciliation_issues(limit=5, lookahead_seconds=30)
    latest = store.get_latest_reconciliation_result(decision_id)
    outcome = store.get_execution_outcome(decision_id)

    assert resolved == 1
    assert latest is not None
    assert latest["status"] == "RECONCILIATION_CONFIRMED"
    assert latest["matched_state_message_id"] == confirmed_state.message_id
    assert store.count_reconciliation_results_by_status("RECONCILIATION_MISMATCH") == 0
    assert store.count_reconciliation_results_by_status("RECONCILIATION_CONFIRMED") == 1
    assert outcome is not None
    assert outcome["reconciliation_status"] == "RECONCILIATION_CONFIRMED"


def test_execution_service_skips_blocked_risk_decision(tmp_path: Path) -> None:
    broker = StaticExecutionBroker(state=make_state())
    audit_store = SQLiteAuditStore(tmp_path / "audit.sqlite3")
    reconciliation = BridgeReconciliationStore(tmp_path / "execution.sqlite3")
    service = ExecutionService(
        broker=broker,
        broker_settings=type(
            "BrokerSettingsStub",
            (),
            {"symbol": "EURUSD", "timeframe": "M5"},
        )(),
        execution_settings=type(
            "ExecutionSettingsStub",
            (),
            {"comment_prefix": "TEST"},
        )(),
        audit_store=audit_store,
        bridge=MT5FileBridge(tmp_path / "inbound", tmp_path / "outbound"),
        reconciliation=reconciliation,
        logger=logging.getLogger("test.execution.service"),
    )

    blocked = RiskDecision(
        approved=False,
        action=SignalAction.BUY,
        symbol="EURUSD",
        timeframe="M5",
        units=0,
        entry_price=None,
        stop_loss=None,
        take_profit=None,
        reason="risk blocked",
        trace_id="trace-blocked",
        decision_id="decision-blocked",
        created_at=utc_now(),
        disposition=RiskDisposition.BLOCK,
    )

    report = service.execute(blocked)

    assert report.status == OrderStatus.SKIPPED
    assert broker.orders == []
