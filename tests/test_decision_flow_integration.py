from __future__ import annotations

import json
from pathlib import Path

from decision.coordinator import build_coordinator
from market_data.feed import SyntheticMarketDataFeed
from settings.loader import load_settings


def _copy_config_tree(source: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    for name in ["base.yaml", "demo.yaml", "news.yaml", "failover.yaml"]:
        target.joinpath(name).write_text(source.joinpath(name).read_text(encoding="utf-8"), encoding="utf-8")


def test_demo_decision_flow_writes_audit_outputs(tmp_path, monkeypatch) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    config_dir = tmp_path / "config"
    _copy_config_tree(repo_root / "config", config_dir)
    monkeypatch.setenv("BOT_AUDIT_DB_PATH", str(tmp_path / "audit.sqlite3"))
    monkeypatch.setenv("BOT_LOG_LEVEL", "INFO")
    monkeypatch.setenv("CODEX_MAINTENANCE_ENABLED", "false")
    monkeypatch.setenv("LOCAL_CONTROL_ENABLED", "false")

    settings = load_settings(mode="demo", config_dir=config_dir, env_file=repo_root / ".env")
    settings.execution.bridge_inbound_dir = tmp_path / "mql5" / "inbound"
    settings.execution.bridge_outbound_dir = tmp_path / "mql5" / "outbound"
    settings.risk.kill_switch_file = tmp_path / "kill_switch.flag"
    coordinator = build_coordinator(settings)
    try:
        feed = SyntheticMarketDataFeed(
            symbol=settings.broker.symbol,
            timeframe=settings.broker.timeframe,
            seed=settings.app.demo_seed,
        )
        bars = feed.generate(coordinator.minimum_history + 10)
        summary = coordinator.run_bars(bars)
    finally:
        close = getattr(coordinator.audit_store, "close", None)
        if callable(close):
            close()

    assert summary.total_bars == len(bars)
    audit_log = settings.monitoring.logs_dir / "audit_events.jsonl"
    assert audit_log.exists()
    events = [json.loads(line) for line in audit_log.read_text(encoding="utf-8").splitlines()]
    event_types = {entry["event_type"] for entry in events}
    assert "signal" in event_types
    assert "risk_decision" in event_types
    assert "heartbeat" in event_types
    assert (settings.monitoring.logs_dir / "daily_summaries").exists()
