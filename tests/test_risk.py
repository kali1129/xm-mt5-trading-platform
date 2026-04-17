from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from common.enums import GateState, RiskDisposition, SignalAction
from common.models import FeatureSnapshot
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


def test_risk_engine_hold_signal_never_approves(tmp_path) -> None:
    decision = build_engine(tmp_path).evaluate(
        signal=make_signal(SignalAction.HOLD),
        bar=make_bar(),
        account=make_account(),
        gate=make_gate(GateState.ALLOW),
        session_allowed=True,
        session_reason="ok",
        snapshot=make_snapshot(),
    )

    assert decision.approved is False
    assert decision.disposition == RiskDisposition.BLOCK
    assert decision.reason_codes == ["NO_ENTRY_SIGNAL"]


def test_risk_engine_approved_decision_respects_invariants(tmp_path) -> None:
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
    assert decision.symbol == "EURUSD"
    assert decision.timeframe == "M5"
    assert decision.units > 0
    assert decision.entry_price is not None and decision.entry_price > 0.0
    assert decision.stop_loss is not None and decision.stop_loss > 0.0
    assert decision.take_profit is not None and decision.take_profit > 0.0
    assert decision.stop_loss < decision.entry_price < decision.take_profit
    assert decision.lots is not None and decision.lots > 0.0
    assert 0.0 < decision.applied_risk_pct <= 0.005


def test_risk_engine_is_deterministic_for_identical_inputs(tmp_path) -> None:
    engine = build_engine(tmp_path)
    signal = make_signal(SignalAction.SELL, trace_id="deterministic-trace")
    bar = make_bar(close=1.0995)
    snapshot = make_snapshot()

    first = engine.evaluate(
        signal=signal,
        bar=bar,
        account=make_account(),
        gate=make_gate(GateState.ALLOW),
        session_allowed=True,
        session_reason="ok",
        snapshot=snapshot,
    )
    second = engine.evaluate(
        signal=signal,
        bar=bar,
        account=make_account(),
        gate=make_gate(GateState.ALLOW),
        session_allowed=True,
        session_reason="ok",
        snapshot=snapshot,
    )

    assert first.approved == second.approved
    assert first.units == second.units
    assert first.stop_loss == second.stop_loss
    assert first.take_profit == second.take_profit
    assert first.reason_codes == second.reason_codes


def test_risk_engine_reduce_risk_never_increases_applied_risk(tmp_path) -> None:
    engine = build_engine(tmp_path)
    base = engine.evaluate(
        signal=make_signal(SignalAction.BUY),
        bar=make_bar(),
        account=make_account(),
        gate=make_gate(GateState.ALLOW),
        session_allowed=True,
        session_reason="ok",
        snapshot=make_snapshot(),
    )
    reduced = engine.evaluate(
        signal=make_signal(SignalAction.BUY),
        bar=make_bar(),
        account=make_account(),
        gate=make_gate(GateState.REDUCE_SIZE),
        session_allowed=True,
        session_reason="ok",
        snapshot=make_snapshot(),
    )

    assert base.approved is True
    assert reduced.approved is True
    assert reduced.disposition == RiskDisposition.REDUCE_RISK
    assert reduced.applied_risk_pct <= base.applied_risk_pct
