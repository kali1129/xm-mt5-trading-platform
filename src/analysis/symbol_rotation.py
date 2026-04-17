"""Safe hysteresis and cooldown rules for symbol-focus rotation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from analysis.agent_consensus import OpportunityAssessment, OpportunityDirective, OpportunitySelection
from common.clock import ensure_utc
from settings.models import OpportunitySettings


@dataclass(frozen=True, slots=True)
class RotationState:
    primary_focus_symbol: str | None
    last_rotation_at: datetime | None
    last_rotation_reason: str | None = None


class SymbolRotationPolicy:
    """Applies bounded hysteresis before changing the primary focus symbol."""

    def __init__(self, settings: OpportunitySettings) -> None:
        self.settings = settings

    def select(
        self,
        *,
        rankings: list[OpportunityAssessment],
        current_state: RotationState | None,
        as_of: datetime,
    ) -> OpportunitySelection:
        if not rankings:
            return OpportunitySelection(
                primary_focus_symbol=None,
                secondary_watch_symbols=(),
                action=OpportunityDirective.HOLD_OFF,
                reason="No hay mercados con datos frescos en el universo activo.",
                limiting_summary="sin datos frescos por ahora",
                changed=current_state is not None and current_state.primary_focus_symbol is not None,
                selected_score=None,
                changed_from_symbol=None if current_state is None else current_state.primary_focus_symbol,
            )

        best = rankings[0]
        secondary = tuple(item.symbol for item in rankings[1 : 1 + self.settings.max_secondary_watch_symbols])
        reference = ensure_utc(as_of)
        current_symbol = None if current_state is None else current_state.primary_focus_symbol
        current_candidate = next((item for item in rankings if item.symbol == current_symbol), None)

        if best.directive not in {
            OpportunityDirective.ALLOW,
            OpportunityDirective.REDUCE_RISK,
        }:
            changed = current_symbol is not None and current_symbol != best.symbol
            return OpportunitySelection(
                primary_focus_symbol=current_symbol or best.symbol,
                secondary_watch_symbols=secondary,
                action=OpportunityDirective.HOLD_OFF,
                reason=best.operator_summary or "ningun mercado supera el umbral minimo",
                limiting_summary=best.operator_action or "espera mejor contexto",
                changed=changed,
                selected_score=best.opportunity_score,
                changed_from_symbol=current_symbol,
            )

        if current_candidate is None or current_symbol is None:
            return OpportunitySelection(
                primary_focus_symbol=best.symbol,
                secondary_watch_symbols=secondary,
                action=OpportunityDirective.SELECT_SYMBOL,
                reason=best.operator_summary or "es el mejor mercado disponible ahora",
                limiting_summary=best.operator_action or "vigila la entrada y el spread",
                changed=current_symbol != best.symbol,
                selected_score=best.opportunity_score,
                changed_from_symbol=current_symbol,
            )

        if best.symbol == current_symbol:
            return OpportunitySelection(
                primary_focus_symbol=current_symbol,
                secondary_watch_symbols=secondary,
                action=OpportunityDirective.SELECT_SYMBOL,
                reason=best.operator_summary or "se mantiene el foco actual",
                limiting_summary=best.operator_action or "sin cambios importantes",
                changed=False,
                selected_score=best.opportunity_score,
                changed_from_symbol=None,
            )

        cooldown_active = False
        if current_state is not None and current_state.last_rotation_at is not None:
            elapsed = (reference - ensure_utc(current_state.last_rotation_at)).total_seconds()
            cooldown_active = elapsed < max(1, self.settings.rotation_cooldown_seconds)
        score_advantage = best.opportunity_score - current_candidate.opportunity_score
        if cooldown_active or score_advantage < float(self.settings.min_rotation_score_advantage):
            return OpportunitySelection(
                primary_focus_symbol=current_symbol,
                secondary_watch_symbols=secondary,
                action=OpportunityDirective.SELECT_SYMBOL,
                reason=current_candidate.operator_summary or "el foco actual sigue siendo suficiente",
                limiting_summary=(
                    "rotacion en enfriamiento"
                    if cooldown_active
                    else "la ventaja del nuevo mercado todavia no es suficiente"
                ),
                changed=False,
                selected_score=current_candidate.opportunity_score,
                changed_from_symbol=None,
            )

        return OpportunitySelection(
            primary_focus_symbol=best.symbol,
            secondary_watch_symbols=secondary,
            action=OpportunityDirective.ROTATE_SYMBOL,
            reason=best.operator_summary or "otro mercado mejoro claramente su calidad",
            limiting_summary=best.operator_action or "vigila el nuevo foco y espera confirmacion",
            changed=True,
            selected_score=best.opportunity_score,
            changed_from_symbol=current_symbol,
        )


__all__ = ["RotationState", "SymbolRotationPolicy"]
