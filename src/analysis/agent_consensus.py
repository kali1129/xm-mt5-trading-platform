"""Shared bounded opportunity-ranking models."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class OpportunityConfidenceBand(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class OpportunityDirective(StrEnum):
    ALLOW = "ALLOW"
    BLOCK = "BLOCK"
    REDUCE_RISK = "REDUCE_RISK"
    REVIEW = "REVIEW"
    SELECT_SYMBOL = "SELECT_SYMBOL"
    ROTATE_SYMBOL = "ROTATE_SYMBOL"
    CANCEL_ENTRY = "CANCEL_ENTRY"
    HOLD_OFF = "HOLD_OFF"


@dataclass(frozen=True, slots=True)
class OpportunityAssessment:
    """One bounded opportunity assessment for a single symbol."""

    symbol: str
    timeframe: str
    opportunity_score: float
    confidence_band: OpportunityConfidenceBand
    directive: OpportunityDirective
    signal_action: str
    signal_strength: float
    spread_penalty: float
    execution_feasibility: float
    news_context_quality: float
    risk_context_quality: float
    session_quality: float
    trend_quality: float
    volatility_quality: float
    symbol_health: float
    recent_outcome_quality: float
    entry_bar_is_new: bool
    entry_candidate: bool
    gate_state: str
    risk_disposition: str
    bar_timestamp: str
    state_timestamp: str
    reason_codes: tuple[str, ...] = ()
    operator_summary: str = ""
    operator_action: str = ""
    technical_notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "opportunity_score": round(float(self.opportunity_score), 4),
            "confidence_band": self.confidence_band.value,
            "directive": self.directive.value,
            "signal_action": self.signal_action,
            "signal_strength": round(float(self.signal_strength), 6),
            "spread_penalty": round(float(self.spread_penalty), 4),
            "execution_feasibility": round(float(self.execution_feasibility), 4),
            "news_context_quality": round(float(self.news_context_quality), 4),
            "risk_context_quality": round(float(self.risk_context_quality), 4),
            "session_quality": round(float(self.session_quality), 4),
            "trend_quality": round(float(self.trend_quality), 4),
            "volatility_quality": round(float(self.volatility_quality), 4),
            "symbol_health": round(float(self.symbol_health), 4),
            "recent_outcome_quality": round(float(self.recent_outcome_quality), 4),
            "entry_bar_is_new": bool(self.entry_bar_is_new),
            "entry_candidate": bool(self.entry_candidate),
            "gate_state": self.gate_state,
            "risk_disposition": self.risk_disposition,
            "bar_timestamp": self.bar_timestamp,
            "state_timestamp": self.state_timestamp,
            "reason_codes": list(self.reason_codes),
            "operator_summary": self.operator_summary,
            "operator_action": self.operator_action,
            "technical_notes": list(self.technical_notes),
        }


@dataclass(frozen=True, slots=True)
class OpportunitySelection:
    """Current bounded market-selection decision."""

    primary_focus_symbol: str | None
    secondary_watch_symbols: tuple[str, ...]
    action: OpportunityDirective
    reason: str
    limiting_summary: str
    changed: bool
    selected_score: float | None = None
    changed_from_symbol: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "primary_focus_symbol": self.primary_focus_symbol,
            "secondary_watch_symbols": list(self.secondary_watch_symbols),
            "action": self.action.value,
            "reason": self.reason,
            "limiting_summary": self.limiting_summary,
            "changed": bool(self.changed),
            "selected_score": None if self.selected_score is None else round(float(self.selected_score), 4),
            "changed_from_symbol": self.changed_from_symbol,
        }


@dataclass(frozen=True, slots=True)
class OpportunityRankingSnapshot:
    """Snapshot persisted for operator views and safe rotation decisions."""

    generated_at: str
    runtime_mode: str
    configured_universe: tuple[str, ...]
    active_watchlist: tuple[str, ...]
    disabled_symbols_today: tuple[str, ...]
    selection: OpportunitySelection
    rankings: tuple[OpportunityAssessment, ...]
    current_context_summary: str
    current_execution_summary: str
    no_trade: bool = False
    last_rotation_reason: str | None = None
    last_rotation_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "runtime_mode": self.runtime_mode,
            "configured_universe": list(self.configured_universe),
            "active_watchlist": list(self.active_watchlist),
            "disabled_symbols_today": list(self.disabled_symbols_today),
            "selection": self.selection.to_dict(),
            "rankings": [item.to_dict() for item in self.rankings],
            "current_context_summary": self.current_context_summary,
            "current_execution_summary": self.current_execution_summary,
            "no_trade": bool(self.no_trade),
            "last_rotation_reason": self.last_rotation_reason,
            "last_rotation_at": self.last_rotation_at,
        }


def confidence_band_for_score(score: float) -> OpportunityConfidenceBand:
    if score >= 0.75:
        return OpportunityConfidenceBand.HIGH
    if score >= 0.5:
        return OpportunityConfidenceBand.MEDIUM
    return OpportunityConfidenceBand.LOW


__all__ = [
    "OpportunityAssessment",
    "OpportunityConfidenceBand",
    "OpportunityDirective",
    "OpportunityRankingSnapshot",
    "OpportunitySelection",
    "confidence_band_for_score",
]
