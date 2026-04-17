"""Deterministic bounded multi-symbol opportunity ranking."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from analysis.agent_consensus import (
    OpportunityAssessment,
    OpportunityDirective,
    confidence_band_for_score,
)
from analysis.live_context_fusion import FusedOpportunityContext, LiveContextFrame, fuse_live_context
from common.enums import GateState, RiskDisposition
from settings.models import OpportunitySettings


@dataclass(frozen=True, slots=True)
class OpportunityInput:
    symbol: str
    timeframe: str
    signal_action: str
    signal_strength: float
    gate_state: str
    gate_reason: str
    risk_disposition: str
    risk_approved: bool
    risk_reason_codes: tuple[str, ...]
    spread_points: float
    spread_block_threshold: float
    spread_reduce_threshold: float
    session_allowed: bool
    session_reason: str
    quote_age_seconds: float | None
    terminal_connected: bool | None
    trade_allowed: bool | None
    bridge_stale: bool
    reconciliation_mismatch_count: int
    reconciliation_pending_count: int
    daily_stop_active: bool
    symbol_allowed_today: bool
    open_positions_on_symbol: int
    recent_closed_trades: int
    recent_win_rate: float | None
    recent_realized_pnl: float | None
    news_context_state: str
    source_state_counts: dict[str, int]
    bar_timestamp: str
    state_timestamp: str
    entry_bar_is_new: bool
    setup_score: float = 0.0
    consecutive_symbol_losses: int = 0


class OpportunityRanker:
    """Builds bounded opportunity assessments and returns ranked symbols."""

    def __init__(self, settings: OpportunitySettings) -> None:
        self.settings = settings

    def assess(self, item: OpportunityInput) -> OpportunityAssessment:
        fused = fuse_live_context(
            LiveContextFrame(
                symbol=item.symbol,
                timeframe=item.timeframe,
                signal_action=_signal_action(item.signal_action),
                signal_strength=item.signal_strength,
                spread_points=item.spread_points,
                spread_block_threshold=item.spread_block_threshold,
                spread_reduce_threshold=item.spread_reduce_threshold,
                gate_state=_gate_state(item.gate_state),
                gate_reason=item.gate_reason,
                risk_disposition=_risk_disposition(item.risk_disposition),
                risk_approved=item.risk_approved,
                risk_reason_codes=item.risk_reason_codes,
                session_allowed=item.session_allowed,
                session_reason=item.session_reason,
                quote_age_seconds=item.quote_age_seconds,
                terminal_connected=item.terminal_connected,
                trade_allowed=item.trade_allowed,
                bridge_stale=item.bridge_stale,
                reconciliation_mismatch_count=item.reconciliation_mismatch_count,
                reconciliation_pending_count=item.reconciliation_pending_count,
                daily_stop_active=item.daily_stop_active,
                symbol_allowed_today=item.symbol_allowed_today,
                open_positions_on_symbol=item.open_positions_on_symbol,
                recent_closed_trades=item.recent_closed_trades,
                recent_win_rate=item.recent_win_rate,
                recent_realized_pnl=item.recent_realized_pnl,
                news_context_state=item.news_context_state,
                source_state_counts=item.source_state_counts,
            )
        )
        score = self._score(item, fused)
        directive = self._directive(item=item, fused=fused, score=score)
        entry_candidate = fused.entry_candidate and score >= self.settings.min_opportunity_score
        return OpportunityAssessment(
            symbol=item.symbol,
            timeframe=item.timeframe,
            opportunity_score=score,
            confidence_band=confidence_band_for_score(score),
            directive=directive,
            signal_action=item.signal_action.upper(),
            signal_strength=item.signal_strength,
            spread_penalty=fused.spread_penalty,
            execution_feasibility=fused.execution_feasibility,
            news_context_quality=fused.news_context_quality,
            risk_context_quality=fused.risk_context_quality,
            session_quality=fused.session_quality,
            trend_quality=fused.trend_quality,
            volatility_quality=fused.volatility_quality,
            symbol_health=fused.symbol_health,
            recent_outcome_quality=fused.recent_outcome_quality,
            entry_bar_is_new=item.entry_bar_is_new,
            entry_candidate=entry_candidate,
            gate_state=item.gate_state,
            risk_disposition=item.risk_disposition,
            bar_timestamp=item.bar_timestamp,
            state_timestamp=item.state_timestamp,
            reason_codes=fused.reason_codes,
            operator_summary=fused.operator_summary,
            operator_action=fused.operator_action,
            technical_notes=fused.technical_notes,
        )

    def rank(self, items: Iterable[OpportunityInput]) -> list[OpportunityAssessment]:
        assessments = [self.assess(item) for item in items]
        return sorted(
            assessments,
            key=lambda item: (
                item.entry_candidate,
                item.opportunity_score,
                item.execution_feasibility,
                item.trend_quality,
            ),
            reverse=True,
        )

    def _score(self, item: OpportunityInput, fused: FusedOpportunityContext) -> float:
        weighted_quality = (
            (fused.trend_quality * self.settings.trend_weight)
            + (fused.volatility_quality * self.settings.volatility_weight)
            + (fused.session_quality * self.settings.session_weight)
            + (fused.news_context_quality * self.settings.news_context_weight)
            + (fused.risk_context_quality * self.settings.risk_context_weight)
            + (fused.execution_feasibility * self.settings.execution_health_weight)
            + (fused.symbol_health * 0.08)
            + (fused.recent_outcome_quality * 0.06)
        )
        penalty = fused.spread_penalty * self.settings.spread_penalty_weight
        if fused.news_context_quality < 0.5:
            penalty += self.settings.context_weak_penalty
        if fused.execution_feasibility < 0.6:
            penalty += self.settings.execution_health_penalty
        if item.reconciliation_mismatch_count > 0:
            penalty += self.settings.reconciliation_penalty
        if item.open_positions_on_symbol > 0:
            weighted_quality += self.settings.open_position_focus_bias
        if abs(float(item.signal_strength)) < float(self.settings.min_signal_strength):
            penalty += 0.40
        # Setup history: bad setups penalised, good setups get a small bonus
        setup = max(-0.20, min(0.10, float(item.setup_score)))
        if setup < 0:
            penalty += abs(setup)
        else:
            weighted_quality += setup
        return max(0.0, min(1.0, weighted_quality - penalty))

    def _directive(
        self,
        *,
        item: OpportunityInput,
        fused: FusedOpportunityContext,
        score: float,
    ) -> OpportunityDirective:
        if item.daily_stop_active or not item.symbol_allowed_today:
            return OpportunityDirective.HOLD_OFF
        if int(item.consecutive_symbol_losses) >= 4:
            return OpportunityDirective.HOLD_OFF  # symbol blocked by consecutive losses
        if abs(float(item.signal_strength)) < float(self.settings.min_signal_strength):
            return OpportunityDirective.HOLD_OFF
        if item.spread_points >= item.spread_block_threshold > 0:
            return OpportunityDirective.HOLD_OFF
        if item.gate_state == GateState.BLOCK_NEW_ENTRIES.value or item.risk_disposition == RiskDisposition.BLOCK.value:
            return OpportunityDirective.BLOCK
        if item.gate_state == GateState.REVIEW_REQUIRED.value:
            return OpportunityDirective.REVIEW
        if item.gate_state == GateState.REDUCE_SIZE.value or item.risk_disposition == RiskDisposition.REDUCE_RISK.value:
            return OpportunityDirective.REDUCE_RISK
        if not fused.entry_candidate or score < self.settings.min_opportunity_score:
            return OpportunityDirective.HOLD_OFF
        return OpportunityDirective.ALLOW


def _gate_state(value: str) -> GateState:
    return GateState(str(value).lower())


def _risk_disposition(value: str) -> RiskDisposition:
    return RiskDisposition(str(value).lower())


def _signal_action(value: str):
    from common.enums import SignalAction

    return SignalAction(str(value).lower())


__all__ = ["OpportunityInput", "OpportunityRanker"]
