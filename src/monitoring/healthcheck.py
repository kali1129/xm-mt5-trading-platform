"""Health checks for MT5 terminal, account state, and runtime status."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Iterable


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class HealthStatus(StrEnum):
    """Normalized health states."""

    OK = "OK"
    WARN = "WARN"
    CRITICAL = "CRITICAL"


@dataclass(frozen=True, slots=True)
class HealthCheckResult:
    """One health check result with metrics and reason codes."""

    component: str
    status: HealthStatus
    timestamp: datetime
    reason_codes: tuple[str, ...] = ()
    metrics: dict[str, Any] = field(default_factory=dict)
    summary: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", _ensure_utc(self.timestamp))

    def to_dict(self) -> dict[str, Any]:
        return {
            "component": self.component,
            "status": self.status.value,
            "timestamp": self.timestamp.isoformat(),
            "reason_codes": list(self.reason_codes),
            "metrics": dict(self.metrics),
            "summary": self.summary,
        }


@dataclass(frozen=True, slots=True)
class SystemHealthSnapshot:
    """Aggregated system health snapshot."""

    mode: str
    timestamp: datetime
    overall_status: HealthStatus
    checks: tuple[HealthCheckResult, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", _ensure_utc(self.timestamp))

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "timestamp": self.timestamp.isoformat(),
            "overall_status": self.overall_status.value,
            "checks": [check.to_dict() for check in self.checks],
        }


class HealthChecker:
    """Builds deterministic health snapshots across the MT5 ecosystem."""

    def check_mt5_terminal(
        self,
        *,
        connected: bool,
        trade_allowed: bool,
        expert_enabled: bool,
        quote_age_seconds: int | None,
        max_quote_age_seconds: int,
        mode: str,
    ) -> HealthCheckResult:
        reason_codes: list[str] = []
        status = HealthStatus.OK
        if not connected:
            status = HealthStatus.CRITICAL
            reason_codes.append("MT5_TERMINAL_DISCONNECTED")
        if connected and not trade_allowed:
            status = HealthStatus.CRITICAL
            reason_codes.append("ACCOUNT_TRADE_DISABLED")
        if connected and not expert_enabled:
            status = HealthStatus.WARN if status != HealthStatus.CRITICAL else status
            reason_codes.append("EXPERT_ADVISOR_DISABLED")
        if quote_age_seconds is not None and quote_age_seconds > max_quote_age_seconds:
            status = HealthStatus.WARN if status == HealthStatus.OK else status
            reason_codes.append("QUOTE_STALE")
        summary = "MT5 terminal healthy." if not reason_codes else "; ".join(reason_codes)
        return HealthCheckResult(
            component="mt5_terminal",
            status=status,
            timestamp=_utc_now(),
            reason_codes=tuple(reason_codes),
            metrics={
                "connected": connected,
                "trade_allowed": trade_allowed,
                "expert_enabled": expert_enabled,
                "quote_age_seconds": quote_age_seconds,
                "max_quote_age_seconds": max_quote_age_seconds,
                "mode": mode,
            },
            summary=summary,
        )

    def check_account_connectivity(
        self,
        *,
        connected: bool,
        balance: float,
        equity: float,
        free_margin: float,
    ) -> HealthCheckResult:
        reason_codes: list[str] = []
        status = HealthStatus.OK
        if not connected:
            status = HealthStatus.CRITICAL
            reason_codes.append("ACCOUNT_DISCONNECTED")
        if balance <= 0.0 or equity <= 0.0:
            status = HealthStatus.CRITICAL
            reason_codes.append("ACCOUNT_EQUITY_INVALID")
        if free_margin <= 0.0 and status != HealthStatus.CRITICAL:
            status = HealthStatus.WARN
            reason_codes.append("FREE_MARGIN_EXHAUSTED")
        return HealthCheckResult(
            component="account_connectivity",
            status=status,
            timestamp=_utc_now(),
            reason_codes=tuple(reason_codes),
            metrics={
                "connected": connected,
                "balance": balance,
                "equity": equity,
                "free_margin": free_margin,
            },
            summary="Account connectivity healthy." if not reason_codes else "; ".join(reason_codes),
        )

    def check_market_data(
        self,
        *,
        market_timestamp: datetime,
        max_stale_seconds: int,
        spread_points: float,
        max_spread_points: float,
        mode: str,
        now: datetime | None = None,
    ) -> HealthCheckResult:
        reference = _ensure_utc(now or _utc_now())
        age_seconds = max(0.0, (reference - _ensure_utc(market_timestamp)).total_seconds())
        reason_codes: list[str] = []
        status = HealthStatus.OK
        if age_seconds > max_stale_seconds:
            status = HealthStatus.CRITICAL if mode == "live" else HealthStatus.WARN
            reason_codes.append("STALE_MARKET_DATA")
        if spread_points > max_spread_points:
            if status == HealthStatus.OK:
                status = HealthStatus.WARN
            reason_codes.append("SPREAD_ANOMALY")
        return HealthCheckResult(
            component="market_data",
            status=status,
            timestamp=reference,
            reason_codes=tuple(reason_codes),
            metrics={
                "market_timestamp": _ensure_utc(market_timestamp).isoformat(),
                "market_age_seconds": age_seconds,
                "max_stale_seconds": max_stale_seconds,
                "spread_points": spread_points,
                "max_spread_points": max_spread_points,
                "mode": mode,
            },
            summary="Market data healthy." if not reason_codes else "; ".join(reason_codes),
        )

    def check_reconciliation_drift(
        self,
        *,
        internal_positions: int,
        broker_positions: int,
        internal_order_ids: Iterable[str] | None = None,
        broker_order_ids: Iterable[str] | None = None,
    ) -> HealthCheckResult:
        internal_ids = {item for item in (internal_order_ids or [])}
        broker_ids = {item for item in (broker_order_ids or [])}
        reason_codes: list[str] = []
        status = HealthStatus.OK
        if internal_positions != broker_positions:
            status = HealthStatus.WARN
            reason_codes.append("POSITION_COUNT_DRIFT")
        if internal_ids != broker_ids and (internal_ids or broker_ids):
            status = HealthStatus.WARN
            reason_codes.append("ORDER_ID_DRIFT")
        return HealthCheckResult(
            component="reconciliation",
            status=status,
            timestamp=_utc_now(),
            reason_codes=tuple(reason_codes),
            metrics={
                "internal_positions": internal_positions,
                "broker_positions": broker_positions,
                "internal_order_ids": sorted(internal_ids),
                "broker_order_ids": sorted(broker_ids),
            },
            summary="Internal state aligned with broker state." if not reason_codes else "; ".join(reason_codes),
        )

    def check_runtime_mode(self, *, mode: str) -> HealthCheckResult:
        normalized = mode.lower()
        reason_codes = [f"MODE_{normalized.upper()}"]
        summary = "Paper mode active." if normalized == "paper" else (
            "Live mode active." if normalized == "live" else f"{normalized.capitalize()} mode active."
        )
        return HealthCheckResult(
            component="runtime_mode",
            status=HealthStatus.OK,
            timestamp=_utc_now(),
            reason_codes=tuple(reason_codes),
            metrics={"mode": normalized},
            summary=summary,
        )

    def check_control_plane(
        self,
        *,
        component: str,
        enabled: bool,
        available: bool,
        local_only: bool,
        degraded_mode: str,
        reason_codes: Iterable[str],
        workspace: str,
        repo_root: str,
        heartbeat_age_seconds: float | None,
        max_heartbeat_age_seconds: int | None,
    ) -> HealthCheckResult:
        collected_reasons = tuple(str(code) for code in reason_codes)
        if not enabled:
            status = HealthStatus.OK
            summary = "Local control plane disabled."
        elif available:
            status = HealthStatus.OK
            summary = "Local control plane available."
        elif local_only:
            status = HealthStatus.WARN
            summary = f"Local control plane unavailable; degraded mode {degraded_mode} active."
        else:
            status = HealthStatus.CRITICAL
            summary = "Local control plane unavailable."
        return HealthCheckResult(
            component=component,
            status=status,
            timestamp=_utc_now(),
            reason_codes=collected_reasons,
            metrics={
                "enabled": enabled,
                "available": available,
                "local_only": local_only,
                "degraded_mode": degraded_mode,
                "workspace": workspace,
                "repo_root": repo_root,
                "heartbeat_age_seconds": heartbeat_age_seconds,
                "max_heartbeat_age_seconds": max_heartbeat_age_seconds,
            },
            summary=summary,
        )

    def snapshot(self, *, mode: str, checks: Iterable[HealthCheckResult]) -> SystemHealthSnapshot:
        collected = tuple(checks)
        overall = HealthStatus.OK
        if any(check.status == HealthStatus.CRITICAL for check in collected):
            overall = HealthStatus.CRITICAL
        elif any(check.status == HealthStatus.WARN for check in collected):
            overall = HealthStatus.WARN
        return SystemHealthSnapshot(
            mode=mode,
            timestamp=_utc_now(),
            overall_status=overall,
            checks=collected,
        )
