"""Live context fusion for bounded multi-symbol opportunity scoring."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from common.enums import GateState, RiskDisposition, SignalAction
from monitoring.telegram_operator_output import simplify_reason_text, summarize_reason_codes


@dataclass(frozen=True, slots=True)
class LiveContextFrame:
    symbol: str
    timeframe: str
    signal_action: SignalAction
    signal_strength: float
    spread_points: float
    spread_block_threshold: float
    spread_reduce_threshold: float
    gate_state: GateState
    gate_reason: str
    risk_disposition: RiskDisposition
    risk_approved: bool
    risk_reason_codes: tuple[str, ...]
    session_allowed: bool
    session_reason: str
    quote_age_seconds: float | None
    terminal_connected: bool | None
    trade_allowed: bool | None
    bridge_stale: bool
    reconciliation_mismatch_count: int
    reconciliation_pending_count: int
    daily_stop_active: bool
    symbol_allowed_today: bool
    open_positions_on_symbol: int
    recent_closed_trades: int
    recent_win_rate: float | None
    recent_realized_pnl: float | None
    news_context_state: str
    source_state_counts: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class FusedOpportunityContext:
    trend_quality: float
    volatility_quality: float
    session_quality: float
    news_context_quality: float
    risk_context_quality: float
    execution_feasibility: float
    spread_penalty: float
    symbol_health: float
    recent_outcome_quality: float
    entry_candidate: bool
    reason_codes: tuple[str, ...]
    operator_summary: str
    operator_action: str
    technical_notes: tuple[str, ...]


def fuse_live_context(frame: LiveContextFrame) -> FusedOpportunityContext:
    reason_codes: list[str] = []
    technical_notes: list[str] = []

    signal_strength = max(0.0, min(abs(float(frame.signal_strength)), 1.0))
    trend_quality = signal_strength
    volatility_quality = 0.45 + min(signal_strength, 0.45)
    if frame.signal_action == SignalAction.HOLD:
        trend_quality = 0.0
        volatility_quality = 0.2
        reason_codes.append("NO_SIGNAL")
        technical_notes.append("Strategy signal is HOLD.")
    elif signal_strength < 0.15:
        trend_quality = signal_strength * 0.5
        volatility_quality = 0.3
        reason_codes.append("LOW_CONVICTION")
        technical_notes.append(f"Signal strength {signal_strength:.3f} below conviction threshold 0.15.")

    session_quality = 1.0 if frame.session_allowed else 0.0
    if not frame.session_allowed:
        reason_codes.append("SESSION_BLOCKED")
        technical_notes.append(f"Session filter blocked symbol: {frame.session_reason}.")

    news_context_quality = _news_quality(frame.news_context_state, frame.gate_state, reason_codes, technical_notes)
    risk_context_quality = _risk_quality(frame, reason_codes, technical_notes)
    execution_feasibility = _execution_quality(frame, reason_codes, technical_notes)
    spread_penalty = _spread_penalty(frame, reason_codes, technical_notes)
    symbol_health = _symbol_health(frame, reason_codes, technical_notes)
    recent_outcome_quality = _recent_outcome_quality(frame)
    entry_candidate = (
        frame.signal_action != SignalAction.HOLD
        and frame.symbol_allowed_today
        and not frame.daily_stop_active
        and frame.gate_state not in {GateState.BLOCK_NEW_ENTRIES, GateState.REVIEW_REQUIRED}
    )
    if not frame.symbol_allowed_today:
        reason_codes.append("SYMBOL_NOT_ALLOWED_TODAY")
    if frame.daily_stop_active:
        reason_codes.append("DAILY_STOP_ACTIVE")

    operator_summary, operator_action = _operator_guidance(
        frame=frame,
        entry_candidate=entry_candidate,
        reason_codes=reason_codes,
    )
    return FusedOpportunityContext(
        trend_quality=max(0.0, min(trend_quality, 1.0)),
        volatility_quality=max(0.0, min(volatility_quality, 1.0)),
        session_quality=max(0.0, min(session_quality, 1.0)),
        news_context_quality=max(0.0, min(news_context_quality, 1.0)),
        risk_context_quality=max(0.0, min(risk_context_quality, 1.0)),
        execution_feasibility=max(0.0, min(execution_feasibility, 1.0)),
        spread_penalty=max(0.0, min(spread_penalty, 1.0)),
        symbol_health=max(0.0, min(symbol_health, 1.0)),
        recent_outcome_quality=max(0.0, min(recent_outcome_quality, 1.0)),
        entry_candidate=entry_candidate,
        reason_codes=tuple(dict.fromkeys(reason_codes)),
        operator_summary=operator_summary,
        operator_action=operator_action,
        technical_notes=tuple(technical_notes),
    )


def _news_quality(
    state: str,
    gate_state: GateState,
    reason_codes: list[str],
    technical_notes: list[str],
) -> float:
    normalized = str(state or "").strip().upper()
    if gate_state == GateState.BLOCK_NEW_ENTRIES:
        reason_codes.append("NEWS_GATE_BLOCKED")
        technical_notes.append("Pretrade/news gate blocked new entries.")
        return 0.0
    if gate_state == GateState.REVIEW_REQUIRED:
        reason_codes.append("NEWS_GATE_REVIEW")
        technical_notes.append("Pretrade/news gate requires review.")
        return 0.2
    if normalized in {"UNAVAILABLE", "STALE_SOURCE", "SOURCE_NOT_POPULATED"}:
        reason_codes.append("WEAK_LIVE_CONTEXT")
        technical_notes.append(f"News context state is {normalized}.")
        return 0.35
    if normalized == "EMPTY_HEALTHY":
        reason_codes.append("EMPTY_NEWS_FALLBACK")
        technical_notes.append("News collector is healthy but empty.")
        return 0.5
    if gate_state == GateState.REDUCE_SIZE:
        reason_codes.append("REDUCE_RISK_CONTEXT")
        return 0.55
    return 0.9


def _risk_quality(
    frame: LiveContextFrame,
    reason_codes: list[str],
    technical_notes: list[str],
) -> float:
    if frame.daily_stop_active:
        technical_notes.append("Daily stop is active.")
        return 0.0
    if frame.risk_approved:
        return 0.9 if frame.risk_disposition == RiskDisposition.ALLOW else 0.7
    if frame.risk_disposition == RiskDisposition.REDUCE_RISK:
        reason_codes.extend(frame.risk_reason_codes)
        technical_notes.append("Risk engine approved only in reduced-risk mode.")
        return 0.55
    if frame.risk_reason_codes:
        reason_codes.extend(frame.risk_reason_codes)
        technical_notes.append(
            "Risk engine blocked entry: " + ",".join(frame.risk_reason_codes[:4])
        )
    return 0.15


def _execution_quality(
    frame: LiveContextFrame,
    reason_codes: list[str],
    technical_notes: list[str],
) -> float:
    score = 1.0
    if frame.terminal_connected is False:
        reason_codes.append("MT5_DISCONNECTED")
        technical_notes.append("MT5 terminal is disconnected.")
        return 0.0
    if frame.trade_allowed is False:
        reason_codes.append("TRADE_NOT_ALLOWED")
        technical_notes.append("MT5 reports trading disabled.")
        return 0.0
    if frame.bridge_stale:
        reason_codes.append("STALE_BRIDGE_MESSAGES")
        technical_notes.append("Bridge state is stale for this symbol.")
        return 0.0
    if frame.reconciliation_mismatch_count > 0:
        reason_codes.append("RECONCILIATION_MISMATCH_PRESENT")
        technical_notes.append("Reconciliation mismatches remain unresolved.")
        score -= 0.4
    if frame.reconciliation_pending_count > 0:
        reason_codes.append("RECONCILIATION_PENDING")
        technical_notes.append("Reconciliation still has pending decisions.")
        score -= 0.15
    if frame.quote_age_seconds is not None and frame.quote_age_seconds > 20:
        reason_codes.append("QUOTE_STALE")
        technical_notes.append("Quote age is elevated.")
        score -= 0.2
    return max(score, 0.0)


def _spread_penalty(
    frame: LiveContextFrame,
    reason_codes: list[str],
    technical_notes: list[str],
) -> float:
    if frame.spread_block_threshold <= 0:
        return 0.0
    spread = float(frame.spread_points)
    block = float(frame.spread_block_threshold)
    reduce = min(float(frame.spread_reduce_threshold), block)
    if spread >= block:
        reason_codes.append("MARKET_SPREAD_ELEVATED")
        technical_notes.append("Spread exceeds block threshold.")
        return 1.0
    if spread >= reduce:
        reason_codes.append("SPREAD_REDUCE_THRESHOLD_EXCEEDED")
        technical_notes.append("Spread exceeds reduced-risk threshold.")
        return min(0.8, max((spread - reduce) / max(block - reduce, 1.0), 0.35))
    return max(0.0, spread / max(block, 1.0) * 0.25)


def _symbol_health(
    frame: LiveContextFrame,
    reason_codes: list[str],
    technical_notes: list[str],
) -> float:
    score = 1.0
    if frame.open_positions_on_symbol > 0:
        score -= 0.15
    if not frame.symbol_allowed_today:
        technical_notes.append("Symbol is disabled for today's entries.")
        score -= 0.75
    if frame.quote_age_seconds is not None and frame.quote_age_seconds > 30:
        score -= 0.2
    if frame.news_context_state in {"UNAVAILABLE", "STALE_SOURCE"}:
        score -= 0.15
    if score < 0.4:
        reason_codes.append("SYMBOL_HEALTH_WEAK")
    return max(score, 0.0)


def _recent_outcome_quality(frame: LiveContextFrame) -> float:
    if frame.recent_closed_trades <= 0 or frame.recent_win_rate is None:
        return 0.5
    pnl_bias = 0.1 if (frame.recent_realized_pnl or 0.0) > 0 else -0.1 if (frame.recent_realized_pnl or 0.0) < 0 else 0.0
    return max(0.0, min(1.0, (float(frame.recent_win_rate) * 0.8) + 0.1 + pnl_bias))


def _operator_guidance(
    *,
    frame: LiveContextFrame,
    entry_candidate: bool,
    reason_codes: list[str],
) -> tuple[str, str]:
    if frame.daily_stop_active:
        return "objetivo diario ya alcanzado", "espera al siguiente dia de trading"
    if not frame.symbol_allowed_today:
        return "este mercado no esta habilitado hoy", "ajusta Symbols hoy si quieres incluirlo"
    if frame.signal_action == SignalAction.HOLD:
        return "sin señal valida todavia", "espera una mejor oportunidad"
    if "MARKET_SPREAD_ELEVATED" in reason_codes or "SPREAD_REDUCE_THRESHOLD_EXCEEDED" in reason_codes:
        return (
            "spread demasiado alto",
            f"espera a que {frame.symbol} mejore su costo de entrada",
        )
    if frame.gate_state == GateState.REDUCE_SIZE:
        return "contexto debil, operar solo con cautela", "espera mejor contexto o riesgo menor"
    if frame.gate_state == GateState.REVIEW_REQUIRED:
        return "contexto en revision", "consulta el detalle tecnico antes de insistir"
    if frame.gate_state == GateState.BLOCK_NEW_ENTRIES:
        return "esperando mejor contexto", "no fuerces entradas hasta que el contexto mejore"
    if not entry_candidate:
        return simplify_reason_text(";".join(reason_codes)), summarize_reason_codes(reason_codes, fallback="espera una mejor oportunidad")
    return "es el mejor mercado disponible ahora", "vigila la entrada y el spread"


__all__ = ["FusedOpportunityContext", "LiveContextFrame", "fuse_live_context"]
