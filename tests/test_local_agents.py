from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from analysis import (
    AgentCoordinator,
    AgentEventBus,
    AgentEventType,
    AgentLaunchRegistry,
    AgentProcessStatus,
    AgentRuntimeConfig,
    AgentStateRecord,
    AgentStateStore,
    AnalysisGate,
    AnalysisProfileContext,
    ProfileRunner,
)
from monitoring.audit_logger import AuditLogger
from settings.loader import load_settings


def test_profile_runner_chain_exposes_merged_timing_window() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    runner = ProfileRunner.from_yaml(repo_root / "config" / "analysis-profiles.yaml")
    context = AnalysisProfileContext(
        symbol="BTCUSD",
        timestamp=datetime(2026, 4, 6, 4, 0, tzinfo=UTC),
        timeframe="M5",
        context_age_seconds=30.0,
        market_data={
            "spread_points": 5000,
            "configured_block_spread_points": 6000,
            "configured_reduce_spread_points": 4800,
            "quote_age_seconds": 1,
            "terminal_connected": True,
            "trade_allowed": True,
        },
        operational_state={
            "session_allowed": True,
            "session_reason": "Session filter passed.",
            "open_positions": 0,
            "max_open_positions": 1,
            "reconciliation_pending_count": 0,
            "reconciliation_deferred_count": 0,
            "reconciliation_mismatch_count": 0,
            "consecutive_losses": 0,
            "reduced_risk_mode_active": False,
        },
        anomaly_signals=(),
        log_lines=(),
        active_events=(),
        collected_headlines=(),
        relevant_headlines=(),
        stale_headlines=(),
    )

    result = runner.run_chain(
        context=context,
        profile_names=("market_watch", "spread_watch", "session_watch"),
        chain_name="timing_window_chain",
    )

    assert result.timing_window is not None
    assert result.timing_window.min_holding_minutes == 5
    assert result.timing_window.max_holding_minutes == 40
    assert result.timing_window.preferred_holding_window_minutes == 20
    assert result.timing_window.time_based_exit_enabled is True
    assert result.timing_window.session_end_exit_enabled is True
    assert result.timing_window.volatility_exit_enabled is True


def test_agent_launch_registry_matches_expected_launchers() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    registry = AgentLaunchRegistry.from_yaml(repo_root / "config" / "analysis-profiles.yaml", root_path=repo_root)

    assert registry.runtime.launcher_dir == (repo_root / ".codex-agents").resolve()
    assert registry.names() == (
        "market_watch",
        "news_scan",
        "macro_window",
        "anomaly_check",
        "log_review",
        "pretrade_context",
        "spread_watch",
        "reconcile_watch",
        "risk_review",
        "session_watch",
    )
    assert registry.specs[0].launcher_filename == "Local Analysis Agent 01 - market_watch.cmd"
    assert registry.specs[-1].launcher_filename == "Local Analysis Agent 10 - session_watch.cmd"


def test_agent_state_store_summarize_marks_active_stale_and_stop_requested(tmp_path: Path) -> None:
    registry = AgentLaunchRegistry(
        root_path=tmp_path,
        runtime=AgentRuntimeConfig(
            loop_interval_seconds=30,
            heartbeat_stale_after_seconds=120,
            state_dir=tmp_path / "state",
            control_dir=tmp_path / "control",
            event_bus_path=tmp_path / "agent_events.jsonl",
            audit_log_path=tmp_path / "agent_audit.jsonl",
            log_sample_limit=20,
            launcher_dir=tmp_path / ".codex-agents",
        ),
        specs=AgentLaunchRegistry.default_specs(),
    )
    store = AgentStateStore(
        registry.runtime.state_dir,
        registry.runtime.control_dir,
        process_exists_fn=lambda pid: pid == 101,
    )
    now = datetime(2026, 4, 6, 5, 0, tzinfo=UTC)
    store.write_state(
        AgentStateRecord(
            agent_name="market_watch",
            profile_name="market_watch",
            pid=101,
            status=AgentProcessStatus.RUNNING,
            started_at=now - timedelta(minutes=2),
            updated_at=now,
            last_decision_gate=AnalysisGate.ALLOW,
        )
    )
    store.write_state(
        AgentStateRecord(
            agent_name="news_scan",
            profile_name="news_scan",
            pid=202,
            status=AgentProcessStatus.RUNNING,
            started_at=now - timedelta(minutes=5),
            updated_at=now - timedelta(minutes=10),
            last_decision_gate=AnalysisGate.REVIEW,
        )
    )
    store.write_state(
        AgentStateRecord(
            agent_name="macro_window",
            profile_name="macro_window",
            pid=303,
            status=AgentProcessStatus.STOP_REQUESTED,
            started_at=now - timedelta(minutes=1),
            updated_at=now - timedelta(seconds=5),
        )
    )
    store.request_stop("macro_window")

    summary = store.summarize(registry, as_of=now, stale_after_seconds=120)

    assert summary["active_count"] == 1
    assert summary["stale_count"] == 1
    assert summary["stop_requested_count"] == 1
    by_name = {item["agent_name"]: item for item in summary["agents"]}
    assert by_name["market_watch"]["active"] is True
    assert by_name["news_scan"]["status"] == "STALE"
    assert by_name["macro_window"]["status"] == "STOP_REQUESTED"


def test_agent_event_bus_persists_recent_events(tmp_path: Path) -> None:
    bus = AgentEventBus(tmp_path / "agent_events.jsonl")
    bus.publish(
        event_type=AgentEventType.AGENT_STARTED,
        agent_name="market_watch",
        profile_name="market_watch",
        correlation_id="cid-001",
        payload={"status": "started"},
        timestamp=datetime(2026, 4, 6, 5, 15, tzinfo=UTC),
    )
    bus.publish(
        event_type=AgentEventType.AGENT_RESULT,
        agent_name="market_watch",
        profile_name="market_watch",
        correlation_id="cid-002",
        payload={"decision_gate": "ALLOW"},
        timestamp=datetime(2026, 4, 6, 5, 16, tzinfo=UTC),
    )

    records = bus.recent_events(limit=10, agent_name="market_watch")

    assert len(records) == 2
    assert records[-1]["event_type"] == "AGENT_RESULT"
    assert records[-1]["payload"]["decision_gate"] == "ALLOW"


def test_agent_coordinator_start_agent_uses_repo_pythonpath_and_logs(tmp_path: Path, monkeypatch) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    settings = load_settings(
        mode="demo",
        config_dir=repo_root / "config",
        env_file=repo_root / ".env",
    )
    object.__setattr__(settings, "root_path", tmp_path)
    settings.monitoring.logs_dir = tmp_path / "logs"
    settings.monitoring.logs_dir.mkdir(parents=True, exist_ok=True)
    settings.monitoring.audit_db_path = tmp_path / "audit.sqlite3"
    settings.execution.bridge_inbound_dir = tmp_path / "mql5" / "inbound"
    settings.execution.bridge_outbound_dir = tmp_path / "mql5" / "outbound"
    settings.execution.bridge_inbound_dir.mkdir(parents=True, exist_ok=True)
    settings.execution.bridge_outbound_dir.mkdir(parents=True, exist_ok=True)
    (tmp_path / "src").mkdir(parents=True, exist_ok=True)

    registry = AgentLaunchRegistry(
        root_path=tmp_path,
        runtime=AgentRuntimeConfig(
            loop_interval_seconds=30,
            heartbeat_stale_after_seconds=120,
            state_dir=tmp_path / "data" / "analysis_agents" / "state",
            control_dir=tmp_path / "data" / "analysis_agents" / "control",
            event_bus_path=tmp_path / "data" / "analysis_agents" / "agent_events.jsonl",
            audit_log_path=tmp_path / "logs" / "control_center" / "local_agents_audit.jsonl",
            log_sample_limit=20,
            launcher_dir=tmp_path / ".codex-agents",
        ),
        specs=AgentLaunchRegistry.default_specs(),
    )

    captured: dict[str, object] = {}

    class _FakeProcess:
        pid = 7777

    def _fake_popen(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return _FakeProcess()

    monkeypatch.setattr("analysis.agent_coordinator.subprocess.Popen", _fake_popen)

    coordinator = AgentCoordinator(
        settings,
        registry=registry,
        profile_runner=ProfileRunner.from_yaml(repo_root / "config" / "analysis-profiles.yaml"),
        state_store=AgentStateStore(registry.runtime.state_dir, registry.runtime.control_dir),
        event_bus=AgentEventBus(registry.runtime.event_bus_path),
        audit_logger=AuditLogger(registry.runtime.audit_log_path),
    )
    try:
        result = coordinator.start_agent("market_watch")
    finally:
        coordinator.close()

    assert result["started"] is True
    assert result["pid"] == 7777
    command = list(captured["command"])
    assert command[1:3] == ["-m", "analysis.agent_coordinator"]
    env = captured["kwargs"]["env"]
    assert str((tmp_path / "src").resolve()) in str(env["PYTHONPATH"])
    assert captured["kwargs"]["cwd"] == tmp_path


def test_launcher_files_exist_for_all_registered_agents() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    agent_dir = repo_root / ".codex-agents"
    expected = [
        "Local Analysis Agent 01 - market_watch.cmd",
        "Local Analysis Agent 02 - news_scan.cmd",
        "Local Analysis Agent 03 - macro_window.cmd",
        "Local Analysis Agent 04 - anomaly_check.cmd",
        "Local Analysis Agent 05 - log_review.cmd",
        "Local Analysis Agent 06 - pretrade_context.cmd",
        "Local Analysis Agent 07 - spread_watch.cmd",
        "Local Analysis Agent 08 - reconcile_watch.cmd",
        "Local Analysis Agent 09 - risk_review.cmd",
        "Local Analysis Agent 10 - session_watch.cmd",
        "Local Analysis Agents - start_all.cmd",
        "Local Analysis Agents - stop_all.cmd",
        "Local Analysis Agents - status.cmd",
        "_local_agent_common.cmd",
    ]

    assert all((agent_dir / name).exists() for name in expected)
