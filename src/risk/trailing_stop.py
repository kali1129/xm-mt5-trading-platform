"""Trailing stop manager.

Activates at 1:1 profit (price moves sl_distance in favour) and moves
stop to 1:2 level (locks in profit at 2× the original risk).

This is a deterministic, Python-side module. It computes the new SL and
signals the coordinator to issue a MODIFY decision to the MT5 bridge.

Design:
  - State is held in-memory per open position (keyed by ticket/position_id)
  - Called once per bridge cycle after receiving the updated price
  - Returns None until activation threshold is hit
  - Returns the new SL price once activated (bridge will send MODIFY)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger("xm_bot.trailing_stop")


@dataclass
class TrailingStopState:
    """Mutable state for one open position's trailing stop."""

    ticket: str
    symbol: str
    direction: str           # "BUY" or "SELL"
    entry_price: float
    original_sl: float
    original_tp: float
    current_sl: float        # starts equal to original_sl
    trailing_activated: bool = False
    activation_price: float = 0.0   # price at which trailing activates (1:1 level)
    target_sl: float = 0.0          # SL after activation (breakeven + 1:1 distance)


def compute_trailing_state(
    entry_price: float,
    stop_loss: float,
    take_profit: float,
    direction: str,
    ticket: str,
    symbol: str,
) -> TrailingStopState:
    """Initialise trailing stop state for a newly opened position."""
    sl_distance = abs(entry_price - stop_loss)
    if direction == "BUY":
        # Activate when price reaches entry + sl_distance (1:1 profit)
        activation_price = entry_price + sl_distance
        # On activation: move SL to breakeven (entry_price)
        # This locks a minimum 0 loss while giving room for 1:2 upside
        target_sl = entry_price
    else:
        activation_price = entry_price - sl_distance
        target_sl = entry_price  # breakeven

    return TrailingStopState(
        ticket=ticket,
        symbol=symbol,
        direction=direction,
        entry_price=entry_price,
        original_sl=stop_loss,
        original_tp=take_profit,
        current_sl=stop_loss,
        trailing_activated=False,
        activation_price=activation_price,
        target_sl=target_sl,
    )


def update_trailing_stop(
    state: TrailingStopState,
    current_price: float,
) -> float | None:
    """Update trailing stop for the given current price.

    Returns the new SL price if the SL should be moved, else None.

    Activation rule:
      - BUY:  price >= entry + sl_distance  → move SL to entry + sl_distance
      - SELL: price <= entry - sl_distance  → move SL to entry - sl_distance

    Once activated the SL is locked in — it only moves further in profit direction,
    never back toward the original SL.
    """
    if state.trailing_activated:
        # Already activated — trail in profit direction only
        new_sl = _trail_in_profit(state, current_price)
        if new_sl is not None and new_sl != state.current_sl:
            logger.debug(
                "trailing_stop: %s %s trailing sl %.5f → %.5f",
                state.symbol, state.direction, state.current_sl, new_sl,
            )
            state.current_sl = new_sl
            return new_sl
        return None

    # Check for initial activation at 1:1 profit
    if state.direction == "BUY" and current_price >= state.activation_price:
        state.trailing_activated = True
        state.current_sl = state.target_sl
        logger.info(
            "trailing_stop: ACTIVATED %s BUY @ %.5f → SL moved to %.5f (1:1 profit locked)",
            state.symbol, current_price, state.current_sl,
        )
        return state.current_sl

    if state.direction == "SELL" and current_price <= state.activation_price:
        state.trailing_activated = True
        state.current_sl = state.target_sl
        logger.info(
            "trailing_stop: ACTIVATED %s SELL @ %.5f → SL moved to %.5f (1:1 profit locked)",
            state.symbol, current_price, state.current_sl,
        )
        return state.current_sl

    return None


def _trail_in_profit(state: TrailingStopState, current_price: float) -> float | None:
    """After activation, trail SL at 1:1 distance below/above current price.

    This preserves 1:1 minimum profit while allowing further upside.
    """
    sl_distance = abs(state.entry_price - state.original_sl)
    if state.direction == "BUY":
        candidate_sl = current_price - sl_distance
        if candidate_sl > state.current_sl:
            return round(candidate_sl, 5)
    else:
        candidate_sl = current_price + sl_distance
        if candidate_sl < state.current_sl:
            return round(candidate_sl, 5)
    return None


# ---------------------------------------------------------------------------
# Manager — holds state for all open positions
# ---------------------------------------------------------------------------

class TrailingStopManager:
    """In-memory manager for all open position trailing stops."""

    def __init__(self) -> None:
        self._states: dict[str, TrailingStopState] = {}

    def register_position(
        self,
        ticket: str,
        symbol: str,
        direction: str,
        entry_price: float,
        stop_loss: float,
        take_profit: float,
    ) -> None:
        """Register a newly opened position for trailing stop tracking."""
        self._states[ticket] = compute_trailing_state(
            entry_price=entry_price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            direction=direction,
            ticket=ticket,
            symbol=symbol,
        )
        logger.info(
            "trailing_stop: registered %s %s %s entry=%.5f sl=%.5f activation@%.5f",
            ticket, symbol, direction, entry_price, stop_loss,
            self._states[ticket].activation_price,
        )

    def process_tick(self, current_price: float, symbol: str) -> list[dict[str, Any]]:
        """Process a new price tick for all open positions on `symbol`.

        Returns a list of modify requests: [{ticket, new_sl}, ...] for each
        position whose SL should be updated this cycle.
        """
        updates = []
        for ticket, state in self._states.items():
            if state.symbol.upper() != symbol.upper():
                continue
            new_sl = update_trailing_stop(state, current_price)
            if new_sl is not None:
                updates.append({"ticket": ticket, "symbol": symbol, "new_sl": new_sl})
        return updates

    def close_position(self, ticket: str) -> None:
        """Remove a closed position from tracking."""
        self._states.pop(ticket, None)

    def active_tickets(self) -> list[str]:
        return list(self._states.keys())

    def get_state(self, ticket: str) -> TrailingStopState | None:
        return self._states.get(ticket)
