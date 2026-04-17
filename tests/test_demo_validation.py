from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from decision.decision_contract import (
    BridgeAction,
    ConfidenceInfo,
    DecisionMessage,
    ExecutionResultMessage,
    ExecutionStatus,
    RecentBar,
    StateMessage,
    TerminalStatus,
    build_message_id,
)
from execution.reconciliation import BridgeReconciliationStore
from monitoring.demo_validation import capture_demo_validation_baseline, validate_supervised_demo
from settings.loader import load_settings
from settings.startup_self_check import StartupSelfCheckResult


def _build_settings(tmp_path: Path) -> object:
    repo_root = Path(__file__).resolve().parents[1]
    settings = load_settings(
        mode="demo",
        config_dir=repo_root / "config",
        env_file=repo_root / ".env",
    )
    settings.monitoring.logs_dir = tmp_path / "logs"
    settings.monitoring.logs_dir.mkdir(parents=True, exist_ok=True)
    settings.monitoring.audit_db_path = tmp_path / "audit.sqlite3"
    settings.execution.bridge_inbound_dir = tmp_path / "mql5" / "inbound"
    settings.execution.bridge_outbound_dir = tmp_path / "mql5" / "outbound"
    settings.execution.bridge_inbound_dir.mkdir(parents=True, exist_ok=True)
    settings.execution.bridge_outbound_dir.mkdir(parents=True, exist_ok=True)
    return settings


def _startup_check() -> StartupSelfCheckResult:
    result = StartupSelfCheckResult(mode="live")
    result.add_item(
        name="mt5_connectivity",
        ok=True,
        severity="INFO",
        message="MT5 connectivity probe succeeded.",
        details={"login": 123456, "server": "XM-Demo"},
    )
    result.add_item(
        name="mt5_login_mode",
        ok=True,
        severity="INFO",
        message="Live mode is configured for manual connected-terminal operation.",
        details={"mode": "MANUAL_CONNECTED_TERMINAL_MODE"},
    )
    result.add_item(
        name="telegram_control",
        ok=True,
        severity="INFO",
        message="Telegram control is enabled and configured.",
        details={"enabled": True},
    )
    result.add_item(
        name="codex_availability",
        ok=True,
        severity="INFO",
        message="Codex bounded analysis is enabled.",
        details={"enabled": True},
    )
    result.add_item(
        name="news_collector_status",
        ok=True,
        severity="INFO",
        message="News collector configuration loaded successfully.",
        details={"configured_sources": ["rss_primary"]},
    )
    result.add_item(
        name="failover_mode",
        ok=True,
        severity="INFO",
        message="Failover policy loaded.",
        details={"default_mode": "REVIEW_REQUIRED"},
    )
    result.add_item(
        name="reconciliation_health",
        ok=True,
        severity="INFO",
        message="Reconciliation backlog is within configured thresholds.",
        details={"pending_count": 0, "deferred_count": 0},
    )
    result.add_item(
        name="duplicate_runtime_processes",
        ok=True,
        severity="INFO",
        message="No duplicate supervised runtime processes were detected.",
        details={"process_count": 0},
    )
    result.add_item(
        name="local_control_health",
        ok=True,
        severity="INFO",
        message="Local control center ready in standalone mode.",
        details={"available": True},
    )
    return result


def _state_message(symbol: str, timeframe: str, end_time: datetime) -> StateMessage:
    bars = [
        RecentBar(
            timestamp=end_time - timedelta(minutes=5),
            open=1.0990,
            high=1.1002,
            low=1.0988,
            close=1.1000,
            volume=1000.0,
        ),
        RecentBar(
            timestamp=end_time,
            open=1.1000,
            high=1.1010,
            low=1.0998,
            close=1.1008,
            volume=1005.0,
        ),
    ]
    return StateMessage(
        message_id=build_message_id("state", when=end_time),
        symbol=symbol,
        timeframe=timeframe,
        timestamp=end_time,
        bid=1.1007,
        ask=1.1009,
        spread=12.0,
        recent_bars=bars,
        open_positions=[],
        balance=10_000.0,
        equity=10_010.0,
        free_margin=10_000.0,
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
            ping_ms=25,
        ),
    )


def _write_audit_event(path: Path, *, event_type: str, trace_id: str) -> None:
    payload = {
        "event_type": event_type,
        "trace_id": trace_id,
        "timestamp": datetime.now(UTC).isoformat(),
        "severity": "INFO",
        "correlation_id": trace_id,
        "summary": event_type,
        "payload": {},
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload))
        handle.write("\n")


def test_demo_validation_reports_fresh_runtime_artifacts(tmp_path: Path) -> None:
    settings = _build_settings(tmp_path)
    state = _state_message(settings.broker.symbol, settings.broker.timeframe, datetime.now(UTC))
    state_path = settings.execution.bridge_outbound_dir / f"state_{state.message_id}.json"
    state_path.write_text(state.to_json(), encoding="utf-8")
    (settings.execution.bridge_inbound_dir / "control_flags.txt").write_text(
        "timestamp=2026-04-03T20:00:00Z\nallow_new_entries=true\nclose_only=false\nkill_switch=false\n",
        encoding="utf-8",
    )

    decision = DecisionMessage(
        decision_id="decision-e2e-001",
        symbol=settings.broker.symbol,
        timeframe=settings.broker.timeframe,
        action=BridgeAction.OPEN_LONG,
        stop_loss=1.0990,
        take_profit=1.1030,
        risk_pct=0.005,
        reason_codes=["TEST_APPROVED"],
        confidence_info=ConfidenceInfo(score=0.8, source="test", notes=[]),
        valid_for_seconds=30,
        state_message_id=state.message_id,
    )
    result = ExecutionResultMessage(
        message_id=build_message_id("execution"),
        decision_id=decision.decision_id,
        symbol=decision.symbol,
        status=ExecutionStatus.FILLED,
        reason="filled",
        state_message_id=state.message_id,
        broker_order_id="12345",
        fill_price=1.1009,
        filled_volume=0.1,
    )
    result_path = settings.execution.bridge_outbound_dir / f"execution_{result.message_id}.json"
    result_path.write_text(result.to_json(), encoding="utf-8")

    store = BridgeReconciliationStore(settings.monitoring.audit_db_path)
    try:
        store.record_decision(decision, file_path=str(settings.execution.bridge_inbound_dir / "decision.json"))
        store.record_execution_attempt(
            attempt_id="attempt-001",
            decision_id=decision.decision_id,
            trace_id="trace-live-001",
            symbol=decision.symbol,
            action=decision.action.value,
            phase="submit",
            created_at=datetime.now(UTC).isoformat(),
            payload={"decision_id": decision.decision_id},
        )
        store.record_execution_outcome(
            decision_id=decision.decision_id,
            trace_id="trace-live-001",
            symbol=decision.symbol,
            status="filled",
            created_at=datetime.now(UTC).isoformat(),
            payload={"decision_id": decision.decision_id, "status": "filled"},
        )
        store.record_reconciliation_result(
            decision_id=decision.decision_id,
            symbol=decision.symbol,
            status="confirmed",
            created_at=datetime.now(UTC).isoformat(),
            payload={"decision_id": decision.decision_id, "status": "confirmed"},
        )
        store.set_bar_watermark(
            symbol=decision.symbol,
            timeframe=decision.timeframe,
            timestamp=state.recent_bars[-1].timestamp,
            state_message_id=state.message_id,
            trace_id="trace-live-001",
            decision_id=decision.decision_id,
        )
    finally:
        store.close()

    audit_log = settings.monitoring.logs_dir / "audit_events.jsonl"
    _write_audit_event(audit_log, event_type="signal", trace_id="trace-live-001")
    _write_audit_event(audit_log, event_type="risk_decision", trace_id="trace-live-001")
    with (settings.monitoring.logs_dir / "news_gate_audit.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(
            json.dumps(
                {
                    "decision": {
                        "timestamp": datetime.now(UTC).isoformat(),
                        "decision_gate": "REDUCE_RISK",
                        "impact_level": "medium",
                        "reasons": ["FRESH_RELEVANT_HEADLINES"],
                    },
                    "analysis_chain": {
                        "decision_gate": "REVIEW",
                        "impact_level": "medium",
                        "summary": "Profiles flagged spread and pretrade ambiguity.",
                        "executed_profiles": 3,
                        "completed_profiles": 3,
                        "timed_out_profiles": 0,
                        "fallback_profiles": 0,
                    },
                }
            )
        )
        handle.write("\n")
    with audit_log.open("a", encoding="utf-8") as handle:
        handle.write(
            json.dumps(
                {
                    "event_type": "failover_event",
                    "trace_id": "trace-failover-001",
                    "timestamp": datetime.now(UTC).isoformat(),
                    "severity": "WARNING",
                    "correlation_id": "trace-failover-001",
                    "summary": "Failover visible",
                    "payload": {
                        "mode": "REVIEW_REQUIRED",
                        "reason_code": "CODEX_UNAVAILABLE",
                        "reason_codes": ["CODEX_UNAVAILABLE"],
                        "operator_summary": "Codex unavailable; review required.",
                    },
                }
            )
        )
        handle.write("\n")

    report = validate_supervised_demo(settings, startup_check=_startup_check(), freshness_seconds=120)
    items = {item.name: item for item in report.items}

    assert report.has_errors is False
    assert items["mt5_connectivity"].ok is True
    assert items["telegram_control"].ok is True
    assert items["failover_visibility"].ok is True
    assert items["latest_analysis_chain"].ok is True
    assert items["bridge_outbound_state"].ok is True
    assert items["runtime_watermark"].ok is True
    assert items["decision_id_continuity"].ok is True


def test_demo_validation_explains_missing_analysis_chain_for_healthy_empty_sources(tmp_path: Path) -> None:
    settings = _build_settings(tmp_path)
    with (settings.monitoring.logs_dir / "news_gate_audit.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(
            json.dumps(
                {
                    "decision": {
                        "timestamp": datetime.now(UTC).isoformat(),
                        "decision_gate": "REVIEW",
                        "impact_level": "medium",
                        "reasons": ["MISSING_CONTEXT_TIMESTAMP"],
                    }
                }
            )
        )
        handle.write("\n")

    startup_check = _startup_check()
    news_item = next(item for item in startup_check.items if item.name == "news_collector_status")
    news_item.details["source_state_counts"] = {"EMPTY_HEALTHY": 1}

    report = validate_supervised_demo(settings, startup_check=startup_check, freshness_seconds=120)
    item = next(entry for entry in report.items if entry.name == "latest_analysis_chain")

    assert item.ok is False
    assert item.severity == "WARNING"
    assert "healthy but empty" in item.message


def test_demo_validation_compares_restart_baseline_without_duplicates(tmp_path: Path) -> None:
    settings = _build_settings(tmp_path)
    state = _state_message(settings.broker.symbol, settings.broker.timeframe, datetime.now(UTC))
    state_path = settings.execution.bridge_outbound_dir / f"state_{state.message_id}.json"
    state_path.write_text(state.to_json(), encoding="utf-8")
    (settings.execution.bridge_inbound_dir / "control_flags.txt").write_text(
        "timestamp=2026-04-03T20:00:00Z\nallow_new_entries=true\nclose_only=false\nkill_switch=false\n",
        encoding="utf-8",
    )

    store = BridgeReconciliationStore(settings.monitoring.audit_db_path)
    try:
        store.set_bar_watermark(
            symbol=settings.broker.symbol,
            timeframe=settings.broker.timeframe,
            timestamp=state.recent_bars[-1].timestamp,
            state_message_id=state.message_id,
            trace_id="trace-dedupe-001",
            decision_id="decision-dedupe-001",
        )
        store.record_execution_attempt(
            attempt_id="attempt-dedupe-001",
            decision_id="decision-dedupe-001",
            trace_id="trace-dedupe-001",
            symbol=settings.broker.symbol,
            action="HOLD",
            phase="skip",
            created_at=datetime.now(UTC).isoformat(),
            payload={"decision_id": "decision-dedupe-001"},
        )
    finally:
        store.close()

    audit_log = settings.monitoring.logs_dir / "audit_events.jsonl"
    _write_audit_event(audit_log, event_type="signal", trace_id="trace-dedupe-001")
    _write_audit_event(audit_log, event_type="risk_decision", trace_id="trace-dedupe-001")

    baseline = capture_demo_validation_baseline(settings, startup_check=_startup_check())
    report = validate_supervised_demo(
        settings,
        startup_check=_startup_check(),
        freshness_seconds=120,
        baseline=baseline,
    )
    items = {item.name: item for item in report.items}

    assert items["restart_dedupe_check"].ok is True


def test_demo_validation_downgrades_stale_inbound_flags_when_outbound_state_is_fresh(tmp_path: Path) -> None:
    settings = _build_settings(tmp_path)
    state = _state_message(settings.broker.symbol, settings.broker.timeframe, datetime.now(UTC))
    state_path = settings.execution.bridge_outbound_dir / f"state_{state.message_id}.json"
    state_path.write_text(state.to_json(), encoding="utf-8")

    control_flags = settings.execution.bridge_inbound_dir / "control_flags.txt"
    control_flags.write_text(
        "timestamp=2026-04-03T20:00:00Z\nallow_new_entries=true\nclose_only=false\nkill_switch=false\n",
        encoding="utf-8",
    )
    stale_time = datetime.now().timestamp() - 3600
    control_flags.touch()
    import os
    os.utime(control_flags, (stale_time, stale_time))

    report = validate_supervised_demo(settings, startup_check=_startup_check(), freshness_seconds=120)
    item = next(entry for entry in report.items if entry.name == "bridge_inbound_activity")

    assert item.ok is True
    assert item.severity == "WARNING"
    assert "no-op or dedupe-skip cycle" in item.message
