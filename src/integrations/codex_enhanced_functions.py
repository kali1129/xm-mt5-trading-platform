"""Enhanced Codex AI function integrations for spread, regime, debrief, stop/TP, and sizing.

All classes follow the same defensive pattern as CodexMaintenanceAdapter:
- Use CodexFunctionSlotStore for per-function slot management
- Catch all exceptions and return deterministic fallbacks on error
- Record interactions to logs/codex_enhanced_interactions.jsonl
- All methods are synchronous
- Codex is advisory only: failures always fall back gracefully
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from common.clock import utc_now
from common.enums import GateState
from common.jsonl import append_jsonl
from integrations.codex_function_slots import CodexFunction, CodexFunctionSlotStore


_LOG_PATH = Path("logs") / "codex_enhanced_interactions.jsonl"
_logger = logging.getLogger("xm_bot.codex_enhanced")


# ---------------------------------------------------------------------------
# Utility helpers
# ---------------------------------------------------------------------------

def _json_safe(value: Any) -> Any:
    """Recursively make a value JSON-serializable."""
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(v) for v in value]
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if hasattr(value, "value"):  # enums
        return value.value
    return value


def _record_interaction(
    *,
    function_name: str,
    status: str,
    prompt: str,
    response: dict[str, Any] | None,
    fallback_used: bool,
    duration_ms: int,
    error: str | None,
) -> None:
    record = {
        "timestamp": utc_now().isoformat(),
        "function": function_name,
        "status": status,
        "duration_ms": duration_ms,
        "fallback_used": fallback_used,
        "prompt_length": len(prompt),
        "response": _json_safe(response),
        "error": error,
    }
    try:
        append_jsonl(_LOG_PATH, record)
    except OSError as exc:
        _logger.warning("codex_enhanced: failed to write interaction log: %s", exc)


def _call_codex(
    prompt: str,
    *,
    slot_store: CodexFunctionSlotStore | None,
    function: CodexFunction,
    correlation_id: str,
) -> dict[str, Any]:
    """Attempt a Codex call via the configured slot store.

    Returns the parsed JSON dict from Codex, or raises on failure/no transport.
    The slot store provides environment-variable-based API key lookup.

    TODO: wire up actual subprocess/API transport when credentials are ready.
    Until then this raises RuntimeError so callers fall back to deterministic logic.
    """
    if slot_store is None:
        raise RuntimeError("codex_enhanced: slot_store not configured")

    slot = slot_store.acquire_slot(function)
    if slot is None:
        raise RuntimeError(f"codex_enhanced: no available slot for {function.value}")

    api_key = slot.api_key
    if not api_key:
        raise RuntimeError(f"codex_enhanced: slot {slot.slot_id} has no API key configured")

    # TODO: implement actual Codex subprocess/API call using slot.label (CODEX_HOME path)
    # and api_key.  For now, raise so the caller uses deterministic fallback.
    raise RuntimeError(
        f"codex_enhanced: transport not yet wired for {function.value} slot={slot.slot_id}"
    )


# ---------------------------------------------------------------------------
# Return dataclasses
# ---------------------------------------------------------------------------

@dataclass
class SpreadClassification:
    regime: str  # "NORMAL" | "ELEVATED_STABLE" | "SPIKING" | "POST_NEWS_SETTLING"
    gate_state: GateState
    reduce_factor: float
    confidence: float
    reason: str
    source: str = "codex"
    fallback_used: bool = False


@dataclass
class RegimeClassification:
    regime: str  # "TRENDING" | "RANGING" | "TRANSITIONING" | "HIGH_VOLATILITY_BREAKOUT"
    trend_direction: str  # "UP" | "DOWN" | "NEUTRAL"
    confidence: float
    allow_trend_entries: bool
    allow_range_entries: bool
    sizing_multiplier: float
    reason: str
    source: str = "codex"
    fallback_used: bool = False


@dataclass
class TradeDebrief:
    deal_id: str
    outcome: str  # "WIN" | "LOSS" | "BREAKEVEN"
    primary_driver: str
    lessons: list[str]
    confidence: float
    summary: str
    source: str = "codex"
    fallback_used: bool = False


@dataclass
class StopTpReview:
    verdict: str  # "ACCEPT" | "WIDEN_STOP" | "TIGHTEN_TP" | "DEFER"
    adjusted_stop_loss: float | None
    adjusted_take_profit: float | None
    stop_distance_atr: float
    tp_distance_atr: float
    rr_ratio: float
    confidence: float
    reason: str
    source: str = "codex"
    fallback_used: bool = False


@dataclass
class SizingReview:
    risk_multiplier: float  # 0.2 - 1.0
    reason: str
    confidence: float
    reduce_reason: str | None
    source: str = "codex"
    fallback_used: bool = False


# ---------------------------------------------------------------------------
# Class 1: CodexSpreadRegimeGate
# ---------------------------------------------------------------------------

class CodexSpreadRegimeGate:
    """Classifies current spread regime and maps to a GateState."""

    _REGIME_TO_GATE: dict[str, tuple[GateState, float]] = {
        "NORMAL": (GateState.ALLOW, 1.0),
        "ELEVATED_STABLE": (GateState.REDUCE_SIZE, 0.5),
        "SPIKING": (GateState.BLOCK_NEW_ENTRIES, 0.0),
        "POST_NEWS_SETTLING": (GateState.BLOCK_NEW_ENTRIES, 0.0),
    }

    def __init__(
        self,
        *,
        slot_store: CodexFunctionSlotStore | None = None,
        logger: logging.Logger | None = None,
        interaction_log_path: Path | None = None,
    ) -> None:
        self._slot_store = slot_store
        self._logger = logger or _logger
        self._log_path = interaction_log_path or _LOG_PATH

    def classify_spread(
        self,
        *,
        symbol: str,
        spread_points: float,
        atr_points: float,
        configured_max_points: float,
        bar_timestamp: str,
        correlation_id: str | None = None,
    ) -> SpreadClassification:
        started = time.perf_counter()
        safe_atr = max(atr_points, 0.001)
        prompt = (
            f"You are a spread regime classifier for a BTCUSD M5 trading bot.\n\n"
            f"Current spread data:\n"
            f"- Symbol: {symbol}\n"
            f"- Spread points: {spread_points:.1f}\n"
            f"- ATR (points): {safe_atr:.1f}\n"
            f"- Configured max spread: {configured_max_points:.1f}\n"
            f"- Bar timestamp: {bar_timestamp}\n"
            f"- Spread/ATR ratio: {spread_points / safe_atr:.2f}\n\n"
            f"Classify the spread regime as exactly ONE of:\n"
            f"- NORMAL: spread is routine, below 60% of configured max\n"
            f"- ELEVATED_STABLE: spread is above 60% of max but stable, proceed with caution\n"
            f"- SPIKING: spread is above configured max or >2x ATR, do not enter\n"
            f"- POST_NEWS_SETTLING: spread was spiking but returning to normal, wait for stabilization\n\n"
            f'Respond ONLY with valid JSON:\n'
            f'{{"regime": "NORMAL|ELEVATED_STABLE|SPIKING|POST_NEWS_SETTLING", '
            f'"confidence": 0.0-1.0, "reason": "brief explanation under 100 chars"}}'
        )
        try:
            raw = _call_codex(
                prompt,
                slot_store=self._slot_store,
                function=CodexFunction.SPREAD_REGIME_GATE,
                correlation_id=correlation_id or "",
            )
            regime = str(raw.get("regime", "NORMAL")).upper()
            if regime not in self._REGIME_TO_GATE:
                regime = "NORMAL"
            gate_state, reduce_factor = self._REGIME_TO_GATE[regime]
            result = SpreadClassification(
                regime=regime,
                gate_state=gate_state,
                reduce_factor=reduce_factor,
                confidence=float(raw.get("confidence", 0.5)),
                reason=str(raw.get("reason", ""))[:100],
                source="codex",
                fallback_used=False,
            )
            _record_interaction(
                function_name="spread_regime_gate",
                status="success",
                prompt=prompt,
                response=raw,
                fallback_used=False,
                duration_ms=int((time.perf_counter() - started) * 1000),
                error=None,
            )
            return result
        except Exception as exc:
            self._logger.debug("codex_spread_regime_gate error (using fallback): %s", exc)
            fallback = self._deterministic_fallback(
                spread_points=spread_points,
                configured_max_points=configured_max_points,
                atr_points=safe_atr,
            )
            _record_interaction(
                function_name="spread_regime_gate",
                status="fallback",
                prompt=prompt,
                response=None,
                fallback_used=True,
                duration_ms=int((time.perf_counter() - started) * 1000),
                error=str(exc),
            )
            return fallback

    def _deterministic_fallback(
        self,
        *,
        spread_points: float,
        configured_max_points: float,
        atr_points: float,
    ) -> SpreadClassification:
        safe_max = max(configured_max_points, 0.001)
        if spread_points > safe_max or spread_points > atr_points * 2:
            return SpreadClassification(
                regime="SPIKING",
                gate_state=GateState.BLOCK_NEW_ENTRIES,
                reduce_factor=0.0,
                confidence=0.9,
                reason="spread above configured max or >2x ATR",
                source="fallback",
                fallback_used=True,
            )
        if spread_points > safe_max * 0.6:
            return SpreadClassification(
                regime="ELEVATED_STABLE",
                gate_state=GateState.REDUCE_SIZE,
                reduce_factor=0.5,
                confidence=0.8,
                reason="spread above 60% of configured max",
                source="fallback",
                fallback_used=True,
            )
        return SpreadClassification(
            regime="NORMAL",
            gate_state=GateState.ALLOW,
            reduce_factor=1.0,
            confidence=0.9,
            reason="spread within normal range",
            source="fallback",
            fallback_used=True,
        )


# ---------------------------------------------------------------------------
# Class 2: CodexRegimeClassifier
# ---------------------------------------------------------------------------

class CodexRegimeClassifier:
    """Classifies market regime and determines whether trend entries are allowed."""

    def __init__(
        self,
        *,
        slot_store: CodexFunctionSlotStore | None = None,
        logger: logging.Logger | None = None,
        interaction_log_path: Path | None = None,
    ) -> None:
        self._slot_store = slot_store
        self._logger = logger or _logger
        self._log_path = interaction_log_path or _LOG_PATH

    def classify_regime(
        self,
        *,
        symbol: str,
        timeframe: str,
        close: float,
        ema_fast: float,
        ema_slow: float,
        rsi: float,
        atr: float,
        bar_count_in_direction: int,
        recent_highs: list[float],
        recent_lows: list[float],
        correlation_id: str | None = None,
    ) -> RegimeClassification:
        started = time.perf_counter()
        safe_close = max(close, 0.001)
        safe_atr = max(atr, 0.001)
        recent_range = (max(recent_highs) - min(recent_lows)) if recent_highs and recent_lows else safe_atr
        prompt = (
            f"You are a market regime classifier for a BTCUSD M5 scalping bot.\n\n"
            f"Technical snapshot:\n"
            f"- Symbol: {symbol} | Timeframe: {timeframe}\n"
            f"- Close: {close:.2f}\n"
            f"- EMA fast: {ema_fast:.2f} | EMA slow: {ema_slow:.2f}\n"
            f"- EMA separation %: {abs(ema_fast - ema_slow) / safe_close * 100:.3f}%\n"
            f"- RSI(14): {rsi:.1f}\n"
            f"- ATR: {safe_atr:.2f}\n"
            f"- Bars in current direction: {bar_count_in_direction}\n"
            f"- Recent 5-bar range: {recent_range:.2f} ({recent_range / safe_atr:.1f}x ATR)\n\n"
            f"Classify the market regime as exactly ONE of:\n"
            f"- TRENDING: clear directional move, EMAs separated, RSI not in extreme reversal territory\n"
            f"- RANGING: price oscillating, EMAs near-parallel or crossed multiple times, RSI between 40-60\n"
            f"- TRANSITIONING: EMAs recently crossed, unclear direction, avoid new entries\n"
            f"- HIGH_VOLATILITY_BREAKOUT: ATR spike > 2x normal, price moving fast, breakout mode\n\n"
            f"Also identify trend direction (UP if EMA fast > slow, DOWN if opposite, NEUTRAL if transitioning).\n\n"
            f'Respond ONLY with valid JSON:\n'
            f'{{"regime": "...", "trend_direction": "UP|DOWN|NEUTRAL", '
            f'"confidence": 0.0-1.0, "reason": "under 100 chars"}}'
        )
        try:
            raw = _call_codex(
                prompt,
                slot_store=self._slot_store,
                function=CodexFunction.REGIME_CLASSIFIER,
                correlation_id=correlation_id or "",
            )
            regime = str(raw.get("regime", "TRANSITIONING")).upper()
            valid_regimes = {"TRENDING", "RANGING", "TRANSITIONING", "HIGH_VOLATILITY_BREAKOUT"}
            if regime not in valid_regimes:
                regime = "TRANSITIONING"
            trend_direction = str(raw.get("trend_direction", "NEUTRAL")).upper()
            if trend_direction not in {"UP", "DOWN", "NEUTRAL"}:
                trend_direction = "NEUTRAL"
            result = self._build_result(
                regime=regime,
                trend_direction=trend_direction,
                confidence=float(raw.get("confidence", 0.5)),
                reason=str(raw.get("reason", ""))[:100],
                source="codex",
                fallback_used=False,
            )
            _record_interaction(
                function_name="regime_classifier",
                status="success",
                prompt=prompt,
                response=raw,
                fallback_used=False,
                duration_ms=int((time.perf_counter() - started) * 1000),
                error=None,
            )
            return result
        except Exception as exc:
            self._logger.debug("codex_regime_classifier error (using fallback): %s", exc)
            fallback = self._deterministic_fallback(
                ema_fast=ema_fast,
                ema_slow=ema_slow,
                rsi=rsi,
                close=safe_close,
            )
            _record_interaction(
                function_name="regime_classifier",
                status="fallback",
                prompt=prompt,
                response=None,
                fallback_used=True,
                duration_ms=int((time.perf_counter() - started) * 1000),
                error=str(exc),
            )
            return fallback

    @staticmethod
    def _build_result(
        *,
        regime: str,
        trend_direction: str,
        confidence: float,
        reason: str,
        source: str,
        fallback_used: bool,
    ) -> RegimeClassification:
        allow_trend = regime == "TRENDING"
        allow_range = regime == "RANGING"
        sizing_map = {
            "TRENDING": 1.0,
            "HIGH_VOLATILITY_BREAKOUT": 0.7,
            "RANGING": 0.5,
            "TRANSITIONING": 0.5,
        }
        return RegimeClassification(
            regime=regime,
            trend_direction=trend_direction,
            confidence=confidence,
            allow_trend_entries=allow_trend,
            allow_range_entries=allow_range,
            sizing_multiplier=sizing_map.get(regime, 0.5),
            reason=reason,
            source=source,
            fallback_used=fallback_used,
        )

    def _deterministic_fallback(
        self,
        *,
        ema_fast: float,
        ema_slow: float,
        rsi: float,
        close: float,
    ) -> RegimeClassification:
        ema_sep_pct = abs(ema_fast - ema_slow) / max(close, 0.001) * 100
        if ema_fast > ema_slow and 45 <= rsi <= 75:
            return self._build_result(
                regime="TRENDING",
                trend_direction="UP",
                confidence=0.7,
                reason="ema_fast>ema_slow, RSI in range 45-75",
                source="fallback",
                fallback_used=True,
            )
        if ema_fast < ema_slow and 25 <= rsi <= 55:
            return self._build_result(
                regime="TRENDING",
                trend_direction="DOWN",
                confidence=0.7,
                reason="ema_fast<ema_slow, RSI in range 25-55",
                source="fallback",
                fallback_used=True,
            )
        if ema_sep_pct < 0.1:
            return self._build_result(
                regime="RANGING",
                trend_direction="NEUTRAL",
                confidence=0.6,
                reason="EMA separation < 0.1% of close",
                source="fallback",
                fallback_used=True,
            )
        return self._build_result(
            regime="TRANSITIONING",
            trend_direction="NEUTRAL",
            confidence=0.5,
            reason="no clear trend signal",
            source="fallback",
            fallback_used=True,
        )


# ---------------------------------------------------------------------------
# Class 3: CodexPostTradeDebrief
# ---------------------------------------------------------------------------

class CodexPostTradeDebrief:
    """Out-of-band post-trade analysis. Never on the live execution path."""

    def __init__(
        self,
        *,
        slot_store: CodexFunctionSlotStore | None = None,
        logger: logging.Logger | None = None,
        interaction_log_path: Path | None = None,
    ) -> None:
        self._slot_store = slot_store
        self._logger = logger or _logger
        self._log_path = interaction_log_path or _LOG_PATH

    def debrief_closed_trade(
        self,
        *,
        deal_id: str,
        symbol: str,
        side: str,
        entry_price: float,
        exit_price: float,
        stop_loss: float | None,
        take_profit: float | None,
        net_pnl: float,
        volume: float,
        opened_at: str,
        closed_at: str,
        session_label: str | None,
        decision_ref: str | None,
        recent_context: str | None = None,
        correlation_id: str | None = None,
    ) -> TradeDebrief:
        started = time.perf_counter()
        context_line = f"- Context: {recent_context}" if recent_context else ""
        prompt = (
            f"You are a post-trade analyst for a BTCUSD M5 scalping bot. Analyze this closed trade.\n\n"
            f"Trade details:\n"
            f"- Deal: {deal_id} | Side: {side}\n"
            f"- Entry: {entry_price:.2f} | Exit: {exit_price:.2f}\n"
            f"- Stop Loss: {stop_loss} | Take Profit: {take_profit}\n"
            f"- Net P&L: {net_pnl:.2f} USD | Volume: {volume} lots\n"
            f"- Opened: {opened_at} → Closed: {closed_at}\n"
            f"- Session: {session_label or 'unknown'}\n"
            f"{context_line}\n\n"
            f"Classify the PRIMARY driver of this result (win or loss):\n"
            f"- GOOD_ENTRY: correct direction, proper levels, trade worked as planned\n"
            f"- STOP_SWEPT: SL was too tight, price temporarily moved against then reversed\n"
            f"- TP_NOT_REACHED: price went in right direction but fell short of TP\n"
            f"- WRONG_DIRECTION: fundamental mis-read of market direction\n"
            f"- SLIPPAGE_ERODED: technically correct but spread/slippage ate the edge\n"
            f"- SESSION_TIMING: entered during low-liquidity or high-news-risk window\n"
            f"- SPREAD_COST: spread was too wide relative to expected profit\n"
            f"- UNKNOWN: insufficient information\n\n"
            f"Provide 1-3 actionable lessons for the bot operator.\n\n"
            f'Respond ONLY with valid JSON:\n'
            f'{{"outcome": "WIN|LOSS|BREAKEVEN", "primary_driver": "...", '
            f'"lessons": ["lesson1", ...], "confidence": 0.0-1.0, "summary": "under 200 chars"}}'
        )
        try:
            raw = _call_codex(
                prompt,
                slot_store=self._slot_store,
                function=CodexFunction.POST_TRADE_DEBRIEF,
                correlation_id=correlation_id or "",
            )
            outcome = str(raw.get("outcome", "UNKNOWN")).upper()
            if outcome not in {"WIN", "LOSS", "BREAKEVEN"}:
                outcome = "UNKNOWN"
            driver = str(raw.get("primary_driver", "UNKNOWN")).upper()
            valid_drivers = {
                "GOOD_ENTRY", "STOP_SWEPT", "TP_NOT_REACHED", "WRONG_DIRECTION",
                "SLIPPAGE_ERODED", "SESSION_TIMING", "SPREAD_COST", "UNKNOWN",
            }
            if driver not in valid_drivers:
                driver = "UNKNOWN"
            lessons_raw = raw.get("lessons", [])
            lessons = [str(l) for l in lessons_raw[:3]] if isinstance(lessons_raw, list) else []
            result = TradeDebrief(
                deal_id=deal_id,
                outcome=outcome,
                primary_driver=driver,
                lessons=lessons,
                confidence=float(raw.get("confidence", 0.5)),
                summary=str(raw.get("summary", ""))[:200],
                source="codex",
                fallback_used=False,
            )
            _record_interaction(
                function_name="post_trade_debrief",
                status="success",
                prompt=prompt,
                response=raw,
                fallback_used=False,
                duration_ms=int((time.perf_counter() - started) * 1000),
                error=None,
            )
            return result
        except Exception as exc:
            self._logger.debug("codex_post_trade_debrief error (using fallback): %s", exc)
            fallback = self._deterministic_fallback(
                deal_id=deal_id,
                net_pnl=net_pnl,
                exit_price=exit_price,
                stop_loss=stop_loss,
            )
            _record_interaction(
                function_name="post_trade_debrief",
                status="fallback",
                prompt=prompt,
                response=None,
                fallback_used=True,
                duration_ms=int((time.perf_counter() - started) * 1000),
                error=str(exc),
            )
            return fallback

    @staticmethod
    def _deterministic_fallback(
        *,
        deal_id: str,
        net_pnl: float,
        exit_price: float,
        stop_loss: float | None,
    ) -> TradeDebrief:
        if net_pnl > 0:
            return TradeDebrief(
                deal_id=deal_id,
                outcome="WIN",
                primary_driver="GOOD_ENTRY",
                lessons=[],
                confidence=0.5,
                summary=f"Trade closed with profit {net_pnl:.2f}",
                source="fallback",
                fallback_used=True,
            )
        if (
            net_pnl < 0
            and stop_loss is not None
            and abs(exit_price - stop_loss) < abs(net_pnl) * 0.1
        ):
            return TradeDebrief(
                deal_id=deal_id,
                outcome="LOSS",
                primary_driver="STOP_SWEPT",
                lessons=["Consider widening stop loss slightly"],
                confidence=0.5,
                summary=f"Trade closed near stop loss, P&L {net_pnl:.2f}",
                source="fallback",
                fallback_used=True,
            )
        if net_pnl < 0:
            return TradeDebrief(
                deal_id=deal_id,
                outcome="LOSS",
                primary_driver="WRONG_DIRECTION",
                lessons=["Review entry signal quality"],
                confidence=0.5,
                summary=f"Trade closed at loss {net_pnl:.2f}",
                source="fallback",
                fallback_used=True,
            )
        return TradeDebrief(
            deal_id=deal_id,
            outcome="BREAKEVEN",
            primary_driver="UNKNOWN",
            lessons=[],
            confidence=0.4,
            summary=f"Trade near breakeven, P&L {net_pnl:.2f}",
            source="fallback",
            fallback_used=True,
        )


# ---------------------------------------------------------------------------
# Class 4: CodexStopTpAdvisor
# ---------------------------------------------------------------------------

class CodexStopTpAdvisor:
    """Reviews stop/TP levels for structural validity before order placement.

    Conservative-only principle: adjustments may only widen stops or tighten TP.
    """

    def __init__(
        self,
        *,
        slot_store: CodexFunctionSlotStore | None = None,
        logger: logging.Logger | None = None,
        interaction_log_path: Path | None = None,
    ) -> None:
        self._slot_store = slot_store
        self._logger = logger or _logger
        self._log_path = interaction_log_path or _LOG_PATH

    def review_stop_levels(
        self,
        *,
        symbol: str,
        side: str,
        entry_price: float,
        stop_loss: float,
        take_profit: float,
        atr: float,
        recent_high: float,
        recent_low: float,
        spread_points: float,
        correlation_id: str | None = None,
    ) -> StopTpReview:
        started = time.perf_counter()
        safe_atr = max(atr, 0.001)
        stop_dist = abs(entry_price - stop_loss)
        tp_dist = abs(take_profit - entry_price)
        rr = tp_dist / max(stop_dist, 0.001)
        prompt = (
            f"You are a stop/TP placement advisor for a BTCUSD M5 scalping bot.\n\n"
            f"Proposed trade levels:\n"
            f"- Symbol: {symbol} | Side: {side}\n"
            f"- Entry: {entry_price:.2f}\n"
            f"- Stop Loss: {stop_loss:.2f} (distance: {stop_dist:.2f} = {stop_dist / safe_atr:.1f}x ATR)\n"
            f"- Take Profit: {take_profit:.2f} (distance: {tp_dist:.2f} = {tp_dist / safe_atr:.1f}x ATR)\n"
            f"- ATR(14): {safe_atr:.2f}\n"
            f"- Recent 20-bar high: {recent_high:.2f} | Recent 20-bar low: {recent_low:.2f}\n"
            f"- Spread: {spread_points:.1f} points\n"
            f"- R:R ratio: {rr:.2f}\n\n"
            f"Review the stop/TP placement and give ONE verdict:\n"
            f"- ACCEPT: levels are structurally sound\n"
            f"- WIDEN_STOP: stop is too close to entry (< 0.8x ATR), suggest moving it wider\n"
            f"- TIGHTEN_TP: TP is unrealistically far (> 4x ATR for M5), suggest a closer target\n"
            f"- DEFER: levels are so poor the trade should not be taken\n\n"
            f"If WIDEN_STOP, provide adjusted_stop_loss that is AT LEAST 1.0x ATR from entry.\n"
            f"If TIGHTEN_TP, provide adjusted_take_profit that is maximum 3x ATR from entry.\n"
            f"IMPORTANT: never suggest a tighter stop or a further TP — only conservative adjustments.\n\n"
            f'Respond ONLY with valid JSON:\n'
            f'{{"verdict": "ACCEPT|WIDEN_STOP|TIGHTEN_TP|DEFER", '
            f'"adjusted_stop_loss": null_or_float, "adjusted_take_profit": null_or_float, '
            f'"confidence": 0.0-1.0, "reason": "under 100 chars"}}'
        )
        try:
            raw = _call_codex(
                prompt,
                slot_store=self._slot_store,
                function=CodexFunction.STOP_TP_ADVISOR,
                correlation_id=correlation_id or "",
            )
            verdict = str(raw.get("verdict", "ACCEPT")).upper()
            if verdict not in {"ACCEPT", "WIDEN_STOP", "TIGHTEN_TP", "DEFER"}:
                verdict = "ACCEPT"
            adj_sl_raw = raw.get("adjusted_stop_loss")
            adj_tp_raw = raw.get("adjusted_take_profit")
            adj_sl: float | None = float(adj_sl_raw) if adj_sl_raw is not None else None
            adj_tp: float | None = float(adj_tp_raw) if adj_tp_raw is not None else None

            # Enforce conservative-only principle
            if adj_sl is not None and verdict == "WIDEN_STOP":
                # For BUY: SL must be lower (further away); for SELL: SL must be higher
                side_upper = side.upper()
                if side_upper in ("BUY", "LONG"):
                    adj_sl = min(adj_sl, stop_loss)   # more conservative = further below entry
                elif side_upper in ("SELL", "SHORT"):
                    adj_sl = max(adj_sl, stop_loss)   # more conservative = further above entry
            if adj_tp is not None and verdict == "TIGHTEN_TP":
                side_upper = side.upper()
                if side_upper in ("BUY", "LONG"):
                    adj_tp = min(adj_tp, take_profit)  # closer = lower TP for buys
                elif side_upper in ("SELL", "SHORT"):
                    adj_tp = max(adj_tp, take_profit)  # closer = higher TP for sells

            result = StopTpReview(
                verdict=verdict,
                adjusted_stop_loss=adj_sl,
                adjusted_take_profit=adj_tp,
                stop_distance_atr=stop_dist / safe_atr,
                tp_distance_atr=tp_dist / safe_atr,
                rr_ratio=rr,
                confidence=float(raw.get("confidence", 0.5)),
                reason=str(raw.get("reason", ""))[:100],
                source="codex",
                fallback_used=False,
            )
            _record_interaction(
                function_name="stop_tp_advisor",
                status="success",
                prompt=prompt,
                response=raw,
                fallback_used=False,
                duration_ms=int((time.perf_counter() - started) * 1000),
                error=None,
            )
            return result
        except Exception as exc:
            self._logger.debug("codex_stop_tp_advisor error (using fallback): %s", exc)
            # Conservative default: always ACCEPT current levels
            fallback = StopTpReview(
                verdict="ACCEPT",
                adjusted_stop_loss=None,
                adjusted_take_profit=None,
                stop_distance_atr=stop_dist / safe_atr,
                tp_distance_atr=tp_dist / safe_atr,
                rr_ratio=rr,
                confidence=0.5,
                reason="fallback: accepting current levels",
                source="fallback",
                fallback_used=True,
            )
            _record_interaction(
                function_name="stop_tp_advisor",
                status="fallback",
                prompt=prompt,
                response=None,
                fallback_used=True,
                duration_ms=int((time.perf_counter() - started) * 1000),
                error=str(exc),
            )
            return fallback


# ---------------------------------------------------------------------------
# Class 5: CodexTradeSizingReview
# ---------------------------------------------------------------------------

class CodexTradeSizingReview:
    """Advises a risk multiplier [0.2, 1.0] based on account state and regime.

    The multiplier is always in [0.2, 1.0]. The caller must use:
        effective_multiplier = min(codex_multiplier, deterministic_multiplier)
    """

    def __init__(
        self,
        *,
        slot_store: CodexFunctionSlotStore | None = None,
        logger: logging.Logger | None = None,
        interaction_log_path: Path | None = None,
    ) -> None:
        self._slot_store = slot_store
        self._logger = logger or _logger
        self._log_path = interaction_log_path or _LOG_PATH

    def review_sizing(
        self,
        *,
        symbol: str,
        daily_pnl_usd: float,
        daily_pnl_pct: float,
        consecutive_losses: int,
        consecutive_wins: int,
        open_positions: int,
        regime: str | None,
        current_risk_pct: float,
        equity: float,
        correlation_id: str | None = None,
    ) -> SizingReview:
        started = time.perf_counter()
        prompt = (
            f"You are a position sizing advisor for a BTCUSD M5 scalping bot.\n\n"
            f"Current account state:\n"
            f"- Symbol: {symbol}\n"
            f"- Equity: ${equity:.2f}\n"
            f"- Daily P&L: {daily_pnl_usd:+.2f} USD ({daily_pnl_pct:+.2f}%)\n"
            f"- Consecutive losses: {consecutive_losses}\n"
            f"- Consecutive wins: {consecutive_wins}\n"
            f"- Open positions: {open_positions}\n"
            f"- Market regime: {regime or 'unknown'}\n"
            f"- Base risk per trade: {current_risk_pct:.2%}\n\n"
            f"Advise a risk multiplier between 0.2 and 1.0 (NEVER above 1.0):\n"
            f"- 1.0: conditions are normal, full risk allowed\n"
            f"- 0.7: mild caution (e.g., 2 consecutive losses OR daily P&L -0.5% to -1%)\n"
            f"- 0.5: moderate caution (e.g., 3 consecutive losses OR daily P&L -1% to -2%)\n"
            f"- 0.3: high caution (e.g., 4+ consecutive losses OR daily P&L worse than -2%)\n"
            f"- 0.2: defensive mode (severe drawdown or very adverse conditions)\n\n"
            f"Never suggest a multiplier above 1.0. When in doubt, reduce.\n\n"
            f'Respond ONLY with valid JSON:\n'
            f'{{"risk_multiplier": 0.2-1.0, "reason": "under 100 chars", "confidence": 0.0-1.0}}'
        )
        try:
            raw = _call_codex(
                prompt,
                slot_store=self._slot_store,
                function=CodexFunction.TRADE_SIZING_REVIEW,
                correlation_id=correlation_id or "",
            )
            multiplier = float(raw.get("risk_multiplier", 1.0))
            multiplier = max(0.2, min(1.0, multiplier))  # clamp strictly
            reason = str(raw.get("reason", ""))[:100]
            result = SizingReview(
                risk_multiplier=multiplier,
                reason=reason,
                confidence=float(raw.get("confidence", 0.5)),
                reduce_reason=reason if multiplier < 1.0 else None,
                source="codex",
                fallback_used=False,
            )
            _record_interaction(
                function_name="trade_sizing_review",
                status="success",
                prompt=prompt,
                response=raw,
                fallback_used=False,
                duration_ms=int((time.perf_counter() - started) * 1000),
                error=None,
            )
            return result
        except Exception as exc:
            self._logger.debug("codex_trade_sizing_review error (using fallback): %s", exc)
            fallback = self._deterministic_fallback(consecutive_losses=consecutive_losses)
            _record_interaction(
                function_name="trade_sizing_review",
                status="fallback",
                prompt=prompt,
                response=None,
                fallback_used=True,
                duration_ms=int((time.perf_counter() - started) * 1000),
                error=str(exc),
            )
            return fallback

    @staticmethod
    def _deterministic_fallback(*, consecutive_losses: int) -> SizingReview:
        if consecutive_losses <= 1:
            multiplier, reason = 1.0, "0-1 consecutive losses: full size"
        elif consecutive_losses == 2:
            multiplier, reason = 0.7, "2 consecutive losses: mild caution"
        elif consecutive_losses == 3:
            multiplier, reason = 0.5, "3 consecutive losses: moderate caution"
        else:
            multiplier, reason = 0.3, f"{consecutive_losses} consecutive losses: high caution"
        return SizingReview(
            risk_multiplier=multiplier,
            reason=reason,
            confidence=0.8,
            reduce_reason=reason if multiplier < 1.0 else None,
            source="fallback",
            fallback_used=True,
        )


# ---------------------------------------------------------------------------
# Exports
# ---------------------------------------------------------------------------

__all__ = [
    "CodexSpreadRegimeGate",
    "CodexRegimeClassifier",
    "CodexPostTradeDebrief",
    "CodexStopTpAdvisor",
    "CodexTradeSizingReview",
    "SpreadClassification",
    "RegimeClassification",
    "TradeDebrief",
    "StopTpReview",
    "SizingReview",
]
