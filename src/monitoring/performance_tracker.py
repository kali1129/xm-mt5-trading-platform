"""In-memory performance counters plus persistent daily PnL stop management."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, tzinfo
import json
from math import isfinite
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from common.enums import GateState, OrderStatus
from common.models import ClosedTradeEvent


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _safe_timezone(name: str) -> tzinfo:
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        return UTC


def _utc_isoformat(value: datetime | None) -> str | None:
    return None if value is None else _ensure_utc(value).isoformat()


def _coerce_positive_usd(value: float | int | str | None) -> float | None:
    if value is None:
        return None
    amount = float(value)
    if not isfinite(amount) or amount <= 0.0:
        raise ValueError("USD_AMOUNT_INVALID")
    return round(amount, 2)


def _normalize_symbols(symbols: list[str] | tuple[str, ...] | set[str] | None) -> tuple[str, ...]:
    normalized: list[str] = []
    seen: set[str] = set()
    for raw_value in symbols or ():
        symbol = str(raw_value).strip().upper()
        if not symbol or symbol in seen:
            continue
        seen.add(symbol)
        normalized.append(symbol)
    return tuple(normalized)


@dataclass(frozen=True, slots=True)
class DailyPnLStatus:
    """Persistent operator-configurable daily PnL stop state."""

    trading_day: str
    timezone: str
    daily_profit_target_usd: float
    daily_loss_limit_usd: float
    today_pnl_realized_usd: float
    daily_trading_enabled: bool
    allowed_symbols_today: tuple[str, ...]
    configured_symbols: tuple[str, ...]
    trading_stopped_for_day: bool
    stop_reason_code: str | None
    stop_triggered_at: datetime | None
    last_reset_at: datetime
    last_updated_at: datetime
    profit_target_source: str = "default"
    loss_limit_source: str = "default"
    target_override_usd: float | None = None
    loss_limit_override_usd: float | None = None
    changed_by: str | None = None
    source_channel: str | None = None
    close_only_mode: bool = True
    resume_on_next_day: bool = True
    processed_trade_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "stop_triggered_at", None if self.stop_triggered_at is None else _ensure_utc(self.stop_triggered_at))
        object.__setattr__(self, "last_reset_at", _ensure_utc(self.last_reset_at))
        object.__setattr__(self, "last_updated_at", _ensure_utc(self.last_updated_at))
        object.__setattr__(self, "allowed_symbols_today", _normalize_symbols(self.allowed_symbols_today))
        object.__setattr__(self, "configured_symbols", _normalize_symbols(self.configured_symbols))
        object.__setattr__(self, "processed_trade_ids", tuple(str(item) for item in self.processed_trade_ids))

    @property
    def remaining_profit_to_target_usd(self) -> float:
        return max(0.0, round(self.daily_profit_target_usd - self.today_pnl_realized_usd, 2))

    @property
    def remaining_loss_capacity_usd(self) -> float:
        return max(0.0, round(self.daily_loss_limit_usd + min(0.0, self.today_pnl_realized_usd), 2))

    def to_dict(self) -> dict[str, Any]:
        return {
            "trading_day": self.trading_day,
            "timezone": self.timezone,
            "daily_profit_target_usd": self.daily_profit_target_usd,
            "daily_loss_limit_usd": self.daily_loss_limit_usd,
            "today_pnl_realized_usd": round(self.today_pnl_realized_usd, 2),
            "daily_trading_enabled": self.daily_trading_enabled,
            "allowed_symbols_today": list(self.allowed_symbols_today),
            "configured_symbols": list(self.configured_symbols),
            "trading_stopped_for_day": self.trading_stopped_for_day,
            "stop_reason_code": self.stop_reason_code,
            "stop_triggered_at": _utc_isoformat(self.stop_triggered_at),
            "last_reset_at": self.last_reset_at.isoformat(),
            "last_updated_at": self.last_updated_at.isoformat(),
            "profit_target_source": self.profit_target_source,
            "loss_limit_source": self.loss_limit_source,
            "target_override_usd": self.target_override_usd,
            "loss_limit_override_usd": self.loss_limit_override_usd,
            "changed_by": self.changed_by,
            "source_channel": self.source_channel,
            "close_only_mode": self.close_only_mode,
            "resume_on_next_day": self.resume_on_next_day,
            "remaining_profit_to_target_usd": self.remaining_profit_to_target_usd,
            "remaining_loss_capacity_usd": self.remaining_loss_capacity_usd,
            "processed_trade_ids": list(self.processed_trade_ids),
        }


@dataclass(frozen=True, slots=True)
class DailyPnLEvent:
    """One auditable daily PnL state transition."""

    event_type: str
    trading_day: str
    timestamp: datetime
    summary: str
    reason_code: str
    payload: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", _ensure_utc(self.timestamp))

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_type": self.event_type,
            "trading_day": self.trading_day,
            "timestamp": self.timestamp.isoformat(),
            "summary": self.summary,
            "reason_code": self.reason_code,
            "payload": dict(self.payload),
        }


class DailyPnLManager:
    """Persists daily PnL targets, limits, realized PnL, and stop state."""

    def __init__(
        self,
        *,
        state_path: Path,
        timezone: str,
        default_daily_profit_target_usd: float,
        default_daily_loss_limit_usd: float,
        close_only_mode: bool = True,
        configured_symbols: tuple[str, ...] = (),
    ) -> None:
        self.state_path = state_path
        self.timezone = timezone
        self.default_daily_profit_target_usd = _coerce_positive_usd(default_daily_profit_target_usd) or 0.0
        self.default_daily_loss_limit_usd = _coerce_positive_usd(default_daily_loss_limit_usd) or 0.0
        self.close_only_mode = bool(close_only_mode)
        self.configured_symbols = _normalize_symbols(configured_symbols)
        self._timezone_info = _safe_timezone(timezone)

    @classmethod
    def from_settings(cls, settings: Any) -> "DailyPnLManager":
        return cls(
            state_path=settings.risk.daily_pnl_state_file,
            timezone=settings.app.timezone,
            default_daily_profit_target_usd=settings.risk.default_daily_profit_target_usd,
            default_daily_loss_limit_usd=settings.risk.default_daily_loss_limit_usd,
            close_only_mode=settings.risk.daily_stop_close_only_mode,
            configured_symbols=tuple(settings.risk.allowed_symbols),
        )

    def snapshot(self, *, reference_time: datetime | None = None) -> DailyPnLStatus:
        status, _events = self.ensure_current_day(reference_time=reference_time)
        return status

    def load_persisted_status(self) -> DailyPnLStatus | None:
        return self._load_status()

    def ensure_current_day(self, *, reference_time: datetime | None = None) -> tuple[DailyPnLStatus, list[DailyPnLEvent]]:
        reference = _ensure_utc(reference_time or _utc_now())
        trading_day = self._trading_day(reference)
        status = self._load_status()
        # Never downgrade to an earlier trading day — broker/bar timestamps can lag
        # behind the coordinator clock (e.g. MT5 server at UTC+N sends stale bar
        # timestamps that appear to be yesterday).  If we already have a persisted
        # status for a LATER day, keep it and return no events.
        if status is not None and trading_day < status.trading_day:
            return status, []
        if status is None or status.trading_day != trading_day:
            status = self._default_status(reference=reference, trading_day=trading_day)
            self._persist(status)
            return status, [
                DailyPnLEvent(
                    event_type="TRADING_DAY_RESET",
                    trading_day=trading_day,
                    timestamp=reference,
                    summary=(
                        "Trading-day state reset. New entries may resume if runtime safety checks pass, "
                        f"trading remains enabled, and allowed symbols default to {', '.join(status.allowed_symbols_today) or 'configured symbols'}."
                    ),
                    reason_code="TRADING_DAY_RESET",
                    payload=status.to_dict(),
                )
            ]
        normalized_allowed = tuple(symbol for symbol in status.allowed_symbols_today if symbol in self.configured_symbols)
        if not normalized_allowed:
            normalized_allowed = self.configured_symbols
        if (
            status.configured_symbols != self.configured_symbols
            or normalized_allowed != status.allowed_symbols_today
        ):
            status = self._replace_status(
                status,
                configured_symbols=self.configured_symbols,
                allowed_symbols_today=normalized_allowed,
                last_updated_at=reference,
            )
            self._persist(status)
        return status, []

    def set_daily_profit_target(
        self,
        *,
        amount_usd: float,
        changed_by: str,
        source_channel: str,
        correlation_id: str,
        reference_time: datetime | None = None,
    ) -> tuple[DailyPnLStatus, list[DailyPnLEvent]]:
        target = _coerce_positive_usd(amount_usd)
        reference = _ensure_utc(reference_time or _utc_now())
        status, events = self.ensure_current_day(reference_time=reference)
        updated = self._replace_status(
            status,
            target_override_usd=target,
            changed_by=changed_by,
            source_channel=source_channel,
            last_updated_at=reference,
        )
        events.append(
            DailyPnLEvent(
                event_type="DAILY_TARGET_CHANGED",
                trading_day=updated.trading_day,
                timestamp=reference,
                summary=f"Daily profit target set to ${target:.2f}.",
                reason_code="DAILY_TARGET_CHANGED",
                payload={
                    "correlation_id": correlation_id,
                    "changed_by": changed_by,
                    "source_channel": source_channel,
                    "daily_profit_target_usd": updated.daily_profit_target_usd,
                    "today_pnl_realized_usd": updated.today_pnl_realized_usd,
                },
            )
        )
        evaluated, stop_events = self._evaluate_stop(updated, reference_time=reference)
        self._persist(evaluated)
        return evaluated, events + stop_events

    def set_daily_loss_limit(
        self,
        *,
        amount_usd: float,
        changed_by: str,
        source_channel: str,
        correlation_id: str,
        reference_time: datetime | None = None,
    ) -> tuple[DailyPnLStatus, list[DailyPnLEvent]]:
        loss_limit = _coerce_positive_usd(amount_usd)
        reference = _ensure_utc(reference_time or _utc_now())
        status, events = self.ensure_current_day(reference_time=reference)
        updated = self._replace_status(
            status,
            loss_limit_override_usd=loss_limit,
            changed_by=changed_by,
            source_channel=source_channel,
            last_updated_at=reference,
        )
        events.append(
            DailyPnLEvent(
                event_type="DAILY_LOSS_LIMIT_CHANGED",
                trading_day=updated.trading_day,
                timestamp=reference,
                summary=f"Daily loss limit set to ${loss_limit:.2f}.",
                reason_code="DAILY_LOSS_LIMIT_CHANGED",
                payload={
                    "correlation_id": correlation_id,
                    "changed_by": changed_by,
                    "source_channel": source_channel,
                    "daily_loss_limit_usd": updated.daily_loss_limit_usd,
                    "today_pnl_realized_usd": updated.today_pnl_realized_usd,
                },
            )
        )
        evaluated, stop_events = self._evaluate_stop(updated, reference_time=reference)
        self._persist(evaluated)
        return evaluated, events + stop_events

    def set_daily_trading_enabled(
        self,
        *,
        enabled: bool,
        changed_by: str,
        source_channel: str,
        correlation_id: str,
        reference_time: datetime | None = None,
    ) -> tuple[DailyPnLStatus, list[DailyPnLEvent]]:
        reference = _ensure_utc(reference_time or _utc_now())
        status, events = self.ensure_current_day(reference_time=reference)
        updated = self._replace_status(
            status,
            daily_trading_enabled=bool(enabled),
            changed_by=changed_by,
            source_channel=source_channel,
            last_updated_at=reference,
        )
        event_type = "DAILY_TRADING_ENABLED" if enabled else "DAILY_TRADING_DISABLED"
        summary = (
            "Trading manually enabled for the current trading day. New entries still require runtime safety checks."
            if enabled
            else "Trading manually disabled for the current trading day. New entries remain blocked until the next trading-day reset or a new enable action."
        )
        events.append(
            DailyPnLEvent(
                event_type=event_type,
                trading_day=updated.trading_day,
                timestamp=reference,
                summary=summary,
                reason_code=event_type,
                payload={
                    "correlation_id": correlation_id,
                    "changed_by": changed_by,
                    "source_channel": source_channel,
                    "daily_trading_enabled": updated.daily_trading_enabled,
                    "allowed_symbols_today": list(updated.allowed_symbols_today),
                },
            )
        )
        self._persist(updated)
        return updated, events

    def set_allowed_symbols_today(
        self,
        *,
        symbols: list[str] | tuple[str, ...] | set[str],
        changed_by: str,
        source_channel: str,
        correlation_id: str,
        reference_time: datetime | None = None,
    ) -> tuple[DailyPnLStatus, list[DailyPnLEvent]]:
        requested_symbols = _normalize_symbols(symbols)
        if not requested_symbols:
            raise ValueError("ALLOWED_SYMBOLS_REQUIRED")
        invalid_symbols = tuple(symbol for symbol in requested_symbols if symbol not in self.configured_symbols)
        if invalid_symbols:
            raise ValueError("ALLOWED_SYMBOLS_OUT_OF_BOUNDS")
        reference = _ensure_utc(reference_time or _utc_now())
        status, events = self.ensure_current_day(reference_time=reference)
        updated = self._replace_status(
            status,
            allowed_symbols_today=requested_symbols,
            changed_by=changed_by,
            source_channel=source_channel,
            last_updated_at=reference,
        )
        events.append(
            DailyPnLEvent(
                event_type="ALLOWED_SYMBOLS_TODAY_CHANGED",
                trading_day=updated.trading_day,
                timestamp=reference,
                summary=(
                    "Allowed symbols for the current trading day set to "
                    f"{', '.join(updated.allowed_symbols_today)}."
                ),
                reason_code="ALLOWED_SYMBOLS_TODAY_CHANGED",
                payload={
                    "correlation_id": correlation_id,
                    "changed_by": changed_by,
                    "source_channel": source_channel,
                    "allowed_symbols_today": list(updated.allowed_symbols_today),
                    "configured_symbols": list(updated.configured_symbols),
                },
            )
        )
        self._persist(updated)
        return updated, events

    def sync_realized_pnl(
        self,
        *,
        today_pnl_realized_usd: float,
        reference_time: datetime | None = None,
        changed_by: str = "runtime",
        source_channel: str = "runtime",
    ) -> tuple[DailyPnLStatus, list[DailyPnLEvent]]:
        reference = _ensure_utc(reference_time or _utc_now())
        status, events = self.ensure_current_day(reference_time=reference)
        realized = round(float(today_pnl_realized_usd), 2)
        if realized == round(status.today_pnl_realized_usd, 2):
            return status, events
        updated = self._replace_status(
            status,
            today_pnl_realized_usd=realized,
            changed_by=changed_by,
            source_channel=source_channel,
            last_updated_at=reference,
        )
        evaluated, stop_events = self._evaluate_stop(updated, reference_time=reference)
        self._persist(evaluated)
        return evaluated, events + stop_events

    def record_closed_trade(
        self,
        event: ClosedTradeEvent,
        *,
        changed_by: str = "runtime",
        source_channel: str = "runtime",
    ) -> tuple[DailyPnLStatus, list[DailyPnLEvent]]:
        reference = event.closed_at
        status, events = self.ensure_current_day(reference_time=reference)
        if event.deal_id in status.processed_trade_ids:
            return status, events
        processed_trade_ids = (*status.processed_trade_ids, event.deal_id)
        if len(processed_trade_ids) > 500:
            processed_trade_ids = processed_trade_ids[-500:]
        updated = self._replace_status(
            status,
            today_pnl_realized_usd=round(status.today_pnl_realized_usd + float(event.net_pnl), 2),
            processed_trade_ids=processed_trade_ids,
            changed_by=changed_by,
            source_channel=source_channel,
            last_updated_at=reference,
        )
        evaluated, stop_events = self._evaluate_stop(updated, reference_time=reference)
        self._persist(evaluated)
        return evaluated, events + stop_events

    def _evaluate_stop(
        self,
        status: DailyPnLStatus,
        *,
        reference_time: datetime,
    ) -> tuple[DailyPnLStatus, list[DailyPnLEvent]]:
        if status.trading_stopped_for_day:
            return status, []
        if status.today_pnl_realized_usd >= status.daily_profit_target_usd:
            updated = self._replace_status(
                status,
                trading_stopped_for_day=True,
                stop_reason_code="DAILY_PROFIT_TARGET_REACHED",
                stop_triggered_at=reference_time,
                last_updated_at=reference_time,
            )
            return updated, [
                DailyPnLEvent(
                    event_type="DAILY_PROFIT_TARGET_REACHED",
                    trading_day=updated.trading_day,
                    timestamp=reference_time,
                    summary=(
                        f"Daily profit target reached at ${updated.today_pnl_realized_usd:.2f}. "
                        "New trades are stopped for today."
                    ),
                    reason_code="DAILY_PROFIT_TARGET_REACHED",
                    payload=updated.to_dict(),
                )
            ]
        if status.today_pnl_realized_usd <= -status.daily_loss_limit_usd:
            updated = self._replace_status(
                status,
                trading_stopped_for_day=True,
                stop_reason_code="DAILY_LOSS_LIMIT_REACHED",
                stop_triggered_at=reference_time,
                last_updated_at=reference_time,
            )
            return updated, [
                DailyPnLEvent(
                    event_type="DAILY_LOSS_LIMIT_REACHED",
                    trading_day=updated.trading_day,
                    timestamp=reference_time,
                    summary=(
                        f"Daily loss limit reached at ${updated.today_pnl_realized_usd:.2f}. "
                        "New trades are stopped for today."
                    ),
                    reason_code="DAILY_LOSS_LIMIT_REACHED",
                    payload=updated.to_dict(),
                )
            ]
        return status, []

    def _default_status(self, *, reference: datetime, trading_day: str) -> DailyPnLStatus:
        return DailyPnLStatus(
            trading_day=trading_day,
            timezone=self.timezone,
            daily_profit_target_usd=self.default_daily_profit_target_usd,
            daily_loss_limit_usd=self.default_daily_loss_limit_usd,
            today_pnl_realized_usd=0.0,
            daily_trading_enabled=True,
            allowed_symbols_today=self.configured_symbols,
            configured_symbols=self.configured_symbols,
            trading_stopped_for_day=False,
            stop_reason_code=None,
            stop_triggered_at=None,
            last_reset_at=reference,
            last_updated_at=reference,
            profit_target_source="default",
            loss_limit_source="default",
            target_override_usd=None,
            loss_limit_override_usd=None,
            changed_by=None,
            source_channel=None,
            close_only_mode=self.close_only_mode,
            resume_on_next_day=True,
            processed_trade_ids=(),
        )

    def _replace_status(self, status: DailyPnLStatus, **changes: Any) -> DailyPnLStatus:
        target_override = changes.get("target_override_usd", status.target_override_usd)
        loss_override = changes.get("loss_limit_override_usd", status.loss_limit_override_usd)
        effective_target = float(target_override if target_override is not None else self.default_daily_profit_target_usd)
        effective_loss_limit = float(loss_override if loss_override is not None else self.default_daily_loss_limit_usd)
        configured_symbols = _normalize_symbols(changes.get("configured_symbols", status.configured_symbols))
        allowed_symbols_today = _normalize_symbols(changes.get("allowed_symbols_today", status.allowed_symbols_today))
        if configured_symbols:
            allowed_symbols_today = tuple(symbol for symbol in allowed_symbols_today if symbol in configured_symbols)
        if not allowed_symbols_today:
            allowed_symbols_today = configured_symbols
        return DailyPnLStatus(
            trading_day=str(changes.get("trading_day", status.trading_day)),
            timezone=str(changes.get("timezone", status.timezone)),
            daily_profit_target_usd=round(effective_target, 2),
            daily_loss_limit_usd=round(effective_loss_limit, 2),
            today_pnl_realized_usd=round(float(changes.get("today_pnl_realized_usd", status.today_pnl_realized_usd)), 2),
            daily_trading_enabled=bool(changes.get("daily_trading_enabled", status.daily_trading_enabled)),
            allowed_symbols_today=allowed_symbols_today,
            configured_symbols=configured_symbols,
            trading_stopped_for_day=bool(changes.get("trading_stopped_for_day", status.trading_stopped_for_day)),
            stop_reason_code=changes.get("stop_reason_code", status.stop_reason_code),
            stop_triggered_at=changes.get("stop_triggered_at", status.stop_triggered_at),
            last_reset_at=changes.get("last_reset_at", status.last_reset_at),
            last_updated_at=changes.get("last_updated_at", status.last_updated_at),
            profit_target_source="override" if target_override is not None else "default",
            loss_limit_source="override" if loss_override is not None else "default",
            target_override_usd=target_override,
            loss_limit_override_usd=loss_override,
            changed_by=changes.get("changed_by", status.changed_by),
            source_channel=changes.get("source_channel", status.source_channel),
            close_only_mode=bool(changes.get("close_only_mode", status.close_only_mode)),
            resume_on_next_day=bool(changes.get("resume_on_next_day", status.resume_on_next_day)),
            processed_trade_ids=tuple(str(item) for item in changes.get("processed_trade_ids", status.processed_trade_ids)),
        )

    def _load_status(self) -> DailyPnLStatus | None:
        if not self.state_path.exists():
            return None
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(payload, dict):
            return None
        stop_triggered_at_raw = payload.get("stop_triggered_at")
        return DailyPnLStatus(
            trading_day=str(payload.get("trading_day", "")),
            timezone=str(payload.get("timezone", self.timezone)),
            daily_profit_target_usd=float(payload.get("daily_profit_target_usd", self.default_daily_profit_target_usd)),
            daily_loss_limit_usd=float(payload.get("daily_loss_limit_usd", self.default_daily_loss_limit_usd)),
            today_pnl_realized_usd=float(payload.get("today_pnl_realized_usd", 0.0)),
            daily_trading_enabled=bool(payload.get("daily_trading_enabled", True)),
            allowed_symbols_today=tuple(
                str(item).upper()
                for item in payload.get("allowed_symbols_today", list(self.configured_symbols))
            ),
            configured_symbols=tuple(
                str(item).upper()
                for item in payload.get("configured_symbols", list(self.configured_symbols))
            ),
            trading_stopped_for_day=bool(payload.get("trading_stopped_for_day", False)),
            stop_reason_code=str(payload["stop_reason_code"]) if payload.get("stop_reason_code") is not None else None,
            stop_triggered_at=(
                datetime.fromisoformat(str(stop_triggered_at_raw).replace("Z", "+00:00"))
                if stop_triggered_at_raw is not None
                else None
            ),
            last_reset_at=datetime.fromisoformat(str(payload["last_reset_at"]).replace("Z", "+00:00")),
            last_updated_at=datetime.fromisoformat(str(payload["last_updated_at"]).replace("Z", "+00:00")),
            profit_target_source=str(payload.get("profit_target_source", "default")),
            loss_limit_source=str(payload.get("loss_limit_source", "default")),
            target_override_usd=(
                float(payload["target_override_usd"]) if payload.get("target_override_usd") is not None else None
            ),
            loss_limit_override_usd=(
                float(payload["loss_limit_override_usd"]) if payload.get("loss_limit_override_usd") is not None else None
            ),
            changed_by=str(payload["changed_by"]) if payload.get("changed_by") is not None else None,
            source_channel=str(payload["source_channel"]) if payload.get("source_channel") is not None else None,
            close_only_mode=bool(payload.get("close_only_mode", self.close_only_mode)),
            resume_on_next_day=bool(payload.get("resume_on_next_day", True)),
            processed_trade_ids=tuple(str(item) for item in payload.get("processed_trade_ids", [])),
        )

    def _persist(self, status: DailyPnLStatus) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(
            json.dumps(status.to_dict(), indent=2, sort_keys=True),
            encoding="utf-8",
        )

    def _trading_day(self, reference: datetime) -> str:
        localized = _ensure_utc(reference).astimezone(self._timezone_info)
        return localized.date().isoformat()


@dataclass(frozen=True, slots=True)
class PerformanceSnapshot:
    """High-level runtime performance counters."""

    timestamp: datetime
    mode: str
    total_signals: int
    approved_decisions: int
    blocked_trades: int
    execution_attempts: int
    rejected_orders: int
    filled_orders: int
    simulated_orders: int
    news_gate_blocks: int
    failover_events: int
    closed_trades: int
    winning_trades: int
    losing_trades: int
    win_rate: float
    realized_pnl: float
    anomaly_counters: dict[str, int]
    per_symbol_decisions: dict[str, int]

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", _ensure_utc(self.timestamp))

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp.isoformat(),
            "mode": self.mode,
            "total_signals": self.total_signals,
            "approved_decisions": self.approved_decisions,
            "blocked_trades": self.blocked_trades,
            "execution_attempts": self.execution_attempts,
            "rejected_orders": self.rejected_orders,
            "filled_orders": self.filled_orders,
            "simulated_orders": self.simulated_orders,
            "news_gate_blocks": self.news_gate_blocks,
            "failover_events": self.failover_events,
            "closed_trades": self.closed_trades,
            "winning_trades": self.winning_trades,
            "losing_trades": self.losing_trades,
            "win_rate": self.win_rate,
            "realized_pnl": self.realized_pnl,
            "anomaly_counters": dict(self.anomaly_counters),
            "per_symbol_decisions": dict(self.per_symbol_decisions),
        }

    def to_text(self) -> str:
        lines = [
            f"Performance snapshot at {self.timestamp.isoformat()}",
            f"Mode: {self.mode}",
            f"Signals: {self.total_signals}",
            f"Approved decisions: {self.approved_decisions}",
            f"Blocked trades: {self.blocked_trades}",
            f"Execution attempts: {self.execution_attempts}",
            f"Rejected orders: {self.rejected_orders}",
            f"Filled orders: {self.filled_orders}",
            f"Simulated orders: {self.simulated_orders}",
            f"News gate blocks: {self.news_gate_blocks}",
            f"Failover events: {self.failover_events}",
            f"Closed trades: {self.closed_trades}",
            f"Winning trades: {self.winning_trades}",
            f"Losing trades: {self.losing_trades}",
            f"Win rate: {self.win_rate:.2%}",
            f"Realized PnL: {self.realized_pnl:.2f}",
        ]
        if self.anomaly_counters:
            lines.append("Anomaly counters:")
            for code, count in sorted(self.anomaly_counters.items()):
                lines.append(f"- {code}: {count}")
        return "\n".join(lines)


class PerformanceTracker:
    """Tracks runtime counts for monitoring and dashboards."""

    def __init__(self) -> None:
        self.total_signals = 0
        self.approved_decisions = 0
        self.blocked_trades = 0
        self.execution_attempts = 0
        self.rejected_orders = 0
        self.filled_orders = 0
        self.simulated_orders = 0
        self.news_gate_blocks = 0
        self.failover_events = 0
        self.closed_trades = 0
        self.winning_trades = 0
        self.losing_trades = 0
        self.realized_pnl = 0.0
        self.anomaly_counters: Counter[str] = Counter()
        self.per_symbol_decisions: Counter[str] = Counter()

    def record_signal(self, signal: Any) -> None:
        self.total_signals += 1
        symbol = str(getattr(signal, "metadata", {}).get("symbol", "unknown"))
        self.per_symbol_decisions.update([symbol])

    def record_risk_decision(self, decision: Any) -> None:
        symbol = str(getattr(decision, "symbol", "unknown") or "unknown")
        self.per_symbol_decisions.update([symbol])
        reason_codes = list(getattr(decision, "reason_codes", []))
        self.anomaly_counters.update(reason_codes)
        if bool(getattr(decision, "approved", False)):
            self.approved_decisions += 1
        else:
            self.blocked_trades += 1

    def record_execution_attempt(self, attempt: Any) -> None:
        self.execution_attempts += 1
        self.anomaly_counters.update(list(getattr(attempt, "reason_codes", [])))

    def record_execution_outcome(self, outcome: Any) -> None:
        status = getattr(getattr(outcome, "status", None), "value", "").lower()
        if status == OrderStatus.REJECTED.value:
            self.rejected_orders += 1
        elif status == OrderStatus.FILLED.value:
            self.filled_orders += 1
        elif status == OrderStatus.SIMULATED.value:
            self.simulated_orders += 1
        self.anomaly_counters.update(list(getattr(outcome, "reason_codes", [])))

    def record_news_gate(self, gate: Any) -> None:
        state = getattr(getattr(gate, "state", None), "value", str(getattr(gate, "decision_gate", ""))).lower()
        if state in {GateState.BLOCK_NEW_ENTRIES.value, GateState.REVIEW_REQUIRED.value, "block", "review"}:
            self.news_gate_blocks += 1
        reasons = list(getattr(gate, "reasons", []))
        if not reasons and hasattr(gate, "reason"):
            reasons = [str(getattr(gate, "reason"))]
        self.anomaly_counters.update(reasons)

    def record_failover(self, decision: Any) -> None:
        self.failover_events += 1
        reason_codes = list(getattr(decision, "reason_codes", []))
        if not reason_codes and getattr(decision, "reason_code", None):
            reason_codes = [str(getattr(decision, "reason_code"))]
        self.anomaly_counters.update(str(code) for code in reason_codes)

    def record_closed_trade(self, event: ClosedTradeEvent) -> None:
        self.closed_trades += 1
        self.realized_pnl += float(event.net_pnl)
        self.per_symbol_decisions.update([event.symbol])
        if event.net_pnl > 0.0:
            self.winning_trades += 1
        elif event.net_pnl < 0.0:
            self.losing_trades += 1
        if event.reason:
            self.anomaly_counters.update([str(event.reason)])

    def snapshot(self, *, mode: str) -> PerformanceSnapshot:
        win_rate = self.winning_trades / self.closed_trades if self.closed_trades else 0.0
        return PerformanceSnapshot(
            timestamp=_utc_now(),
            mode=mode,
            total_signals=self.total_signals,
            approved_decisions=self.approved_decisions,
            blocked_trades=self.blocked_trades,
            execution_attempts=self.execution_attempts,
            rejected_orders=self.rejected_orders,
            filled_orders=self.filled_orders,
            simulated_orders=self.simulated_orders,
            news_gate_blocks=self.news_gate_blocks,
            failover_events=self.failover_events,
            closed_trades=self.closed_trades,
            winning_trades=self.winning_trades,
            losing_trades=self.losing_trades,
            win_rate=win_rate,
            realized_pnl=self.realized_pnl,
            anomaly_counters=dict(self.anomaly_counters),
            per_symbol_decisions=dict(self.per_symbol_decisions),
        )
