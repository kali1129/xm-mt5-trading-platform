from __future__ import annotations

import json
from pathlib import Path

from backtest.engine import BacktestConfig, BacktestEngine
from backtest.report import BacktestReportWriter
from backtest.walk_forward import WalkForwardValidator
from decision.coordinator import build_coordinator
from market_data.feed import SyntheticMarketDataFeed
from settings.loader import load_settings
from settings.models import AppSettings


def _load_backtest_settings(tmp_path: Path, monkeypatch) -> tuple[Path, AppSettings]:
    repo_root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("BOT_AUDIT_DB_PATH", str(tmp_path / "audit.sqlite3"))
    monkeypatch.setenv("BOT_LOG_LEVEL", "INFO")
    monkeypatch.setenv("CODEX_MAINTENANCE_ENABLED", "false")
    monkeypatch.setenv("LOCAL_CONTROL_ENABLED", "false")
    settings = load_settings(mode="backtest", config_dir=repo_root / "config", env_file=repo_root / ".env")
    return repo_root, settings


def _generate_bars(settings: AppSettings, count: int) -> list[object]:
    feed = SyntheticMarketDataFeed(
        symbol=settings.broker.symbol,
        timeframe=settings.broker.timeframe,
        seed=settings.app.demo_seed,
    )
    return feed.generate(count)


def _close_coordinator(coordinator: object) -> None:
    audit_store = getattr(coordinator, "audit_store", None)
    close = getattr(audit_store, "close", None)
    if callable(close):
        close()


def test_backtest_engine_detailed_run_is_internally_consistent(tmp_path: Path, monkeypatch) -> None:
    _, settings = _load_backtest_settings(tmp_path, monkeypatch)
    coordinator = build_coordinator(settings)
    try:
        bars = _generate_bars(settings, 260)
        engine = BacktestEngine(
            coordinator,
            config=BacktestConfig(
                symbol=settings.broker.symbol,
                timeframe=settings.broker.timeframe,
                parameter_group_name="test-group",
            ),
        )
        result = engine.run_detailed(bars)
    finally:
        _close_coordinator(coordinator)

    assert result.summary.total_bars == len(bars)
    assert result.metrics.total_trades == len(result.trade_log)
    assert len(result.equity_curve) >= len(bars)
    assert round(result.summary.final_equity, 8) == round(result.equity_curve[-1].equity, 8)
    assert result.parameter_group["group_name"] == "test-group"
    assert result.start == bars[0].timestamp
    assert result.end == bars[-1].timestamp


def test_backtest_engine_can_be_reused_without_state_leak(tmp_path: Path, monkeypatch) -> None:
    _, settings = _load_backtest_settings(tmp_path, monkeypatch)
    coordinator = build_coordinator(settings)
    try:
        bars = _generate_bars(settings, 220)
        engine = BacktestEngine(coordinator)
        first = engine.run_detailed(bars)
        second = engine.run_detailed(bars)
    finally:
        _close_coordinator(coordinator)

    assert round(first.summary.final_equity, 8) == round(second.summary.final_equity, 8)
    assert first.metrics.total_trades == second.metrics.total_trades
    assert first.failure_reason_counts == second.failure_reason_counts


def test_backtest_report_writer_exports_json_html_and_csv(tmp_path: Path, monkeypatch) -> None:
    _, settings = _load_backtest_settings(tmp_path, monkeypatch)
    coordinator = build_coordinator(settings)
    try:
        bars = _generate_bars(settings, 240)
        result = BacktestEngine(coordinator).run_detailed(bars)
    finally:
        _close_coordinator(coordinator)

    result.metrics.profit_factor = float("inf")
    writer = BacktestReportWriter(tmp_path / "reports")
    outputs = writer.write(result)

    summary_payload = json.loads(outputs["summary_json"].read_text(encoding="utf-8"))
    assert outputs["summary_html"].exists()
    assert outputs["trade_log_csv"].exists()
    assert outputs["equity_curve_csv"].exists()
    assert summary_payload["metrics"]["profit_factor"] is None
    assert summary_payload["summary"]["total_bars"] == len(bars)


def test_walk_forward_returns_window_summaries(tmp_path: Path, monkeypatch) -> None:
    repo_root, settings = _load_backtest_settings(tmp_path, monkeypatch)
    bars = _generate_bars(settings, 360)

    def coordinator_factory() -> object:
        runtime_settings = load_settings(
            mode="backtest",
            config_dir=repo_root / "config",
            env_file=repo_root / ".env",
        )
        return build_coordinator(runtime_settings)

    validator = WalkForwardValidator(
        coordinator_factory=coordinator_factory,
        window_size=120,
        step_size=60,
        test_window_size=60,
    )
    result = validator.run_detailed(bars)

    assert result.windows > 0
    assert len(result.window_results) == result.windows
    assert len(result.summaries) == result.windows
    assert result.average_final_equity > 0.0
