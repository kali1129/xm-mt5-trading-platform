"""Hard guardrails around daily loss, drawdown, loss streaks, and daily PnL stops."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from common.models import AccountSnapshot
from monitoring.performance_tracker import DailyPnLStatus
from settings.models import RiskSettings


@dataclass(slots=True)
class DrawdownGuardResult:
    """Outcome of equity and loss-streak checks."""

    blocked: bool
    reason_codes: list[str] = field(default_factory=list)
    audit_payload: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class DailyPnLGuardResult:
    """Outcome of operator-configurable daily target/loss stop checks."""

    blocked: bool
    close_only_mode: bool
    reason_codes: list[str] = field(default_factory=list)
    audit_payload: dict[str, Any] = field(default_factory=dict)


def evaluate_drawdown_guard(
    *,
    account: AccountSnapshot,
    settings: RiskSettings,
    as_of: datetime,
) -> DrawdownGuardResult:
    """Block entries when drawdown or loss streak rules are breached."""

    reason_codes: list[str] = []
    audit_payload: dict[str, Any] = {
        "equity": account.equity,
        "balance": account.balance,
        "day_start_equity": account.day_start_equity,
        "peak_equity": account.peak_equity,
        "consecutive_losses": account.consecutive_losses,
    }

    if account.day_start_equity <= 0.0:
        return DrawdownGuardResult(
            blocked=True,
            reason_codes=["INVALID_DAY_START_EQUITY"],
            audit_payload=audit_payload,
        )

    daily_loss_pct = max(0.0, account.day_start_equity - account.equity) / account.day_start_equity
    audit_payload["daily_loss_pct"] = daily_loss_pct
    if daily_loss_pct >= settings.max_daily_loss_pct:
        reason_codes.append("MAX_DAILY_LOSS_REACHED")

    reference_peak = account.peak_equity or max(account.day_start_equity, account.equity)
    if reference_peak <= 0.0:
        reason_codes.append("INVALID_PEAK_EQUITY")
    else:
        drawdown_pct = max(0.0, reference_peak - account.equity) / reference_peak
        audit_payload["drawdown_pct"] = drawdown_pct
        if drawdown_pct >= settings.max_drawdown_pct:
            reason_codes.append("MAX_DRAWDOWN_REACHED")

    if settings.max_consecutive_losses > 0 and account.consecutive_losses >= settings.max_consecutive_losses:
        reason_codes.append("MAX_CONSECUTIVE_LOSSES_REACHED")

    if account.last_loss_at is not None and settings.cooldown_after_loss_minutes > 0:
        cooldown_until = account.last_loss_at + timedelta(minutes=settings.cooldown_after_loss_minutes)
        audit_payload["cooldown_until"] = cooldown_until.isoformat()
        if as_of < cooldown_until:
            reason_codes.append("LOSS_COOLDOWN_ACTIVE")

    return DrawdownGuardResult(
        blocked=bool(reason_codes),
        reason_codes=reason_codes,
        audit_payload=audit_payload,
    )


def evaluate_daily_pnl_guard(
    *,
    status: DailyPnLStatus | None,
    symbol: str | None = None,
) -> DailyPnLGuardResult:
    """Block new entries when the operator-configured daily stop state is active."""

    if status is None:
        return DailyPnLGuardResult(
            blocked=False,
            close_only_mode=False,
            reason_codes=[],
            audit_payload={},
        )

    audit_payload = status.to_dict()
    current_symbol = str(symbol or "").strip().upper()
    if current_symbol:
        audit_payload["current_symbol"] = current_symbol
    reason_codes: list[str] = []
    if not status.daily_trading_enabled:
        reason_codes.append("DAILY_TRADING_DISABLED")
    if current_symbol and status.allowed_symbols_today and current_symbol not in status.allowed_symbols_today:
        reason_codes.append("SYMBOL_NOT_ALLOWED_TODAY")
    if status.trading_stopped_for_day:
        reason_codes.append(str(status.stop_reason_code or "DAILY_TRADING_STOPPED"))
    if not reason_codes:
        return DailyPnLGuardResult(
            blocked=False,
            close_only_mode=bool(status.close_only_mode),
            reason_codes=[],
            audit_payload=audit_payload,
        )
    return DailyPnLGuardResult(
        blocked=True,
        close_only_mode=bool(status.close_only_mode),
        reason_codes=reason_codes,
        audit_payload=audit_payload,
    )
