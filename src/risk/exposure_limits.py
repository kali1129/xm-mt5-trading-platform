"""Exposure, spread, and symbol-session guardrails."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from common.models import AccountSnapshot, MarketBar
from features.session_features import session_label
from risk.position_sizing import SymbolRiskProfile
from settings.models import RiskSettings


@dataclass(slots=True)
class ExposureCheckResult:
    """Outcome of deterministic exposure checks."""

    blocked: bool
    reason_codes: list[str] = field(default_factory=list)
    audit_payload: dict[str, Any] = field(default_factory=dict)


def evaluate_exposure_limits(
    *,
    bar: MarketBar,
    account: AccountSnapshot,
    settings: RiskSettings,
    profile: SymbolRiskProfile,
) -> ExposureCheckResult:
    """Block entries when spread, exposure, or sessions exceed configured limits."""

    reason_codes: list[str] = []
    audit_payload = {
        "symbol": bar.symbol,
        "spread_points": bar.spread_points,
        "max_spread_points": profile.max_spread_points,
        "open_positions": account.open_positions,
        "max_open_positions": settings.max_open_positions,
    }

    if account.open_positions >= settings.max_open_positions:
        reason_codes.append("MAX_OPEN_POSITIONS_REACHED")

    symbol_exposure = account.symbol_exposure_units.get(bar.symbol, 0)
    audit_payload["symbol_exposure_units"] = symbol_exposure
    audit_payload["max_symbol_exposure_units"] = profile.max_symbol_exposure_units
    if symbol_exposure >= profile.max_symbol_exposure_units:
        reason_codes.append("MAX_SYMBOL_EXPOSURE_REACHED")

    if float(bar.spread_points) > profile.max_spread_points:
        reason_codes.append("SPREAD_LIMIT_EXCEEDED")

    current_session = session_label(bar.timestamp).upper()
    audit_payload["session"] = current_session
    audit_payload["allowed_sessions"] = list(profile.allowed_sessions)
    if profile.allowed_sessions and current_session not in profile.allowed_sessions:
        reason_codes.append("SESSION_NOT_ALLOWED")

    return ExposureCheckResult(
        blocked=bool(reason_codes),
        reason_codes=reason_codes,
        audit_payload=audit_payload,
    )
