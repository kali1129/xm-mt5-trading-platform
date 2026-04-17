"""Dataclasses shared across the application."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Iterator

from common.clock import ensure_utc
from common.enums import GateState, ImpactLevel, OrderStatus, RiskDisposition, SignalAction


@dataclass(slots=True)
class MarketBar:
    """Normalized OHLCV market bar."""

    symbol: str
    timeframe: str
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    spread_points: int

    def __post_init__(self) -> None:
        self.timestamp = ensure_utc(self.timestamp)

    def to_record(self) -> dict[str, Any]:
        """Return a record suitable for downstream feature pipelines."""

        return {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "timestamp": self.timestamp,
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "volume": self.volume,
            "spread_points": self.spread_points,
        }


@dataclass(slots=True)
class QuoteState:
    """Latest normalized quote snapshot."""

    symbol: str
    timestamp: datetime
    bid: float
    ask: float
    spread_points: float
    last: float | None = None
    volume: float | None = None
    quote_age_seconds: int | None = None
    terminal_connected: bool | None = None
    trade_allowed: bool | None = None
    session_status: str | None = None
    source_mode: str = "unknown"

    def __post_init__(self) -> None:
        self.timestamp = ensure_utc(self.timestamp)

    @property
    def mid(self) -> float:
        """Return the midpoint between bid and ask."""

        return (self.bid + self.ask) / 2.0

    def is_stale(self, max_age_seconds: int, *, as_of: datetime | None = None) -> bool:
        """Return True when the quote exceeds the allowed age."""

        reference = ensure_utc(as_of) if as_of is not None else datetime.now(UTC)
        return (reference - self.timestamp).total_seconds() > max_age_seconds

    def to_record(self) -> dict[str, Any]:
        """Return a mapping representation for logs and frames."""

        return {
            "symbol": self.symbol,
            "timestamp": self.timestamp,
            "bid": self.bid,
            "ask": self.ask,
            "spread_points": self.spread_points,
            "last": self.last,
            "volume": self.volume,
            "quote_age_seconds": self.quote_age_seconds,
            "terminal_connected": self.terminal_connected,
            "trade_allowed": self.trade_allowed,
            "session_status": self.session_status,
            "source_mode": self.source_mode,
        }


@dataclass(slots=True)
class DataQualityFlag:
    """One data-quality finding produced by validation."""

    code: str
    severity: str
    message: str
    affected_timestamps: list[datetime] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class MarketDataQualityReport:
    """Structured quality findings for one market-data payload."""

    symbol: str
    timeframe: str | None
    generated_at: datetime
    flags: list[DataQualityFlag] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.generated_at = ensure_utc(self.generated_at)

    def add_flag(self, flag: DataQualityFlag) -> None:
        """Append a flag to the report."""

        self.flags.append(flag)

    @property
    def has_errors(self) -> bool:
        """Return True when at least one error-level flag exists."""

        return any(flag.severity.lower() == "error" for flag in self.flags)

    @property
    def has_warnings(self) -> bool:
        """Return True when at least one warning-level flag exists."""

        return any(flag.severity.lower() == "warning" for flag in self.flags)

    def extend(self, other: "MarketDataQualityReport") -> None:
        """Merge another report into this one."""

        self.flags.extend(other.flags)


@dataclass(slots=True)
class FeatureSnapshot:
    """Indicator snapshot used by deterministic strategies."""

    symbol: str
    timestamp: datetime
    values: dict[str, float]
    is_fresh: bool = True
    schema_name: str | None = None
    schema_version: str | None = None
    labels: dict[str, str] = field(default_factory=dict)
    validation_flags: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.timestamp = ensure_utc(self.timestamp)

    def to_record(self) -> dict[str, Any]:
        """Return a flat record for logging or frame conversion."""

        record: dict[str, Any] = {
            "symbol": self.symbol,
            "timestamp": self.timestamp,
            "is_fresh": self.is_fresh,
            "schema_name": self.schema_name,
            "schema_version": self.schema_version,
        }
        record.update(self.values)
        for key, value in self.labels.items():
            record[f"label_{key}"] = value
        if self.validation_flags:
            record["validation_flags"] = list(self.validation_flags)
        return record


@dataclass(slots=True)
class Signal:
    """Strategy output before risk controls are applied."""

    action: SignalAction
    strength: float
    reason: str
    trace_id: str
    stop_loss: float | None = None
    take_profit: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class NewsEvent:
    """Context or calendar event used by the news gate."""

    timestamp: datetime
    title: str
    impact: ImpactLevel
    symbols: list[str] = field(default_factory=list)


@dataclass(slots=True)
class NewsGateDecision:
    """Outcome of the contextual gate."""

    state: GateState
    reason: str
    reduce_factor: float = 1.0


@dataclass(slots=True)
class AccountSnapshot:
    """Minimal broker/account state used by risk management."""

    balance: float
    equity: float
    free_margin: float
    day_start_equity: float
    open_positions: int
    peak_equity: float | None = None
    open_positions_by_symbol: dict[str, int] = field(default_factory=dict)
    symbol_exposure_units: dict[str, int] = field(default_factory=dict)
    consecutive_losses: int = 0
    last_closed_pnl: float | None = None
    last_loss_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.last_loss_at is not None:
            self.last_loss_at = ensure_utc(self.last_loss_at)


@dataclass(slots=True)
class RiskDecision:
    """Risk engine output with exact, bounded order parameters."""

    approved: bool
    action: SignalAction
    symbol: str | None
    timeframe: str | None
    units: int
    entry_price: float | None
    stop_loss: float | None
    take_profit: float | None
    reason: str
    trace_id: str
    decision_id: str | None = None
    created_at: datetime | None = None
    disposition: RiskDisposition = RiskDisposition.BLOCK
    reason_codes: list[str] = field(default_factory=list)
    applied_risk_pct: float = 0.0
    lots: float | None = None
    audit_payload: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.created_at is not None:
            self.created_at = ensure_utc(self.created_at)


@dataclass(slots=True)
class TradeIntent:
    """Executable broker intent produced after all controls pass."""

    decision_id: str
    symbol: str
    timeframe: str
    action: SignalAction
    units: int
    entry_price: float
    stop_loss: float
    take_profit: float
    comment: str
    trace_id: str
    timestamp: datetime
    lots: float | None = None
    risk_pct: float | None = None


@dataclass(slots=True)
class ExecutionReport:
    """Execution outcome from paper or MT5 broker adapters."""

    status: OrderStatus
    trace_id: str
    timestamp: datetime
    message: str
    broker_order_id: str | None = None
    fill_price: float | None = None


@dataclass(slots=True)
class ClosedTradeEvent:
    """One closed trade detected from broker history for live reporting."""

    deal_id: str
    symbol: str
    side: str
    volume: float
    closed_at: datetime
    exit_price: float
    net_pnl: float
    gross_pnl: float
    commission: float
    swap: float
    fee: float = 0.0
    position_id: str | None = None
    order_id: str | None = None
    comment: str | None = None
    reason: str | None = None
    timeframe: str | None = None
    session_label: str | None = None
    decision_ref: str | None = None

    def __post_init__(self) -> None:
        self.closed_at = ensure_utc(self.closed_at)

    def to_dict(self) -> dict[str, Any]:
        return {
            "deal_id": self.deal_id,
            "symbol": self.symbol,
            "side": self.side,
            "volume": self.volume,
            "closed_at": self.closed_at.isoformat(),
            "exit_price": self.exit_price,
            "net_pnl": self.net_pnl,
            "gross_pnl": self.gross_pnl,
            "commission": self.commission,
            "swap": self.swap,
            "fee": self.fee,
            "position_id": self.position_id,
            "order_id": self.order_id,
            "comment": self.comment,
            "reason": self.reason,
            "timeframe": self.timeframe,
            "session_label": self.session_label,
            "decision_ref": self.decision_ref,
        }


@dataclass(slots=True)
class TradePerformanceSummary:
    """Closed-trade performance summary used by live notifications."""

    generated_at: datetime
    symbol: str | None
    closed_trades: int
    wins: int
    losses: int
    win_rate: float
    realized_pnl: float
    last_closed_at: datetime | None = None

    def __post_init__(self) -> None:
        self.generated_at = ensure_utc(self.generated_at)
        if self.last_closed_at is not None:
            self.last_closed_at = ensure_utc(self.last_closed_at)

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at.isoformat(),
            "symbol": self.symbol,
            "closed_trades": self.closed_trades,
            "wins": self.wins,
            "losses": self.losses,
            "win_rate": self.win_rate,
            "realized_pnl": self.realized_pnl,
            "last_closed_at": None if self.last_closed_at is None else self.last_closed_at.isoformat(),
        }


@dataclass(slots=True)
class AuditEvent:
    """Append-only audit event."""

    event_type: str
    trace_id: str
    payload: dict[str, Any]
    created_at: datetime
    level: str = "INFO"


@dataclass(slots=True)
class BacktestSummary:
    """Backtest and demo summary metrics."""

    total_bars: int
    decisions: int
    approved_trades: int
    closed_trades: int
    final_equity: float
    realized_pnl: float


@dataclass(slots=True)
class MarketBarSeries:
    """A typed rolling bar series optionally annotated with quote and quality state."""

    symbol: str
    timeframe: str
    bars: list[MarketBar]
    source_mode: str
    quote_state: QuoteState | None = None
    quality_report: MarketDataQualityReport | None = None

    def __iter__(self) -> Iterator[MarketBar]:
        return iter(self.bars)

    def __len__(self) -> int:
        return len(self.bars)

    @property
    def latest(self) -> MarketBar | None:
        """Return the most recent bar or None when empty."""

        if not self.bars:
            return None
        return self.bars[-1]

    @property
    def quality_flags(self) -> list[DataQualityFlag]:
        """Return all quality flags attached to the series."""

        if self.quality_report is None:
            return []
        return self.quality_report.flags

    def window(self, size: int) -> "MarketBarSeries":
        """Return the trailing rolling window."""

        if size <= 0:
            raise ValueError("size must be positive.")
        return MarketBarSeries(
            symbol=self.symbol,
            timeframe=self.timeframe,
            bars=list(self.bars[-size:]),
            source_mode=self.source_mode,
            quote_state=self.quote_state,
            quality_report=self.quality_report,
        )

    def rolling_windows(self, size: int, step: int = 1) -> Iterator["MarketBarSeries"]:
        """Yield rolling windows for feature or strategy pipelines."""

        if size <= 0:
            raise ValueError("size must be positive.")
        if step <= 0:
            raise ValueError("step must be positive.")
        for end in range(size, len(self.bars) + 1, step):
            yield MarketBarSeries(
                symbol=self.symbol,
                timeframe=self.timeframe,
                bars=list(self.bars[end - size : end]),
                source_mode=self.source_mode,
                quote_state=self.quote_state,
                quality_report=self.quality_report,
            )

    def to_records(self) -> list[dict[str, Any]]:
        """Return records that are ready for feature engineering."""

        return [bar.to_record() for bar in self.bars]

    def to_frame(self) -> Any:
        """Return a pandas DataFrame when pandas is installed."""

        try:
            import pandas as pd
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise RuntimeError("pandas is not installed; use to_records() instead.") from exc
        frame = pd.DataFrame(self.to_records())
        if not frame.empty:
            frame = frame.sort_values("timestamp").reset_index(drop=True)
        return frame
