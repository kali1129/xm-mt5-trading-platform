from __future__ import annotations

import json
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
import logging

from common.enums import GateState, OrderStatus, RiskDisposition, SignalAction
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
from monitoring.alerts import AlertManager
from monitoring.audit_logger import AuditLogger
from monitoring.dashboards import DashboardBuilder
from monitoring.healthcheck import HealthChecker, HealthStatus
from monitoring.news_audit_log import NewsAuditLogger
from monitoring.performance_tracker import DailyPnLManager, PerformanceTracker
from monitoring.service import MonitoringService
from monitoring.telegram_notifier import TelegramNotificationConfig, TelegramNotifier
from persistence.sqlite_store import SQLiteAuditStore


def test_healthcheck_and_alerts_cover_terminal_and_stale_data(tmp_path: Path) -> None:
    checker = HealthChecker()
    now = datetime(2024, 1, 2, 10, 0, tzinfo=UTC)
    terminal = checker.check_mt5_terminal(
        connected=False,
        trade_allowed=False,
        expert_enabled=False,
        quote_age_seconds=45,
        max_quote_age_seconds=10,
        mode="live",
    )
    market = checker.check_market_data(
        market_timestamp=now - timedelta(seconds=120),
        max_stale_seconds=30,
        spread_points=40,
        max_spread_points=20,
        mode="live",
        now=now,
    )
    snapshot = checker.snapshot(mode="live", checks=[terminal, market])
    manager = AlertManager(tmp_path / "alerts.jsonl")

    alerts = manager.from_health_snapshot(snapshot)
    for alert in alerts:
        manager.emit(alert)

    assert snapshot.overall_status == HealthStatus.CRITICAL
    assert len(alerts) == 2
    assert manager.anomaly_counters()["HEALTH_MT5_TERMINAL"] == 1
    assert manager.anomaly_counters()["HEALTH_MARKET_DATA"] == 1

    report = manager.build_incident_report(title="Live health degraded", alerts=alerts)
    assert report.severity.value == "CRITICAL"
    assert "2 alert(s) captured." in report.summary


def test_audit_logger_writes_daily_summary_and_reason_counters(tmp_path: Path) -> None:
    logger = AuditLogger(tmp_path / "audit_events.jsonl")
    signal = Signal(action=SignalAction.BUY, strength=0.7, reason="trend", trace_id="trace-1")
    risk = RiskDecision(
        approved=False,
        action=SignalAction.BUY,
        symbol="EURUSD",
        timeframe="M5",
        units=0,
        entry_price=None,
        stop_loss=None,
        take_profit=None,
        reason="MAX_DAILY_LOSS_REACHED",
        trace_id="trace-1",
        decision_id="trace-1",
        created_at=datetime(2024, 1, 2, tzinfo=UTC),
        disposition=RiskDisposition.BLOCK,
        reason_codes=["MAX_DAILY_LOSS_REACHED"],
    )

    logger.record_signal(signal)
    logger.record_risk_decision(risk)
    logger.record_blocked_trade(
        trace_id="trace-1",
        payload={"reason_codes": ["MAX_DAILY_LOSS_REACHED"], "symbol": "EURUSD"},
    )

    summary = logger.build_daily_summary()
    assert summary.total_events == 3
    assert summary.counts_by_event_type["signal"] == 1
    assert summary.counts_by_event_type["blocked_trade"] == 1
    assert summary.anomaly_counters["MAX_DAILY_LOSS_REACHED"] >= 2

    json_path, text_path = logger.write_daily_summary(summary.summary_date)
    assert json_path.exists()
    assert text_path.exists()


def test_news_audit_log_summarizes_gate_decisions(tmp_path: Path) -> None:
    logger = NewsAuditLogger(tmp_path / "news_gate_audit.jsonl")
    logger.record(
        {
            "decision": {
                "timestamp": datetime(2024, 1, 2, 9, 0, tzinfo=UTC).isoformat(),
                "decision_gate": "BLOCK",
                "reasons": ["HIGH_IMPACT_EVENT"],
            }
        }
    )
    logger.record(
        {
            "decision": {
                "timestamp": datetime(2024, 1, 2, 9, 30, tzinfo=UTC).isoformat(),
                "decision_gate": "REVIEW",
                "reasons": ["CONFLICTING_HEADLINES"],
            }
        }
    )

    summary = logger.build_daily_summary(date(2024, 1, 2))
    assert summary.total_records == 2
    assert summary.decisions_by_gate["BLOCK"] == 1
    assert summary.reason_counters["CONFLICTING_HEADLINES"] == 1


def test_performance_tracker_and_dashboard_builder_capture_counters() -> None:
    tracker = PerformanceTracker()
    tracker.record_signal(Signal(action=SignalAction.SELL, strength=0.4, reason="breakout", trace_id="t-1"))
    tracker.record_risk_decision(
        RiskDecision(
            approved=False,
            action=SignalAction.SELL,
            symbol="XAUUSD",
            timeframe="M5",
            units=0,
            entry_price=None,
            stop_loss=None,
            take_profit=None,
            reason="NEWS_GATE_BLOCKED",
            trace_id="t-1",
            decision_id="t-1",
            created_at=datetime(2024, 1, 2, tzinfo=UTC),
            disposition=RiskDisposition.BLOCK,
            reason_codes=["NEWS_GATE_BLOCKED"],
        )
    )
    tracker.record_news_gate(
        NewsGateDecision(state=GateState.BLOCK_NEW_ENTRIES, reason="HIGH_IMPACT_EVENT", reduce_factor=0.0)
    )
    tracker.record_failover(type("Failover", (), {"reason_code": "RATE_LIMIT"})())

    checker = HealthChecker()
    health = checker.snapshot(mode="paper", checks=[checker.check_runtime_mode(mode="paper")])
    dashboard = DashboardBuilder().build(
        mode="paper",
        health_snapshot=health,
        performance_snapshot=tracker.snapshot(mode="paper"),
        alerts=[],
    )

    assert dashboard.performance["blocked_trades"] == 1
    assert dashboard.performance["failover_events"] == 1
    assert dashboard.health["overall_status"] == "OK"


def test_monitoring_service_sends_telegram_execution_and_close_updates(tmp_path: Path) -> None:
    sent_payloads: list[dict[str, str]] = []
    base_time = datetime.now(tz=UTC).replace(microsecond=0)

    def transport(url: str, payload: dict[str, str], timeout_seconds: float) -> tuple[int, dict[str, object]]:
        del url, timeout_seconds
        sent_payloads.append(payload)
        return 200, {"ok": True}

    notifier = TelegramNotifier(
        TelegramNotificationConfig(
            enabled=True,
            bot_token="test-token",
            chat_id="123456",
            heartbeat_interval_seconds=3600,
        ),
        transport=transport,
    )
    service = MonitoringService(
        SQLiteAuditStore(tmp_path / "audit.sqlite3"),
        logging.getLogger("test.monitoring.telegram"),
        audit_logger=AuditLogger(tmp_path / "audit_events.jsonl"),
        telegram_notifier=notifier,
    )

    service.notify_execution_decision(
        mode="live",
        bar=MarketBar(
            symbol="BTCUSD",
            timeframe="M5",
            timestamp=base_time,
            open=68000.0,
            high=68100.0,
            low=67950.0,
            close=68050.0,
            volume=100.0,
            spread_points=500,
        ),
        snapshot=FeatureSnapshot(
            symbol="BTCUSD",
            timestamp=base_time,
            values={"ema_fast": 1.0},
            labels={"session": "WEEKEND"},
        ),
        signal=Signal(
            action=SignalAction.BUY,
            strength=0.81,
            reason="EMA_FAST_ABOVE_SLOW,RSI_CONFIRMED",
            trace_id="cycle-live-btc-001",
        ),
        gate=NewsGateDecision(state=GateState.REDUCE_SIZE, reason="FRESH_RELEVANT_HEADLINES", reduce_factor=0.5),
        risk_decision=RiskDecision(
            approved=True,
            action=SignalAction.BUY,
            symbol="BTCUSD",
            timeframe="M5",
            units=1,
            entry_price=68050.0,
            stop_loss=67900.0,
            take_profit=68400.0,
            reason="ATR_STOP_VALIDATED",
            trace_id="cycle-live-btc-001",
            decision_id="cycle-live-btc-001",
            created_at=base_time,
            disposition=RiskDisposition.REDUCE_RISK,
            reason_codes=["ATR_STOP_VALIDATED", "REDUCED_RISK_MODE"],
            applied_risk_pct=0.0025,
            lots=0.01,
        ),
        report=ExecutionReport(
            status=OrderStatus.FILLED,
            trace_id="cycle-live-btc-001",
            timestamp=base_time,
            message="Filled",
            broker_order_id="42",
            fill_price=68055.0,
        ),
        reconciliation_payload={"status": "RECONCILIATION_CONFIRMED"},
    )

    service.record_closed_trade(
        mode="live",
        event=ClosedTradeEvent(
            deal_id="9001",
            symbol="BTCUSD",
            side="BUY",
            volume=0.01,
            closed_at=base_time + timedelta(minutes=30),
            exit_price=68320.0,
            net_pnl=18.5,
            gross_pnl=20.0,
            commission=-1.5,
            swap=0.0,
            timeframe="M5",
            reason="TAKE_PROFIT",
        ),
        summary=TradePerformanceSummary(
            generated_at=base_time + timedelta(minutes=30),
            symbol="BTCUSD",
            closed_trades=4,
            wins=3,
            losses=1,
            win_rate=0.75,
            realized_pnl=42.0,
            last_closed_at=base_time + timedelta(minutes=30),
        ),
    )

    assert len(sent_payloads) == 2
    # Simple message now shows: emoji symbol direction @ price + SL/TP/lots + signal driver
    assert "BTCUSD" in sent_payloads[0]["text"]
    assert "BUY" in sent_payloads[0]["text"]
    assert "68050.00" in sent_payloads[0]["text"]
    assert "67900.00" in sent_payloads[0]["text"]  # SL in simple message
    assert "BTCUSD" in sent_payloads[1]["text"]  # closed trade simple message includes symbol
    assert "18.50" in sent_payloads[1]["text"]  # PnL in simple message


def test_monitoring_service_dedupes_repeated_failover_and_blocked_trade_notifications(tmp_path: Path) -> None:
    sent_payloads: list[dict[str, str]] = []

    def transport(url: str, payload: dict[str, str], timeout_seconds: float) -> tuple[int, dict[str, object]]:
        del url, timeout_seconds
        sent_payloads.append(payload)
        return 200, {"ok": True}

    audit_logger = AuditLogger(tmp_path / "audit_events.jsonl")
    notifier = TelegramNotifier(
        TelegramNotificationConfig(
            enabled=True,
            bot_token="test-token",
            chat_id="123456",
            heartbeat_interval_seconds=3600,
        ),
        transport=transport,
    )
    service = MonitoringService(
        SQLiteAuditStore(tmp_path / "audit.sqlite3"),
        logging.getLogger("test.monitoring.telegram.dedupe"),
        audit_logger=audit_logger,
        telegram_notifier=notifier,
    )

    failover_payload = {
        "mode": "REVIEW_REQUIRED",
        "reason_code": "STARTUP_SELF_CHECK_DEGRADED",
        "reason_codes": ["STARTUP_SELF_CHECK_DEGRADED"],
        "allow_new_trades": False,
        "allow_manage_open_positions": True,
        "manage_open_positions_only": False,
        "review_required": True,
        "pause_service": False,
        "operator_summary": "Runtime monitoring only.",
    }
    blocked_trade_payload = {
        "symbol": "BTCUSD",
        "reason": "NEWS_GATE_BLOCKED",
        "reason_codes": ["NEWS_GATE_BLOCKED"],
        "gate_state": "block_new_entries",
        "gate_reason": "SPREAD_BLOCK_THRESHOLD_EXCEEDED",
        "contextual_reason_codes": ["SPREAD_BLOCK_THRESHOLD_EXCEEDED"],
        "operational_reason_codes": ["STARTUP_SELF_CHECK_DEGRADED"],
        "failover_mode": "REVIEW_REQUIRED",
        "monitoring_only": True,
        "spread_points": 5000,
    }

    service.record_failover_event(trace_id="trace-001", correlation_id="trace-001", payload=failover_payload)
    service.record_failover_event(trace_id="trace-002", correlation_id="trace-002", payload=failover_payload)
    service.record_blocked_trade(trace_id="trace-001", payload=blocked_trade_payload)
    service.record_blocked_trade(trace_id="trace-002", payload=blocked_trade_payload)

    assert len(sent_payloads) == 2
    failover_text = sent_payloads[0]["text"]
    blocked_text = sent_payloads[1]["text"]
    # simple-mode: failover sends a brief review notice; blocked trade shows symbol
    assert "revisión" in failover_text.lower() or "revision" in failover_text.lower() or "⚠️" in failover_text
    assert "BTCUSD" in blocked_text

    records = [json.loads(line) for line in (tmp_path / "audit_events.jsonl").read_text(encoding="utf-8").splitlines()]
    telegram_records = [record for record in records if record["event_type"] == "telegram_notification"]
    assert len(telegram_records) == 4
    suppressed_records = [record for record in telegram_records if record["payload"]["suppressed"]]
    assert len(suppressed_records) == 2


def test_monitoring_service_suppresses_repeated_summaries_until_digest_cooldown(tmp_path: Path) -> None:
    sent_payloads: list[dict[str, str]] = []
    base_time = datetime.now(tz=UTC).replace(microsecond=0)

    def transport(url: str, payload: dict[str, str], timeout_seconds: float) -> tuple[int, dict[str, object]]:
        del url, timeout_seconds
        sent_payloads.append(payload)
        return 200, {"ok": True}

    notifier = TelegramNotifier(
        TelegramNotificationConfig(
            enabled=True,
            bot_token="test-token",
            chat_id="123456",
            heartbeat_interval_seconds=1,
            summary_cooldown_seconds=60,
        ),
        transport=transport,
    )
    service = MonitoringService(
        SQLiteAuditStore(tmp_path / "audit.sqlite3"),
        logging.getLogger("test.monitoring.telegram.summary"),
        audit_logger=AuditLogger(tmp_path / "audit_events.jsonl"),
        telegram_notifier=notifier,
    )

    def emit_summary(at_seconds: int) -> None:
        timestamp = base_time + timedelta(seconds=at_seconds)
        service.emit_heartbeat(
            "live",
            MarketBar(
                symbol="BTCUSD",
                timeframe="M5",
                timestamp=timestamp,
                open=68000.0,
                high=68100.0,
                low=67950.0,
                close=68050.0,
                volume=100.0,
                spread_points=500,
            ),
            NewsGateDecision(state=GateState.REDUCE_SIZE, reason="EMPTY_HEALTHY", reduce_factor=0.5),
            ExecutionReport(
                status=OrderStatus.SKIPPED,
                trace_id=f"heartbeat-{at_seconds}",
                timestamp=timestamp,
                message="skipped",
            ),
        )

    emit_summary(0)
    emit_summary(10)
    emit_summary(75)

    assert len(sent_payloads) == 2
    # simple-mode heartbeat: shows symbol/timeframe and PnL status line
    assert "BTCUSD" in sent_payloads[0]["text"]
    assert "💓" in sent_payloads[0]["text"]
    assert "🔕 Similares omitidas: 1" in sent_payloads[1]["text"]


def test_monitoring_service_applies_per_hour_message_cap(tmp_path: Path) -> None:
    sent_payloads: list[dict[str, str]] = []

    def transport(url: str, payload: dict[str, str], timeout_seconds: float) -> tuple[int, dict[str, object]]:
        del url, timeout_seconds
        sent_payloads.append(payload)
        return 200, {"ok": True}

    audit_logger = AuditLogger(tmp_path / "audit_events.jsonl")
    notifier = TelegramNotifier(
        TelegramNotificationConfig(
            enabled=True,
            bot_token="test-token",
            chat_id="123456",
            heartbeat_interval_seconds=3600,
            max_messages_per_hour_per_chat=1,
        ),
        transport=transport,
    )
    service = MonitoringService(
        SQLiteAuditStore(tmp_path / "audit.sqlite3"),
        logging.getLogger("test.monitoring.telegram.cap"),
        audit_logger=audit_logger,
        telegram_notifier=notifier,
    )

    service.record_blocked_trade(
        trace_id="trace-cap-1",
        payload={
            "symbol": "BTCUSD",
            "timeframe": "M5",
            "reason": "NEWS_GATE_BLOCKED",
            "reason_codes": ["NEWS_GATE_BLOCKED"],
            "gate_state": "block_new_entries",
            "gate_reason": "EMPTY_NEWS_FALLBACK",
            "contextual_reason_codes": ["EMPTY_NEWS_FALLBACK"],
            "operational_reason_codes": [],
            "failover_mode": None,
            "monitoring_only": True,
            "spread_points": 5000,
        },
    )
    service.record_failover_event(
        trace_id="trace-cap-2",
        correlation_id="trace-cap-2",
        payload={
            "mode": "REVIEW_REQUIRED",
            "reason_code": "STALE_BRIDGE_MESSAGES",
            "reason_codes": ["STALE_BRIDGE_MESSAGES"],
            "allow_new_trades": False,
            "allow_manage_open_positions": True,
            "manage_open_positions_only": False,
            "review_required": True,
            "pause_service": False,
            "operator_summary": "Runtime monitoring only.",
        },
    )

    assert len(sent_payloads) == 1
    records = [json.loads(line) for line in (tmp_path / "audit_events.jsonl").read_text(encoding="utf-8").splitlines()]
    suppressed = [
        record
        for record in records
        if record["event_type"] == "telegram_notification"
        and record["payload"]["suppressed"]
        and record["payload"]["error"] == "MESSAGE_CAP_REACHED"
    ]
    assert len(suppressed) == 1


def test_monitoring_service_emits_state_change_even_inside_cooldown(tmp_path: Path) -> None:
    sent_payloads: list[dict[str, str]] = []

    def transport(url: str, payload: dict[str, str], timeout_seconds: float) -> tuple[int, dict[str, object]]:
        del url, timeout_seconds
        sent_payloads.append(payload)
        return 200, {"ok": True}

    notifier = TelegramNotifier(
        TelegramNotificationConfig(
            enabled=True,
            bot_token="test-token",
            chat_id="123456",
            blocked_trade_cooldown_seconds=3600,
        ),
        transport=transport,
    )
    service = MonitoringService(
        SQLiteAuditStore(tmp_path / "audit.sqlite3"),
        logging.getLogger("test.monitoring.telegram.statechange"),
        audit_logger=AuditLogger(tmp_path / "audit_events.jsonl"),
        telegram_notifier=notifier,
    )

    base_payload = {
        "symbol": "BTCUSD",
        "timeframe": "M5",
        "reason": "NEWS_GATE_BLOCKED",
        "reason_codes": ["NEWS_GATE_BLOCKED"],
        "gate_state": "block_new_entries",
        "contextual_reason_codes": ["EMPTY_NEWS_FALLBACK"],
        "operational_reason_codes": [],
        "failover_mode": None,
        "monitoring_only": True,
        "spread_points": 5000,
    }
    service.record_blocked_trade(trace_id="trace-state-1", payload={**base_payload, "gate_reason": "EMPTY_NEWS_FALLBACK"})
    service.record_blocked_trade(trace_id="trace-state-2", payload={**base_payload, "gate_reason": "STALE_SOURCE"})

    assert len(sent_payloads) == 2
    assert "esperando mejor contexto" in sent_payloads[0]["text"]
    assert sent_payloads[0]["text"] != sent_payloads[1]["text"]
    assert "stale source" in sent_payloads[1]["text"].lower()


def test_monitoring_service_allows_only_one_runtime_telegram_publisher(tmp_path: Path) -> None:
    sent_payloads: list[dict[str, str]] = []
    governor_state_path = tmp_path / "telegram_notification_state.json"
    publisher_lease_path = tmp_path / "telegram_notification_publisher.json"

    def transport(url: str, payload: dict[str, str], timeout_seconds: float) -> tuple[int, dict[str, object]]:
        del url, timeout_seconds
        sent_payloads.append(payload)
        return 200, {"ok": True}

    live_notifier = TelegramNotifier(
        TelegramNotificationConfig(
            enabled=True,
            bot_token="test-token",
            chat_id="123456",
            governor_state_path=governor_state_path,
            runtime_mode="live",
            publisher_lease_path=publisher_lease_path,
        ),
        transport=transport,
    )
    paper_notifier = TelegramNotifier(
        TelegramNotificationConfig(
            enabled=True,
            bot_token="test-token",
            chat_id="123456",
            governor_state_path=governor_state_path,
            runtime_mode="paper",
            publisher_lease_path=publisher_lease_path,
        ),
        transport=transport,
    )
    live_service = MonitoringService(
        SQLiteAuditStore(tmp_path / "audit-live.sqlite3"),
        logging.getLogger("test.monitoring.telegram.publisher.live"),
        audit_logger=AuditLogger(tmp_path / "audit-live.jsonl"),
        telegram_notifier=live_notifier,
        runtime_mode="live",
    )
    paper_service = MonitoringService(
        SQLiteAuditStore(tmp_path / "audit-paper.sqlite3"),
        logging.getLogger("test.monitoring.telegram.publisher.paper"),
        audit_logger=AuditLogger(tmp_path / "audit-paper.jsonl"),
        telegram_notifier=paper_notifier,
        runtime_mode="paper",
    )

    payload = {
        "symbol": "EURUSD",
        "timeframe": "M5",
        "reason": "NEWS_GATE_BLOCKED",
        "reason_codes": ["NEWS_GATE_BLOCKED"],
        "gate_state": "block_new_entries",
        "gate_reason": "EMPTY_NEWS_FALLBACK",
        "contextual_reason_codes": ["EMPTY_NEWS_FALLBACK"],
        "operational_reason_codes": [],
        "failover_mode": None,
        "monitoring_only": True,
        "spread_points": 12,
    }
    live_service.record_blocked_trade(trace_id="live-001", payload=payload)
    paper_service.record_blocked_trade(trace_id="paper-001", payload=payload)

    assert len(sent_payloads) == 1
    paper_records = [
        json.loads(line)
        for line in (tmp_path / "audit-paper.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    suppressed = [
        record
        for record in paper_records
        if record["event_type"] == "telegram_notification"
        and record["payload"]["suppressed"]
        and record["payload"]["error"] == "NOT_TELEGRAM_PUBLISHER"
    ]
    assert len(suppressed) == 1


def test_monitoring_service_only_selected_runtime_mode_publishes_to_operator_chat(tmp_path: Path) -> None:
    sent_payloads: list[dict[str, str]] = []
    event_time = datetime.now(tz=UTC).replace(microsecond=0)
    publisher_lease_path = tmp_path / "telegram_notification_publisher.json"
    runtime_mode_state_path = tmp_path / "runtime_mode_state.json"
    runtime_mode_state_path.write_text(
        json.dumps(
            {
                "current_mode": "DEMO",
                "requested_mode": "DEMO",
                "updated_at": event_time.isoformat(),
            }
        ),
        encoding="utf-8",
    )

    def transport(url: str, payload: dict[str, str], timeout_seconds: float) -> tuple[int, dict[str, object]]:
        del url, timeout_seconds
        sent_payloads.append(payload)
        return 200, {"ok": True}

    live_notifier = TelegramNotifier(
        TelegramNotificationConfig(
            enabled=True,
            bot_token="test-token",
            chat_id="123456",
            governor_state_path=tmp_path / "live" / "telegram_notification_state.json",
            runtime_mode="live",
            runtime_mode_state_path=runtime_mode_state_path,
            publisher_lease_path=publisher_lease_path,
        ),
        transport=transport,
    )
    demo_notifier = TelegramNotifier(
        TelegramNotificationConfig(
            enabled=True,
            bot_token="test-token",
            chat_id="123456",
            governor_state_path=tmp_path / "demo" / "telegram_notification_state.json",
            runtime_mode="demo",
            runtime_mode_state_path=runtime_mode_state_path,
            publisher_lease_path=publisher_lease_path,
        ),
        transport=transport,
    )
    live_service = MonitoringService(
        SQLiteAuditStore(tmp_path / "audit-live.sqlite3"),
        logging.getLogger("test.monitoring.telegram.selected.live"),
        audit_logger=AuditLogger(tmp_path / "audit-live.jsonl"),
        telegram_notifier=live_notifier,
        runtime_mode="live",
    )
    demo_service = MonitoringService(
        SQLiteAuditStore(tmp_path / "audit-demo.sqlite3"),
        logging.getLogger("test.monitoring.telegram.selected.demo"),
        audit_logger=AuditLogger(tmp_path / "audit-demo.jsonl"),
        telegram_notifier=demo_notifier,
        runtime_mode="demo",
    )

    payload = {
        "timestamp": event_time.isoformat(),
        "symbol": "EURUSD",
        "timeframe": "M5",
        "reason": "NEWS_GATE_BLOCKED",
        "reason_codes": ["NEWS_GATE_BLOCKED"],
        "gate_state": "block_new_entries",
        "gate_reason": "EMPTY_NEWS_FALLBACK",
        "contextual_reason_codes": ["EMPTY_NEWS_FALLBACK"],
        "operational_reason_codes": [],
        "failover_mode": None,
        "monitoring_only": True,
        "spread_points": 12,
    }
    demo_service.record_blocked_trade(trace_id="demo-001", payload=payload)
    live_service.record_blocked_trade(trace_id="live-001", payload=payload)

    assert len(sent_payloads) == 1
    assert "EURUSD" in sent_payloads[0]["text"]
    demo_records = [
        json.loads(line)
        for line in (tmp_path / "audit-demo.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    suppressed = [
        record
        for record in demo_records
        if record["event_type"] == "telegram_notification"
        and record["payload"]["suppressed"]
        and record["payload"]["error"] == "RUNTIME_MODE_NOT_SELECTED"
    ]
    assert len(suppressed) == 1


def test_monitoring_service_suppresses_historical_blocked_trade_replay(tmp_path: Path) -> None:
    sent_payloads: list[dict[str, str]] = []
    runtime_mode_state_path = tmp_path / "runtime_mode_state.json"
    runtime_mode_state_path.write_text(
        json.dumps(
            {
                "current_mode": "DEMO",
                "requested_mode": "DEMO",
                "updated_at": "2026-04-05T12:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )

    def transport(url: str, payload: dict[str, str], timeout_seconds: float) -> tuple[int, dict[str, object]]:
        del url, timeout_seconds
        sent_payloads.append(payload)
        return 200, {"ok": True}

    notifier = TelegramNotifier(
        TelegramNotificationConfig(
            enabled=True,
            bot_token="test-token",
            chat_id="123456",
            runtime_mode="live",
            runtime_mode_state_path=runtime_mode_state_path,
            event_max_age_seconds=600,
        ),
        transport=transport,
    )
    service = MonitoringService(
        SQLiteAuditStore(tmp_path / "audit.sqlite3"),
        logging.getLogger("test.monitoring.telegram.historical"),
        audit_logger=AuditLogger(tmp_path / "audit.jsonl"),
        telegram_notifier=notifier,
        runtime_mode="live",
    )

    service.record_blocked_trade(
        trace_id="historical-001",
        payload={
            "timestamp": "2024-01-01T17:55:00+00:00",
            "symbol": "EURUSD",
            "timeframe": "M5",
            "reason": "NEWS_GATE_BLOCKED",
            "reason_codes": ["NEWS_GATE_BLOCKED"],
            "gate_state": "block_new_entries",
            "gate_reason": "EMPTY_NEWS_FALLBACK",
            "contextual_reason_codes": ["EMPTY_NEWS_FALLBACK"],
            "operational_reason_codes": [],
            "failover_mode": None,
            "monitoring_only": True,
            "spread_points": 12,
        },
    )

    assert sent_payloads == []
    records = [json.loads(line) for line in (tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()]
    suppressed = [
        record
        for record in records
        if record["event_type"] == "telegram_notification"
        and record["payload"]["suppressed"]
        and record["payload"]["error"] == "EVENT_TOO_OLD_FOR_TELEGRAM"
    ]
    assert len(suppressed) == 1


def test_monitoring_service_suppresses_historical_trade_replay(tmp_path: Path) -> None:
    sent_payloads: list[dict[str, str]] = []
    runtime_mode_state_path = tmp_path / "runtime_mode_state.json"
    runtime_mode_state_path.write_text(
        json.dumps(
            {
                "current_mode": "DEMO",
                "requested_mode": "DEMO",
                "updated_at": "2026-04-07T12:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )

    def transport(url: str, payload: dict[str, str], timeout_seconds: float) -> tuple[int, dict[str, object]]:
        del url, timeout_seconds
        sent_payloads.append(payload)
        return 200, {"ok": True}

    notifier = TelegramNotifier(
        TelegramNotificationConfig(
            enabled=True,
            bot_token="test-token",
            chat_id="123456",
            runtime_mode="live",
            runtime_mode_state_path=runtime_mode_state_path,
            event_max_age_seconds=600,
        ),
        transport=transport,
    )
    service = MonitoringService(
        SQLiteAuditStore(tmp_path / "audit.sqlite3"),
        logging.getLogger("test.monitoring.telegram.trade-replay"),
        audit_logger=AuditLogger(tmp_path / "audit.jsonl"),
        telegram_notifier=notifier,
        runtime_mode="live",
    )

    historical_time = datetime(2024, 1, 1, 17, 55, tzinfo=UTC)
    service.notify_execution_decision(
        mode="live",
        bar=MarketBar(
            symbol="EURUSD",
            timeframe="M5",
            timestamp=historical_time,
            open=1.1,
            high=1.2,
            low=1.0,
            close=1.15,
            volume=10.0,
            spread_points=12,
        ),
        snapshot=FeatureSnapshot(
            symbol="EURUSD",
            timestamp=historical_time,
            values={"ema_fast": 1.0},
            labels={"session": "LONDON"},
        ),
        signal=Signal(
            action=SignalAction.BUY,
            strength=0.75,
            reason="historical replay",
            trace_id="historical-trade-001",
        ),
        gate=NewsGateDecision(state=GateState.REDUCE_SIZE, reason="EMPTY_NEWS_FALLBACK", reduce_factor=0.5),
        risk_decision=RiskDecision(
            approved=True,
            action=SignalAction.BUY,
            symbol="EURUSD",
            timeframe="M5",
            units=1,
            entry_price=1.15,
            stop_loss=1.14,
            take_profit=1.16,
            reason="historical replay",
            trace_id="historical-trade-001",
            decision_id="historical-trade-001",
            created_at=historical_time,
            disposition=RiskDisposition.REDUCE_RISK,
            reason_codes=["NEWS_GATE_REDUCED"],
            applied_risk_pct=0.001,
            lots=0.01,
        ),
        report=ExecutionReport(
            status=OrderStatus.REJECTED,
            trace_id="historical-trade-001",
            timestamp=historical_time,
            message="Historical replay should be suppressed",
        ),
    )

    assert sent_payloads == []
    records = [json.loads(line) for line in (tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()]
    suppressed = [
        record
        for record in records
        if record["event_type"] == "telegram_notification"
        and record["payload"]["suppressed"]
        and record["payload"]["error"] == "EVENT_TOO_OLD_FOR_TELEGRAM"
    ]
    assert len(suppressed) == 1


def test_telegram_notifier_reclaims_stale_ineligible_publisher_lease(tmp_path: Path) -> None:
    sent_payloads: list[dict[str, str]] = []
    publisher_lease_path = tmp_path / "telegram_notification_publisher.json"
    runtime_mode_state_path = tmp_path / "runtime_mode_state.json"
    runtime_mode_state_path.write_text(
        json.dumps(
            {
                "current_mode": "DEMO",
                "requested_mode": "DEMO",
                "updated_at": "2026-04-05T12:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    publisher_lease_path.write_text(
        json.dumps(
            {
                "runtime_mode": "demo",
                "pid": os.getpid(),
                "chat_id": "123456",
                "lease_seconds": 120,
                "last_seen_at": datetime.now(tz=UTC).isoformat(),
                "last_event_type": "blocked_trade",
            }
        ),
        encoding="utf-8",
    )

    def transport(url: str, payload: dict[str, str], timeout_seconds: float) -> tuple[int, dict[str, object]]:
        del url, timeout_seconds
        sent_payloads.append(payload)
        return 200, {"ok": True}

    notifier = TelegramNotifier(
        TelegramNotificationConfig(
            enabled=True,
            bot_token="test-token",
            chat_id="123456",
            runtime_mode="live",
            runtime_mode_state_path=runtime_mode_state_path,
            publisher_lease_path=publisher_lease_path,
        ),
        transport=transport,
    )

    result = notifier.send_event(
        event_type="blocked_trade",
        correlation_id="reclaim-001",
        text="XM BOT | OPERACION BLOQUEADA",
        occurred_at=datetime.now(tz=UTC),
        event_class="blocked_trade",
        source_runtime_mode="live",
    )

    assert result.delivered is True
    updated_lease = json.loads(publisher_lease_path.read_text(encoding="utf-8"))
    assert updated_lease["runtime_mode"] == "live"


def test_monitoring_service_suppresses_demo_and_paper_summaries_in_normal_mode(tmp_path: Path) -> None:
    sent_payloads: list[dict[str, str]] = []

    def transport(url: str, payload: dict[str, str], timeout_seconds: float) -> tuple[int, dict[str, object]]:
        del url, timeout_seconds
        sent_payloads.append(payload)
        return 200, {"ok": True}

    notifier = TelegramNotifier(
        TelegramNotificationConfig(
            enabled=True,
            bot_token="test-token",
            chat_id="123456",
            heartbeat_interval_seconds=1,
            single_runtime_publisher=False,
            runtime_mode="demo",
        ),
        transport=transport,
    )
    service = MonitoringService(
        SQLiteAuditStore(tmp_path / "audit-demo.sqlite3"),
        logging.getLogger("test.monitoring.telegram.demo-summary"),
        audit_logger=AuditLogger(tmp_path / "audit-demo.jsonl"),
        telegram_notifier=notifier,
        runtime_mode="demo",
    )

    service.emit_heartbeat(
        "demo",
        MarketBar(
            symbol="EURUSD",
            timeframe="M5",
            timestamp=datetime(2026, 4, 5, 12, 0, tzinfo=UTC),
            open=1.1,
            high=1.2,
            low=1.0,
            close=1.15,
            volume=10.0,
            spread_points=12,
        ),
        NewsGateDecision(state=GateState.ALLOW, reason="EMPTY_HEALTHY", reduce_factor=1.0),
        ExecutionReport(
            status=OrderStatus.SKIPPED,
            trace_id="demo-heartbeat-001",
            timestamp=datetime(2026, 4, 5, 12, 0, tzinfo=UTC),
            message="skipped",
        ),
    )

    assert sent_payloads == []
    records = [
        json.loads(line)
        for line in (tmp_path / "audit-demo.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    suppressed = [
        record
        for record in records
        if record["event_type"] == "telegram_notification"
        and record["payload"]["suppressed"]
        and record["payload"]["error"] == "MODE_SUPPRESSED"
    ]
    assert len(suppressed) == 1


def test_monitoring_service_uses_symbol_specific_spread_thresholds(tmp_path: Path) -> None:
    service = MonitoringService(
        SQLiteAuditStore(tmp_path / "audit.sqlite3"),
        logging.getLogger("test.monitoring.symbol-spread"),
        audit_logger=AuditLogger(tmp_path / "audit.jsonl"),
        alert_manager=AlertManager(tmp_path / "alerts.jsonl"),
        max_spread_points=10.0,
        max_spread_points_by_symbol={"default": 10.0, "EURUSD": 25.0},
        runtime_mode="live",
    )

    service.emit_heartbeat(
        "live",
        MarketBar(
            symbol="EURUSD",
            timeframe="M5",
            timestamp=datetime(2026, 4, 5, 12, 0, tzinfo=UTC),
            open=1.1,
            high=1.2,
            low=1.0,
            close=1.15,
            volume=10.0,
            spread_points=12,
        ),
        NewsGateDecision(state=GateState.ALLOW, reason="EMPTY_HEALTHY", reduce_factor=1.0),
        ExecutionReport(
            status=OrderStatus.SKIPPED,
            trace_id="spread-eurusd-001",
            timestamp=datetime(2026, 4, 5, 12, 0, tzinfo=UTC),
            message="skipped",
        ),
    )
    assert service._recent_alerts == []

    service.emit_heartbeat(
        "live",
        MarketBar(
            symbol="GBPUSD",
            timeframe="M5",
            timestamp=datetime(2026, 4, 5, 12, 5, tzinfo=UTC),
            open=1.3,
            high=1.31,
            low=1.29,
            close=1.305,
            volume=10.0,
            spread_points=12,
        ),
        NewsGateDecision(state=GateState.ALLOW, reason="EMPTY_HEALTHY", reduce_factor=1.0),
        ExecutionReport(
            status=OrderStatus.SKIPPED,
            trace_id="spread-gbpusd-001",
            timestamp=datetime(2026, 4, 5, 12, 5, tzinfo=UTC),
            message="skipped",
        ),
    )

    assert len(service._recent_alerts) == 1
    assert service._recent_alerts[0].code == "SPREAD_ANOMALY"


def test_monitoring_service_keeps_llm_context_audit_off_telegram(tmp_path: Path) -> None:
    sent_payloads: list[dict[str, str]] = []

    def transport(url: str, payload: dict[str, str], timeout_seconds: float) -> tuple[int, dict[str, object]]:
        del url, timeout_seconds
        sent_payloads.append(payload)
        return 200, {"ok": True}

    notifier = TelegramNotifier(
        TelegramNotificationConfig(enabled=True, bot_token="test-token", chat_id="123456"),
        transport=transport,
    )
    service = MonitoringService(
        SQLiteAuditStore(tmp_path / "audit.sqlite3"),
        logging.getLogger("test.monitoring.telegram.coordinator"),
        audit_logger=AuditLogger(tmp_path / "audit_events.jsonl"),
        telegram_notifier=notifier,
    )

    service.record_llm_context_decision(
        trace_id="llm-context-001",
        correlation_id="llm-context-001",
        payload={"decision_gate": "REVIEW", "source": "local_analysis_agent"},
    )

    assert sent_payloads == []


def test_monitoring_service_notifies_only_on_codex_auth_state_change(tmp_path: Path) -> None:
    sent_payloads: list[dict[str, str]] = []
    base_time = datetime.now(tz=UTC).replace(microsecond=0)

    def transport(url: str, payload: dict[str, str], timeout_seconds: float) -> tuple[int, dict[str, object]]:
        del url, timeout_seconds
        sent_payloads.append(payload)
        return 200, {"ok": True}

    notifier = TelegramNotifier(
        TelegramNotificationConfig(enabled=True, bot_token="test-token", chat_id="123456"),
        transport=transport,
    )
    service = MonitoringService(
        SQLiteAuditStore(tmp_path / "audit.sqlite3"),
        logging.getLogger("test.monitoring.telegram.codexauth"),
        audit_logger=AuditLogger(tmp_path / "audit_events.jsonl"),
        telegram_notifier=notifier,
    )

    service.record_codex_auth_state(
        payload={
            "checked_at": base_time.isoformat(),
            "codex_auth_status": "LOGGED_OUT",
            "codex_auth_mode": "NONE",
            "codex_limit_status": "UNKNOWN",
            "codex_last_error": "Codex is logged out.",
        },
        notification_state="LOGGED_OUT",
    )
    service.record_codex_auth_state(
        payload={
            "checked_at": (base_time + timedelta(minutes=1)).isoformat(),
            "codex_auth_status": "LOGGED_OUT",
            "codex_auth_mode": "NONE",
            "codex_limit_status": "UNKNOWN",
            "codex_last_error": "Codex is logged out.",
        },
        notification_state=None,
    )
    service.record_codex_auth_state(
        payload={
            "checked_at": (base_time + timedelta(minutes=5)).isoformat(),
            "codex_auth_status": "LOGGED_IN",
            "codex_auth_mode": "CHATGPT",
            "codex_limit_status": "OK",
            "codex_last_error": None,
        },
        notification_state="RECOVERED",
    )

    assert len(sent_payloads) == 2
    assert "🤖 Codex" in sent_payloads[0]["text"]
    assert "sin conexión" in sent_payloads[0]["text"] or "debug" in sent_payloads[0]["text"]
    assert "reconectado" in sent_payloads[1]["text"] or "✅" in sent_payloads[1]["text"]


def test_monitoring_service_notifies_rate_limited_codex_state_once(tmp_path: Path) -> None:
    sent_payloads: list[dict[str, str]] = []
    base_time = datetime.now(tz=UTC).replace(microsecond=0)

    def transport(url: str, payload: dict[str, str], timeout_seconds: float) -> tuple[int, dict[str, object]]:
        del url, timeout_seconds
        sent_payloads.append(payload)
        return 200, {"ok": True}

    notifier = TelegramNotifier(
        TelegramNotificationConfig(enabled=True, bot_token="test-token", chat_id="123456"),
        transport=transport,
    )
    service = MonitoringService(
        SQLiteAuditStore(tmp_path / "audit.sqlite3"),
        logging.getLogger("test.monitoring.telegram.codexauth.rate"),
        audit_logger=AuditLogger(tmp_path / "audit_events.jsonl"),
        telegram_notifier=notifier,
    )

    service.record_codex_auth_state(
        payload={
            "checked_at": base_time.isoformat(),
            "codex_auth_status": "LOGGED_IN",
            "codex_auth_mode": "CHATGPT",
            "codex_limit_status": "RATE_LIMITED",
            "codex_last_error": "rate limit reached",
        },
        notification_state="RATE_LIMITED",
    )
    service.record_codex_auth_state(
        payload={
            "checked_at": (base_time + timedelta(minutes=1)).isoformat(),
            "codex_auth_status": "LOGGED_IN",
            "codex_auth_mode": "CHATGPT",
            "codex_limit_status": "RATE_LIMITED",
            "codex_last_error": "rate limit reached",
        },
        notification_state=None,
    )

    assert len(sent_payloads) == 1
    assert "🤖 Codex" in sent_payloads[0]["text"]
    assert "sin conexión" in sent_payloads[0]["text"] or "debug" in sent_payloads[0]["text"]


def test_monitoring_service_notifies_usage_exhausted_codex_state_once(tmp_path: Path) -> None:
    sent_payloads: list[dict[str, str]] = []
    base_time = datetime.now(tz=UTC).replace(microsecond=0)

    def transport(url: str, payload: dict[str, str], timeout_seconds: float) -> tuple[int, dict[str, object]]:
        del url, timeout_seconds
        sent_payloads.append(payload)
        return 200, {"ok": True}

    notifier = TelegramNotifier(
        TelegramNotificationConfig(enabled=True, bot_token="test-token", chat_id="123456"),
        transport=transport,
    )
    service = MonitoringService(
        SQLiteAuditStore(tmp_path / "audit.sqlite3"),
        logging.getLogger("test.monitoring.telegram.codexauth.usage"),
        audit_logger=AuditLogger(tmp_path / "audit_events.jsonl"),
        telegram_notifier=notifier,
    )

    service.record_codex_auth_state(
        payload={
            "checked_at": base_time.isoformat(),
            "codex_auth_status": "LOGGED_IN",
            "codex_auth_mode": "CHATGPT",
            "codex_limit_status": "USAGE_EXHAUSTED",
            "codex_last_error": "usage exhausted for active account",
        },
        notification_state="USAGE_EXHAUSTED",
    )
    service.record_codex_auth_state(
        payload={
            "checked_at": (base_time + timedelta(minutes=1)).isoformat(),
            "codex_auth_status": "LOGGED_IN",
            "codex_auth_mode": "CHATGPT",
            "codex_limit_status": "USAGE_EXHAUSTED",
            "codex_last_error": "usage exhausted for active account",
        },
        notification_state=None,
    )

    assert len(sent_payloads) == 1
    assert "🤖 Codex" in sent_payloads[0]["text"]
    assert "sin conexión" in sent_payloads[0]["text"] or "debug" in sent_payloads[0]["text"]


def test_monitoring_service_uses_verbose_operator_preference_when_requested(tmp_path: Path) -> None:
    sent_payloads: list[dict[str, str]] = []
    runtime_mode_state_path = tmp_path / "data" / "control_center" / "runtime_mode_state.json"
    runtime_mode_state_path.parent.mkdir(parents=True, exist_ok=True)
    runtime_mode_state_path.write_text(
        json.dumps({"current_mode": "DEMO", "requested_mode": "DEMO"}),
        encoding="utf-8",
    )
    (runtime_mode_state_path.parent / "telegram_operator_preferences.json").write_text(
        json.dumps({"by_chat": {"123456": "VERBOSE"}}),
        encoding="utf-8",
    )

    def transport(url: str, payload: dict[str, str], timeout_seconds: float) -> tuple[int, dict[str, object]]:
        del url, timeout_seconds
        sent_payloads.append(payload)
        return 200, {"ok": True}

    notifier = TelegramNotifier(
        TelegramNotificationConfig(
            enabled=True,
            bot_token="test-token",
            chat_id="123456",
            runtime_mode="live",
            runtime_mode_state_path=runtime_mode_state_path,
        ),
        transport=transport,
    )
    service = MonitoringService(
        SQLiteAuditStore(tmp_path / "audit.sqlite3"),
        logging.getLogger("test.monitoring.telegram.verbose"),
        audit_logger=AuditLogger(tmp_path / "audit_events.jsonl"),
        telegram_notifier=notifier,
        runtime_mode="live",
    )

    service.record_failover_event(
        trace_id="verbose-001",
        correlation_id="verbose-001",
        payload={
            "mode": "REVIEW_REQUIRED",
            "reason_code": "STARTUP_SELF_CHECK_DEGRADED",
            "reason_codes": ["STARTUP_SELF_CHECK_DEGRADED"],
            "allow_new_trades": False,
            "allow_manage_open_positions": True,
            "manage_open_positions_only": False,
            "review_required": True,
            "pause_service": False,
            "operator_summary": "Runtime monitoring only.",
        },
    )

    assert len(sent_payloads) == 1
    assert "XM BOT | FAILOVER ACTIVO" in sent_payloads[0]["text"]
    assert "Reasons: STARTUP_SELF_CHECK_DEGRADED" in sent_payloads[0]["text"]


def test_daily_pnl_manager_persists_limits_and_resets_next_day(tmp_path: Path) -> None:
    manager = DailyPnLManager(
        state_path=tmp_path / "daily_pnl_state.json",
        timezone="UTC",
        default_daily_profit_target_usd=25.0,
        default_daily_loss_limit_usd=20.0,
        close_only_mode=True,
        configured_symbols=("BTCUSD", "XAUUSD"),
    )

    initial, reset_events = manager.ensure_current_day(reference_time=datetime(2026, 4, 6, 8, 0, tzinfo=UTC))
    disabled, disable_events = manager.set_daily_trading_enabled(
        enabled=False,
        changed_by="telegram-operator",
        source_channel="telegram-bot",
        correlation_id="corr-disable",
        reference_time=datetime(2026, 4, 6, 8, 2, tzinfo=UTC),
    )
    symbol_limited, symbol_events = manager.set_allowed_symbols_today(
        symbols=["BTCUSD"],
        changed_by="telegram-operator",
        source_channel="telegram-bot",
        correlation_id="corr-symbols",
        reference_time=datetime(2026, 4, 6, 8, 3, tzinfo=UTC),
    )
    updated, change_events = manager.set_daily_profit_target(
        amount_usd=40.0,
        changed_by="telegram-operator",
        source_channel="telegram-bot",
        correlation_id="corr-target",
        reference_time=datetime(2026, 4, 6, 8, 5, tzinfo=UTC),
    )
    after_trade, _ = manager.record_closed_trade(
        ClosedTradeEvent(
            deal_id="deal-001",
            symbol="BTCUSD",
            side="BUY",
            volume=0.01,
            closed_at=datetime(2026, 4, 6, 8, 10, tzinfo=UTC),
            exit_price=68050.0,
            net_pnl=12.5,
            gross_pnl=13.0,
            commission=-0.5,
            swap=0.0,
        )
    )
    next_day, next_day_events = manager.ensure_current_day(reference_time=datetime(2026, 4, 7, 0, 5, tzinfo=UTC))

    assert initial.today_pnl_realized_usd == 0.0
    assert reset_events[0].reason_code == "TRADING_DAY_RESET"
    assert initial.allowed_symbols_today == ("BTCUSD", "XAUUSD")
    assert disabled.daily_trading_enabled is False
    assert disable_events[0].reason_code == "DAILY_TRADING_DISABLED"
    assert symbol_limited.allowed_symbols_today == ("BTCUSD",)
    assert symbol_events[0].reason_code == "ALLOWED_SYMBOLS_TODAY_CHANGED"
    assert updated.daily_profit_target_usd == 40.0
    assert updated.profit_target_source == "override"
    assert change_events[0].reason_code == "DAILY_TARGET_CHANGED"
    assert after_trade.today_pnl_realized_usd == 12.5
    assert after_trade.processed_trade_ids == ("deal-001",)
    assert next_day.today_pnl_realized_usd == 0.0
    assert next_day.daily_profit_target_usd == 25.0
    assert next_day.profit_target_source == "default"
    assert next_day.daily_trading_enabled is True
    assert next_day.allowed_symbols_today == ("BTCUSD", "XAUUSD")
    assert next_day_events[0].reason_code == "TRADING_DAY_RESET"


def test_monitoring_service_daily_loss_limit_hit_notifies_once(tmp_path: Path) -> None:
    sent_payloads: list[dict[str, str]] = []
    closed_at = datetime.now(tz=UTC).replace(microsecond=0)

    def transport(url: str, payload: dict[str, str], timeout_seconds: float) -> tuple[int, dict[str, object]]:
        del url, timeout_seconds
        sent_payloads.append(payload)
        return 200, {"ok": True}

    notifier = TelegramNotifier(
        TelegramNotificationConfig(enabled=True, bot_token="test-token", chat_id="123456"),
        transport=transport,
    )
    manager = DailyPnLManager(
        state_path=tmp_path / "daily_pnl_state.json",
        timezone="UTC",
        default_daily_profit_target_usd=25.0,
        default_daily_loss_limit_usd=20.0,
        close_only_mode=True,
    )
    service = MonitoringService(
        SQLiteAuditStore(tmp_path / "audit.sqlite3"),
        logging.getLogger("test.monitoring.daily-pnl"),
        audit_logger=AuditLogger(tmp_path / "audit_events.jsonl"),
        telegram_notifier=notifier,
        daily_pnl_manager=manager,
    )

    service.record_closed_trade(
        mode="live",
        event=ClosedTradeEvent(
            deal_id="deal-101",
            symbol="BTCUSD",
            side="BUY",
            volume=0.01,
            closed_at=closed_at,
            exit_price=68000.0,
            net_pnl=-25.0,
            gross_pnl=-24.5,
            commission=-0.5,
            swap=0.0,
        ),
    )
    service.record_closed_trade(
        mode="live",
        event=ClosedTradeEvent(
            deal_id="deal-101",
            symbol="BTCUSD",
            side="BUY",
            volume=0.01,
            closed_at=closed_at,
            exit_price=68000.0,
            net_pnl=-25.0,
            gross_pnl=-24.5,
            commission=-0.5,
            swap=0.0,
        ),
    )

    assert any("🛑 Limite diario alcanzado" in payload["text"] for payload in sent_payloads)
    assert sum(1 for payload in sent_payloads if "🛑 Limite diario alcanzado" in payload["text"]) == 1
