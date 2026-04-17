"""Realistic deterministic backtesting engine aligned with live components."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any

from backtest.metrics import BacktestMetrics, EquityPoint, TradeRecord, calculate_metrics
from backtest.slippage import (
    CommissionSettings,
    DeterministicSlippageModel,
    FixedCommissionModel,
    SlippageSettings,
)
from common.enums import SignalAction
from common.models import AccountSnapshot, BacktestSummary, MarketBar
from execution.signals import ApprovedExecutionDecision, ExecutionContractError, ExecutionReasonCode
from execution.sl_tp_manager import SLTPManager
from features.session_features import session_label

if TYPE_CHECKING:
    from decision.coordinator import TradingCoordinator


@dataclass(frozen=True, slots=True)
class BacktestConfig:
    """Execution and reporting settings for one backtest run."""

    symbol: str | None = None
    timeframe: str | None = None
    start: datetime | None = None
    end: datetime | None = None
    initial_balance: float = 10_000.0
    force_close_at_end: bool = True
    data_source: str = "synthetic"
    parameter_group_name: str | None = None
    slippage: SlippageSettings = field(default_factory=SlippageSettings)
    commission: CommissionSettings = field(default_factory=CommissionSettings)


@dataclass(slots=True)
class PendingOrder:
    """Decision approved on bar N and executed on bar N+1."""

    decision: ApprovedExecutionDecision
    scheduled_at: datetime
    reason_codes: list[str] = field(default_factory=list)


@dataclass(slots=True)
class SimulatedPosition:
    """One open position held by the backtest simulator."""

    trade_id: str
    decision_id: str
    trace_id: str
    symbol: str
    timeframe: str
    action: SignalAction
    units: int
    lots: float
    entry_time: datetime
    entry_session: str
    entry_price: float
    stop_loss: float
    take_profit: float
    slippage_entry: float
    commission_entry: float
    entry_bar_index: int


@dataclass(slots=True)
class BacktestRunResult:
    """Detailed result for one backtest run."""

    summary: BacktestSummary
    metrics: BacktestMetrics
    symbol: str
    timeframe: str
    start: datetime | None
    end: datetime | None
    parameter_group: dict[str, Any]
    trade_log: list[TradeRecord]
    equity_curve: list[EquityPoint]
    failure_reason_counts: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "summary": {
                "total_bars": self.summary.total_bars,
                "decisions": self.summary.decisions,
                "approved_trades": self.summary.approved_trades,
                "closed_trades": self.summary.closed_trades,
                "final_equity": self.summary.final_equity,
                "realized_pnl": self.summary.realized_pnl,
            },
            "metrics": self.metrics.to_dict(),
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "start": self.start.isoformat() if self.start is not None else None,
            "end": self.end.isoformat() if self.end is not None else None,
            "parameter_group": dict(self.parameter_group),
            "trade_log": [trade.to_dict() for trade in self.trade_log],
            "equity_curve": [point.to_dict() for point in self.equity_curve],
            "failure_reason_counts": dict(self.failure_reason_counts),
        }


class BacktestEngine:
    """Runs a deterministic backtest using the live strategy and risk stack."""

    def __init__(
        self,
        coordinator: "TradingCoordinator",
        *,
        config: BacktestConfig | None = None,
        slippage_model: DeterministicSlippageModel | None = None,
        commission_model: FixedCommissionModel | None = None,
    ) -> None:
        self.coordinator = coordinator
        self.config = config or BacktestConfig(
            symbol=coordinator.settings.broker.symbol,
            timeframe=coordinator.settings.broker.timeframe,
        )
        self.slippage_model = slippage_model or DeterministicSlippageModel(self.config.slippage)
        self.commission_model = commission_model or FixedCommissionModel(self.config.commission)
        self.sl_tp_manager = SLTPManager()
        self._reset_state()

    def _reset_state(self) -> None:
        """Reset simulator state so one engine instance can be reused safely."""

        self._balance = self.config.initial_balance
        self._day_start_equity = self.config.initial_balance
        self._peak_equity = self.config.initial_balance
        self._current_day: date | None = None
        self._last_mark_price: float | None = None
        self._positions: list[SimulatedPosition] = []
        self._pending_order: PendingOrder | None = None
        self._trades: list[TradeRecord] = []
        self._equity_curve: list[EquityPoint] = []
        self._failure_reasons: Counter[str] = Counter()
        self._closed_trades = 0
        self._realized_pnl = 0.0
        self._consecutive_losses = 0
        self._last_closed_pnl: float | None = None
        self._last_loss_at: datetime | None = None

    def _audit(self, event_type: str, trace_id: str, payload: dict[str, Any]) -> None:
        audit_store = getattr(self.coordinator, "audit_store", None)
        if audit_store is not None:
            audit_store.record_payload(event_type, trace_id, payload)

    def _filtered_bars(self, bars: list[MarketBar]) -> list[MarketBar]:
        symbol = self.config.symbol or self.coordinator.settings.broker.symbol
        timeframe = (self.config.timeframe or self.coordinator.settings.broker.timeframe).upper()
        filtered = [
            bar
            for bar in bars
            if bar.symbol == symbol and bar.timeframe.upper() == timeframe
        ]
        if self.config.start is not None:
            start = self.config.start.astimezone(UTC)
            filtered = [bar for bar in filtered if bar.timestamp >= start]
        if self.config.end is not None:
            end = self.config.end.astimezone(UTC)
            filtered = [bar for bar in filtered if bar.timestamp <= end]
        return sorted(filtered, key=lambda item: item.timestamp)

    def _mark_to_market_equity(self, mark_price: float | None) -> float:
        if mark_price is None:
            return self._balance
        unrealized = 0.0
        for position in self._positions:
            direction = 1.0 if position.action == SignalAction.BUY else -1.0
            unrealized += (mark_price - position.entry_price) * position.units * direction
        equity = self._balance + unrealized
        self._peak_equity = max(self._peak_equity, equity)
        return equity

    def _build_account_snapshot(self, symbol: str, mark_price: float | None) -> AccountSnapshot:
        open_positions_by_symbol: dict[str, int] = {}
        symbol_exposure_units: dict[str, int] = {}
        for position in self._positions:
            open_positions_by_symbol[position.symbol] = open_positions_by_symbol.get(position.symbol, 0) + 1
            symbol_exposure_units[position.symbol] = symbol_exposure_units.get(position.symbol, 0) + position.units
        equity = self._mark_to_market_equity(mark_price)
        return AccountSnapshot(
            balance=self._balance,
            equity=equity,
            free_margin=equity,
            day_start_equity=self._day_start_equity,
            open_positions=len(self._positions),
            peak_equity=self._peak_equity,
            open_positions_by_symbol=open_positions_by_symbol,
            symbol_exposure_units=symbol_exposure_units,
            consecutive_losses=self._consecutive_losses,
            last_closed_pnl=self._last_closed_pnl,
            last_loss_at=self._last_loss_at,
        )

    def _record_equity_point(self, bar: MarketBar) -> None:
        equity = self._mark_to_market_equity(bar.close)
        drawdown_pct = 0.0 if self._peak_equity <= 0.0 else max(0.0, self._peak_equity - equity) / self._peak_equity
        self._equity_curve.append(
            EquityPoint(
                timestamp=bar.timestamp,
                balance=self._balance,
                equity=equity,
                drawdown_pct=drawdown_pct,
                open_positions=len(self._positions),
                exposure_units=sum(position.units for position in self._positions),
            )
        )
        self._last_mark_price = bar.close

    def _roll_day(self, bar: MarketBar) -> None:
        bar_day = bar.timestamp.date()
        if self._current_day == bar_day:
            return
        reference = self._last_mark_price if self._last_mark_price is not None else bar.open
        self._day_start_equity = self._mark_to_market_equity(reference)
        self._current_day = bar_day

    def _count_failure(self, codes: list[str] | tuple[str, ...]) -> None:
        for code in codes:
            self._failure_reasons[code] += 1

    def _entry_session(self, timestamp: datetime) -> str:
        return session_label(timestamp).upper()

    def _close_position(
        self,
        *,
        position: SimulatedPosition,
        exit_bar: MarketBar,
        exit_price: float,
        slippage_exit: float,
        exit_reason: str,
        bar_index: int,
    ) -> None:
        commission_exit = self.commission_model.calculate(symbol=position.symbol, lots=position.lots)
        direction = 1.0 if position.action == SignalAction.BUY else -1.0
        gross_pnl = (exit_price - position.entry_price) * position.units * direction
        total_net_pnl = gross_pnl - position.commission_entry - commission_exit
        self._balance += gross_pnl - commission_exit
        self._realized_pnl = self._balance - self.config.initial_balance
        self._closed_trades += 1
        self._last_closed_pnl = total_net_pnl

        if total_net_pnl < 0.0:
            self._consecutive_losses += 1
            self._last_loss_at = exit_bar.timestamp
        else:
            self._consecutive_losses = 0

        trade = TradeRecord(
            trade_id=position.trade_id,
            decision_id=position.decision_id,
            symbol=position.symbol,
            timeframe=position.timeframe,
            side=position.action.value,
            entry_time=position.entry_time,
            exit_time=exit_bar.timestamp,
            entry_session=position.entry_session,
            exit_reason=exit_reason,
            units=position.units,
            lots=position.lots,
            entry_price=position.entry_price,
            exit_price=exit_price,
            stop_loss=position.stop_loss,
            take_profit=position.take_profit,
            commission=position.commission_entry + commission_exit,
            slippage_entry=position.slippage_entry,
            slippage_exit=slippage_exit,
            gross_pnl=gross_pnl,
            net_pnl=total_net_pnl,
            bars_held=max(1, bar_index - position.entry_bar_index + 1),
        )
        self._trades.append(trade)
        self._audit("backtest_trade_closed", position.trace_id, {"trade": trade.to_dict()})

    def _process_exits(self, bar: MarketBar, bar_index: int) -> None:
        survivors: list[SimulatedPosition] = []
        for position in self._positions:
            stop_hit = False
            tp_hit = False
            if position.action == SignalAction.BUY:
                stop_hit = bar.low <= position.stop_loss
                tp_hit = bar.high >= position.take_profit
            else:
                stop_hit = bar.high >= position.stop_loss
                tp_hit = bar.low <= position.take_profit

            if not stop_hit and not tp_hit:
                survivors.append(position)
                continue

            if stop_hit and tp_hit:
                # Conservative assumption for single-bar ambiguity: the adverse fill wins.
                exit_reason = "STOP_AND_TP_SAME_BAR_STOP_FIRST"
                target = position.stop_loss
                exit_type = "STOP_LOSS"
            elif stop_hit:
                exit_reason = "STOP_LOSS"
                target = position.stop_loss
                exit_type = "STOP_LOSS"
            else:
                exit_reason = "TAKE_PROFIT"
                target = position.take_profit
                exit_type = "TAKE_PROFIT"

            fill_price, slippage_exit = self.slippage_model.apply_exit(
                action=position.action,
                target_price=target,
                bar=bar,
                exit_type=exit_type,
            )
            self._close_position(
                position=position,
                exit_bar=bar,
                exit_price=fill_price,
                slippage_exit=slippage_exit,
                exit_reason=exit_reason,
                bar_index=bar_index,
            )

        self._positions = survivors

    def _execute_pending_order(self, bar: MarketBar, bar_index: int) -> None:
        pending = self._pending_order
        if pending is None:
            return

        bid, ask = self.slippage_model.quote_from_open(bar)
        sltp = self.sl_tp_manager.validate(pending.decision, bid=bid, ask=ask)
        if not sltp.allowed:
            self._count_failure(sltp.reason_codes)
            self._audit(
                "backtest_entry_rejected",
                pending.decision.trace_id,
                {"reason_codes": sltp.reason_codes, "payload": sltp.audit_payload},
            )
            self._pending_order = None
            return

        fill_price, slippage_entry = self.slippage_model.apply_entry(
            action=pending.decision.action,
            bar=bar,
        )
        if pending.decision.action == SignalAction.BUY and not (sltp.stop_loss < fill_price < sltp.take_profit):
            self._count_failure([ExecutionReasonCode.SLTP_INVALID.value])
            self._pending_order = None
            return
        if pending.decision.action == SignalAction.SELL and not (sltp.take_profit < fill_price < sltp.stop_loss):
            self._count_failure([ExecutionReasonCode.SLTP_INVALID.value])
            self._pending_order = None
            return

        commission_entry = self.commission_model.calculate(
            symbol=pending.decision.symbol,
            lots=pending.decision.lots or 0.0,
        )
        self._balance -= commission_entry
        position = SimulatedPosition(
            trade_id=f"trade-{len(self._trades) + len(self._positions) + 1:06d}",
            decision_id=pending.decision.decision_id,
            trace_id=pending.decision.trace_id,
            symbol=pending.decision.symbol,
            timeframe=pending.decision.timeframe,
            action=pending.decision.action,
            units=pending.decision.units,
            lots=pending.decision.lots or 0.0,
            entry_time=bar.timestamp,
            entry_session=self._entry_session(bar.timestamp),
            entry_price=fill_price,
            stop_loss=sltp.stop_loss,
            take_profit=sltp.take_profit,
            slippage_entry=slippage_entry,
            commission_entry=commission_entry,
            entry_bar_index=bar_index,
        )
        self._positions.append(position)
        self._audit(
            "backtest_trade_opened",
            position.trace_id,
            {
                "trade_id": position.trade_id,
                "entry_price": position.entry_price,
                "stop_loss": position.stop_loss,
                "take_profit": position.take_profit,
                "lots": position.lots,
            },
        )
        self._pending_order = None

    def _force_close_positions(self, final_bar: MarketBar, bar_index: int) -> None:
        for position in list(self._positions):
            spread = self.slippage_model.spread_price(final_bar) / 2.0
            target = final_bar.close - spread if position.action == SignalAction.BUY else final_bar.close + spread
            fill_price, slippage_exit = self.slippage_model.apply_exit(
                action=position.action,
                target_price=target,
                bar=final_bar,
                exit_type="END_OF_TEST",
            )
            self._close_position(
                position=position,
                exit_bar=final_bar,
                exit_price=fill_price,
                slippage_exit=slippage_exit,
                exit_reason="FORCED_END_OF_TEST",
                bar_index=bar_index,
            )
        self._positions = []

    def _parameter_group(self) -> dict[str, Any]:
        settings = self.coordinator.settings
        return {
            "group_name": self.config.parameter_group_name or settings.strategy.name,
            "strategy_name": settings.strategy.name,
            "strategy_fast_period": settings.strategy.fast_period,
            "strategy_slow_period": settings.strategy.slow_period,
            "strategy_params": dict(settings.strategy.params),
            "risk_max_risk_per_trade_pct": settings.risk.max_risk_per_trade_pct,
            "risk_max_daily_loss_pct": settings.risk.max_daily_loss_pct,
            "risk_max_drawdown_pct": settings.risk.max_drawdown_pct,
            "slippage_base_points": self.config.slippage.base_points,
            "slippage_max_points": self.config.slippage.max_points,
            "commission_per_lot": self.config.commission.per_lot,
        }

    def run_detailed(self, bars: list[MarketBar]) -> BacktestRunResult:
        self._reset_state()
        filtered = self._filtered_bars(bars)
        if not filtered:
            empty_summary = BacktestSummary(
                total_bars=0,
                decisions=0,
                approved_trades=0,
                closed_trades=0,
                final_equity=self.config.initial_balance,
                realized_pnl=0.0,
            )
            empty_metrics = calculate_metrics(
                trades=[],
                equity_curve=[],
                initial_equity=self.config.initial_balance,
                failure_reason_counts={},
            )
            return BacktestRunResult(
                summary=empty_summary,
                metrics=empty_metrics,
                symbol=self.config.symbol or self.coordinator.settings.broker.symbol,
                timeframe=self.config.timeframe or self.coordinator.settings.broker.timeframe,
                start=self.config.start,
                end=self.config.end,
                parameter_group=self._parameter_group(),
                trade_log=[],
                equity_curve=[],
                failure_reason_counts={},
            )

        history: list[MarketBar] = []
        decisions = 0
        approved_decisions = 0

        for bar_index, bar in enumerate(filtered):
            self._roll_day(bar)
            self._execute_pending_order(bar, bar_index)
            self._process_exits(bar, bar_index)
            self._record_equity_point(bar)

            history.append(bar)
            if len(history) < self.coordinator.minimum_history:
                continue
            if bar_index >= len(filtered) - 1:
                continue

            trace_id = f"cycle-{bar_index:06d}"
            snapshot = self.coordinator.feature_pipeline.build_snapshot(history)
            signal = self.coordinator.strategy.generate(snapshot, trace_id)
            session_allowed, session_reason = self.coordinator.session_filter.evaluate(bar)
            events = self.coordinator.news_provider.events_for_symbol(bar.symbol)
            gate = self.coordinator.news_gate.evaluate(
                as_of=bar.timestamp,
                symbol=bar.symbol,
                events=events,
                context_timestamp=bar.timestamp,
            )
            account = self._build_account_snapshot(bar.symbol, bar.close)
            risk_decision = self.coordinator.risk_engine.evaluate(
                signal=signal,
                bar=bar,
                account=account,
                gate=gate,
                session_allowed=session_allowed,
                session_reason=session_reason,
                snapshot=snapshot,
            )
            decisions += 1

            self._audit("backtest_signal", trace_id, {"signal": signal, "risk_decision": risk_decision})

            if not risk_decision.approved:
                self._count_failure(risk_decision.reason_codes or [risk_decision.reason])
                continue

            try:
                approved = ApprovedExecutionDecision.from_risk_decision(risk_decision)
            except ExecutionContractError as exc:
                self._count_failure([str(exc)])
                continue

            approved_decisions += 1
            self._pending_order = PendingOrder(
                decision=approved,
                scheduled_at=bar.timestamp,
                reason_codes=list(risk_decision.reason_codes),
            )

        final_bar = filtered[-1]
        if self.config.force_close_at_end and self._positions:
            self._force_close_positions(final_bar, len(filtered) - 1)
            self._record_equity_point(final_bar)

        final_equity = self._equity_curve[-1].equity if self._equity_curve else self.config.initial_balance
        summary = BacktestSummary(
            total_bars=len(filtered),
            decisions=decisions,
            approved_trades=approved_decisions,
            closed_trades=self._closed_trades,
            final_equity=final_equity,
            realized_pnl=self._balance - self.config.initial_balance,
        )
        metrics = calculate_metrics(
            trades=self._trades,
            equity_curve=self._equity_curve,
            initial_equity=self.config.initial_balance,
            failure_reason_counts=self._failure_reasons,
        )
        return BacktestRunResult(
            summary=summary,
            metrics=metrics,
            symbol=filtered[0].symbol,
            timeframe=filtered[0].timeframe,
            start=filtered[0].timestamp,
            end=filtered[-1].timestamp,
            parameter_group=self._parameter_group(),
            trade_log=list(self._trades),
            equity_curve=list(self._equity_curve),
            failure_reason_counts=dict(self._failure_reasons),
        )

    def run(self, bars: list[MarketBar]) -> BacktestSummary:
        """Return the legacy summary contract for the coordinator path."""

        return self.run_detailed(bars).summary
