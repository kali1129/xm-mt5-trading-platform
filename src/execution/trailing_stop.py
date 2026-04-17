"""Deterministic trailing-stop utilities.

This module is intentionally conservative and not auto-enabled by the router.
It provides auditable calculations that can be invoked later by a position
management loop without introducing discretionary behavior.
"""

from __future__ import annotations

from dataclasses import dataclass

from common.enums import SignalAction


@dataclass(frozen=True, slots=True)
class TrailingStopRule:
    """Static rule for trailing stop evaluation."""

    trigger_distance: float
    trail_distance: float
    min_step: float = 0.0


@dataclass(frozen=True, slots=True)
class TrailingStopUpdate:
    """One proposed stop update."""

    should_update: bool
    new_stop_loss: float | None
    reason_code: str


def evaluate_trailing_stop(
    *,
    action: SignalAction,
    entry_price: float,
    current_price: float,
    current_stop_loss: float,
    rule: TrailingStopRule,
) -> TrailingStopUpdate:
    """Evaluate one deterministic trailing-stop adjustment."""

    if rule.trigger_distance <= 0.0 or rule.trail_distance <= 0.0:
        return TrailingStopUpdate(False, None, "TRAILING_RULE_INVALID")

    if action == SignalAction.BUY:
        profit_distance = current_price - entry_price
        if profit_distance < rule.trigger_distance:
            return TrailingStopUpdate(False, None, "TRAILING_NOT_TRIGGERED")
        candidate = current_price - rule.trail_distance
        if candidate <= current_stop_loss + rule.min_step:
            return TrailingStopUpdate(False, None, "TRAILING_STEP_TOO_SMALL")
        return TrailingStopUpdate(True, candidate, "TRAILING_LONG_UPDATED")

    if action == SignalAction.SELL:
        profit_distance = entry_price - current_price
        if profit_distance < rule.trigger_distance:
            return TrailingStopUpdate(False, None, "TRAILING_NOT_TRIGGERED")
        candidate = current_price + rule.trail_distance
        if candidate >= current_stop_loss - rule.min_step:
            return TrailingStopUpdate(False, None, "TRAILING_STEP_TOO_SMALL")
        return TrailingStopUpdate(True, candidate, "TRAILING_SHORT_UPDATED")

    return TrailingStopUpdate(False, None, "TRAILING_ACTION_UNSUPPORTED")
