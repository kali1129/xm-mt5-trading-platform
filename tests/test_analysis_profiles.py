from __future__ import annotations

import time
from datetime import UTC, datetime
from pathlib import Path

from analysis import (
    AnalysisChainConfig,
    AnalysisGate,
    AnalysisProfileContext,
    AnalysisProfileDefinition,
    AnalysisProfileExecutionStatus,
    AnalysisProfileResult,
    ProfileRegistry,
    ProfileRunner,
)
from common.enums import ImpactLevel
from decision.pretrade_gate import PreTradeGate
from settings.models import NewsSettings


def _settings() -> NewsSettings:
    return NewsSettings(
        enabled=True,
        stale_after_seconds=900,
        block_high_impact_minutes_before=30,
        block_high_impact_minutes_after=30,
        reduce_medium_impact=True,
    )


def _context() -> AnalysisProfileContext:
    return AnalysisProfileContext(
        symbol="EURUSD",
        timestamp=datetime(2026, 4, 5, 12, 0, tzinfo=UTC),
        timeframe="M5",
        context_age_seconds=15.0,
        collected_headlines=(),
        relevant_headlines=(),
        stale_headlines=(),
        active_events=(),
        market_data={
            "spread_points": 12,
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
    )


def test_profile_runner_chains_profiles_and_uses_strictest_gate() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    runner = ProfileRunner.from_yaml(repo_root / "config" / "analysis-profiles.yaml")
    context = AnalysisProfileContext(
        symbol="EURUSD",
        timestamp=datetime(2026, 4, 5, 12, 0, tzinfo=UTC),
        timeframe="M5",
        context_age_seconds=20.0,
        collected_headlines=(),
        relevant_headlines=(),
        stale_headlines=(),
        active_events=(
            {
                "event_id": "evt-001",
                "title": "US CPI",
                "impact_level": "medium",
                "source": "calendar_primary",
            },
        ),
        market_data={
            "spread_points": 14,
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
        },
        anomaly_signals=(),
        log_lines=(),
    )

    result = runner.run_chain(
        context=context,
        profile_names=("market_watch", "macro_window", "session_watch"),
        chain_name="test_chain",
    )

    assert result.decision_gate == AnalysisGate.REDUCE_RISK
    assert "EVENT_WINDOW_MEDIUM_IMPACT" in result.reason_codes
    assert len(result.profile_results) == 3


def test_profile_runner_uses_timeout_fallback_and_continues_chain() -> None:
    def slow_profile(context: AnalysisProfileContext, definition: AnalysisProfileDefinition) -> AnalysisProfileResult:
        del context, definition
        time.sleep(0.02)
        return AnalysisProfileResult(
            profile_name="slow_profile",
            decision_gate=AnalysisGate.ALLOW,
            impact_level=ImpactLevel.LOW,
            reasons=("SLOW_PROFILE_CLEAR",),
            summary="Slow profile completed.",
        )

    registry = ProfileRegistry(
        {
            "slow_profile": slow_profile,
            "session_watch": ProfileRegistry.default_evaluators()["session_watch"],
        }
    )
    runner = ProfileRunner(
        config=AnalysisChainConfig(
            enabled=True,
            default_chain=("slow_profile", "session_watch"),
            profiles={
                "slow_profile": AnalysisProfileDefinition(
                    name="slow_profile",
                    timeout_seconds=0.001,
                    timeout_gate=AnalysisGate.REVIEW,
                ),
                "session_watch": AnalysisProfileDefinition(
                    name="session_watch",
                    required_inputs=("operational_state",),
                ),
            },
            config_path="inline",
        ),
        registry=registry,
    )

    result = runner.run_default_chain(context=_context())

    assert result.decision_gate == AnalysisGate.REVIEW
    assert result.profile_results[0].execution_status == AnalysisProfileExecutionStatus.TIMEOUT_FALLBACK
    assert result.profile_results[1].execution_status == AnalysisProfileExecutionStatus.COMPLETED
    assert result.timed_out_profiles == 1


def test_pretrade_gate_loads_analysis_profiles_and_applies_local_context() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    gate = PreTradeGate.from_yaml(
        _settings(),
        config_path=repo_root / "config" / "news.yaml",
    )

    decision = gate.evaluate(
        as_of=datetime(2026, 4, 5, 12, 0, tzinfo=UTC),
        symbol="EURUSD",
        events=[],
        context_timestamp=datetime(2026, 4, 5, 11, 59, tzinfo=UTC),
        headlines=[],
        analysis_context={
            "timeframe": "M5",
            "market_data": {
                "spread_points": 120,
                "quote_age_seconds": 1,
                "terminal_connected": True,
                "trade_allowed": True,
            },
            "operational_state": {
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
            "anomaly_signals": [],
            "log_lines": [],
        },
    )

    assert decision.decision_gate == "BLOCK"
    assert "SPREAD_BLOCK_THRESHOLD_EXCEEDED" in decision.reasons
    assert decision.analysis_chain is not None
    assert decision.analysis_chain.decision_gate == AnalysisGate.BLOCK


def test_analysis_profiles_use_symbol_aware_spread_thresholds_when_runtime_supplies_them() -> None:
    registry = ProfileRegistry()
    definition = AnalysisProfileDefinition(name="spread_watch")
    context = AnalysisProfileContext(
        symbol="BTCUSD",
        timestamp=datetime(2026, 4, 5, 12, 0, tzinfo=UTC),
        timeframe="M5",
        market_data={
            "spread_points": 5000,
            "configured_block_spread_points": 6000,
            "configured_reduce_spread_points": 4800,
        },
    )

    result = registry.evaluate("spread_watch", context=context, definition=definition)

    assert result.decision_gate == AnalysisGate.REDUCE_RISK
    assert "SPREAD_REDUCE_THRESHOLD_EXCEEDED" in result.reasons
