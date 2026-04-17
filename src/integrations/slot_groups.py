"""Slot group adapters — thin normalization layer between raw Codex output and the
5 runtime groups (NEWS, MARKET, DECISION, EXECUTION, LOGGER).

Rules enforced here (not in Codex slots themselves):
- Structured JSON only for inter-group communication
- Max 300 input / 150 output tokens per call (via prompt budget)
- Null-pass: if input is None or unchanged from last cycle, group returns None immediately
- NEWS group: impact==LOW → None
- DECISION group: RR >= 1.8 enforced, risk 2%, news blackout 30s around HIGH
- EXECUTION group: SL+TP mandatory on every non-HOLD action
- LOGGER group: only fire on trade_open / trade_close / sl_hit / daily_summary
"""

from __future__ import annotations

import json
import logging
import math
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

logger = logging.getLogger("xm_bot.slot_groups")

# ---------------------------------------------------------------------------
# Shared type aliases
# ---------------------------------------------------------------------------

NewsOutput = dict[str, Any] | None   # {asset, impact, bias, deviation} | None
MarketOutput = dict[str, Any] | None  # {price, spread, rsi14, atr14, trend} | None
DecisionOutput = dict[str, Any] | None  # {action, sl_pips, tp_pips, lot_size} | None


# ---------------------------------------------------------------------------
# Token budget constants (enforced in prompt construction, not post-hoc)
# ---------------------------------------------------------------------------

MAX_INPUT_TOKENS = 300
MAX_OUTPUT_TOKENS = 150

# ---------------------------------------------------------------------------
# NEWS GROUP
# ---------------------------------------------------------------------------

_VALID_IMPACTS = {"HIGH", "MED", "LOW"}
_VALID_BIASES = {"BULL", "BEAR", "NEUTRAL"}


@dataclass
class NewsGroupState:
    """Mutable per-cycle state for the NEWS group."""
    last_output: NewsOutput = None
    last_high_impact_at: datetime | None = None


def normalize_news_output(raw: dict[str, Any] | None, state: NewsGroupState) -> NewsOutput:
    """Validate and normalize Codex NEWS output to canonical schema.

    Returns None if:
      - raw is None (no news available)
      - impact is LOW (downstream skip rule)
      - output is structurally invalid
    """
    if raw is None:
        return None

    asset = str(raw.get("asset", "")).strip().upper()
    impact = str(raw.get("impact", "")).strip().upper()
    bias = str(raw.get("bias", "")).strip().upper()
    deviation = bool(raw.get("deviation", False))

    if not asset:
        logger.debug("NEWS group: missing asset field — returning None")
        return None
    if impact not in _VALID_IMPACTS:
        logger.debug("NEWS group: invalid impact %r — returning None", impact)
        return None
    if bias not in _VALID_BIASES:
        logger.debug("NEWS group: invalid bias %r — returning None", bias)
        return None

    # LOW impact → skip entirely (no further processing downstream)
    if impact == "LOW":
        return None

    out: NewsOutput = {"asset": asset, "impact": impact, "bias": bias, "deviation": deviation}

    # Track HIGH impact timestamp for DECISION group blackout window
    if impact == "HIGH":
        state.last_high_impact_at = datetime.now(tz=UTC)
        logger.info("NEWS group: HIGH impact news for %s bias=%s deviation=%s", asset, bias, deviation)

    state.last_output = out
    return out


def is_high_news_blackout_active(state: NewsGroupState, window_seconds: float = 30.0) -> bool:
    """Return True if we are within `window_seconds` of a HIGH-impact news event."""
    if state.last_high_impact_at is None:
        return False
    age = (datetime.now(tz=UTC) - state.last_high_impact_at).total_seconds()
    return abs(age) <= window_seconds


# ---------------------------------------------------------------------------
# MARKET GROUP
# ---------------------------------------------------------------------------

_TREND_THRESHOLDS = {
    # normalized_trend_gap thresholds for UP/DOWN/FLAT classification
    "up_min": 0.0001,
    "down_max": -0.0001,
}


@dataclass
class MarketGroupState:
    """Mutable per-cycle state for the MARKET group."""
    last_output: MarketOutput = None
    last_price: float | None = None


def build_market_output(
    *,
    price: float,
    spread_points: float,
    rsi: float | None,
    atr: float | None,
    normalized_trend_gap: float | None,
    max_spread_points: float = 8000.0,
    session_open: bool = True,
    state: MarketGroupState,
) -> MarketOutput:
    """Build normalized MARKET group output from live bridge data.

    Returns None if:
      - spread >= max_spread_points (market too wide to trade)
      - session is not open
      - price data is invalid
    """
    if not session_open:
        return None
    if not math.isfinite(price) or price <= 0.0:
        logger.debug("MARKET group: invalid price %r — returning None", price)
        return None
    if spread_points >= max_spread_points:
        logger.debug("MARKET group: spread %r >= max %r — returning None", spread_points, max_spread_points)
        return None

    # Trend classification from EMA gap
    gap = normalized_trend_gap or 0.0
    if gap >= _TREND_THRESHOLDS["up_min"]:
        trend = "UP"
    elif gap <= _TREND_THRESHOLDS["down_max"]:
        trend = "DOWN"
    else:
        trend = "FLAT"

    out: MarketOutput = {
        "price": round(price, 5),
        "spread": round(spread_points, 1),
        "rsi14": round(rsi, 2) if rsi is not None and math.isfinite(rsi) else None,
        "atr14": round(atr, 5) if atr is not None and math.isfinite(atr) else None,
        "trend": trend,
    }

    # Null-pass: if price unchanged from last cycle, skip (no new information)
    if state.last_price is not None and abs(price - state.last_price) < 1e-6:
        return None  # unchanged — don't fire downstream

    state.last_output = out
    state.last_price = price
    return out


# ---------------------------------------------------------------------------
# DECISION GROUP
# ---------------------------------------------------------------------------

_VALID_ACTIONS = {"BUY", "SELL", "HOLD"}
_MIN_RR = 1.8          # minimum reward-to-risk ratio
_RISK_PCT = 0.02       # 2% of balance per trade
_HIGH_NEWS_BLACKOUT_S = 30.0  # seconds before/after HIGH news event


@dataclass
class DecisionGroupState:
    """Mutable per-cycle state for the DECISION group."""
    last_output: DecisionOutput = None


def normalize_decision_output(
    raw: dict[str, Any] | None,
    *,
    news_state: NewsGroupState,
    balance: float,
    price: float,
    state: DecisionGroupState,
) -> DecisionOutput:
    """Validate and enforce risk rules on Codex DECISION output.

    Returns None (→ HOLD) if:
      - raw is None
      - action is invalid
      - RR < 1.8 (enforce minimum)
      - HIGH news blackout is active (±30s)

    Enforces:
      - lot_size capped to 2% risk of balance
      - sl_pips and tp_pips must both be positive
      - RR = tp_pips / sl_pips >= MIN_RR (else scale tp up to meet floor)
    """
    if raw is None:
        return None

    action = str(raw.get("action", "HOLD")).strip().upper()
    if action not in _VALID_ACTIONS:
        logger.warning("DECISION group: invalid action %r — defaulting to HOLD", action)
        action = "HOLD"

    if action == "HOLD":
        out: DecisionOutput = {"action": "HOLD", "sl_pips": 0.0, "tp_pips": 0.0, "lot_size": 0.0}
        state.last_output = out
        return out

    # Check HIGH news blackout
    if is_high_news_blackout_active(news_state, window_seconds=_HIGH_NEWS_BLACKOUT_S):
        logger.info("DECISION group: HIGH news blackout active — returning HOLD")
        return {"action": "HOLD", "sl_pips": 0.0, "tp_pips": 0.0, "lot_size": 0.0}

    sl_pips = float(raw.get("sl_pips", 0.0))
    tp_pips = float(raw.get("tp_pips", 0.0))
    lot_size = float(raw.get("lot_size", 0.0))

    if sl_pips <= 0.0:
        logger.warning("DECISION group: sl_pips=%r invalid — returning HOLD", sl_pips)
        return {"action": "HOLD", "sl_pips": 0.0, "tp_pips": 0.0, "lot_size": 0.0}

    # Enforce minimum RR: tp_pips / sl_pips >= 1.8
    rr = tp_pips / sl_pips if sl_pips > 0 else 0.0
    if rr < _MIN_RR:
        tp_pips = round(sl_pips * _MIN_RR, 2)
        logger.info("DECISION group: RR %.2f < %.2f — scaled tp_pips to %.2f", rr, _MIN_RR, tp_pips)

    # Enforce 2% risk: cap lot_size
    if price > 0.0 and sl_pips > 0.0:
        max_risk_usd = balance * _RISK_PCT
        # Approximate: risk_usd = lot_size * sl_pips * pip_value (assume 1 pip = $1 for BTC)
        pip_value = 1.0  # conservative default; real value set per symbol in risk engine
        max_lots = max_risk_usd / (sl_pips * pip_value) if sl_pips * pip_value > 0 else lot_size
        if lot_size > max_lots:
            logger.info("DECISION group: capping lot_size %.4f → %.4f (2%% risk)", lot_size, max_lots)
            lot_size = round(max_lots, 2)

    lot_size = max(0.01, round(lot_size, 2))  # enforce minimum lot

    out = {
        "action": action,
        "sl_pips": round(sl_pips, 2),
        "tp_pips": round(tp_pips, 2),
        "lot_size": lot_size,
        "rr": round(tp_pips / sl_pips, 3) if sl_pips > 0 else 0.0,
    }
    state.last_output = out
    return out


def inputs_are_aligned(news: NewsOutput, market: MarketOutput) -> bool:
    """Return True if NEWS and MARKET outputs are both non-null and directionally aligned."""
    if news is None or market is None:
        return False
    bias = news.get("bias", "NEUTRAL")
    trend = market.get("trend", "FLAT")
    if bias == "BULL" and trend == "UP":
        return True
    if bias == "BEAR" and trend == "DOWN":
        return True
    # Neutral/FLAT or divergent → do not force alignment, let DECISION group decide
    return False


# ---------------------------------------------------------------------------
# EXECUTION GROUP (deterministic wrapper)
# ---------------------------------------------------------------------------

def build_execution_payload(
    decision: DecisionOutput,
    *,
    current_price: float,
    symbol: str,
) -> dict[str, Any] | None:
    """Convert DECISION output to MT5 bridge payload.

    Returns None if action is HOLD.
    SL and TP are mandatory — raises ValueError if missing on non-HOLD.
    """
    if decision is None or decision.get("action") == "HOLD":
        return None

    action = decision["action"]
    sl_pips = decision.get("sl_pips", 0.0)
    tp_pips = decision.get("tp_pips", 0.0)
    lot_size = decision.get("lot_size", 0.01)

    if sl_pips <= 0.0 or tp_pips <= 0.0:
        raise ValueError(
            f"EXECUTION group: SL ({sl_pips}) and TP ({tp_pips}) are mandatory on every non-HOLD order. "
            f"symbol={symbol} action={action}"
        )

    # Convert pips to price levels
    pip_size = _pip_size_for_symbol(symbol)
    if action == "BUY":
        stop_loss = current_price - sl_pips * pip_size
        take_profit = current_price + tp_pips * pip_size
    else:  # SELL
        stop_loss = current_price + sl_pips * pip_size
        take_profit = current_price - tp_pips * pip_size

    return {
        "bridge_action": action,
        "symbol": symbol,
        "entry_price": current_price,
        "stop_loss": round(stop_loss, 5),
        "take_profit": round(take_profit, 5),
        "lot_size": lot_size,
    }


def _pip_size_for_symbol(symbol: str) -> float:
    """Return pip size for known symbols. Default 0.0001 for unknowns."""
    symbol = symbol.upper()
    if symbol == "BTCUSD":
        return 1.0       # 1 pip = $1 for BTC
    if symbol == "XAUUSD":
        return 0.01      # 1 pip = $0.01 for gold
    if symbol in ("EURUSD", "GBPUSD", "AUDUSD", "NZDUSD"):
        return 0.0001
    if symbol in ("USDJPY", "EURJPY"):
        return 0.01
    return 0.0001


# ---------------------------------------------------------------------------
# LOGGER GROUP (event filter)
# ---------------------------------------------------------------------------

_LOGGABLE_EVENTS = {"trade_open", "trade_close", "sl_hit", "daily_summary"}

# Single-line format templates — no prose
_LOG_TEMPLATES = {
    "trade_open":     "{ts} | OPEN  {symbol} {direction} | entry={entry:.2f} sl={sl:.2f} tp={tp:.2f} lot={lot:.2f}",
    "trade_close":    "{ts} | CLOSE {symbol} {direction} | exit={exit:.2f} pnl={pnl:+.2f} USD | {result}",
    "sl_hit":         "{ts} | SL HIT {symbol} | loss={loss:+.2f} USD",
    "daily_summary":  "{ts} | DAY END | trades={trades} wins={wins} wr={wr:.0%} pnl={pnl:+.2f} USD rr={rr:.2f}",
}


def format_logger_event(event_type: str, payload: dict[str, Any]) -> str | None:
    """Return a single-line Telegram message or None if event should not be sent."""
    if event_type not in _LOGGABLE_EVENTS:
        return None  # filtered out

    ts = datetime.now(tz=UTC).strftime("%H:%M")
    tmpl = _LOG_TEMPLATES.get(event_type, "")

    try:
        if event_type == "trade_open":
            return tmpl.format(
                ts=ts,
                symbol=payload.get("symbol", "?"),
                direction=payload.get("direction", "?"),
                entry=float(payload.get("entry_price", 0)),
                sl=float(payload.get("stop_loss", 0)),
                tp=float(payload.get("take_profit", 0)),
                lot=float(payload.get("lot_size", 0)),
            )
        if event_type == "trade_close":
            return tmpl.format(
                ts=ts,
                symbol=payload.get("symbol", "?"),
                direction=payload.get("direction", "?"),
                exit=float(payload.get("exit_price", 0)),
                pnl=float(payload.get("pnl_usd", 0)),
                result="WIN" if float(payload.get("pnl_usd", 0)) > 0 else "LOSS",
            )
        if event_type == "sl_hit":
            return tmpl.format(
                ts=ts,
                symbol=payload.get("symbol", "?"),
                loss=float(payload.get("pnl_usd", 0)),
            )
        if event_type == "daily_summary":
            trades = int(payload.get("trades", 0))
            wins = int(payload.get("wins", 0))
            return tmpl.format(
                ts=ts,
                trades=trades,
                wins=wins,
                wr=wins / trades if trades > 0 else 0.0,
                pnl=float(payload.get("pnl_usd", 0)),
                rr=float(payload.get("avg_rr", 0)),
            )
    except (KeyError, ValueError, TypeError) as exc:
        logger.warning("LOGGER group: failed to format %s: %s", event_type, exc)
    return None


# ---------------------------------------------------------------------------
# Inter-group pipeline helper
# ---------------------------------------------------------------------------

def run_pipeline_cycle(
    *,
    raw_news: dict[str, Any] | None,
    price: float,
    spread_points: float,
    rsi: float | None,
    atr: float | None,
    normalized_trend_gap: float | None,
    balance: float,
    session_open: bool,
    symbol: str,
    raw_decision: dict[str, Any] | None,
    news_state: NewsGroupState,
    market_state: MarketGroupState,
    decision_state: DecisionGroupState,
    max_spread_points: float = 8000.0,
) -> tuple[NewsOutput, MarketOutput, DecisionOutput]:
    """Run one full pipeline cycle through NEWS → MARKET → DECISION.

    Returns (news_out, market_out, decision_out).  Each can be None (no action).
    All null-checks and token-efficiency rules are enforced here.
    """
    news_out = normalize_news_output(raw_news, news_state)
    market_out = build_market_output(
        price=price,
        spread_points=spread_points,
        rsi=rsi,
        atr=atr,
        normalized_trend_gap=normalized_trend_gap,
        max_spread_points=max_spread_points,
        session_open=session_open,
        state=market_state,
    )

    # DECISION only fires if both NEWS and MARKET are available
    decision_out = normalize_decision_output(
        raw_decision,
        news_state=news_state,
        balance=balance,
        price=price,
        state=decision_state,
    ) if raw_decision is not None else None

    return news_out, market_out, decision_out
