"""Metrics and typed outputs for deterministic backtests."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from statistics import mean, stdev
from typing import Any

from common.clock import ensure_utc


@dataclass(slots=True)
class TradeRecord:
    """Closed trade record exported by the backtest engine."""

    trade_id: str
    decision_id: str
    symbol: str
    timeframe: str
    side: str
    entry_time: datetime
    exit_time: datetime
    entry_session: str
    exit_reason: str
    units: int
    lots: float
    entry_price: float
    exit_price: float
    stop_loss: float
    take_profit: float
    commission: float
    slippage_entry: float
    slippage_exit: float
    gross_pnl: float
    net_pnl: float
    bars_held: int

    def __post_init__(self) -> None:
        self.entry_time = ensure_utc(self.entry_time)
        self.exit_time = ensure_utc(self.exit_time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "trade_id": self.trade_id,
            "decision_id": self.decision_id,
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "side": self.side,
            "entry_time": self.entry_time.isoformat(),
            "exit_time": self.exit_time.isoformat(),
            "entry_session": self.entry_session,
            "exit_reason": self.exit_reason,
            "units": self.units,
            "lots": self.lots,
            "entry_price": self.entry_price,
            "exit_price": self.exit_price,
            "stop_loss": self.stop_loss,
            "take_profit": self.take_profit,
            "commission": self.commission,
            "slippage_entry": self.slippage_entry,
            "slippage_exit": self.slippage_exit,
            "gross_pnl": self.gross_pnl,
            "net_pnl": self.net_pnl,
            "bars_held": self.bars_held,
        }


@dataclass(slots=True)
class EquityPoint:
    """One equity-curve observation."""

    timestamp: datetime
    balance: float
    equity: float
    drawdown_pct: float
    open_positions: int
    exposure_units: int

    def __post_init__(self) -> None:
        self.timestamp = ensure_utc(self.timestamp)

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp.isoformat(),
            "balance": self.balance,
            "equity": self.equity,
            "drawdown_pct": self.drawdown_pct,
            "open_positions": self.open_positions,
            "exposure_units": self.exposure_units,
        }


@dataclass(slots=True)
class SessionStat:
    """Summary statistics for trades entered in one session."""

    trades: int = 0
    wins: int = 0
    losses: int = 0
    net_pnl: float = 0.0

    @property
    def win_rate(self) -> float:
        return self.wins / self.trades if self.trades else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "trades": self.trades,
            "wins": self.wins,
            "losses": self.losses,
            "win_rate": self.win_rate,
            "net_pnl": self.net_pnl,
        }


@dataclass(slots=True)
class ExposureMetrics:
    """Exposure-related summary metrics."""

    time_in_market_pct: float
    average_open_positions: float
    max_open_positions: int
    average_exposure_units: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "time_in_market_pct": self.time_in_market_pct,
            "average_open_positions": self.average_open_positions,
            "max_open_positions": self.max_open_positions,
            "average_exposure_units": self.average_exposure_units,
        }


@dataclass(slots=True)
class BacktestMetrics:
    """Full summary metrics for a backtest run."""

    total_trades: int
    win_rate: float
    average_win: float
    average_loss: float
    expectancy: float
    profit_factor: float
    maximum_drawdown_pct: float
    return_by_month: dict[str, float]
    max_consecutive_losses: int
    exposure: ExposureMetrics
    session_stats: dict[str, SessionStat]
    failure_reason_counts: dict[str, int]
    gross_profit: float = 0.0
    gross_loss: float = 0.0
    # Risk-adjusted metrics
    total_return_pct: float = 0.0
    sharpe_ratio: float = 0.0
    calmar_ratio: float = 0.0
    annualised_return_pct: float = 0.0
    annualised_volatility_pct: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_trades": self.total_trades,
            "win_rate": self.win_rate,
            "average_win": self.average_win,
            "average_loss": self.average_loss,
            "expectancy": self.expectancy,
            "profit_factor": self.profit_factor,
            "maximum_drawdown_pct": self.maximum_drawdown_pct,
            "return_by_month": dict(self.return_by_month),
            "max_consecutive_losses": self.max_consecutive_losses,
            "exposure": self.exposure.to_dict(),
            "session_stats": {
                session: stat.to_dict() for session, stat in self.session_stats.items()
            },
            "failure_reason_counts": dict(self.failure_reason_counts),
            "gross_profit": self.gross_profit,
            "gross_loss": self.gross_loss,
            "total_return_pct": self.total_return_pct,
            "sharpe_ratio": self.sharpe_ratio,
            "calmar_ratio": self.calmar_ratio,
            "annualised_return_pct": self.annualised_return_pct,
            "annualised_volatility_pct": self.annualised_volatility_pct,
        }


def _annualisation_factor(equity_curve: list[EquityPoint]) -> float:
    """Estimate how many bars fit in a calendar year for annualisation."""
    if len(equity_curve) < 2:
        return 1.0
    span_seconds = (equity_curve[-1].timestamp - equity_curve[0].timestamp).total_seconds()
    if span_seconds <= 0:
        return 1.0
    bars_per_year = len(equity_curve) / (span_seconds / (365.25 * 24 * 3600))
    return max(bars_per_year, 1.0)


def _sharpe_ratio(
    trade_returns: list[float],
    *,
    risk_free_rate: float = 0.0,
    periods_per_year: float = 252.0,
) -> float:
    """Annualised Sharpe ratio from a sequence of per-trade returns."""
    if len(trade_returns) < 2:
        return 0.0
    avg = mean(trade_returns)
    try:
        vol = stdev(trade_returns)
    except Exception:
        return 0.0
    if vol == 0.0:
        return 0.0
    excess = avg - risk_free_rate / periods_per_year
    return (excess / vol) * math.sqrt(periods_per_year)


def calculate_metrics(
    *,
    trades: list[TradeRecord],
    equity_curve: list[EquityPoint],
    initial_equity: float,
    failure_reason_counts: Counter[str] | dict[str, int],
) -> BacktestMetrics:
    """Compute trade, drawdown, monthly, session, exposure, and risk-adjusted metrics."""

    positive = [trade.net_pnl for trade in trades if trade.net_pnl > 0.0]
    negative = [trade.net_pnl for trade in trades if trade.net_pnl < 0.0]
    total_trades = len(trades)
    wins = len(positive)
    losses = len(negative)
    win_rate = wins / total_trades if total_trades else 0.0
    average_win = mean(positive) if positive else 0.0
    average_loss = mean(negative) if negative else 0.0
    expectancy = mean([trade.net_pnl for trade in trades]) if trades else 0.0
    gross_profit = sum(positive)
    gross_loss = abs(sum(negative))
    if gross_loss > 0.0:
        profit_factor = gross_profit / gross_loss
    elif gross_profit > 0.0:
        profit_factor = float("inf")
    else:
        profit_factor = 0.0

    maximum_drawdown = max((point.drawdown_pct for point in equity_curve), default=0.0)

    month_end_equity: dict[str, float] = {}
    for point in equity_curve:
        month_key = point.timestamp.strftime("%Y-%m")
        month_end_equity[month_key] = point.equity
    return_by_month: dict[str, float] = {}
    previous_equity = initial_equity
    for month_key in sorted(month_end_equity):
        end_equity = month_end_equity[month_key]
        if previous_equity > 0.0:
            return_by_month[month_key] = (end_equity - previous_equity) / previous_equity
        else:
            return_by_month[month_key] = 0.0
        previous_equity = end_equity

    consecutive_losses = 0
    max_consecutive_losses = 0
    session_stats: defaultdict[str, SessionStat] = defaultdict(SessionStat)
    for trade in trades:
        if trade.net_pnl < 0.0:
            consecutive_losses += 1
            max_consecutive_losses = max(max_consecutive_losses, consecutive_losses)
        else:
            consecutive_losses = 0

        stat = session_stats[trade.entry_session]
        stat.trades += 1
        stat.net_pnl += trade.net_pnl
        if trade.net_pnl > 0.0:
            stat.wins += 1
        elif trade.net_pnl < 0.0:
            stat.losses += 1

    total_points = len(equity_curve)
    time_in_market = sum(1 for point in equity_curve if point.open_positions > 0)
    average_open_positions = (
        sum(point.open_positions for point in equity_curve) / total_points if total_points else 0.0
    )
    average_exposure_units = (
        sum(point.exposure_units for point in equity_curve) / total_points if total_points else 0.0
    )
    max_open_positions = max((point.open_positions for point in equity_curve), default=0)
    exposure = ExposureMetrics(
        time_in_market_pct=(time_in_market / total_points) if total_points else 0.0,
        average_open_positions=average_open_positions,
        max_open_positions=max_open_positions,
        average_exposure_units=average_exposure_units,
    )

    if isinstance(failure_reason_counts, Counter):
        failure_counts = dict(failure_reason_counts)
    else:
        failure_counts = dict(failure_reason_counts)

    # -------------------------------------------------------------------
    # Risk-adjusted metrics
    # -------------------------------------------------------------------
    final_equity = equity_curve[-1].equity if equity_curve else initial_equity
    total_return_pct = (
        (final_equity - initial_equity) / initial_equity if initial_equity > 0.0 else 0.0
    )

    # Per-trade return as fraction of initial equity for Sharpe calculation.
    bars_per_year = _annualisation_factor(equity_curve)
    trade_returns_pct = [
        trade.net_pnl / initial_equity for trade in trades if initial_equity > 0.0
    ]
    sharpe = _sharpe_ratio(trade_returns_pct, periods_per_year=max(bars_per_year, 1.0))

    # Annualised return: CAGR from duration of equity curve.
    span_seconds = 0.0
    if len(equity_curve) >= 2:
        span_seconds = (equity_curve[-1].timestamp - equity_curve[0].timestamp).total_seconds()
    years = span_seconds / (365.25 * 24 * 3600) if span_seconds > 0 else 1.0
    annualised_return = (
        ((final_equity / initial_equity) ** (1.0 / years) - 1.0)
        if initial_equity > 0.0 and years > 0.0
        else 0.0
    )

    # Annualised volatility from per-bar equity returns.
    bar_returns: list[float] = []
    if len(equity_curve) >= 2:
        for i in range(1, len(equity_curve)):
            prev = equity_curve[i - 1].equity
            if prev > 0.0:
                bar_returns.append((equity_curve[i].equity - prev) / prev)
    ann_vol = 0.0
    if len(bar_returns) >= 2:
        try:
            ann_vol = stdev(bar_returns) * math.sqrt(max(bars_per_year, 1.0))
        except Exception:
            ann_vol = 0.0

    # Calmar ratio: annualised return / maximum drawdown.
    calmar = (
        annualised_return / maximum_drawdown
        if maximum_drawdown > 0.0
        else (annualised_return if annualised_return > 0.0 else 0.0)
    )

    return BacktestMetrics(
        total_trades=total_trades,
        win_rate=win_rate,
        average_win=average_win,
        average_loss=average_loss,
        expectancy=expectancy,
        profit_factor=profit_factor,
        maximum_drawdown_pct=maximum_drawdown,
        return_by_month=return_by_month,
        max_consecutive_losses=max_consecutive_losses,
        exposure=exposure,
        session_stats=dict(session_stats),
        failure_reason_counts=failure_counts,
        gross_profit=gross_profit,
        gross_loss=gross_loss,
        total_return_pct=total_return_pct,
        sharpe_ratio=round(sharpe, 4),
        calmar_ratio=round(calmar, 4),
        annualised_return_pct=round(annualised_return, 6),
        annualised_volatility_pct=round(ann_vol, 6),
    )
