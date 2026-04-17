"""Deterministic position sizing helpers for MT5/XM symbols."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any

from settings.models import RiskSettings


def resolve_symbol_value(mapping: dict[str, Any], symbol: str, fallback: Any) -> Any:
    """Resolve a symbol-specific value with `default` fallback support."""

    if symbol in mapping:
        return mapping[symbol]
    if "default" in mapping:
        return mapping["default"]
    return fallback


@dataclass(frozen=True, slots=True)
class SymbolRiskProfile:
    """Resolved, symbol-specific risk parameters."""

    symbol: str
    contract_size: int
    min_lot: float
    max_lot: float
    lot_step: float
    max_symbol_exposure_units: int
    max_spread_points: float
    allowed_sessions: tuple[str, ...]
    min_stop_distance_price: float
    max_stop_distance_price: float


@dataclass(slots=True)
class PositionSizingResult:
    """Outcome of fixed-risk position sizing."""

    allowed: bool
    units: int
    lots: float
    applied_risk_pct: float
    applied_risk_amount: float
    reason_codes: list[str] = field(default_factory=list)
    audit_payload: dict[str, Any] = field(default_factory=dict)


def build_symbol_risk_profile(settings: RiskSettings, symbol: str) -> SymbolRiskProfile:
    """Resolve symbol-level sizing and trading constraints from settings."""

    return SymbolRiskProfile(
        symbol=symbol,
        contract_size=int(resolve_symbol_value(settings.contract_size_by_symbol, symbol, 100000)),
        min_lot=float(resolve_symbol_value(settings.min_lot_by_symbol, symbol, 0.01)),
        max_lot=float(resolve_symbol_value(settings.max_lot_by_symbol, symbol, 1.0)),
        lot_step=float(resolve_symbol_value(settings.lot_step_by_symbol, symbol, 0.01)),
        max_symbol_exposure_units=int(
            resolve_symbol_value(settings.max_symbol_exposure_units, symbol, settings.max_position_units)
        ),
        max_spread_points=float(
            resolve_symbol_value(settings.max_spread_points_by_symbol, symbol, float("inf"))
        ),
        allowed_sessions=tuple(
            str(value).upper()
            for value in resolve_symbol_value(settings.allowed_sessions_by_symbol, symbol, ["LONDON", "NEW_YORK"])
        ),
        min_stop_distance_price=float(
            resolve_symbol_value(settings.min_stop_distance_price_by_symbol, symbol, settings.stop_loss_pct)
        ),
        max_stop_distance_price=float(
            resolve_symbol_value(settings.max_stop_distance_price_by_symbol, symbol, 10.0)
        ),
    )


def _round_down(value: float, step: float) -> float:
    if step <= 0:
        raise ValueError("lot step must be positive.")
    return math.floor(value / step) * step


def _exposure_units_from_lots(lots: float, contract_size: int) -> int:
    raw_units = lots * contract_size
    if raw_units <= 0.0:
        return 0
    # Fractional-contract symbols such as BTCUSD still need a positive exposure
    # footprint for deterministic risk guardrails and duplicate prevention.
    return max(1, int(math.ceil(raw_units - 1e-12)))


def calculate_position_size(
    *,
    equity: float,
    risk_pct: float,
    entry_price: float,
    stop_loss: float,
    profile: SymbolRiskProfile,
    min_position_units: int,
    max_position_units: int,
    existing_symbol_exposure_units: int = 0,
) -> PositionSizingResult:
    """Return deterministic lots and units for a fixed-risk trade."""

    stop_distance = abs(entry_price - stop_loss)
    if equity <= 0.0 or risk_pct <= 0.0 or stop_distance <= 0.0:
        return PositionSizingResult(
            allowed=False,
            units=0,
            lots=0.0,
            applied_risk_pct=0.0,
            applied_risk_amount=0.0,
            reason_codes=["INVALID_SIZING_INPUT"],
            audit_payload={
                "equity": equity,
                "risk_pct": risk_pct,
                "entry_price": entry_price,
                "stop_loss": stop_loss,
                "stop_distance": stop_distance,
            },
        )

    risk_amount = equity * risk_pct
    loss_per_lot = stop_distance * profile.contract_size
    if loss_per_lot <= 0.0:
        return PositionSizingResult(
            allowed=False,
            units=0,
            lots=0.0,
            applied_risk_pct=0.0,
            applied_risk_amount=0.0,
            reason_codes=["INVALID_LOSS_PER_LOT"],
            audit_payload={"loss_per_lot": loss_per_lot},
        )

    raw_lots = risk_amount / loss_per_lot
    bounded_lots = min(raw_lots, profile.max_lot)

    remaining_symbol_capacity = max(0, profile.max_symbol_exposure_units - existing_symbol_exposure_units)
    remaining_global_capacity = max_position_units
    capacity_units = min(remaining_symbol_capacity, remaining_global_capacity)
    if capacity_units <= 0:
        return PositionSizingResult(
            allowed=False,
            units=0,
            lots=0.0,
            applied_risk_pct=0.0,
            applied_risk_amount=0.0,
            reason_codes=["SYMBOL_EXPOSURE_LIMIT_REACHED"],
            audit_payload={
                "existing_symbol_exposure_units": existing_symbol_exposure_units,
                "max_symbol_exposure_units": profile.max_symbol_exposure_units,
            },
        )

    capacity_lots = capacity_units / profile.contract_size
    bounded_lots = min(bounded_lots, capacity_lots)
    rounded_lots = round(_round_down(bounded_lots, profile.lot_step), 8)

    if rounded_lots < profile.min_lot:
        return PositionSizingResult(
            allowed=False,
            units=0,
            lots=0.0,
            applied_risk_pct=0.0,
            applied_risk_amount=0.0,
            reason_codes=["LOT_SIZE_BELOW_MINIMUM"],
            audit_payload={
                "raw_lots": raw_lots,
                "rounded_lots": rounded_lots,
                "min_lot": profile.min_lot,
            },
        )

    units = _exposure_units_from_lots(rounded_lots, profile.contract_size)
    if units < min_position_units:
        return PositionSizingResult(
            allowed=False,
            units=0,
            lots=0.0,
            applied_risk_pct=0.0,
            applied_risk_amount=0.0,
            reason_codes=["POSITION_UNITS_BELOW_MINIMUM"],
            audit_payload={"units": units, "min_position_units": min_position_units},
        )

    applied_risk_amount = rounded_lots * loss_per_lot
    applied_risk_pct = 0.0 if equity <= 0.0 else applied_risk_amount / equity
    reason_codes = ["POSITION_SIZE_OK"]
    if rounded_lots < raw_lots:
        reason_codes.append("POSITION_SIZE_CAPPED")

    return PositionSizingResult(
        allowed=True,
        units=units,
        lots=rounded_lots,
        applied_risk_pct=applied_risk_pct,
        applied_risk_amount=applied_risk_amount,
        reason_codes=reason_codes,
        audit_payload={
            "risk_amount": risk_amount,
            "loss_per_lot": loss_per_lot,
            "raw_lots": raw_lots,
            "rounded_lots": rounded_lots,
            "raw_units": rounded_lots * profile.contract_size,
            "units": units,
            "existing_symbol_exposure_units": existing_symbol_exposure_units,
        },
    )
