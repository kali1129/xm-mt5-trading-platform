from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from common.enums import GateState, RiskDisposition, SignalAction
from common.models import FeatureSnapshot, Signal
from monitoring.performance_tracker import DailyPnLStatus
from risk.engine import RiskEngine
from settings.models import RiskSettings
from tests.factories import make_account, make_bar, make_gate, make_signal


def build_settings(tmp_path: Path, **overrides: object) -> RiskSettings:
    payload: dict[str, object] = {
        "max_risk_per_trade_pct": 0.005,
        "max_daily_loss_pct": 0.02,
        "max_drawdown_pct": 0.08,
        "default_daily_profit_target_usd": 25.0,
        "default_daily_loss_limit_usd": 25.0,
        "strategy_capital_usd": None,
        "allowed_symbols": ["EURUSD", "XAUUSD", "BTCUSD"],
        "max_open_positions": 1,
        "stop_loss_pct": 0.002,
        "default_stop_loss_atr_multiple": 1.5,
        "reward_to_risk": 1.5,
        "max_position_units": 100000,
        "min_position_units": 1000,
        "cooldown_after_loss_minutes": 30,
        "max_consecutive_losses": 3,
        "reduced_risk_mode": False,
        "reduced_risk_factor": 0.5,
        "kill_switch_enabled": True,
        "kill_switch_file": tmp_path / "kill_switch.flag",
        "daily_pnl_state_file": tmp_path / "daily_pnl_state.json",
        "daily_stop_close_only_mode": True,
        "max_symbol_exposure_units": {"default": 100000, "EURUSD": 100000, "XAUUSD": 500},
        "max_spread_points_by_symbol": {"default": 35.0, "EURUSD": 25.0, "XAUUSD": 80.0},
        "allowed_sessions_by_symbol": {
            "default": ["LONDON", "NEW_YORK"],
            "XAUUSD": ["LONDON", "NEW_YORK", "US_CLOSE"],
        },
        "contract_size_by_symbol": {"default": 100000, "XAUUSD": 100},
        "min_lot_by_symbol": {"default": 0.01, "XAUUSD": 0.01},
        "max_lot_by_symbol": {"default": 1.0, "XAUUSD": 2.0},
        "lot_step_by_symbol": {"default": 0.01, "XAUUSD": 0.01},
        "min_stop_distance_price_by_symbol": {"default": 0.0005, "XAUUSD": 2.0},
        "max_stop_distance_price_by_symbol": {"default": 0.01, "XAUUSD": 30.0},
    }
    payload.update(overrides)
    return RiskSettings(**payload)


def build_engine(tmp_path: Path, **overrides: object) -> RiskEngine:
    return RiskEngine(build_settings(tmp_path, **overrides))


def make_snapshot(symbol: str = "EURUSD", atr: float = 0.0008) -> FeatureSnapshot:
    return FeatureSnapshot(
        symbol=symbol,
        timestamp=datetime(2024, 1, 2, 10, 0, tzinfo=UTC),
        values={"atr": atr},
        is_fresh=True,
        labels={"session": "LONDON"},
    )


def test_risk_engine_allows_bounded_trade(tmp_path: Path) -> None:
    decision = build_engine(tmp_path).evaluate(
        signal=make_signal(SignalAction.BUY),
        bar=make_bar(),
        account=make_account(),
        gate=make_gate(GateState.ALLOW),
        session_allowed=True,
        session_reason="ok",
        snapshot=make_snapshot(),
    )

    assert decision.approved is True
    assert decision.disposition == RiskDisposition.ALLOW
    assert decision.units >= 1000
    assert decision.lots is not None
    assert decision.stop_loss is not None
    assert decision.take_profit is not None
    assert "POSITION_SIZE_OK" in decision.reason_codes


def test_risk_engine_blocks_on_news_gate(tmp_path: Path) -> None:
    decision = build_engine(tmp_path).evaluate(
        signal=make_signal(SignalAction.BUY),
        bar=make_bar(),
        account=make_account(),
        gate=make_gate(GateState.BLOCK_NEW_ENTRIES),
        session_allowed=True,
        session_reason="ok",
        snapshot=make_snapshot(),
    )

    assert decision.approved is False
    assert decision.reason_codes == ["NEWS_GATE_BLOCKED"]


def test_risk_engine_reduces_risk_when_gate_requests_smaller_size(tmp_path: Path) -> None:
    decision = build_engine(tmp_path).evaluate(
        signal=make_signal(SignalAction.BUY),
        bar=make_bar(),
        account=make_account(),
        gate=make_gate(GateState.REDUCE_SIZE),
        session_allowed=True,
        session_reason="ok",
        snapshot=make_snapshot(),
    )

    assert decision.approved is True
    assert decision.disposition == RiskDisposition.REDUCE_RISK
    assert decision.applied_risk_pct < 0.005
    assert "NEWS_GATE_REDUCED" in decision.reason_codes


def test_risk_engine_blocks_on_daily_loss_limit(tmp_path: Path) -> None:
    decision = build_engine(tmp_path).evaluate(
        signal=make_signal(SignalAction.BUY),
        bar=make_bar(),
        account=make_account(equity=9700.0),
        gate=make_gate(GateState.ALLOW),
        session_allowed=True,
        session_reason="ok",
        snapshot=make_snapshot(),
    )

    assert decision.approved is False
    assert "MAX_DAILY_LOSS_REACHED" in decision.reason_codes


def test_risk_engine_blocks_when_daily_profit_target_was_already_reached(tmp_path: Path) -> None:
    decision = build_engine(tmp_path).evaluate(
        signal=make_signal(SignalAction.BUY),
        bar=make_bar(),
        account=make_account(),
        gate=make_gate(GateState.ALLOW),
        session_allowed=True,
        session_reason="ok",
        snapshot=make_snapshot(),
        daily_pnl_status=DailyPnLStatus(
            trading_day="2026-04-06",
            timezone="UTC",
            daily_profit_target_usd=25.0,
            daily_loss_limit_usd=25.0,
            today_pnl_realized_usd=25.0,
            daily_trading_enabled=True,
            allowed_symbols_today=("EURUSD",),
            configured_symbols=("EURUSD", "XAUUSD"),
            trading_stopped_for_day=True,
            stop_reason_code="DAILY_PROFIT_TARGET_REACHED",
            stop_triggered_at=datetime(2026, 4, 6, 12, 0, tzinfo=UTC),
            last_reset_at=datetime(2026, 4, 6, 0, 0, tzinfo=UTC),
            last_updated_at=datetime(2026, 4, 6, 12, 0, tzinfo=UTC),
            close_only_mode=True,
        ),
    )

    assert decision.approved is False
    assert decision.reason_codes == ["DAILY_PROFIT_TARGET_REACHED"]


def test_risk_engine_blocks_when_trading_is_disabled_for_today(tmp_path: Path) -> None:
    decision = build_engine(tmp_path).evaluate(
        signal=make_signal(SignalAction.BUY),
        bar=make_bar(),
        account=make_account(),
        gate=make_gate(GateState.ALLOW),
        session_allowed=True,
        session_reason="ok",
        snapshot=make_snapshot(),
        daily_pnl_status=DailyPnLStatus(
            trading_day="2026-04-06",
            timezone="UTC",
            daily_profit_target_usd=25.0,
            daily_loss_limit_usd=25.0,
            today_pnl_realized_usd=5.0,
            daily_trading_enabled=False,
            allowed_symbols_today=("EURUSD",),
            configured_symbols=("EURUSD", "XAUUSD"),
            trading_stopped_for_day=False,
            stop_reason_code=None,
            stop_triggered_at=None,
            last_reset_at=datetime(2026, 4, 6, 0, 0, tzinfo=UTC),
            last_updated_at=datetime(2026, 4, 6, 12, 0, tzinfo=UTC),
            close_only_mode=True,
        ),
    )

    assert decision.approved is False
    assert decision.reason_codes == ["DAILY_TRADING_DISABLED"]


def test_risk_engine_blocks_when_symbol_is_not_allowed_today(tmp_path: Path) -> None:
    bar = make_bar()
    bar.symbol = "EURUSD"
    decision = build_engine(tmp_path).evaluate(
        signal=make_signal(SignalAction.BUY),
        bar=bar,
        account=make_account(),
        gate=make_gate(GateState.ALLOW),
        session_allowed=True,
        session_reason="ok",
        snapshot=make_snapshot(symbol="EURUSD"),
        daily_pnl_status=DailyPnLStatus(
            trading_day="2026-04-06",
            timezone="UTC",
            daily_profit_target_usd=25.0,
            daily_loss_limit_usd=25.0,
            today_pnl_realized_usd=5.0,
            daily_trading_enabled=True,
            allowed_symbols_today=("BTCUSD",),
            configured_symbols=("EURUSD", "BTCUSD"),
            trading_stopped_for_day=False,
            stop_reason_code=None,
            stop_triggered_at=None,
            last_reset_at=datetime(2026, 4, 6, 0, 0, tzinfo=UTC),
            last_updated_at=datetime(2026, 4, 6, 12, 0, tzinfo=UTC),
            close_only_mode=True,
        ),
    )

    assert decision.approved is False
    assert decision.reason_codes == ["SYMBOL_NOT_ALLOWED_TODAY"]


def test_risk_engine_blocks_on_drawdown_limit(tmp_path: Path) -> None:
    decision = build_engine(tmp_path, max_drawdown_pct=0.05).evaluate(
        signal=make_signal(SignalAction.BUY),
        bar=make_bar(),
        account=make_account(equity=10000.0, peak_equity=11000.0),
        gate=make_gate(GateState.ALLOW),
        session_allowed=True,
        session_reason="ok",
        snapshot=make_snapshot(),
    )

    assert decision.approved is False
    assert "MAX_DRAWDOWN_REACHED" in decision.reason_codes


def test_risk_engine_blocks_on_max_open_positions(tmp_path: Path) -> None:
    decision = build_engine(tmp_path).evaluate(
        signal=make_signal(SignalAction.BUY),
        bar=make_bar(),
        account=make_account(open_positions=1),
        gate=make_gate(GateState.ALLOW),
        session_allowed=True,
        session_reason="ok",
        snapshot=make_snapshot(),
    )

    assert decision.approved is False
    assert "MAX_OPEN_POSITIONS_REACHED" in decision.reason_codes


def test_risk_engine_blocks_on_symbol_exposure(tmp_path: Path) -> None:
    decision = build_engine(tmp_path).evaluate(
        signal=make_signal(SignalAction.BUY),
        bar=make_bar(),
        account=make_account(symbol_exposure_units={"EURUSD": 100000}),
        gate=make_gate(GateState.ALLOW),
        session_allowed=True,
        session_reason="ok",
        snapshot=make_snapshot(),
    )

    assert decision.approved is False
    assert "MAX_SYMBOL_EXPOSURE_REACHED" in decision.reason_codes


def test_risk_engine_blocks_on_spread_threshold(tmp_path: Path) -> None:
    decision = build_engine(tmp_path).evaluate(
        signal=make_signal(SignalAction.BUY),
        bar=make_bar(spread_points=40),
        account=make_account(),
        gate=make_gate(GateState.ALLOW),
        session_allowed=True,
        session_reason="ok",
        snapshot=make_snapshot(),
    )

    assert decision.approved is False
    assert "SPREAD_LIMIT_EXCEEDED" in decision.reason_codes


def test_risk_engine_blocks_on_internal_session_restriction(tmp_path: Path) -> None:
    asia_bar = make_bar()
    asia_bar.timestamp = datetime(2024, 1, 2, 2, 0, tzinfo=UTC)

    decision = build_engine(tmp_path).evaluate(
        signal=make_signal(SignalAction.BUY),
        bar=asia_bar,
        account=make_account(),
        gate=make_gate(GateState.ALLOW),
        session_allowed=True,
        session_reason="ok",
        snapshot=make_snapshot(),
    )

    assert decision.approved is False
    assert "SESSION_NOT_ALLOWED" in decision.reason_codes


def test_risk_engine_blocks_on_loss_cooldown(tmp_path: Path) -> None:
    decision = build_engine(tmp_path).evaluate(
        signal=make_signal(SignalAction.BUY),
        bar=make_bar(),
        account=make_account(last_loss_at=datetime(2024, 1, 2, 9, 45, tzinfo=UTC)),
        gate=make_gate(GateState.ALLOW),
        session_allowed=True,
        session_reason="ok",
        snapshot=make_snapshot(),
    )

    assert decision.approved is False
    assert "LOSS_COOLDOWN_ACTIVE" in decision.reason_codes


def test_risk_engine_blocks_on_consecutive_losses(tmp_path: Path) -> None:
    decision = build_engine(tmp_path).evaluate(
        signal=make_signal(SignalAction.BUY),
        bar=make_bar(),
        account=make_account(consecutive_losses=3),
        gate=make_gate(GateState.ALLOW),
        session_allowed=True,
        session_reason="ok",
        snapshot=make_snapshot(),
    )

    assert decision.approved is False
    assert "MAX_CONSECUTIVE_LOSSES_REACHED" in decision.reason_codes


def test_risk_engine_blocks_when_kill_switch_is_engaged(tmp_path: Path) -> None:
    flag_file = tmp_path / "kill_switch.flag"
    flag_file.write_text("manual emergency stop", encoding="utf-8")

    decision = build_engine(tmp_path).evaluate(
        signal=make_signal(SignalAction.BUY),
        bar=make_bar(),
        account=make_account(),
        gate=make_gate(GateState.ALLOW),
        session_allowed=True,
        session_reason="ok",
        snapshot=make_snapshot(),
    )

    assert decision.approved is False
    assert decision.reason_codes == ["KILL_SWITCH_ENGAGED"]


def test_risk_engine_validates_supplied_stop_levels(tmp_path: Path) -> None:
    invalid_signal = Signal(
        action=SignalAction.BUY,
        strength=1.0,
        reason="manual test",
        trace_id="trace-stop",
        stop_loss=1.1010,
        take_profit=1.1020,
    )

    decision = build_engine(tmp_path).evaluate(
        signal=invalid_signal,
        bar=make_bar(close=1.1000),
        account=make_account(),
        gate=make_gate(GateState.ALLOW),
        session_allowed=True,
        session_reason="ok",
        snapshot=make_snapshot(),
    )

    assert decision.approved is False
    assert "INVALID_LONG_STOP" in decision.reason_codes


def test_risk_engine_supports_xauusd_symbol_profile(tmp_path: Path) -> None:
    xau_bar = make_bar(close=2300.0, spread_points=50)
    xau_bar.symbol = "XAUUSD"
    xau_bar.timeframe = "M15"
    xau_bar.open = 2298.0
    xau_bar.high = 2304.0
    xau_bar.low = 2296.0

    decision = build_engine(
        tmp_path,
        min_position_units=1,
        max_position_units=500,
        max_risk_per_trade_pct=0.003,
    ).evaluate(
        signal=make_signal(SignalAction.BUY),
        bar=xau_bar,
        account=make_account(),
        gate=make_gate(GateState.ALLOW),
        session_allowed=True,
        session_reason="ok",
        snapshot=make_snapshot(symbol="XAUUSD", atr=3.0),
    )

    assert decision.approved is True
    assert decision.lots is not None
    assert 0.01 <= decision.lots <= 2.0
    assert decision.units > 0


def test_risk_engine_supports_fractional_contract_crypto_profiles(tmp_path: Path) -> None:
    btc_bar = make_bar(close=67000.0, spread_points=5000)
    btc_bar.symbol = "BTCUSD"
    btc_bar.timeframe = "M5"
    btc_bar.open = 66950.0
    btc_bar.high = 67120.0
    btc_bar.low = 66840.0
    btc_bar.timestamp = datetime(2024, 1, 6, 8, 0, tzinfo=UTC)

    decision = build_engine(
        tmp_path,
        min_position_units=1,
        max_position_units=1,
        max_risk_per_trade_pct=0.0025,
        max_symbol_exposure_units={"default": 100000, "BTCUSD": 1},
        max_spread_points_by_symbol={"default": 35.0, "BTCUSD": 6000.0},
        allowed_sessions_by_symbol={
            "default": ["LONDON", "NEW_YORK"],
            "BTCUSD": ["ASIA", "LONDON", "NEW_YORK", "US_CLOSE", "OFF_HOURS", "WEEKEND"],
        },
        contract_size_by_symbol={"default": 100000, "BTCUSD": 1},
        min_lot_by_symbol={"default": 0.01, "BTCUSD": 0.01},
        max_lot_by_symbol={"default": 1.0, "BTCUSD": 1.0},
        lot_step_by_symbol={"default": 0.01, "BTCUSD": 0.01},
        min_stop_distance_price_by_symbol={"default": 0.0005, "BTCUSD": 20.0},
        max_stop_distance_price_by_symbol={"default": 0.01, "BTCUSD": 3000.0},
    ).evaluate(
        signal=make_signal(SignalAction.BUY),
        bar=btc_bar,
        account=make_account(),
        gate=make_gate(GateState.ALLOW),
        session_allowed=True,
        session_reason="ok",
        snapshot=make_snapshot(symbol="BTCUSD", atr=180.0),
    )

    assert decision.approved is True
    assert decision.lots is not None
    assert 0.01 <= decision.lots <= 1.0
    assert decision.units == 1


# ── Conviction filter tests ────────────────────────────────────────────────────

def test_risk_engine_blocks_weak_signal_below_conviction_threshold(tmp_path: Path) -> None:
    """Signal with strength 0.05 < min_signal_conviction 0.10 → SIGNAL_CONVICTION_TOO_LOW."""
    decision = build_engine(tmp_path, min_signal_conviction=0.10).evaluate(
        signal=make_signal(SignalAction.BUY, strength=0.05),
        bar=make_bar(),
        account=make_account(),
        gate=make_gate(GateState.ALLOW),
        session_allowed=True,
        session_reason="ok",
        snapshot=make_snapshot(),
    )

    assert decision.approved is False
    assert "SIGNAL_CONVICTION_TOO_LOW" in decision.reason_codes


def test_risk_engine_allows_signal_at_conviction_threshold(tmp_path: Path) -> None:
    """Signal with strength exactly equal to min_signal_conviction → approved."""
    decision = build_engine(tmp_path, min_signal_conviction=0.10).evaluate(
        signal=make_signal(SignalAction.BUY, strength=0.10),
        bar=make_bar(),
        account=make_account(),
        gate=make_gate(GateState.ALLOW),
        session_allowed=True,
        session_reason="ok",
        snapshot=make_snapshot(),
    )

    assert decision.approved is True
    assert "SIGNAL_CONVICTION_TOO_LOW" not in decision.reason_codes


def test_risk_engine_bypasses_conviction_when_threshold_is_zero(tmp_path: Path) -> None:
    """min_signal_conviction=0.0 disables the filter entirely — even strength=0.01 passes."""
    decision = build_engine(tmp_path, min_signal_conviction=0.0).evaluate(
        signal=make_signal(SignalAction.BUY, strength=0.01),
        bar=make_bar(),
        account=make_account(),
        gate=make_gate(GateState.ALLOW),
        session_allowed=True,
        session_reason="ok",
        snapshot=make_snapshot(),
    )

    assert "SIGNAL_CONVICTION_TOO_LOW" not in decision.reason_codes


def test_risk_engine_conviction_block_recorded_in_audit_payload(tmp_path: Path) -> None:
    """Audit payload includes signal_strength and min_conviction when blocked."""
    audited: list[dict] = []

    def hook(event_type: str, trace_id: str, payload: dict) -> None:
        audited.append({"event_type": event_type, "payload": payload})

    engine = RiskEngine(build_settings(tmp_path, min_signal_conviction=0.15), audit_hook=hook)
    engine.evaluate(
        signal=make_signal(SignalAction.BUY, strength=0.08),
        bar=make_bar(),
        account=make_account(),
        gate=make_gate(GateState.ALLOW),
        session_allowed=True,
        session_reason="ok",
        snapshot=make_snapshot(),
    )

    assert len(audited) == 1
    p = audited[0]["payload"]
    assert p["signal_strength"] == pytest.approx(0.08)
    assert p["min_conviction"] == pytest.approx(0.15)
