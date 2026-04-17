"""Rolling walk-forward validation without parameter fitting."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from statistics import mean

from backtest.engine import BacktestEngine, BacktestRunResult
from common.models import BacktestSummary, MarketBar


@dataclass(slots=True)
class WalkForwardWindow:
    """One train/test window evaluated with a fixed parameter set."""

    index: int
    train_start_bar: int
    train_end_bar: int
    test_start_bar: int
    test_end_bar: int
    train_result: BacktestRunResult
    test_result: BacktestRunResult

    def to_dict(self) -> dict[str, object]:
        return {
            "index": self.index,
            "train_start_bar": self.train_start_bar,
            "train_end_bar": self.train_end_bar,
            "test_start_bar": self.test_start_bar,
            "test_end_bar": self.test_end_bar,
            "train_summary": self.train_result.to_dict()["summary"],
            "test_summary": self.test_result.to_dict()["summary"],
        }


@dataclass(slots=True)
class WalkForwardResult:
    """Aggregated walk-forward result."""

    windows: int
    average_final_equity: float
    summaries: list[BacktestSummary]
    window_results: list[WalkForwardWindow] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "windows": self.windows,
            "average_final_equity": self.average_final_equity,
            "summaries": [
                {
                    "total_bars": summary.total_bars,
                    "decisions": summary.decisions,
                    "approved_trades": summary.approved_trades,
                    "closed_trades": summary.closed_trades,
                    "final_equity": summary.final_equity,
                    "realized_pnl": summary.realized_pnl,
                }
                for summary in self.summaries
            ],
            "window_results": [window.to_dict() for window in self.window_results],
        }


class WalkForwardValidator:
    """Runs repeated train/test windows with fixed parameters and no curve fitting."""

    def __init__(
        self,
        coordinator_factory: Callable[[], object],
        window_size: int,
        step_size: int,
        *,
        test_window_size: int | None = None,
    ) -> None:
        self.coordinator_factory = coordinator_factory
        self.window_size = window_size
        self.step_size = step_size
        self.test_window_size = test_window_size or step_size

    def _cleanup_coordinator(self, coordinator: object) -> None:
        audit_store = getattr(coordinator, "audit_store", None)
        close = getattr(audit_store, "close", None)
        if callable(close):
            close()

    def run_detailed(self, bars: list[MarketBar]) -> WalkForwardResult:
        windows: list[WalkForwardWindow] = []
        total_required = self.window_size + self.test_window_size
        if len(bars) < total_required:
            return WalkForwardResult(windows=0, average_final_equity=0.0, summaries=[], window_results=[])

        index = 0
        for train_start in range(0, len(bars) - total_required + 1, self.step_size):
            train_end = train_start + self.window_size
            test_end = train_end + self.test_window_size
            train_bars = bars[train_start:train_end]
            test_bars = bars[train_end:test_end]
            train_coordinator = self.coordinator_factory()
            test_coordinator = self.coordinator_factory()
            try:
                train_engine = BacktestEngine(train_coordinator)
                test_engine = BacktestEngine(test_coordinator)
                train_result = train_engine.run_detailed(train_bars)
                test_result = test_engine.run_detailed(test_bars)
            finally:
                self._cleanup_coordinator(train_coordinator)
                self._cleanup_coordinator(test_coordinator)
            windows.append(
                WalkForwardWindow(
                    index=index,
                    train_start_bar=train_start,
                    train_end_bar=train_end - 1,
                    test_start_bar=train_end,
                    test_end_bar=test_end - 1,
                    train_result=train_result,
                    test_result=test_result,
                )
            )
            index += 1

        summaries = [window.test_result.summary for window in windows]
        average_equity = mean(summary.final_equity for summary in summaries) if summaries else 0.0
        return WalkForwardResult(
            windows=len(windows),
            average_final_equity=average_equity,
            summaries=summaries,
            window_results=windows,
        )

    def run(self, bars: list[MarketBar]) -> WalkForwardResult:
        """Compatibility wrapper for existing callers."""

        return self.run_detailed(bars)
