from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from common.enums import OrderStatus, SignalAction
from common.models import MarketBar, TradeIntent
from market_data.feed import SyntheticMarketDataFeed
from paper.simulator import PaperBroker
from scripts.run_paper import run_paper_session
from settings.loader import load_settings


def _bar(
    *,
    timestamp: datetime,
    open_price: float,
    high: float,
    low: float,
    close: float,
    spread_points: int = 10,
) -> MarketBar:
    return MarketBar(
        symbol="EURUSD",
        timeframe="M5",
        timestamp=timestamp,
        open=open_price,
        high=high,
        low=low,
        close=close,
        volume=100.0,
        spread_points=spread_points,
    )


def test_paper_simulator_fills_and_closes_trade() -> None:
    simulator = PaperBroker(initial_balance=10_000.0)
    opened_at = datetime(2024, 1, 2, 10, 0, tzinfo=UTC)
    entry_bar = _bar(
        timestamp=opened_at,
        open_price=1.1000,
        high=1.1004,
        low=1.0997,
        close=1.1002,
    )
    exit_bar = _bar(
        timestamp=opened_at + timedelta(minutes=5),
        open_price=1.1003,
        high=1.1022,
        low=1.1001,
        close=1.1018,
    )

    simulator.connect()
    simulator.on_bar(entry_bar)
    report = simulator.place_order(
        TradeIntent(
            decision_id="decision-001",
            symbol="EURUSD",
            timeframe="M5",
            action=SignalAction.BUY,
            units=1000,
            entry_price=1.1002,
            stop_loss=1.0990,
            take_profit=1.1015,
            comment="TEST:decision",
            trace_id="trace-001",
            timestamp=opened_at,
            lots=0.01,
            risk_pct=0.005,
        )
    )

    assert report.status == OrderStatus.SIMULATED
    assert len(simulator.position_states()) == 1

    simulator.on_bar(exit_bar)
    result = simulator.snapshot_result()

    assert result.summary.total_trades == 1
    assert result.summary.open_positions == 0
    assert len(result.trade_ledger) == 1
    assert result.trade_ledger[0].exit_reason == "TAKE_PROFIT"
    assert result.trade_ledger[0].net_pnl > 0.0


def test_paper_session_records_blocked_trades(tmp_path: Path, monkeypatch) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("BOT_AUDIT_DB_PATH", str(tmp_path / "paper_audit.sqlite3"))
    monkeypatch.setenv("BOT_LOG_LEVEL", "INFO")
    monkeypatch.setenv("CODEX_MAINTENANCE_ENABLED", "false")
    monkeypatch.setenv("LOCAL_CONTROL_ENABLED", "false")

    settings = load_settings(mode="paper", config_dir=repo_root / "config", env_file=repo_root / ".env")
    settings.broker.symbol = "EURUSD"
    settings.broker.timeframe = "M5"
    settings.risk.max_spread_points_by_symbol = {"default": 0.0, "EURUSD": 0.0}

    bars = SyntheticMarketDataFeed(
        symbol="EURUSD",
        timeframe="M5",
        seed=settings.app.demo_seed,
    ).generate(120)
    simulator = PaperBroker(initial_balance=10_000.0)

    result = run_paper_session(
        settings=settings,
        bars_by_symbol={"EURUSD": bars},
        simulator=simulator,
    )

    assert result.summary.blocked_trades > 0
    assert result.strategy_rationale_log
    assert result.summary.total_trades == 0
    assert any(entry.stage == "risk" for entry in result.blocked_trades)
