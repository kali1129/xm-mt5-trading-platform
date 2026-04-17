from __future__ import annotations

from pathlib import Path

from decision.coordinator import _run_mode
from settings.loader import load_settings


def test_demo_run_is_deterministic(tmp_path: Path, monkeypatch) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("BOT_AUDIT_DB_PATH", str(tmp_path / "audit.sqlite3"))
    monkeypatch.setenv("BOT_LOG_LEVEL", "INFO")
    monkeypatch.setenv("CODEX_MAINTENANCE_ENABLED", "false")
    monkeypatch.setenv("LOCAL_CONTROL_ENABLED", "false")

    settings = load_settings(mode="demo", config_dir=repo_root / "config", env_file=repo_root / ".env")
    first = _run_mode(settings, bars=120)
    second = _run_mode(settings, bars=120)

    assert first.total_bars == second.total_bars
    assert first.approved_trades == second.approved_trades
    assert round(first.realized_pnl, 8) == round(second.realized_pnl, 8)
