from __future__ import annotations

from pathlib import Path

from backtest.engine import BacktestEngine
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


def test_backtest_sanity_metrics_match_trade_log(tmp_path, monkeypatch) -> None:
    _, settings = _load_backtest_settings(tmp_path, monkeypatch)
    coordinator = build_coordinator(settings)
    try:
        bars = _generate_bars(settings, 260)
        result = BacktestEngine(coordinator).run_detailed(bars)
    finally:
        _close_coordinator(coordinator)

    assert result.summary.total_bars == len(bars)
    assert result.metrics.total_trades == len(result.trade_log)
    assert result.summary.closed_trades == len(result.trade_log)
    assert result.metrics.maximum_drawdown_pct >= 0.0
    assert result.metrics.max_consecutive_losses >= 0


def test_backtest_empty_input_returns_zero_trade_summary(tmp_path, monkeypatch) -> None:
    _, settings = _load_backtest_settings(tmp_path, monkeypatch)
    coordinator = build_coordinator(settings)
    try:
        result = BacktestEngine(coordinator).run_detailed([])
    finally:
        _close_coordinator(coordinator)

    assert result.summary.total_bars == 0
    assert result.metrics.total_trades == 0
    assert result.trade_log == []
    assert result.failure_reason_counts == {}
