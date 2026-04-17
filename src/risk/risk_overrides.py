"""Deterministic risk overrides that can only reduce, never increase, exposure."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from common.enums import GateState, RiskDisposition
from common.models import NewsGateDecision
from settings.models import RiskSettings


@dataclass(slots=True)
class RiskOverrideResult:
    """Outcome of applying bounded risk reductions."""

    disposition: RiskDisposition
    risk_multiplier: float
    reason_codes: list[str] = field(default_factory=list)
    audit_payload: dict[str, Any] = field(default_factory=dict)


def evaluate_risk_overrides(
    *,
    settings: RiskSettings,
    gate: NewsGateDecision,
) -> RiskOverrideResult:
    """Combine gate and operator reductions into one deterministic multiplier."""

    multiplier = 1.0
    reason_codes = ["RISK_BASELINE"]

    if gate.state == GateState.REDUCE_SIZE:
        multiplier *= max(0.0, min(gate.reduce_factor, 1.0))
        reason_codes.append("NEWS_GATE_REDUCED")

    if settings.reduced_risk_mode:
        multiplier *= max(0.0, min(settings.reduced_risk_factor, 1.0))
        reason_codes.append("REDUCED_RISK_MODE")

    multiplier = max(0.0, min(multiplier, 1.0))
    disposition = RiskDisposition.REDUCE_RISK if multiplier < 1.0 else RiskDisposition.ALLOW
    if multiplier <= 0.0:
        disposition = RiskDisposition.BLOCK
        reason_codes.append("RISK_MULTIPLIER_ZERO")

    return RiskOverrideResult(
        disposition=disposition,
        risk_multiplier=multiplier,
        reason_codes=reason_codes,
        audit_payload={
            "gate_state": gate.state.value,
            "gate_reduce_factor": gate.reduce_factor,
            "reduced_risk_mode": settings.reduced_risk_mode,
            "reduced_risk_factor": settings.reduced_risk_factor,
            "risk_multiplier": multiplier,
        },
    )
