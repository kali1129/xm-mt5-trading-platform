from __future__ import annotations

from datetime import UTC, datetime, timedelta
import os
from pathlib import Path
from types import MethodType, SimpleNamespace

import pytest

from common.enums import SignalAction
from common.models import TradeIntent
from brokers.mt5_connector import (
    BridgeStateUnavailableError,
    MT5ExecutionBridge,
)
from decision.decision_contract import (
    BridgeAction,
    ConfidenceInfo,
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
from execution.reconciliation import BridgeReconciliationStore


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


def build_connector(
    tmp_path: Path,
    *,
    contract_size_by_symbol: dict[str, int] | None = None,
) -> tuple[MT5ExecutionBridge, Path, Path]:
    inbound = tmp_path / "inbound"
    outbound = tmp_path / "outbound"
    reconciliation = BridgeReconciliationStore(tmp_path / "bridge.sqlite3")
    connector = MT5ExecutionBridge(
        inbound_dir=inbound,
        outbound_dir=outbound,
        reconciliation=reconciliation,
        state_max_age_seconds=10,
        decision_timeout_seconds=2,
        result_poll_interval_seconds=0.05,
        file_settle_seconds=0.0,
        contract_size_by_symbol=contract_size_by_symbol,
    )
    connector.connect()
    return connector, inbound, outbound


def test_connector_reads_latest_state(tmp_path: Path) -> None:
    connector, _inbound, outbound = build_connector(tmp_path)
    state = make_state_message()
    (outbound / f"state_{state.message_id}.json").write_text(state.to_json(), encoding="utf-8")

    restored = connector.receive_latest_state()

    assert restored.message_id == state.message_id
    assert connector.get_account_snapshot("EURUSD").equity == pytest.approx(10012.5)


def test_connector_archives_stale_and_processed_state_backlog(tmp_path: Path) -> None:
    connector, _inbound, outbound = build_connector(tmp_path)
    newest = make_state_message()
    processed = make_state_message()
    processed.message_id = "state-processed-fresh"
    processed.timestamp = newest.timestamp - timedelta(seconds=5)
    processed.recent_bars[0].timestamp = processed.timestamp
    stale = make_state_message()
    stale.message_id = "state-stale-old"
    stale.timestamp = newest.timestamp - timedelta(seconds=45)
    stale.recent_bars[0].timestamp = stale.timestamp

    processed_path = outbound / f"state_{processed.message_id}.json"
    stale_path = outbound / f"state_{stale.message_id}.json"
    newest_path = outbound / f"state_{newest.message_id}.json"
    processed_path.write_text(processed.to_json(), encoding="utf-8")
    stale_path.write_text(stale.to_json(), encoding="utf-8")
    newest_path.write_text(newest.to_json(), encoding="utf-8")

    connector.reconciliation.record_state(processed, file_path=str(processed_path))

    restored = connector.receive_latest_state()

    assert restored.message_id == newest.message_id
    assert newest_path.exists()
    assert not stale_path.exists()
    assert not processed_path.exists()
    assert (outbound / "_archive" / "stale_state" / stale_path.name).exists()
    archived_processed = list((outbound / "_archive" / "processed_state").glob(f"{processed_path.stem}*.json"))
    assert archived_processed


def test_connector_rejects_missing_state(tmp_path: Path) -> None:
    connector, _inbound, _outbound = build_connector(tmp_path)
    with pytest.raises(BridgeStateUnavailableError):
        connector.receive_latest_state()


def test_connector_publishes_decision_and_reads_result(tmp_path: Path) -> None:
    connector, inbound, outbound = build_connector(tmp_path)
    state = make_state_message()
    (outbound / f"state_{state.message_id}.json").write_text(state.to_json(), encoding="utf-8")
    connector.receive_latest_state()

    decision = DecisionMessage(
        decision_id=build_message_id("decision"),
        symbol="EURUSD",
        timeframe="M5",
        action=BridgeAction.OPEN_LONG,
        stop_loss=1.08100,
        take_profit=1.08450,
        risk_pct=0.005,
        reason_codes=["RISK_OK", "NEWS_CLEAR"],
        confidence_info=ConfidenceInfo(score=0.75, source="unit-test"),
        valid_for_seconds=15,
        state_message_id=state.message_id,
    )
    path = connector.publish_decision(decision)
    assert path.exists()
    assert list(inbound.glob("decision_*.json"))

    result = ExecutionResultMessage(
        message_id=build_message_id("execution"),
        decision_id=decision.decision_id,
        state_message_id=state.message_id,
        symbol="EURUSD",
        status=ExecutionStatus.FILLED,
        reason="Filled",
        broker_order_id="42",
        fill_price=1.08244,
        filled_volume=0.10,
        retcode=10009,
        error_code=0,
    )
    (outbound / f"execution_{result.message_id}.json").write_text(
        result.to_json(),
        encoding="utf-8",
    )

    restored = connector.await_execution_result(decision.decision_id, timeout_seconds=1)

    assert restored.message_id == result.message_id
    assert connector.reconciliation.get_result_for_decision(decision.decision_id) is not None
    archived_result = outbound / "_archive" / "processed_execution" / f"execution_{result.message_id}.json"
    archived_decision = inbound / "_archive" / "processed_decision" / f"decision_{decision.message_id}.json"
    assert archived_result.exists()
    assert archived_decision.exists()


def test_connector_uses_contract_size_metadata_for_exposure(tmp_path: Path) -> None:
    connector, _inbound, outbound = build_connector(
        tmp_path,
        contract_size_by_symbol={"DEFAULT": 100000, "XAUUSD": 100},
    )
    state = make_state_message()
    state.open_positions.append(
        PositionSnapshot(
            ticket=654321,
            symbol="XAUUSD",
            direction="BUY",
            volume=0.50,
            open_price=2320.0,
            stop_loss=2310.0,
            take_profit=2345.0,
            profit=5.0,
        )
    )
    (outbound / f"state_{state.message_id}.json").write_text(state.to_json(), encoding="utf-8")

    snapshot = connector.get_account_snapshot("EURUSD")

    assert snapshot.symbol_exposure_units["EURUSD"] == 10000
    assert snapshot.symbol_exposure_units["XAUUSD"] == 50


def test_connector_place_order_preserves_trade_intent_decision_id(tmp_path: Path) -> None:
    connector, inbound, outbound = build_connector(tmp_path)
    state = make_state_message()
    (outbound / f"state_{state.message_id}.json").write_text(state.to_json(), encoding="utf-8")

    decision_id = "decision-preserved-001"
    result = ExecutionResultMessage(
        message_id=build_message_id("execution"),
        decision_id=decision_id,
        state_message_id=state.message_id,
        symbol="EURUSD",
        status=ExecutionStatus.FILLED,
        reason="Filled",
        broker_order_id="42",
        fill_price=1.08244,
        filled_volume=0.10,
        retcode=10009,
        error_code=0,
    )
    (outbound / f"execution_{result.message_id}.json").write_text(result.to_json(), encoding="utf-8")

    report = connector.place_order(
        TradeIntent(
            decision_id=decision_id,
            symbol="EURUSD",
            timeframe="M5",
            action=SignalAction.BUY,
            units=1000,
            entry_price=1.08244,
            stop_loss=1.08100,
            take_profit=1.08450,
            comment="test-order",
            trace_id="trace-preserved-001",
            timestamp=utc_now(),
            lots=0.01,
            risk_pct=0.005,
        )
    )

    archived_files = list((inbound / "_archive" / "processed_decision").glob("decision_*.json"))
    assert len(archived_files) == 1
    written = DecisionMessage.from_json(archived_files[0].read_text(encoding="utf-8"))
    assert written.decision_id == decision_id
    assert report.status.value == "filled"


def test_connector_place_order_returns_rejected_when_bridge_rejects(tmp_path: Path) -> None:
    connector, _inbound, outbound = build_connector(tmp_path)
    state = make_state_message()
    state.symbol = "BTCUSD"
    (outbound / f"state_{state.message_id}.json").write_text(state.to_json(), encoding="utf-8")

    decision_id = "btcusd-rejected-001"
    result = ExecutionResultMessage(
        message_id=build_message_id("execution"),
        decision_id=decision_id,
        state_message_id=state.message_id,
        symbol="BTCUSD",
        status=ExecutionStatus.REJECTED,
        reason="OrderCheck failed for open request.",
        broker_order_id=None,
        fill_price=None,
        filled_volume=None,
        retcode=10030,
        error_code=4756,
    )
    (outbound / f"execution_{result.message_id}.json").write_text(
        result.to_json(),
        encoding="utf-8",
    )

    report = connector.place_order(
        TradeIntent(
            decision_id=decision_id,
            symbol="BTCUSD",
            timeframe="M5",
            action=SignalAction.BUY,
            units=1,
            entry_price=69000.0,
            stop_loss=68850.0,
            take_profit=69225.0,
            comment="btcusd-reject",
            trace_id="trace-btcusd-rejected-001",
            timestamp=utc_now(),
            lots=0.01,
            risk_pct=0.001,
        )
    )

    assert report.status.value == "rejected"
    assert report.message == "OrderCheck failed for open request."


def test_connector_cleanup_bridge_backlog_imports_old_results_and_archives_decisions(tmp_path: Path) -> None:
    connector, inbound, outbound = build_connector(tmp_path)
    state = make_state_message()
    state.symbol = "BTCUSD"
    state_path = outbound / f"state_{state.message_id}.json"
    state_path.write_text(state.to_json(), encoding="utf-8")

    decision = DecisionMessage(
        decision_id="cycle-live-btcusd-m5-20260407T123000Z",
        symbol="BTCUSD",
        timeframe="M5",
        action=BridgeAction.OPEN_LONG,
        stop_loss=68894.62,
        take_profit=69232.20,
        risk_pct=0.0012,
        reason_codes=["PYTHON_APPROVED", "BRIDGE_EXECUTION"],
        confidence_info=ConfidenceInfo(score=1.0, source="unit-test"),
        valid_for_seconds=15,
        state_message_id=state.message_id,
    )
    decision_path = connector.publish_decision(decision)
    old_timestamp = (datetime.now(UTC) - timedelta(minutes=10)).timestamp()
    os.utime(decision_path, (old_timestamp, old_timestamp))

    result = ExecutionResultMessage(
        message_id=build_message_id("execution"),
        decision_id=decision.decision_id,
        state_message_id=state.message_id,
        symbol="BTCUSD",
        status=ExecutionStatus.REJECTED,
        reason="OrderCheck failed for open request.",
        broker_order_id=None,
        fill_price=None,
        filled_volume=None,
        retcode=10030,
        error_code=4756,
    )
    result_path = outbound / f"execution_{result.message_id}.json"
    result_path.write_text(result.to_json(), encoding="utf-8")
    os.utime(result_path, (old_timestamp, old_timestamp))

    summary = connector.cleanup_bridge_backlog(older_than_seconds=60, max_execution_files=20)

    assert summary["imported_execution_results"] == 1
    assert connector.reconciliation.get_result_for_decision(decision.decision_id) is not None
    assert not decision_path.exists()
    assert not result_path.exists()
    archived_decision = inbound / "_archive" / "processed_decision" / decision_path.name
    archived_result = outbound / "_archive" / "processed_execution" / result_path.name
    assert archived_decision.exists()
    assert archived_result.exists()


def test_connector_rounds_fractional_contract_exposure_up_to_one_unit(tmp_path: Path) -> None:
    connector, _inbound, outbound = build_connector(
        tmp_path,
        contract_size_by_symbol={"DEFAULT": 100000, "BTCUSD": 1},
    )
    state = make_state_message()
    state.symbol = "BTCUSD"
    state.open_positions = [
        PositionSnapshot(
            ticket=777,
            symbol="BTCUSD",
            direction="BUY",
            volume=0.37,
            open_price=67000.0,
            stop_loss=66800.0,
            take_profit=67400.0,
            profit=15.0,
        )
    ]
    (outbound / f"state_{state.message_id}.json").write_text(state.to_json(), encoding="utf-8")

    snapshot = connector.get_account_snapshot("BTCUSD")

    assert snapshot.symbol_exposure_units["BTCUSD"] == 1


def test_connector_polls_closed_trade_events_without_duplicates(tmp_path: Path) -> None:
    connector, _inbound, _outbound = build_connector(tmp_path)
    closed_at = datetime.now(tz=UTC) - timedelta(minutes=1)
    deals = [
        SimpleNamespace(
            ticket=9001,
            symbol="BTCUSD",
            entry=1,
            type=1,
            volume=0.02,
            price=68250.0,
            profit=25.0,
            commission=-1.0,
            swap=0.0,
            fee=0.0,
            position_id=123,
            order=456,
            comment="XM-BOT:deadbeef",
            time=int(closed_at.timestamp()),
            time_msc=int(closed_at.timestamp() * 1000),
        )
    ]
    fake_mt5 = SimpleNamespace(
        DEAL_ENTRY_OUT=1,
        DEAL_ENTRY_OUT_BY=3,
        DEAL_TYPE_BUY=0,
        DEAL_TYPE_SELL=1,
        initialize=lambda path=None: True,
        shutdown=lambda: True,
        history_deals_get=lambda since, until: deals,
        last_error=lambda: (0, "ok"),
    )
    connector._load_mt5_module = MethodType(lambda self: fake_mt5, connector)

    first = connector.poll_closed_trade_events(symbol="BTCUSD", timeframe="M5")
    second = connector.poll_closed_trade_events(symbol="BTCUSD", timeframe="M5")

    assert len(first) == 1
    assert first[0].symbol == "BTCUSD"
    assert first[0].decision_ref == "deadbeef"
    assert first[0].net_pnl == pytest.approx(24.0)
    assert second == []


def test_connector_does_not_replay_old_closed_trades_when_watermark_is_missing(tmp_path: Path) -> None:
    connector, _inbound, _outbound = build_connector(tmp_path)
    closed_at = datetime.now(tz=UTC) - timedelta(days=4)
    deals = [
        SimpleNamespace(
            ticket=9001,
            symbol="BTCUSD",
            entry=1,
            type=1,
            volume=0.02,
            price=68250.0,
            profit=25.0,
            commission=-1.0,
            swap=0.0,
            fee=0.0,
            position_id=123,
            order=456,
            comment="XM-BOT:deadbeef",
            time=int(closed_at.timestamp()),
            time_msc=int(closed_at.timestamp() * 1000),
        )
    ]
    fake_mt5 = SimpleNamespace(
        DEAL_ENTRY_OUT=1,
        DEAL_ENTRY_OUT_BY=3,
        DEAL_TYPE_BUY=0,
        DEAL_TYPE_SELL=1,
        initialize=lambda path=None: True,
        shutdown=lambda: True,
        history_deals_get=lambda since, until: deals,
        last_error=lambda: (0, "ok"),
    )
    connector._load_mt5_module = MethodType(lambda self: fake_mt5, connector)

    events = connector.poll_closed_trade_events(symbol="BTCUSD", timeframe="M5")

    assert events == []


def test_connector_builds_trade_performance_summary_from_mt5_deals(tmp_path: Path) -> None:
    connector, _inbound, _outbound = build_connector(tmp_path)
    winning_closed_at = datetime(2026, 4, 5, 12, 0, tzinfo=UTC)
    losing_closed_at = datetime(2026, 4, 5, 13, 0, tzinfo=UTC)
    deals = [
        SimpleNamespace(
            ticket=9001,
            symbol="BTCUSD",
            entry=1,
            type=1,
            volume=0.02,
            price=68250.0,
            profit=25.0,
            commission=-1.0,
            swap=0.0,
            fee=0.0,
            position_id=123,
            order=456,
            comment="XM-BOT:win",
            time=int(winning_closed_at.timestamp()),
            time_msc=int(winning_closed_at.timestamp() * 1000),
        ),
        SimpleNamespace(
            ticket=9002,
            symbol="BTCUSD",
            entry=1,
            type=0,
            volume=0.02,
            price=68000.0,
            profit=-10.0,
            commission=-1.0,
            swap=0.0,
            fee=0.0,
            position_id=124,
            order=457,
            comment="XM-BOT:loss",
            time=int(losing_closed_at.timestamp()),
            time_msc=int(losing_closed_at.timestamp() * 1000),
        ),
    ]
    fake_mt5 = SimpleNamespace(
        DEAL_ENTRY_OUT=1,
        DEAL_ENTRY_OUT_BY=3,
        DEAL_TYPE_BUY=0,
        DEAL_TYPE_SELL=1,
        initialize=lambda path=None: True,
        shutdown=lambda: True,
        history_deals_get=lambda since, until: deals,
        last_error=lambda: (0, "ok"),
    )
    connector._load_mt5_module = MethodType(lambda self: fake_mt5, connector)

    summary = connector.get_trade_performance_summary(symbol="BTCUSD")

    assert summary is not None
    assert summary.closed_trades == 2
    assert summary.wins == 1
    assert summary.losses == 1
    assert summary.win_rate == pytest.approx(0.5)
    assert summary.realized_pnl == pytest.approx(13.0)
