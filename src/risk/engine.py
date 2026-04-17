"""Strict, deterministic risk engine for MT5/XM workflows."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from common.enums import GateState, RiskDisposition, SignalAction
from common.models import AccountSnapshot, FeatureSnapshot, MarketBar, NewsGateDecision, RiskDecision, Signal
from monitoring.performance_tracker import DailyPnLStatus
from risk.drawdown_guard import evaluate_daily_pnl_guard, evaluate_drawdown_guard
from risk.exposure_limits import evaluate_exposure_limits
from risk.kill_switch import evaluate_kill_switch
from risk.position_sizing import build_symbol_risk_profile, calculate_position_size
from risk.risk_overrides import evaluate_risk_overrides
from risk.stops import resolve_stop_levels
from settings.models import RiskSettings


AuditHook = Callable[[str, str, dict[str, Any]], None]


class RiskEngine:
    """Transforms strategy signals into exact bounded intents or explicit denials."""

    def __init__(
        self,
        settings: RiskSettings,
        *,
        audit_hook: AuditHook | None = None,
    ) -> None:
        self.settings = settings
        self.audit_hook = audit_hook

    def _emit_audit(self, event_type: str, trace_id: str, payload: dict[str, Any]) -> None:
        if self.audit_hook is not None:
            self.audit_hook(event_type, trace_id, payload)

    def _block(
        self,
        *,
        signal: Signal,
        reason_codes: list[str],
        audit_payload: dict[str, Any],
    ) -> RiskDecision:
        decision = RiskDecision(
            approved=False,
            action=signal.action,
            symbol=audit_payload.get("symbol"),
            timeframe=None,
            units=0,
            entry_price=None,
            stop_loss=None,
            take_profit=None,
            reason=";".join(reason_codes),
            trace_id=signal.trace_id,
            decision_id=signal.trace_id,
            created_at=None,
            disposition=RiskDisposition.BLOCK,
            reason_codes=reason_codes,
            applied_risk_pct=0.0,
            lots=None,
            audit_payload=audit_payload,
        )
        self._emit_audit("risk_rule_trace", signal.trace_id, audit_payload)
        return decision

    def evaluate(
        self,
        signal: Signal,
        bar: MarketBar,
        account: AccountSnapshot,
        gate: NewsGateDecision,
        session_allowed: bool,
        session_reason: str,
        *,
        snapshot: FeatureSnapshot | None = None,
        daily_pnl_status: DailyPnLStatus | None = None,
        codex_risk_multiplier: float = 1.0,
    ) -> RiskDecision:
        profile = build_symbol_risk_profile(self.settings, bar.symbol)
        audit_payload: dict[str, Any] = {
            "symbol": bar.symbol,
            "timeframe": bar.timeframe,
            "signal_action": signal.action.value,
            "gate_state": gate.state.value,
            "session_allowed": session_allowed,
        }

        if signal.action == SignalAction.HOLD:
            return self._block(
                signal=signal,
                reason_codes=["NO_ENTRY_SIGNAL"],
                audit_payload=audit_payload,
            )

        min_conviction = float(self.settings.min_signal_conviction)
        if min_conviction > 0.0 and float(signal.strength) < min_conviction:
            audit_payload["signal_strength"] = float(signal.strength)
            audit_payload["min_conviction"] = min_conviction
            return self._block(
                signal=signal,
                reason_codes=["SIGNAL_CONVICTION_TOO_LOW"],
                audit_payload=audit_payload,
            )

        kill_switch = evaluate_kill_switch(
            enabled=self.settings.kill_switch_enabled,
            flag_path=self.settings.kill_switch_file,
        )
        audit_payload["kill_switch"] = kill_switch.audit_payload
        if kill_switch.engaged:
            return self._block(
                signal=signal,
                reason_codes=kill_switch.reason_codes,
                audit_payload=audit_payload,
            )

        if not session_allowed:
            audit_payload["external_session_reason"] = session_reason
            return self._block(
                signal=signal,
                reason_codes=["FILTER_SESSION_BLOCKED"],
                audit_payload=audit_payload,
            )

        if gate.state in {GateState.BLOCK_NEW_ENTRIES, GateState.REVIEW_REQUIRED}:
            audit_payload["gate_reason"] = gate.reason
            code = "NEWS_GATE_BLOCKED" if gate.state == GateState.BLOCK_NEW_ENTRIES else "MANUAL_REVIEW_REQUIRED"
            return self._block(
                signal=signal,
                reason_codes=[code],
                audit_payload=audit_payload,
            )

        daily_pnl_guard = evaluate_daily_pnl_guard(status=daily_pnl_status, symbol=bar.symbol)
        audit_payload["daily_pnl_guard"] = daily_pnl_guard.audit_payload
        if daily_pnl_guard.blocked:
            return self._block(
                signal=signal,
                reason_codes=daily_pnl_guard.reason_codes,
                audit_payload=audit_payload,
            )

        exposure = evaluate_exposure_limits(
            bar=bar,
            account=account,
            settings=self.settings,
            profile=profile,
        )
        audit_payload["exposure"] = exposure.audit_payload
        if exposure.blocked:
            return self._block(
                signal=signal,
                reason_codes=exposure.reason_codes,
                audit_payload=audit_payload,
            )

        drawdown = evaluate_drawdown_guard(
            account=account,
            settings=self.settings,
            as_of=bar.timestamp,
        )
        audit_payload["drawdown"] = drawdown.audit_payload
        if drawdown.blocked:
            return self._block(
                signal=signal,
                reason_codes=drawdown.reason_codes,
                audit_payload=audit_payload,
            )

        stop_result = resolve_stop_levels(
            signal=signal,
            bar=bar,
            settings=self.settings,
            profile=profile,
            snapshot=snapshot,
        )
        audit_payload["stops"] = stop_result.audit_payload
        if not stop_result.allowed or stop_result.stop_loss is None or stop_result.take_profit is None:
            return self._block(
                signal=signal,
                reason_codes=stop_result.reason_codes or ["STOP_VALIDATION_FAILED"],
                audit_payload=audit_payload,
            )

        overrides = evaluate_risk_overrides(settings=self.settings, gate=gate)
        audit_payload["overrides"] = overrides.audit_payload
        if overrides.disposition == RiskDisposition.BLOCK or overrides.risk_multiplier <= 0.0:
            return self._block(
                signal=signal,
                reason_codes=overrides.reason_codes,
                audit_payload=audit_payload,
            )

        symbol_exposure = account.symbol_exposure_units.get(bar.symbol, 0)
        # Apply Codex sizing multiplier (always ≤ 1.0, conservative-only)
        _effective_risk_pct = (
            self.settings.max_risk_per_trade_pct
            * overrides.risk_multiplier
            * max(0.2, min(1.0, codex_risk_multiplier))
        )
        sizing = calculate_position_size(
            equity=account.equity,
            risk_pct=_effective_risk_pct,
            entry_price=bar.close,
            stop_loss=stop_result.stop_loss,
            profile=profile,
            min_position_units=self.settings.min_position_units,
            max_position_units=self.settings.max_position_units,
            existing_symbol_exposure_units=symbol_exposure,
        )
        audit_payload["position_sizing"] = sizing.audit_payload
        if not sizing.allowed:
            return self._block(
                signal=signal,
                reason_codes=sizing.reason_codes,
                audit_payload=audit_payload,
            )

        reason_codes = []
        reason_codes.extend(stop_result.reason_codes)
        reason_codes.extend(overrides.reason_codes)
        reason_codes.extend(sizing.reason_codes)
        disposition = overrides.disposition if overrides.disposition == RiskDisposition.REDUCE_RISK else RiskDisposition.ALLOW

        decision = RiskDecision(
            approved=True,
            action=signal.action,
            symbol=bar.symbol,
            timeframe=bar.timeframe,
            units=sizing.units,
            entry_price=bar.close,
            stop_loss=stop_result.stop_loss,
            take_profit=stop_result.take_profit,
            reason=";".join(reason_codes),
            trace_id=signal.trace_id,
            decision_id=signal.trace_id,
            created_at=bar.timestamp,
            disposition=disposition,
            reason_codes=reason_codes,
            applied_risk_pct=sizing.applied_risk_pct,
            lots=sizing.lots,
            audit_payload=audit_payload,
        )
        self._emit_audit("risk_rule_trace", signal.trace_id, audit_payload)
        return decision
