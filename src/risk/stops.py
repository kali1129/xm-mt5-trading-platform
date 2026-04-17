"""Deterministic stop-loss and take-profit helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any

from common.enums import SignalAction
from common.models import FeatureSnapshot, MarketBar, Signal
from risk.position_sizing import SymbolRiskProfile
from settings.models import RiskSettings


@dataclass(slots=True)
class StopComputationResult:
    """Resolved stop-loss/take-profit levels."""

    allowed: bool
    stop_loss: float | None
    take_profit: float | None
    stop_distance: float
    reason_codes: list[str] = field(default_factory=list)
    audit_payload: dict[str, Any] = field(default_factory=dict)


def _atr_stop_distance(
    snapshot: FeatureSnapshot | None,
    multiplier: float,
) -> float:
    if snapshot is None:
        return math.nan
    raw_atr = snapshot.values.get("atr", math.nan)
    try:
        atr_value = float(raw_atr)
    except (TypeError, ValueError):
        return math.nan
    if not math.isfinite(atr_value) or atr_value <= 0.0:
        return math.nan
    return atr_value * multiplier


def resolve_stop_levels(
    *,
    signal: Signal,
    bar: MarketBar,
    settings: RiskSettings,
    profile: SymbolRiskProfile,
    snapshot: FeatureSnapshot | None = None,
) -> StopComputationResult:
    """Build or validate protective levels for one entry signal."""

    if signal.action == SignalAction.HOLD:
        return StopComputationResult(
            allowed=False,
            stop_loss=None,
            take_profit=None,
            stop_distance=0.0,
            reason_codes=["NO_ENTRY_SIGNAL"],
        )

    provided_sl = signal.stop_loss
    provided_tp = signal.take_profit
    default_stop = _atr_stop_distance(snapshot, settings.default_stop_loss_atr_multiple)
    if not math.isfinite(default_stop):
        default_stop = bar.close * settings.stop_loss_pct

    stop_distance = max(default_stop, profile.min_stop_distance_price)
    if stop_distance > profile.max_stop_distance_price:
        return StopComputationResult(
            allowed=False,
            stop_loss=None,
            take_profit=None,
            stop_distance=stop_distance,
            reason_codes=["STOP_DISTANCE_TOO_WIDE"],
            audit_payload={
                "stop_distance": stop_distance,
                "max_stop_distance_price": profile.max_stop_distance_price,
            },
        )

    if provided_sl is not None:
        stop_distance = abs(bar.close - provided_sl)

    if stop_distance < profile.min_stop_distance_price:
        return StopComputationResult(
            allowed=False,
            stop_loss=None,
            take_profit=None,
            stop_distance=stop_distance,
            reason_codes=["STOP_DISTANCE_TOO_TIGHT"],
            audit_payload={
                "stop_distance": stop_distance,
                "min_stop_distance_price": profile.min_stop_distance_price,
            },
        )

    if signal.action == SignalAction.BUY:
        stop_loss = provided_sl if provided_sl is not None else bar.close - stop_distance
        if stop_loss >= bar.close:
            return StopComputationResult(
                allowed=False,
                stop_loss=None,
                take_profit=None,
                stop_distance=stop_distance,
                reason_codes=["INVALID_LONG_STOP"],
            )
        take_profit = (
            provided_tp
            if provided_tp is not None
            else bar.close + stop_distance * settings.reward_to_risk
        )
        if take_profit <= bar.close:
            return StopComputationResult(
                allowed=False,
                stop_loss=None,
                take_profit=None,
                stop_distance=stop_distance,
                reason_codes=["INVALID_LONG_TAKE_PROFIT"],
            )
    else:
        stop_loss = provided_sl if provided_sl is not None else bar.close + stop_distance
        if stop_loss <= bar.close:
            return StopComputationResult(
                allowed=False,
                stop_loss=None,
                take_profit=None,
                stop_distance=stop_distance,
                reason_codes=["INVALID_SHORT_STOP"],
            )
        take_profit = (
            provided_tp
            if provided_tp is not None
            else bar.close - stop_distance * settings.reward_to_risk
        )
        if take_profit >= bar.close:
            return StopComputationResult(
                allowed=False,
                stop_loss=None,
                take_profit=None,
                stop_distance=stop_distance,
                reason_codes=["INVALID_SHORT_TAKE_PROFIT"],
            )

    reward_distance = abs(take_profit - bar.close)
    reward_to_risk = 0.0 if stop_distance <= 0.0 else reward_distance / stop_distance
    if reward_to_risk <= 0.0:
        return StopComputationResult(
            allowed=False,
            stop_loss=None,
            take_profit=None,
            stop_distance=stop_distance,
            reason_codes=["INVALID_REWARD_TO_RISK"],
        )

    reason_codes = ["STOPS_RESOLVED"]
    if provided_sl is not None or provided_tp is not None:
        reason_codes.append("SUPPLIED_LEVELS_VALIDATED")
    else:
        reason_codes.append("DEFAULT_LEVELS_APPLIED")

    return StopComputationResult(
        allowed=True,
        stop_loss=stop_loss,
        take_profit=take_profit,
        stop_distance=stop_distance,
        reason_codes=reason_codes,
        audit_payload={
            "stop_distance": stop_distance,
            "reward_to_risk": reward_to_risk,
            "stop_loss": stop_loss,
            "take_profit": take_profit,
        },
    )
