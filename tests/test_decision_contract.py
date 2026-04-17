from __future__ import annotations

from datetime import timedelta

import pytest

from decision.decision_contract import (
    BridgeAction,
    ConfidenceInfo,
    ContractValidationError,
    DecisionMessage,
    ExecutionResultMessage,
    ExecutionStatus,
    PositionSnapshot,
    RecentBar,
    StateMessage,
    TerminalStatus,
    build_message_id,
    utc_now,
)


def make_state_message() -> StateMessage:
    now = utc_now()
    return StateMessage(
        message_id=build_message_id("state"),
        symbol="EURUSD",
        timeframe="M5",
        timestamp=now,
        bid=1.08231,
        ask=1.08244,
        spread=13.0,
        recent_bars=[
            RecentBar(
                timestamp=now,
                open=1.08210,
                high=1.08250,
                low=1.08200,
                close=1.08231,
                volume=1200.0,
            )
        ],
        open_positions=[
            PositionSnapshot(
                ticket=123456,
                symbol="EURUSD",
                direction="BUY",
                volume=0.10,
                open_price=1.08190,
                stop_loss=1.08100,
                take_profit=1.08400,
                profit=12.5,
            )
        ],
        balance=10000.0,
        equity=10012.5,
        free_margin=9800.0,
        terminal_status=TerminalStatus(
            connected=True,
            trade_allowed=True,
            expert_enabled=True,
            dlls_allowed=False,
            trade_context_busy=False,
            quote_age_seconds=0,
            session_status="CONNECTED",
            server="XM-Demo",
            company="MetaQuotes",
            ping_ms=42,
        ),
    )


def test_state_message_roundtrip() -> None:
    original = make_state_message()
    restored = StateMessage.from_json(original.to_json())

    assert restored.message_id == original.message_id
    assert restored.symbol == "EURUSD"
    assert restored.recent_bars[0].close == pytest.approx(1.08231)
    assert restored.open_positions[0].ticket == 123456


def test_open_decision_requires_targets() -> None:
    with pytest.raises(ContractValidationError):
        DecisionMessage(
            decision_id=build_message_id("decision"),
            symbol="EURUSD",
            timeframe="M5",
            action=BridgeAction.OPEN_LONG,
            stop_loss=None,
            take_profit=None,
            risk_pct=0.005,
            reason_codes=["RISK_OK"],
            confidence_info=ConfidenceInfo(score=0.9, source="test"),
            valid_for_seconds=15,
        )


def test_execution_result_roundtrip() -> None:
    payload = ExecutionResultMessage(
        message_id=build_message_id("execution"),
        decision_id=build_message_id("decision"),
        state_message_id=build_message_id("state"),
        symbol="EURUSD",
        status=ExecutionStatus.FILLED,
        reason="Request executed",
        broker_order_id="12345",
        fill_price=1.08244,
        filled_volume=0.10,
        retcode=10009,
        error_code=0,
    )
    restored = ExecutionResultMessage.from_json(payload.to_json())

    assert restored.status == ExecutionStatus.FILLED
    assert restored.broker_order_id == "12345"
    assert restored.fill_price == pytest.approx(1.08244)


def test_state_message_staleness() -> None:
    state = make_state_message()
    state.timestamp = utc_now() - timedelta(seconds=20)

    assert state.is_stale(10) is True
