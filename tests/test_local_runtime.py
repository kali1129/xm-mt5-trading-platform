from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from control.local_runtime import (
    default_local_control_config_path,
    probe_local_control_plane,
)
from decision.coordinator import build_coordinator
from settings.loader import load_settings
import settings.startup_self_check as startup_self_check_module
from settings.startup_self_check import run_startup_self_check


def _copy_config_tree(source: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    for name in [
        "base.yaml",
        "demo.yaml",
        "paper.yaml",
        "live.yaml",
        "news.yaml",
        "failover.yaml",
        "control-center.yaml",
    ]:
        target.joinpath(name).write_text(source.joinpath(name).read_text(encoding="utf-8"), encoding="utf-8")


def _align_workspace(config_path: Path, repo_root: Path) -> None:
    text = config_path.read_text(encoding="utf-8")
    text = text.replace("workspace: xm-mt5-trading-platform", f"workspace: {repo_root.name}")
    config_path.write_text(text, encoding="utf-8")


def test_probe_local_control_plane_reports_available_with_fresh_heartbeat(
    tmp_path: Path,
    monkeypatch,
) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    config_dir = tmp_path / "config"
    _copy_config_tree(repo_root / "config", config_dir)
    _align_workspace(config_dir / "control-center.yaml", tmp_path)
    monkeypatch.setenv("LOCAL_CONTROL_TOKEN_SHA256", "abc123")
    config_path = config_dir / "control-center.yaml"
    config_path.write_text(
        config_path.read_text(encoding="utf-8").replace(
            "gateway_enabled: false",
            "gateway_enabled: true",
        ),
        encoding="utf-8",
    )

    heartbeat_path = tmp_path / "data" / "control_center" / "gateway_heartbeat.json"
    heartbeat_path.parent.mkdir(parents=True, exist_ok=True)
    heartbeat_path.write_text(
        json.dumps(
            {
                "gateway": "local-gateway",
                "workspace": tmp_path.name,
                "repoRoot": str(tmp_path.resolve()),
                "updatedAt": datetime.now(UTC).isoformat(),
                "channels": ["local-gateway"],
            }
        ),
        encoding="utf-8",
    )

    status = probe_local_control_plane(
        config_dir / "control-center.yaml",
        root_path=tmp_path,
        enabled=True,
    )

    assert status.available is True
    assert status.workspace == tmp_path.name
    assert status.repo_root == tmp_path.resolve()
    assert "LOCAL_CONTROL_GATEWAY_READY" in status.reason_codes


def test_startup_self_check_reports_standalone_local_control_as_ready(
    tmp_path: Path,
    monkeypatch,
) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    config_dir = tmp_path / "config"
    _copy_config_tree(repo_root / "config", config_dir)
    _align_workspace(config_dir / "control-center.yaml", tmp_path)
    monkeypatch.setenv("BOT_AUDIT_DB_PATH", str(tmp_path / "audit.sqlite3"))
    monkeypatch.setenv("BOT_LOG_LEVEL", "INFO")
    monkeypatch.setenv("LOCAL_CONTROL_ENABLED", "true")
    monkeypatch.setenv("LOCAL_CONTROL_TOKEN_SHA256", "abc123")

    settings = load_settings(mode="paper", config_dir=config_dir, env_file=repo_root / ".env")
    report = run_startup_self_check(
        settings,
        news_config_path=config_dir / "news.yaml",
        failover_policy_path=config_dir / "failover.yaml",
        write_audit=False,
    )

    item = next(entry for entry in report.items if entry.name == "local_control_health")
    assert item.ok is True
    assert item.severity == "INFO"
    assert item.details["gateway_enabled"] is False
    assert "LOCAL_CONTROL_STANDALONE_READY" in item.details["reason_codes"]


def test_startup_self_check_warns_when_gateway_mode_lacks_heartbeat(
    tmp_path: Path,
    monkeypatch,
) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    config_dir = tmp_path / "config"
    _copy_config_tree(repo_root / "config", config_dir)
    _align_workspace(config_dir / "control-center.yaml", tmp_path)
    config_path = config_dir / "control-center.yaml"
    config_path.write_text(
        config_path.read_text(encoding="utf-8").replace(
            "gateway_enabled: false",
            "gateway_enabled: true",
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("BOT_AUDIT_DB_PATH", str(tmp_path / "audit.sqlite3"))
    monkeypatch.setenv("BOT_LOG_LEVEL", "INFO")
    monkeypatch.setenv("LOCAL_CONTROL_ENABLED", "true")

    settings = load_settings(mode="paper", config_dir=config_dir, env_file=repo_root / ".env")
    report = run_startup_self_check(
        settings,
        news_config_path=config_dir / "news.yaml",
        failover_policy_path=config_dir / "failover.yaml",
        write_audit=False,
    )

    item = next(entry for entry in report.items if entry.name == "local_control_health")
    assert item.ok is False
    assert item.severity == "WARNING"
    assert item.details["degraded_mode"] == "LOCAL_RUNTIME_ONLY"
    assert "LOCAL_CONTROL_GATEWAY_HEARTBEAT_MISSING" in item.details["reason_codes"]


def test_startup_self_check_reports_core_operator_health_items(
    tmp_path: Path,
    monkeypatch,
) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    config_dir = tmp_path / "config"
    _copy_config_tree(repo_root / "config", config_dir)
    _align_workspace(config_dir / "control-center.yaml", tmp_path)
    monkeypatch.setenv("BOT_AUDIT_DB_PATH", str(tmp_path / "audit.sqlite3"))
    monkeypatch.setenv("BOT_LOG_LEVEL", "INFO")
    monkeypatch.setenv("LOCAL_CONTROL_ENABLED", "true")

    settings = load_settings(mode="demo", config_dir=config_dir, env_file=repo_root / ".env")
    report = run_startup_self_check(
        settings,
        news_config_path=config_dir / "news.yaml",
        failover_policy_path=config_dir / "failover.yaml",
        write_audit=False,
    )

    item_names = {entry.name for entry in report.items}
    assert {
        "mt5_connectivity",
        "telegram_control",
        "codex_availability",
        "news_collector_status",
        "failover_mode",
        "duplicate_runtime_processes",
        "reconciliation_health",
        "local_control_health",
    }.issubset(item_names)
    assert all("openclaw" not in name.lower() for name in item_names)


def test_startup_self_check_warns_when_news_sources_are_not_populated(
    tmp_path: Path,
    monkeypatch,
) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    config_dir = tmp_path / "config"
    _copy_config_tree(repo_root / "config", config_dir)
    _align_workspace(config_dir / "control-center.yaml", tmp_path)
    monkeypatch.setenv("BOT_AUDIT_DB_PATH", str(tmp_path / "audit.sqlite3"))
    monkeypatch.setenv("BOT_LOG_LEVEL", "INFO")
    monkeypatch.setenv("LOCAL_CONTROL_ENABLED", "true")

    settings = load_settings(mode="demo", config_dir=config_dir, env_file=repo_root / ".env")
    report = run_startup_self_check(
        settings,
        news_config_path=config_dir / "news.yaml",
        failover_policy_path=config_dir / "failover.yaml",
        write_audit=False,
    )

    item = next(entry for entry in report.items if entry.name == "news_collector_status")
    assert item.ok is False
    assert item.severity == "WARNING"
    assert "not populated yet" in item.message
    assert item.details["source_state_counts"]["SOURCE_NOT_POPULATED"] >= 1


def test_startup_self_check_reports_healthy_empty_news_sources(
    tmp_path: Path,
    monkeypatch,
) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    config_dir = tmp_path / "config"
    _copy_config_tree(repo_root / "config", config_dir)
    _align_workspace(config_dir / "control-center.yaml", tmp_path)
    (tmp_path / "data" / "news").mkdir(parents=True, exist_ok=True)
    (tmp_path / "data" / "news" / "rss_primary.json").write_text("[]", encoding="utf-8")
    (tmp_path / "data" / "news" / "manual_ops.json").write_text("[]", encoding="utf-8")
    monkeypatch.setenv("BOT_AUDIT_DB_PATH", str(tmp_path / "audit.sqlite3"))
    monkeypatch.setenv("BOT_LOG_LEVEL", "INFO")
    monkeypatch.setenv("LOCAL_CONTROL_ENABLED", "true")

    settings = load_settings(mode="demo", config_dir=config_dir, env_file=repo_root / ".env")
    report = run_startup_self_check(
        settings,
        news_config_path=config_dir / "news.yaml",
        failover_policy_path=config_dir / "failover.yaml",
        write_audit=False,
    )

    item = next(entry for entry in report.items if entry.name == "news_collector_status")
    assert item.ok is True
    assert item.severity == "INFO"
    assert "currently empty" in item.message
    assert item.details["source_state_counts"]["EMPTY_HEALTHY"] >= 1


def test_build_coordinator_records_local_control_plane_status(tmp_path: Path, monkeypatch) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    config_dir = tmp_path / "config"
    _copy_config_tree(repo_root / "config", config_dir)
    _align_workspace(config_dir / "control-center.yaml", tmp_path)
    monkeypatch.setenv("BOT_AUDIT_DB_PATH", str(tmp_path / "audit.sqlite3"))
    monkeypatch.setenv("BOT_LOG_LEVEL", "INFO")
    monkeypatch.setenv("CODEX_MAINTENANCE_ENABLED", "false")
    monkeypatch.setenv("LOCAL_CONTROL_ENABLED", "true")
    monkeypatch.setenv("LOCAL_CONTROL_TOKEN_SHA256", "abc123")

    heartbeat_path = tmp_path / "data" / "control_center" / "gateway_heartbeat.json"
    heartbeat_path.parent.mkdir(parents=True, exist_ok=True)
    heartbeat_path.write_text(
        json.dumps(
            {
                "gateway": "local-gateway",
                "workspace": tmp_path.name,
                "repoRoot": str(tmp_path.resolve()),
                "updatedAt": (datetime.now(UTC) - timedelta(seconds=5)).isoformat(),
                "channels": ["local-gateway"],
            }
        ),
        encoding="utf-8",
    )

    settings = load_settings(mode="demo", config_dir=config_dir, env_file=repo_root / ".env")
    coordinator = build_coordinator(settings)
    coordinator.audit_store.close()

    audit_log = settings.monitoring.logs_dir / "audit_events.jsonl"
    event_types = [
        json.loads(line)["event_type"]
        for line in audit_log.read_text(encoding="utf-8").splitlines()
    ]

    assert "local_control_plane" in event_types
    assert default_local_control_config_path(settings.root_path).name == "control-center.yaml"


def test_startup_self_check_warns_on_duplicate_runtime_processes(tmp_path: Path, monkeypatch) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    config_dir = tmp_path / "config"
    _copy_config_tree(repo_root / "config", config_dir)
    _align_workspace(config_dir / "control-center.yaml", tmp_path)
    monkeypatch.setenv("BOT_AUDIT_DB_PATH", str(tmp_path / "audit.sqlite3"))
    monkeypatch.setenv("BOT_LOG_LEVEL", "INFO")
    monkeypatch.setenv("LOCAL_CONTROL_ENABLED", "false")
    monkeypatch.setattr(
        startup_self_check_module,
        "list_runtime_processes",
        lambda _root_path: [
            {"ProcessId": 111, "CommandLine": "python -m decision.coordinator"},
            {"ProcessId": 222, "CommandLine": "powershell scripts/run_live.ps1"},
        ],
    )

    settings = load_settings(mode="paper", config_dir=config_dir, env_file=repo_root / ".env")
    report = run_startup_self_check(
        settings,
        news_config_path=config_dir / "news.yaml",
        failover_policy_path=config_dir / "failover.yaml",
        write_audit=False,
    )

    item = next(entry for entry in report.items if entry.name == "duplicate_runtime_processes")
    assert item.ok is False
    assert item.severity == "WARNING"
    assert item.details["process_count"] == 2
