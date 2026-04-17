"""Deterministic fallback modes for degraded LLM and runtime operation."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum


class FallbackMode(StrEnum):
    """Allowed degraded-operation modes for Codex and runtime failures."""

    QUANT_ONLY = "QUANT_ONLY"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    NO_NEW_TRADES = "NO_NEW_TRADES"
    MANAGE_OPEN_POSITIONS_ONLY = "MANAGE_OPEN_POSITIONS_ONLY"
    QUEUE_CONTEXT_ANALYSIS = "QUEUE_CONTEXT_ANALYSIS"
    PAUSE_SERVICE = "PAUSE_SERVICE"


@dataclass(frozen=True, slots=True)
class FallbackBehavior:
    """Explicit operational behavior associated with one fallback mode."""

    mode: FallbackMode
    escalation_rank: int
    allow_new_trades: bool
    allow_manage_open_positions: bool
    manage_open_positions_only: bool
    queue_context_analysis: bool
    review_required: bool
    pause_service: bool
    description: str

    def to_dict(self) -> dict[str, object]:
        return {
            "mode": self.mode.value,
            "escalation_rank": self.escalation_rank,
            "allow_new_trades": self.allow_new_trades,
            "allow_manage_open_positions": self.allow_manage_open_positions,
            "manage_open_positions_only": self.manage_open_positions_only,
            "queue_context_analysis": self.queue_context_analysis,
            "review_required": self.review_required,
            "pause_service": self.pause_service,
            "description": self.description,
        }


_FALLBACK_BEHAVIORS: dict[FallbackMode, FallbackBehavior] = {
    FallbackMode.QUANT_ONLY: FallbackBehavior(
        mode=FallbackMode.QUANT_ONLY,
        escalation_rank=0,
        allow_new_trades=True,
        allow_manage_open_positions=True,
        manage_open_positions_only=False,
        queue_context_analysis=False,
        review_required=False,
        pause_service=False,
        description="Continue using deterministic quantitative rules only; ignore LLM context.",
    ),
    FallbackMode.QUEUE_CONTEXT_ANALYSIS: FallbackBehavior(
        mode=FallbackMode.QUEUE_CONTEXT_ANALYSIS,
        escalation_rank=1,
        allow_new_trades=False,
        allow_manage_open_positions=True,
        manage_open_positions_only=False,
        queue_context_analysis=True,
        review_required=False,
        pause_service=False,
        description="Queue the context request for later analysis and block fresh entries meanwhile.",
    ),
    FallbackMode.REVIEW_REQUIRED: FallbackBehavior(
        mode=FallbackMode.REVIEW_REQUIRED,
        escalation_rank=2,
        allow_new_trades=False,
        allow_manage_open_positions=True,
        manage_open_positions_only=False,
        queue_context_analysis=False,
        review_required=True,
        pause_service=False,
        description="Block new trades until human review clears degraded operation.",
    ),
    FallbackMode.NO_NEW_TRADES: FallbackBehavior(
        mode=FallbackMode.NO_NEW_TRADES,
        escalation_rank=3,
        allow_new_trades=False,
        allow_manage_open_positions=True,
        manage_open_positions_only=False,
        queue_context_analysis=False,
        review_required=False,
        pause_service=False,
        description="Disallow new trades while continuing bounded monitoring and position defense.",
    ),
    FallbackMode.MANAGE_OPEN_POSITIONS_ONLY: FallbackBehavior(
        mode=FallbackMode.MANAGE_OPEN_POSITIONS_ONLY,
        escalation_rank=4,
        allow_new_trades=False,
        allow_manage_open_positions=True,
        manage_open_positions_only=True,
        queue_context_analysis=False,
        review_required=False,
        pause_service=False,
        description="Only hard-rule management of existing positions may continue.",
    ),
    FallbackMode.PAUSE_SERVICE: FallbackBehavior(
        mode=FallbackMode.PAUSE_SERVICE,
        escalation_rank=5,
        allow_new_trades=False,
        allow_manage_open_positions=False,
        manage_open_positions_only=False,
        queue_context_analysis=False,
        review_required=True,
        pause_service=True,
        description="Pause the supervised runtime and require operator intervention before continuing.",
    ),
}


def resolve_fallback_behavior(mode: FallbackMode) -> FallbackBehavior:
    """Return the explicit operational behavior for a configured fallback mode."""

    return _FALLBACK_BEHAVIORS[mode]


def fallback_mode_rank(mode: FallbackMode) -> int:
    """Return the deterministic strictness rank for one fallback mode."""

    return _FALLBACK_BEHAVIORS[mode].escalation_rank


def strictest_fallback_mode(modes: Iterable[FallbackMode]) -> FallbackMode:
    """Return the strictest fallback mode from a non-empty iterable."""

    collected = tuple(modes)
    if not collected:
        raise ValueError("At least one fallback mode is required.")
    return max(collected, key=fallback_mode_rank)
