from __future__ import annotations

from datetime import UTC, datetime, timedelta

from analysis.agent_consensus import OpportunityDirective
from analysis.market_universe_manager import MarketUniverseManager
from analysis.opportunity_ranker import OpportunityInput, OpportunityRanker
from analysis.symbol_rotation import RotationState, SymbolRotationPolicy
from settings.models import OpportunitySettings


def _opportunity_settings() -> OpportunitySettings:
    return OpportunitySettings(
        enabled=True,
        scan_interval_seconds=5,
        min_opportunity_score=0.55,
        min_signal_strength=0.00005,
        min_rotation_score_advantage=0.08,
        rotation_cooldown_seconds=300,
        max_secondary_watch_symbols=2,
        trend_weight=0.24,
        volatility_weight=0.12,
        session_weight=0.08,
        news_context_weight=0.18,
        risk_context_weight=0.16,
        execution_health_weight=0.14,
        spread_penalty_weight=0.18,
        context_weak_penalty=0.12,
        execution_health_penalty=0.18,
        reconciliation_penalty=0.12,
        open_position_focus_bias=0.05,
    )


def _input(
    symbol: str,
    *,
    signal_strength: float,
    spread_points: float,
    spread_reduce_threshold: float,
    spread_block_threshold: float,
    gate_state: str = "allow",
    risk_disposition: str = "allow",
    risk_approved: bool = True,
    signal_action: str = "buy",
    news_context_state: str = "POPULATED_HEALTHY",
    bridge_stale: bool = False,
    terminal_connected: bool | None = True,
    trade_allowed: bool | None = True,
    reconciliation_mismatch_count: int = 0,
    reconciliation_pending_count: int = 0,
    session_allowed: bool = True,
    symbol_allowed_today: bool = True,
    daily_stop_active: bool = False,
    open_positions_on_symbol: int = 0,
    recent_closed_trades: int = 0,
    recent_win_rate: float | None = None,
    recent_realized_pnl: float | None = None,
    entry_bar_is_new: bool = True,
) -> OpportunityInput:
    now = "2026-04-07T12:30:00+00:00"
    return OpportunityInput(
        symbol=symbol,
        timeframe="M5",
        signal_action=signal_action,
        signal_strength=signal_strength,
        gate_state=gate_state,
        gate_reason=gate_state.upper(),
        risk_disposition=risk_disposition,
        risk_approved=risk_approved,
        risk_reason_codes=(),
        spread_points=spread_points,
        spread_block_threshold=spread_block_threshold,
        spread_reduce_threshold=spread_reduce_threshold,
        session_allowed=session_allowed,
        session_reason="SESSION_ALLOWED" if session_allowed else "SESSION_BLOCKED",
        quote_age_seconds=0.0,
        terminal_connected=terminal_connected,
        trade_allowed=trade_allowed,
        bridge_stale=bridge_stale,
        reconciliation_mismatch_count=reconciliation_mismatch_count,
        reconciliation_pending_count=reconciliation_pending_count,
        daily_stop_active=daily_stop_active,
        symbol_allowed_today=symbol_allowed_today,
        open_positions_on_symbol=open_positions_on_symbol,
        recent_closed_trades=recent_closed_trades,
        recent_win_rate=recent_win_rate,
        recent_realized_pnl=recent_realized_pnl,
        news_context_state=news_context_state,
        source_state_counts={"POPULATED_HEALTHY": 2},
        bar_timestamp=now,
        state_timestamp=now,
        entry_bar_is_new=entry_bar_is_new,
    )


def test_market_universe_manager_respects_allowed_symbols_today() -> None:
    universe = MarketUniverseManager().build(
        configured_symbols=["BTCUSD", "XAUUSD", "EURUSD"],
        allowed_symbols_today=["XAUUSD", "EURUSD"],
    )

    assert universe.configured_universe == ("BTCUSD", "XAUUSD", "EURUSD")
    assert universe.active_watchlist == ("XAUUSD", "EURUSD")
    assert universe.disabled_symbols_today == ("BTCUSD",)


def test_opportunity_ranker_ranks_symbols_by_live_quality() -> None:
    ranker = OpportunityRanker(_opportunity_settings())
    rankings = ranker.rank(
        [
            _input(
                "BTCUSD",
                signal_strength=0.82,
                spread_points=5000,
                spread_reduce_threshold=4800,
                spread_block_threshold=6000,
                gate_state="reduce_size",
                risk_disposition="reduce_risk",
                recent_closed_trades=3,
                recent_win_rate=0.66,
                recent_realized_pnl=12.0,
            ),
            _input(
                "XAUUSD",
                signal_strength=0.88,
                spread_points=38,
                spread_reduce_threshold=50,
                spread_block_threshold=80,
                recent_closed_trades=4,
                recent_win_rate=0.75,
                recent_realized_pnl=18.0,
            ),
            _input(
                "EURUSD",
                signal_strength=0.22,
                spread_points=10,
                spread_reduce_threshold=15,
                spread_block_threshold=25,
                signal_action="hold",
                news_context_state="EMPTY_HEALTHY",
            ),
        ]
    )

    assert [item.symbol for item in rankings] == ["XAUUSD", "BTCUSD", "EURUSD"]
    assert rankings[0].directive == OpportunityDirective.ALLOW
    assert rankings[1].directive == OpportunityDirective.REDUCE_RISK
    assert rankings[2].directive == OpportunityDirective.HOLD_OFF


def test_opportunity_ranker_holds_off_when_all_symbols_are_poor() -> None:
    ranker = OpportunityRanker(_opportunity_settings())
    rankings = ranker.rank(
        [
            _input(
                "BTCUSD",
                signal_strength=0.1,
                spread_points=6100,
                spread_reduce_threshold=4800,
                spread_block_threshold=6000,
                gate_state="block_new_entries",
            ),
            _input(
                "XAUUSD",
                signal_strength=0.12,
                spread_points=81,
                spread_reduce_threshold=50,
                spread_block_threshold=80,
                gate_state="review_required",
                risk_approved=False,
                risk_disposition="block",
            ),
        ]
    )

    assert all(item.directive in {OpportunityDirective.BLOCK, OpportunityDirective.REVIEW, OpportunityDirective.HOLD_OFF} for item in rankings)
    assert all(item.entry_candidate is False for item in rankings)


def test_opportunity_ranker_penalizes_weak_context_and_execution_health() -> None:
    ranker = OpportunityRanker(_opportunity_settings())
    healthy = ranker.assess(
        _input(
            "EURUSD",
            signal_strength=0.7,
            spread_points=8,
            spread_reduce_threshold=15,
            spread_block_threshold=25,
            news_context_state="POPULATED_HEALTHY",
        )
    )
    weak = ranker.assess(
        _input(
            "EURUSD",
            signal_strength=0.7,
            spread_points=8,
            spread_reduce_threshold=15,
            spread_block_threshold=25,
            news_context_state="UNAVAILABLE",
            bridge_stale=True,
        )
    )

    assert healthy.opportunity_score > weak.opportunity_score
    assert weak.execution_feasibility == 0.0
    assert "WEAK_LIVE_CONTEXT" in weak.reason_codes
    assert "STALE_BRIDGE_MESSAGES" in weak.reason_codes


def test_symbol_rotation_policy_respects_hysteresis_and_cooldown() -> None:
    policy = SymbolRotationPolicy(_opportunity_settings())
    as_of = datetime(2026, 4, 7, 12, 40, tzinfo=UTC)
    rankings = OpportunityRanker(_opportunity_settings()).rank(
        [
            _input("XAUUSD", signal_strength=0.82, spread_points=40, spread_reduce_threshold=50, spread_block_threshold=80),
            _input("BTCUSD", signal_strength=0.78, spread_points=4200, spread_reduce_threshold=4800, spread_block_threshold=6000),
        ]
    )
    current_state = RotationState(
        primary_focus_symbol="BTCUSD",
        last_rotation_at=as_of - timedelta(seconds=60),
        last_rotation_reason="BTCUSD seguia liderando.",
    )

    selection = policy.select(rankings=rankings, current_state=current_state, as_of=as_of)

    assert selection.primary_focus_symbol == "BTCUSD"
    assert selection.changed is False
    assert selection.action == OpportunityDirective.SELECT_SYMBOL


def test_symbol_rotation_policy_rotates_when_advantage_is_meaningful() -> None:
    policy = SymbolRotationPolicy(_opportunity_settings())
    as_of = datetime(2026, 4, 7, 12, 50, tzinfo=UTC)
    rankings = OpportunityRanker(_opportunity_settings()).rank(
        [
            _input("XAUUSD", signal_strength=0.95, spread_points=32, spread_reduce_threshold=50, spread_block_threshold=80),
            _input("BTCUSD", signal_strength=0.55, spread_points=4700, spread_reduce_threshold=4800, spread_block_threshold=6000),
        ]
    )
    current_state = RotationState(
        primary_focus_symbol="BTCUSD",
        last_rotation_at=as_of - timedelta(minutes=12),
        last_rotation_reason="BTCUSD era el foco previo.",
    )

    selection = policy.select(rankings=rankings, current_state=current_state, as_of=as_of)

    assert selection.primary_focus_symbol == "XAUUSD"
    assert selection.changed is True
    assert selection.changed_from_symbol == "BTCUSD"
    assert selection.action == OpportunityDirective.ROTATE_SYMBOL
