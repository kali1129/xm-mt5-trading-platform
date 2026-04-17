"""Paper-trading simulator that mirrors live execution flow without sending broker orders."""

from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from backtest.slippage import (
    CommissionSettings,
    DeterministicSlippageModel,
    FixedCommissionModel,
    SlippageSettings,
)
from brokers.base import Broker
from common.clock import ensure_utc, utc_now
from common.enums import OrderStatus, SignalAction
from common.models import AccountSnapshot, ExecutionReport, MarketBar, TradeIntent
from decision.decision_contract import PositionSnapshot, RecentBar, StateMessage, TerminalStatus, build_message_id


@dataclass(slots=True)
class PaperPosition:
    """One open virtual position."""

    trade_id: str
    broker_order_id: str
    decision_id: str
    trace_id: str
    symbol: str
    timeframe: str
    action: SignalAction
    units: int
    lots: float
    entry_price: float
    stop_loss: float
    take_profit: float
    slippage_entry: float
    commission_entry: float
    opened_at: datetime
    comment: str

    def __post_init__(self) -> None:
        self.opened_at = ensure_utc(self.opened_at)

    def unrealized_pnl(self, mark_price: float) -> float:
        direction = 1.0 if self.action == SignalAction.BUY else -1.0
        return (mark_price - self.entry_price) * self.units * direction


@dataclass(slots=True)
class PaperPositionState:
    """Serializable state for one currently open virtual position."""

    trade_id: str
    broker_order_id: str
    decision_id: str
    symbol: str
    timeframe: str
    side: str
    units: int
    lots: float
    entry_price: float
    current_price: float
    stop_loss: float
    take_profit: float
    unrealized_pnl: float
    opened_at: datetime

    def __post_init__(self) -> None:
        self.opened_at = ensure_utc(self.opened_at)

    def to_dict(self) -> dict[str, Any]:
        return {
            "trade_id": self.trade_id,
            "broker_order_id": self.broker_order_id,
            "decision_id": self.decision_id,
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "side": self.side,
            "units": self.units,
            "lots": self.lots,
            "entry_price": self.entry_price,
            "current_price": self.current_price,
            "stop_loss": self.stop_loss,
            "take_profit": self.take_profit,
            "unrealized_pnl": self.unrealized_pnl,
            "opened_at": self.opened_at.isoformat(),
        }


@dataclass(slots=True)
class PaperTradeLedgerEntry:
    """Closed virtual trade ledger entry."""

    trade_id: str
    broker_order_id: str
    decision_id: str
    trace_id: str
    symbol: str
    timeframe: str
    side: str
    units: int
    lots: float
    entry_price: float
    exit_price: float
    stop_loss: float
    take_profit: float
    slippage_entry: float
    slippage_exit: float
    commission: float
    gross_pnl: float
    net_pnl: float
    exit_reason: str
    opened_at: datetime
    closed_at: datetime

    def __post_init__(self) -> None:
        self.opened_at = ensure_utc(self.opened_at)
        self.closed_at = ensure_utc(self.closed_at)

    def to_dict(self) -> dict[str, Any]:
        return {
            "trade_id": self.trade_id,
            "broker_order_id": self.broker_order_id,
            "decision_id": self.decision_id,
            "trace_id": self.trace_id,
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "side": self.side,
            "units": self.units,
            "lots": self.lots,
            "entry_price": self.entry_price,
            "exit_price": self.exit_price,
            "stop_loss": self.stop_loss,
            "take_profit": self.take_profit,
            "slippage_entry": self.slippage_entry,
            "slippage_exit": self.slippage_exit,
            "commission": self.commission,
            "gross_pnl": self.gross_pnl,
            "net_pnl": self.net_pnl,
            "exit_reason": self.exit_reason,
            "opened_at": self.opened_at.isoformat(),
            "closed_at": self.closed_at.isoformat(),
        }


@dataclass(slots=True)
class PaperBlockedTrade:
    """Risk- or execution-blocked decision recorded for audit."""

    timestamp: datetime
    trace_id: str
    symbol: str
    timeframe: str
    stage: str
    action: str
    message: str
    reason_codes: list[str] = field(default_factory=list)
    decision_id: str | None = None
    audit_payload: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.timestamp = ensure_utc(self.timestamp)

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp.isoformat(),
            "trace_id": self.trace_id,
            "decision_id": self.decision_id,
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "stage": self.stage,
            "action": self.action,
            "message": self.message,
            "reason_codes": list(self.reason_codes),
            "audit_payload": dict(self.audit_payload),
        }


@dataclass(slots=True)
class PaperStrategyLogEntry:
    """Strategy and risk rationale log for one evaluated bar."""

    timestamp: datetime
    trace_id: str
    symbol: str
    timeframe: str
    signal_action: str
    signal_strength: float
    signal_reason: str
    session_allowed: bool
    session_reason: str
    gate_state: str
    gate_reason: str
    risk_approved: bool
    risk_disposition: str
    risk_reason_codes: list[str] = field(default_factory=list)
    units: int = 0
    lots: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.timestamp = ensure_utc(self.timestamp)

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp.isoformat(),
            "trace_id": self.trace_id,
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "signal_action": self.signal_action,
            "signal_strength": self.signal_strength,
            "signal_reason": self.signal_reason,
            "session_allowed": self.session_allowed,
            "session_reason": self.session_reason,
            "gate_state": self.gate_state,
            "gate_reason": self.gate_reason,
            "risk_approved": self.risk_approved,
            "risk_disposition": self.risk_disposition,
            "risk_reason_codes": list(self.risk_reason_codes),
            "units": self.units,
            "lots": self.lots,
            "metadata": dict(self.metadata),
        }


@dataclass(slots=True)
class PaperPnLSummary:
    """Headline PnL summary for a paper-trading run."""

    initial_balance: float
    cash: float
    equity: float
    realized_pnl: float
    unrealized_pnl: float
    total_trades: int
    wins: int
    losses: int
    open_positions: int
    blocked_trades: int
    strategy_events: int
    trade_count_by_symbol: dict[str, int] = field(default_factory=dict)
    realized_pnl_by_symbol: dict[str, float] = field(default_factory=dict)

    @property
    def win_rate(self) -> float:
        return self.wins / self.total_trades if self.total_trades else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "initial_balance": self.initial_balance,
            "cash": self.cash,
            "equity": self.equity,
            "realized_pnl": self.realized_pnl,
            "unrealized_pnl": self.unrealized_pnl,
            "total_trades": self.total_trades,
            "wins": self.wins,
            "losses": self.losses,
            "win_rate": self.win_rate,
            "open_positions": self.open_positions,
            "blocked_trades": self.blocked_trades,
            "strategy_events": self.strategy_events,
            "trade_count_by_symbol": dict(self.trade_count_by_symbol),
            "realized_pnl_by_symbol": dict(self.realized_pnl_by_symbol),
        }


@dataclass(slots=True)
class PaperRunResult:
    """Serializable result package emitted by the paper runner."""

    summary: PaperPnLSummary
    trade_ledger: list[PaperTradeLedgerEntry]
    position_states: list[PaperPositionState]
    blocked_trades: list[PaperBlockedTrade]
    strategy_rationale_log: list[PaperStrategyLogEntry]

    def to_dict(self) -> dict[str, Any]:
        return {
            "summary": self.summary.to_dict(),
            "trade_ledger": [entry.to_dict() for entry in self.trade_ledger],
            "position_states": [state.to_dict() for state in self.position_states],
            "blocked_trades": [entry.to_dict() for entry in self.blocked_trades],
            "strategy_rationale_log": [entry.to_dict() for entry in self.strategy_rationale_log],
        }


class PaperBroker(Broker):
    """Broker-compatible paper simulator with realistic spread/slippage handling."""

    def __init__(
        self,
        *,
        initial_balance: float = 10_000.0,
        slippage_settings: SlippageSettings | None = None,
        commission_settings: CommissionSettings | None = None,
        state_max_age_seconds: int = 15,
        recent_bars_window: int = 50,
    ) -> None:
        self.initial_balance = initial_balance
        self.state_max_age_seconds = state_max_age_seconds
        self.recent_bars_window = recent_bars_window
        self.slippage_model = DeterministicSlippageModel(slippage_settings)
        self.commission_model = FixedCommissionModel(commission_settings)
        self._reset()

    def _reset(self) -> None:
        self.cash = self.initial_balance
        self.day_start_equity = self.initial_balance
        self.peak_equity = self.initial_balance
        self.closed_trades = 0
        self.realized_pnl = 0.0
        self.consecutive_losses = 0
        self.last_closed_pnl: float | None = None
        self.last_loss_at: datetime | None = None
        self._current_day: date | None = None
        self._trade_sequence = 0
        self._positions: dict[str, PaperPosition] = {}
        self._ledger: list[PaperTradeLedgerEntry] = []
        self._blocked_trades: list[PaperBlockedTrade] = []
        self._strategy_rationale: list[PaperStrategyLogEntry] = []
        self._latest_bars: dict[str, MarketBar] = {}
        self._recent_bars: dict[str, deque[MarketBar]] = {}
        self._seen_decision_ids: set[str] = set()
        self._last_state_symbol: str | None = None

    def connect(self) -> None:
        return None

    def shutdown(self) -> None:
        return None

    @staticmethod
    def _rejected_report(*, trace_id: str, message: str) -> ExecutionReport:
        return ExecutionReport(
            status=OrderStatus.REJECTED,
            trace_id=trace_id,
            timestamp=utc_now(),
            message=message,
        )

    def _quote_from_close(self, bar: MarketBar) -> tuple[float, float]:
        spread_price = self.slippage_model.spread_price(bar)
        half = spread_price / 2.0
        return bar.close - half, bar.close + half

    def _apply_entry_fill(self, action: SignalAction, bar: MarketBar) -> tuple[float, float]:
        bid, ask = self._quote_from_close(bar)
        slippage = self.slippage_model.slippage_price(bar)
        if action == SignalAction.BUY:
            return ask + slippage, slippage
        return bid - slippage, slippage

    def _apply_exit_fill(
        self,
        *,
        action: SignalAction,
        target_price: float,
        bar: MarketBar,
        exit_type: str,
    ) -> tuple[float, float]:
        return self.slippage_model.apply_exit(
            action=action,
            target_price=target_price,
            bar=bar,
            exit_type=exit_type,
        )

    def _mark_price_for_symbol(self, symbol: str) -> float | None:
        bar = self._latest_bars.get(symbol)
        if bar is None:
            return None
        return bar.close

    def _equity(self, *, symbol_override: str | None = None, mark_price: float | None = None) -> float:
        total = self.cash
        for position in self._positions.values():
            current = self._mark_price_for_symbol(position.symbol)
            if symbol_override == position.symbol and mark_price is not None:
                current = mark_price
            if current is None:
                current = position.entry_price
            total += position.unrealized_pnl(current)
        self.peak_equity = max(self.peak_equity, total)
        return total

    def _open_positions_by_symbol(self) -> tuple[dict[str, int], dict[str, int]]:
        counts: dict[str, int] = {}
        exposure_units: dict[str, int] = {}
        for position in self._positions.values():
            counts[position.symbol] = counts.get(position.symbol, 0) + 1
            exposure_units[position.symbol] = exposure_units.get(position.symbol, 0) + position.units
        return counts, exposure_units

    def _roll_day(self, bar: MarketBar) -> None:
        bar_day = bar.timestamp.date()
        if self._current_day == bar_day:
            return
        self.day_start_equity = self._equity(symbol_override=bar.symbol, mark_price=bar.close)
        self._current_day = bar_day

    def on_bar(self, bar: MarketBar) -> None:
        """Advance the simulated market state for one symbol and process exits."""

        self._latest_bars[bar.symbol] = bar
        recent = self._recent_bars.setdefault(bar.symbol, deque(maxlen=self.recent_bars_window))
        recent.append(bar)
        self._last_state_symbol = bar.symbol
        self._roll_day(bar)
        self._process_symbol_exits(bar)

    def _process_symbol_exits(self, bar: MarketBar) -> None:
        active_positions = [position for position in self._positions.values() if position.symbol == bar.symbol]
        for position in active_positions:
            if position.action == SignalAction.BUY:
                stop_hit = bar.low <= position.stop_loss
                take_hit = bar.high >= position.take_profit
            else:
                stop_hit = bar.high >= position.stop_loss
                take_hit = bar.low <= position.take_profit

            if not stop_hit and not take_hit:
                continue

            if stop_hit and take_hit:
                exit_reason = "STOP_AND_TP_SAME_BAR_STOP_FIRST"
                target_price = position.stop_loss
                exit_type = "STOP_LOSS"
            elif stop_hit:
                exit_reason = "STOP_LOSS"
                target_price = position.stop_loss
                exit_type = "STOP_LOSS"
            else:
                exit_reason = "TAKE_PROFIT"
                target_price = position.take_profit
                exit_type = "TAKE_PROFIT"

            fill_price, slippage_exit = self._apply_exit_fill(
                action=position.action,
                target_price=target_price,
                bar=bar,
                exit_type=exit_type,
            )
            self._close_position(
                position=position,
                exit_bar=bar,
                exit_price=fill_price,
                slippage_exit=slippage_exit,
                exit_reason=exit_reason,
            )

    def _close_position(
        self,
        *,
        position: PaperPosition,
        exit_bar: MarketBar,
        exit_price: float,
        slippage_exit: float,
        exit_reason: str,
    ) -> None:
        commission_exit = self.commission_model.calculate(symbol=position.symbol, lots=position.lots)
        direction = 1.0 if position.action == SignalAction.BUY else -1.0
        gross_pnl = (exit_price - position.entry_price) * position.units * direction
        net_pnl = gross_pnl - position.commission_entry - commission_exit
        self.cash += gross_pnl - commission_exit
        self.realized_pnl = self.cash - self.initial_balance
        self.closed_trades += 1
        self.last_closed_pnl = net_pnl
        if net_pnl < 0.0:
            self.consecutive_losses += 1
            self.last_loss_at = exit_bar.timestamp
        else:
            self.consecutive_losses = 0

        self._ledger.append(
            PaperTradeLedgerEntry(
                trade_id=position.trade_id,
                broker_order_id=position.broker_order_id,
                decision_id=position.decision_id,
                trace_id=position.trace_id,
                symbol=position.symbol,
                timeframe=position.timeframe,
                side=position.action.value,
                units=position.units,
                lots=position.lots,
                entry_price=position.entry_price,
                exit_price=exit_price,
                stop_loss=position.stop_loss,
                take_profit=position.take_profit,
                slippage_entry=position.slippage_entry,
                slippage_exit=slippage_exit,
                commission=position.commission_entry + commission_exit,
                gross_pnl=gross_pnl,
                net_pnl=net_pnl,
                exit_reason=exit_reason,
                opened_at=position.opened_at,
                closed_at=exit_bar.timestamp,
            )
        )
        self._positions.pop(position.trade_id, None)

    def get_account_snapshot(self, symbol: str, mark_price: float | None = None) -> AccountSnapshot:
        open_positions_by_symbol, symbol_exposure_units = self._open_positions_by_symbol()
        equity = self._equity(symbol_override=symbol, mark_price=mark_price)
        return AccountSnapshot(
            balance=self.cash,
            equity=equity,
            free_margin=max(0.0, equity),
            day_start_equity=self.day_start_equity,
            open_positions=len(self._positions),
            peak_equity=self.peak_equity,
            open_positions_by_symbol=open_positions_by_symbol,
            symbol_exposure_units=symbol_exposure_units,
            consecutive_losses=self.consecutive_losses,
            last_closed_pnl=self.last_closed_pnl,
            last_loss_at=self.last_loss_at,
        )

    def receive_latest_state(self, **_: object) -> StateMessage:
        if self._last_state_symbol is None or self._last_state_symbol not in self._latest_bars:
            raise RuntimeError("No current market state is available for paper execution.")

        now = utc_now()
        state_symbol = self._last_state_symbol
        latest_bar = self._latest_bars[state_symbol]
        bid, ask = self._quote_from_close(latest_bar)
        recent_bars = [
            RecentBar(
                timestamp=bar.timestamp,
                open=bar.open,
                high=bar.high,
                low=bar.low,
                close=bar.close,
                volume=bar.volume,
            )
            for bar in self._recent_bars.get(state_symbol, deque())
        ]
        position_snapshots: list[PositionSnapshot] = []
        for index, position in enumerate(self._positions.values(), start=1):
            current_price = self._mark_price_for_symbol(position.symbol) or position.entry_price
            position_snapshots.append(
                PositionSnapshot(
                    ticket=index,
                    symbol=position.symbol,
                    direction=position.action.value.upper(),
                    volume=position.lots,
                    open_price=position.entry_price,
                    stop_loss=position.stop_loss,
                    take_profit=position.take_profit,
                    profit=position.unrealized_pnl(current_price),
                )
            )
        account = self.get_account_snapshot(state_symbol, mark_price=latest_bar.close)
        return StateMessage(
            message_id=build_message_id("paper-state", when=now),
            symbol=state_symbol,
            timeframe=latest_bar.timeframe,
            timestamp=now,
            bid=bid,
            ask=ask,
            spread=ask - bid,
            recent_bars=recent_bars,
            open_positions=position_snapshots,
            balance=account.balance,
            equity=account.equity,
            free_margin=account.free_margin,
            terminal_status=TerminalStatus(
                connected=True,
                trade_allowed=True,
                expert_enabled=True,
                dlls_allowed=False,
                trade_context_busy=False,
                quote_age_seconds=0,
                session_status="PAPER",
                server="PAPER",
                company="Codex Paper Simulator",
                ping_ms=0,
            ),
            created_at=now,
        )

    def place_order(self, intent: TradeIntent) -> ExecutionReport:
        if intent.decision_id in self._seen_decision_ids:
            return self._rejected_report(
                trace_id=intent.trace_id,
                message="Duplicate paper decision_id detected.",
            )

        latest_bar = self._latest_bars.get(intent.symbol)
        if latest_bar is None:
            return self._rejected_report(
                trace_id=intent.trace_id,
                message=f"No market state is available for {intent.symbol}.",
            )

        fill_price, slippage_entry = self._apply_entry_fill(intent.action, latest_bar)
        if intent.action == SignalAction.BUY and not (intent.stop_loss < fill_price < intent.take_profit):
            return self._rejected_report(
                trace_id=intent.trace_id,
                message="Invalid BUY SL/TP after paper fill estimation.",
            )
        if intent.action == SignalAction.SELL and not (intent.take_profit < fill_price < intent.stop_loss):
            return self._rejected_report(
                trace_id=intent.trace_id,
                message="Invalid SELL SL/TP after paper fill estimation.",
            )

        commission_entry = self.commission_model.calculate(symbol=intent.symbol, lots=intent.lots or 0.0)
        self.cash -= commission_entry
        self.realized_pnl = self.cash - self.initial_balance
        self._trade_sequence += 1
        broker_order_id = f"paper-{self._trade_sequence:06d}"
        position = PaperPosition(
            trade_id=f"trade-{self._trade_sequence:06d}",
            broker_order_id=broker_order_id,
            decision_id=intent.decision_id,
            trace_id=intent.trace_id,
            symbol=intent.symbol,
            timeframe=intent.timeframe,
            action=intent.action,
            units=intent.units,
            lots=intent.lots or 0.0,
            entry_price=fill_price,
            stop_loss=intent.stop_loss,
            take_profit=intent.take_profit,
            slippage_entry=slippage_entry,
            commission_entry=commission_entry,
            opened_at=intent.timestamp,
            comment=intent.comment,
        )
        self._positions[position.trade_id] = position
        self._seen_decision_ids.add(intent.decision_id)
        return ExecutionReport(
            status=OrderStatus.SIMULATED,
            trace_id=intent.trace_id,
            timestamp=utc_now(),
            message="Paper order simulated.",
            broker_order_id=broker_order_id,
            fill_price=fill_price,
        )

    def record_blocked_trade(self, entry: PaperBlockedTrade) -> None:
        self._blocked_trades.append(entry)

    def record_strategy_rationale(self, entry: PaperStrategyLogEntry) -> None:
        self._strategy_rationale.append(entry)

    def position_states(self) -> list[PaperPositionState]:
        states: list[PaperPositionState] = []
        for position in self._positions.values():
            current_price = self._mark_price_for_symbol(position.symbol) or position.entry_price
            states.append(
                PaperPositionState(
                    trade_id=position.trade_id,
                    broker_order_id=position.broker_order_id,
                    decision_id=position.decision_id,
                    symbol=position.symbol,
                    timeframe=position.timeframe,
                    side=position.action.value,
                    units=position.units,
                    lots=position.lots,
                    entry_price=position.entry_price,
                    current_price=current_price,
                    stop_loss=position.stop_loss,
                    take_profit=position.take_profit,
                    unrealized_pnl=position.unrealized_pnl(current_price),
                    opened_at=position.opened_at,
                )
            )
        return sorted(states, key=lambda item: (item.symbol, item.opened_at))

    def pnl_summary(self) -> PaperPnLSummary:
        position_states = self.position_states()
        unrealized = sum(state.unrealized_pnl for state in position_states)
        wins = sum(1 for trade in self._ledger if trade.net_pnl > 0.0)
        losses = sum(1 for trade in self._ledger if trade.net_pnl < 0.0)
        trade_count_by_symbol = Counter(trade.symbol for trade in self._ledger)
        realized_pnl_by_symbol: dict[str, float] = {}
        for trade in self._ledger:
            realized_pnl_by_symbol[trade.symbol] = realized_pnl_by_symbol.get(trade.symbol, 0.0) + trade.net_pnl
        return PaperPnLSummary(
            initial_balance=self.initial_balance,
            cash=self.cash,
            equity=self.cash + unrealized,
            realized_pnl=self.realized_pnl,
            unrealized_pnl=unrealized,
            total_trades=len(self._ledger),
            wins=wins,
            losses=losses,
            open_positions=len(position_states),
            blocked_trades=len(self._blocked_trades),
            strategy_events=len(self._strategy_rationale),
            trade_count_by_symbol=dict(trade_count_by_symbol),
            realized_pnl_by_symbol=realized_pnl_by_symbol,
        )

    def snapshot_result(self) -> PaperRunResult:
        return PaperRunResult(
            summary=self.pnl_summary(),
            trade_ledger=list(self._ledger),
            position_states=self.position_states(),
            blocked_trades=list(self._blocked_trades),
            strategy_rationale_log=list(self._strategy_rationale),
        )
