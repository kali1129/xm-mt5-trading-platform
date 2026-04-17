"""Contracts for the MT5 <-> Python execution bridge."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import Enum
import json
import math
from typing import Any, Self
from uuid import uuid4


CONTRACT_VERSION = "1.0"


class ContractValidationError(ValueError):
    """Raised when a bridge payload violates the contract."""


class BridgeMessageType(str, Enum):
    """Message categories written through the bridge."""

    STATE = "state"
    DECISION = "decision"
    EXECUTION_RESULT = "execution_result"


class BridgeAction(str, Enum):
    """Actions the Python engine may ask the EA to perform."""

    OPEN_LONG = "OPEN_LONG"
    OPEN_SHORT = "OPEN_SHORT"
    HOLD = "HOLD"
    CLOSE = "CLOSE"
    REDUCE = "REDUCE"
    BLOCK = "BLOCK"


class ExecutionStatus(str, Enum):
    """Execution outcomes emitted by the EA."""

    RECEIVED = "RECEIVED"
    FILLED = "FILLED"
    PARTIAL = "PARTIAL"
    REJECTED = "REJECTED"
    BLOCKED = "BLOCKED"
    DUPLICATE_IGNORED = "DUPLICATE_IGNORED"
    STALE_REJECTED = "STALE_REJECTED"
    TERMINAL_DISCONNECTED = "TERMINAL_DISCONNECTED"
    INVALID_FILL = "INVALID_FILL"
    ERROR = "ERROR"


def utc_now() -> datetime:
    """Return a timezone-aware UTC timestamp."""

    return datetime.now(UTC)


def isoformat_utc(value: datetime) -> str:
    """Format a UTC timestamp using a stable trailing Z."""

    normalized = value.astimezone(UTC)
    return normalized.isoformat().replace("+00:00", "Z")


def parse_utc_timestamp(value: str) -> datetime:
    """Parse timestamps from the bridge payload."""

    normalized = value.strip().replace("Z", "+00:00")
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def build_message_id(prefix: str, when: datetime | None = None) -> str:
    """Create an audit-friendly timestamped message identifier."""

    timestamp = (when or utc_now()).astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    return f"{prefix}-{timestamp}-{uuid4().hex[:8]}"


def _require_mapping(value: Any, context: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ContractValidationError(f"{context} must be a JSON object.")
    return value


def _require_list(value: Any, context: str) -> list[Any]:
    if not isinstance(value, list):
        raise ContractValidationError(f"{context} must be a JSON array.")
    return value


def _require_string(mapping: dict[str, Any], key: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ContractValidationError(f"{key} must be a non-empty string.")
    return value


def _optional_string(mapping: dict[str, Any], key: str) -> str | None:
    value = mapping.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ContractValidationError(f"{key} must be a string or null.")
    return value


def _require_bool(mapping: dict[str, Any], key: str) -> bool:
    value = mapping.get(key)
    if not isinstance(value, bool):
        raise ContractValidationError(f"{key} must be a boolean.")
    return value


def _require_float(mapping: dict[str, Any], key: str) -> float:
    value = mapping.get(key)
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise ContractValidationError(f"{key} must be a finite number.")
    return float(value)


def _optional_float(mapping: dict[str, Any], key: str) -> float | None:
    value = mapping.get(key)
    if value is None:
        return None
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise ContractValidationError(f"{key} must be a finite number or null.")
    return float(value)


def _require_int(mapping: dict[str, Any], key: str) -> int:
    value = mapping.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ContractValidationError(f"{key} must be an integer.")
    return value


def _optional_int(mapping: dict[str, Any], key: str) -> int | None:
    value = mapping.get(key)
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool):
        raise ContractValidationError(f"{key} must be an integer or null.")
    return value


def _require_string_list(mapping: dict[str, Any], key: str) -> list[str]:
    raw = _require_list(mapping.get(key), key)
    items: list[str] = []
    for index, item in enumerate(raw):
        if not isinstance(item, str) or not item.strip():
            raise ContractValidationError(f"{key}[{index}] must be a non-empty string.")
        items.append(item)
    return items


@dataclass(slots=True)
class RecentBar:
    """One recent bar sent by the EA."""

    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": isoformat_utc(self.timestamp),
            "timestamp_epoch": int(self.timestamp.timestamp()),
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "volume": self.volume,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> Self:
        mapping = _require_mapping(payload, "recent_bar")
        return cls(
            timestamp=parse_utc_timestamp(_require_string(mapping, "timestamp")),
            open=_require_float(mapping, "open"),
            high=_require_float(mapping, "high"),
            low=_require_float(mapping, "low"),
            close=_require_float(mapping, "close"),
            volume=_require_float(mapping, "volume"),
        )


@dataclass(slots=True)
class PositionSnapshot:
    """One open position observed by the EA."""

    ticket: int
    symbol: str
    direction: str
    volume: float
    open_price: float
    stop_loss: float | None
    take_profit: float | None
    profit: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticket": self.ticket,
            "symbol": self.symbol,
            "direction": self.direction,
            "volume": self.volume,
            "open_price": self.open_price,
            "stop_loss": self.stop_loss,
            "take_profit": self.take_profit,
            "profit": self.profit,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> Self:
        mapping = _require_mapping(payload, "position")
        return cls(
            ticket=_require_int(mapping, "ticket"),
            symbol=_require_string(mapping, "symbol"),
            direction=_require_string(mapping, "direction"),
            volume=_require_float(mapping, "volume"),
            open_price=_require_float(mapping, "open_price"),
            stop_loss=_optional_float(mapping, "stop_loss"),
            take_profit=_optional_float(mapping, "take_profit"),
            profit=_require_float(mapping, "profit"),
        )


@dataclass(slots=True)
class TerminalStatus:
    """Terminal and session health metadata."""

    connected: bool
    trade_allowed: bool
    expert_enabled: bool
    dlls_allowed: bool
    trade_context_busy: bool
    quote_age_seconds: int
    session_status: str
    server: str
    company: str
    ping_ms: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "connected": self.connected,
            "trade_allowed": self.trade_allowed,
            "expert_enabled": self.expert_enabled,
            "dlls_allowed": self.dlls_allowed,
            "trade_context_busy": self.trade_context_busy,
            "quote_age_seconds": self.quote_age_seconds,
            "session_status": self.session_status,
            "server": self.server,
            "company": self.company,
            "ping_ms": self.ping_ms,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> Self:
        mapping = _require_mapping(payload, "terminal_status")
        return cls(
            connected=_require_bool(mapping, "connected"),
            trade_allowed=_require_bool(mapping, "trade_allowed"),
            expert_enabled=_require_bool(mapping, "expert_enabled"),
            dlls_allowed=_require_bool(mapping, "dlls_allowed"),
            trade_context_busy=_require_bool(mapping, "trade_context_busy"),
            quote_age_seconds=_require_int(mapping, "quote_age_seconds"),
            session_status=_require_string(mapping, "session_status"),
            server=_require_string(mapping, "server"),
            company=_require_string(mapping, "company"),
            ping_ms=_optional_int(mapping, "ping_ms"),
        )


@dataclass(slots=True)
class ConfidenceInfo:
    """Confidence metadata attached to decisions."""

    score: float
    source: str
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": self.score,
            "source": self.source,
            "notes": list(self.notes),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> Self:
        mapping = _require_mapping(payload, "confidence_info")
        score = _require_float(mapping, "score")
        if not 0.0 <= score <= 1.0:
            raise ContractValidationError("confidence_info.score must be between 0 and 1.")
        notes = mapping.get("notes", [])
        if not isinstance(notes, list):
            raise ContractValidationError("confidence_info.notes must be a string array.")
        clean_notes: list[str] = []
        for index, item in enumerate(notes):
            if not isinstance(item, str):
                raise ContractValidationError(
                    f"confidence_info.notes[{index}] must be a string."
                )
            clean_notes.append(item)
        return cls(score=score, source=_require_string(mapping, "source"), notes=clean_notes)


@dataclass(slots=True)
class StateMessage:
    """Normalized market and account state published by the EA."""

    message_id: str
    symbol: str
    timeframe: str
    timestamp: datetime
    bid: float
    ask: float
    spread: float
    recent_bars: list[RecentBar]
    open_positions: list[PositionSnapshot]
    balance: float
    equity: float
    free_margin: float
    terminal_status: TerminalStatus
    created_at: datetime = field(default_factory=utc_now)
    schema_version: str = CONTRACT_VERSION
    message_type: BridgeMessageType = BridgeMessageType.STATE

    def __post_init__(self) -> None:
        if not self.message_id:
            raise ContractValidationError("State message_id is required.")
        if self.bid <= 0 or self.ask <= 0:
            raise ContractValidationError("State bid and ask must be positive.")
        if self.ask < self.bid:
            raise ContractValidationError("State ask must be greater than or equal to bid.")

    def is_stale(self, max_age_seconds: int, as_of: datetime | None = None) -> bool:
        reference = as_of or utc_now()
        age = (reference - self.timestamp).total_seconds()
        return age > max_age_seconds

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "message_type": self.message_type.value,
            "message_id": self.message_id,
            "created_at": isoformat_utc(self.created_at),
            "created_at_epoch": int(self.created_at.timestamp()),
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "timestamp": isoformat_utc(self.timestamp),
            "timestamp_epoch": int(self.timestamp.timestamp()),
            "bid": self.bid,
            "ask": self.ask,
            "spread": self.spread,
            "recent_bars": [bar.to_dict() for bar in self.recent_bars],
            "open_positions": [position.to_dict() for position in self.open_positions],
            "balance": self.balance,
            "equity": self.equity,
            "free_margin": self.free_margin,
            "terminal_status": self.terminal_status.to_dict(),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> Self:
        mapping = _require_mapping(payload, "state_message")
        message_type = BridgeMessageType(_require_string(mapping, "message_type"))
        if message_type is not BridgeMessageType.STATE:
            raise ContractValidationError("state_message.message_type must be 'state'.")
        recent_bars_raw = _require_list(mapping.get("recent_bars"), "recent_bars")
        positions_raw = _require_list(mapping.get("open_positions"), "open_positions")
        return cls(
            schema_version=_require_string(mapping, "schema_version"),
            message_type=message_type,
            message_id=_require_string(mapping, "message_id"),
            created_at=parse_utc_timestamp(_require_string(mapping, "created_at")),
            symbol=_require_string(mapping, "symbol"),
            timeframe=_require_string(mapping, "timeframe"),
            timestamp=parse_utc_timestamp(_require_string(mapping, "timestamp")),
            bid=_require_float(mapping, "bid"),
            ask=_require_float(mapping, "ask"),
            spread=_require_float(mapping, "spread"),
            recent_bars=[RecentBar.from_dict(_require_mapping(item, "recent_bar")) for item in recent_bars_raw],
            open_positions=[
                PositionSnapshot.from_dict(_require_mapping(item, "open_position"))
                for item in positions_raw
            ],
            balance=_require_float(mapping, "balance"),
            equity=_require_float(mapping, "equity"),
            free_margin=_require_float(mapping, "free_margin"),
            terminal_status=TerminalStatus.from_dict(
                _require_mapping(mapping.get("terminal_status"), "terminal_status")
            ),
        )

    @classmethod
    def from_json(cls, raw: str) -> Self:
        return cls.from_dict(_require_mapping(json.loads(raw), "state_message"))


@dataclass(slots=True)
class DecisionMessage:
    """Bounded trade decision returned by Python to the EA."""

    decision_id: str
    symbol: str
    timeframe: str
    action: BridgeAction
    stop_loss: float | None
    take_profit: float | None
    risk_pct: float
    reason_codes: list[str]
    confidence_info: ConfidenceInfo
    valid_for_seconds: int
    state_message_id: str | None = None
    created_at: datetime = field(default_factory=utc_now)
    message_id: str = field(default_factory=lambda: build_message_id("decision"))
    schema_version: str = CONTRACT_VERSION
    message_type: BridgeMessageType = BridgeMessageType.DECISION

    def __post_init__(self) -> None:
        if not self.decision_id:
            raise ContractValidationError("decision_id is required.")
        if self.risk_pct < 0 or self.risk_pct > 1:
            raise ContractValidationError("risk_pct must be between 0 and 1.")
        if self.valid_for_seconds <= 0:
            raise ContractValidationError("valid_for_seconds must be positive.")
        if self.action in {BridgeAction.OPEN_LONG, BridgeAction.OPEN_SHORT}:
            if self.stop_loss is None or self.take_profit is None:
                raise ContractValidationError(
                    "Open actions require stop_loss and take_profit values."
                )
            if self.stop_loss <= 0 or self.take_profit <= 0:
                raise ContractValidationError(
                    "stop_loss and take_profit must be positive for open actions."
                )

    @property
    def valid_until(self) -> datetime:
        return self.created_at + timedelta(seconds=self.valid_for_seconds)

    def is_stale(self, as_of: datetime | None = None) -> bool:
        reference = as_of or utc_now()
        return reference > self.valid_until

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "message_type": self.message_type.value,
            "message_id": self.message_id,
            "decision_id": self.decision_id,
            "state_message_id": self.state_message_id,
            "created_at": isoformat_utc(self.created_at),
            "created_at_epoch": int(self.created_at.timestamp()),
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "action": self.action.value,
            "stop_loss": self.stop_loss,
            "take_profit": self.take_profit,
            "risk_pct": self.risk_pct,
            "reason_codes": list(self.reason_codes),
            "confidence_info": self.confidence_info.to_dict(),
            "valid_for_seconds": self.valid_for_seconds,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> Self:
        mapping = _require_mapping(payload, "decision_message")
        message_type = BridgeMessageType(_require_string(mapping, "message_type"))
        if message_type is not BridgeMessageType.DECISION:
            raise ContractValidationError("decision_message.message_type must be 'decision'.")
        return cls(
            schema_version=_require_string(mapping, "schema_version"),
            message_type=message_type,
            message_id=_require_string(mapping, "message_id"),
            decision_id=_require_string(mapping, "decision_id"),
            state_message_id=_optional_string(mapping, "state_message_id"),
            created_at=parse_utc_timestamp(_require_string(mapping, "created_at")),
            symbol=_require_string(mapping, "symbol"),
            timeframe=_require_string(mapping, "timeframe"),
            action=BridgeAction(_require_string(mapping, "action")),
            stop_loss=_optional_float(mapping, "stop_loss"),
            take_profit=_optional_float(mapping, "take_profit"),
            risk_pct=_require_float(mapping, "risk_pct"),
            reason_codes=_require_string_list(mapping, "reason_codes"),
            confidence_info=ConfidenceInfo.from_dict(
                _require_mapping(mapping.get("confidence_info"), "confidence_info")
            ),
            valid_for_seconds=_require_int(mapping, "valid_for_seconds"),
        )

    @classmethod
    def from_json(cls, raw: str) -> Self:
        return cls.from_dict(_require_mapping(json.loads(raw), "decision_message"))


@dataclass(slots=True)
class ExecutionResultMessage:
    """Execution result emitted by the EA after decision handling."""

    message_id: str
    decision_id: str
    symbol: str
    status: ExecutionStatus
    reason: str
    created_at: datetime = field(default_factory=utc_now)
    state_message_id: str | None = None
    broker_order_id: str | None = None
    fill_price: float | None = None
    filled_volume: float | None = None
    retcode: int | None = None
    error_code: int | None = None
    schema_version: str = CONTRACT_VERSION
    message_type: BridgeMessageType = BridgeMessageType.EXECUTION_RESULT
    confidence_info: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.message_id:
            raise ContractValidationError("message_id is required for execution results.")
        if not self.decision_id:
            raise ContractValidationError("decision_id is required for execution results.")
        if self.fill_price is not None and self.fill_price <= 0:
            raise ContractValidationError("fill_price must be positive when supplied.")
        if self.filled_volume is not None and self.filled_volume < 0:
            raise ContractValidationError("filled_volume must be non-negative when supplied.")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "message_type": self.message_type.value,
            "message_id": self.message_id,
            "decision_id": self.decision_id,
            "state_message_id": self.state_message_id,
            "created_at": isoformat_utc(self.created_at),
            "created_at_epoch": int(self.created_at.timestamp()),
            "symbol": self.symbol,
            "status": self.status.value,
            "reason": self.reason,
            "broker_order_id": self.broker_order_id,
            "fill_price": self.fill_price,
            "filled_volume": self.filled_volume,
            "retcode": self.retcode,
            "error_code": self.error_code,
            "confidence_info": dict(self.confidence_info),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> Self:
        mapping = _require_mapping(payload, "execution_result")
        message_type = BridgeMessageType(_require_string(mapping, "message_type"))
        if message_type is not BridgeMessageType.EXECUTION_RESULT:
            raise ContractValidationError(
                "execution_result.message_type must be 'execution_result'."
            )
        confidence_info = mapping.get("confidence_info", {})
        if not isinstance(confidence_info, dict):
            raise ContractValidationError("confidence_info must be a JSON object.")
        return cls(
            schema_version=_require_string(mapping, "schema_version"),
            message_type=message_type,
            message_id=_require_string(mapping, "message_id"),
            decision_id=_require_string(mapping, "decision_id"),
            state_message_id=_optional_string(mapping, "state_message_id"),
            created_at=parse_utc_timestamp(_require_string(mapping, "created_at")),
            symbol=_require_string(mapping, "symbol"),
            status=ExecutionStatus(_require_string(mapping, "status")),
            reason=_require_string(mapping, "reason"),
            broker_order_id=_optional_string(mapping, "broker_order_id"),
            fill_price=_optional_float(mapping, "fill_price"),
            filled_volume=_optional_float(mapping, "filled_volume"),
            retcode=_optional_int(mapping, "retcode"),
            error_code=_optional_int(mapping, "error_code"),
            confidence_info=confidence_info,
        )

    @classmethod
    def from_json(cls, raw: str) -> Self:
        return cls.from_dict(_require_mapping(json.loads(raw), "execution_result"))
