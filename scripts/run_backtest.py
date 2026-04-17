"""Run a deterministic backtest and write HTML/JSON reports."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
import sys
from typing import Any

import yaml


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_PATH = REPO_ROOT / "src"
if str(SRC_PATH) not in sys.path:
    sys.path.insert(0, str(SRC_PATH))

from backtest.engine import BacktestConfig, BacktestEngine
from backtest.report import BacktestReportWriter
from backtest.slippage import CommissionSettings, SlippageSettings
from backtest.walk_forward import WalkForwardResult, WalkForwardValidator
from decision.coordinator import TradingCoordinator, build_coordinator
from market_data.fetch_rates import MT5RatesFetcher, RatesRequest
from market_data.feed import SyntheticMarketDataFeed
from market_data.quality_checks import MarketDataQualityChecker
from settings.loader import load_settings
from settings.models import AppSettings
from settings.startup_self_check import run_startup_self_check
from common.timeframes import timeframe_to_timedelta


def _read_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def _ensure_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _parse_datetime(value: Any) -> datetime | None:
    if value in {None, ""}:
        return None
    if isinstance(value, datetime):
        return _ensure_utc(value)
    if isinstance(value, str):
        return _ensure_utc(datetime.fromisoformat(value))
    raise TypeError(f"Unsupported datetime value: {value!r}")


def _resolve_path(path_value: str | None, *, root: Path) -> Path | None:
    if not path_value:
        return None
    path = Path(path_value)
    return path if path.is_absolute() else (root / path)


def _default_start_price(symbol: str) -> float:
    mapping = {
        "EURUSD": 1.1000,
        "GBPUSD": 1.2700,
        "USDJPY": 145.00,
        "XAUUSD": 2300.0,
        "XAGUSD": 26.0,
    }
    return mapping.get(symbol.upper(), 1.0)


@dataclass(frozen=True, slots=True)
class WalkForwardScriptConfig:
    enabled: bool = False
    window_size: int = 180
    step_size: int = 90
    test_window_size: int = 90


@dataclass(frozen=True, slots=True)
class ScriptBacktestConfig:
    data_source: str
    symbol: str
    timeframe: str
    bars: int
    start: datetime | None
    end: datetime | None
    start_price: float
    output_dir: Path
    parameter_group_name: str | None
    force_close_at_end: bool
    slippage: SlippageSettings = field(default_factory=SlippageSettings)
    commission: CommissionSettings = field(default_factory=CommissionSettings)
    walk_forward: WalkForwardScriptConfig = field(default_factory=WalkForwardScriptConfig)


def _load_script_config(config_dir: Path, settings: AppSettings) -> ScriptBacktestConfig:
    raw = _read_yaml(config_dir / "backtest.yaml").get("backtest", {})
    symbol = str(raw.get("symbol", settings.broker.symbol))
    timeframe = str(raw.get("timeframe", settings.broker.timeframe)).upper()
    output_dir = _resolve_path(raw.get("output_dir"), root=settings.root_path) or (
        settings.root_path / "reports" / "backtests" / f"{symbol.lower()}_{timeframe.lower()}"
    )
    slippage_raw = raw.get("slippage", {})
    commission_raw = raw.get("commission", {})
    walk_raw = raw.get("walk_forward", {})
    return ScriptBacktestConfig(
        data_source=str(raw.get("data_source", "synthetic")).lower(),
        symbol=symbol,
        timeframe=timeframe,
        bars=int(raw.get("bars", 600)),
        start=_parse_datetime(raw.get("start")),
        end=_parse_datetime(raw.get("end")),
        start_price=float(raw.get("start_price", _default_start_price(symbol))),
        output_dir=output_dir,
        parameter_group_name=str(raw["parameter_group_name"]) if raw.get("parameter_group_name") else None,
        force_close_at_end=bool(raw.get("force_close_at_end", True)),
        slippage=SlippageSettings(
            base_points=float(slippage_raw.get("base_points", 1.0)),
            spread_weight=float(slippage_raw.get("spread_weight", 0.5)),
            range_weight=float(slippage_raw.get("range_weight", 0.2)),
            max_points=float(slippage_raw.get("max_points", 12.0)),
        ),
        commission=CommissionSettings(
            per_lot=float(commission_raw.get("per_lot", 0.0)),
            minimum_per_side=float(commission_raw.get("minimum_per_side", 0.0)),
        ),
        walk_forward=WalkForwardScriptConfig(
            enabled=bool(walk_raw.get("enabled", False)),
            window_size=int(walk_raw.get("window_size", 180)),
            step_size=int(walk_raw.get("step_size", 90)),
            test_window_size=int(walk_raw.get("test_window_size", walk_raw.get("step_size", 90))),
        ),
    )


def _apply_overrides(config: ScriptBacktestConfig, args: argparse.Namespace) -> ScriptBacktestConfig:
    walk_forward = config.walk_forward
    if args.walk_forward:
        walk_forward = replace(walk_forward, enabled=True)
    if args.no_walk_forward:
        walk_forward = replace(walk_forward, enabled=False)
    if args.window_size is not None:
        walk_forward = replace(walk_forward, window_size=args.window_size)
    if args.step_size is not None:
        walk_forward = replace(walk_forward, step_size=args.step_size)
    if args.test_window_size is not None:
        walk_forward = replace(walk_forward, test_window_size=args.test_window_size)

    return ScriptBacktestConfig(
        data_source=str(args.data_source or config.data_source).lower(),
        symbol=str(args.symbol or config.symbol).upper(),
        timeframe=str(args.timeframe or config.timeframe).upper(),
        bars=int(args.bars if args.bars is not None else config.bars),
        start=_parse_datetime(args.start) if args.start is not None else config.start,
        end=_parse_datetime(args.end) if args.end is not None else config.end,
        start_price=float(args.start_price if args.start_price is not None else config.start_price),
        output_dir=_resolve_path(args.output_dir, root=REPO_ROOT) or config.output_dir,
        parameter_group_name=args.parameter_group or config.parameter_group_name,
        force_close_at_end=(
            config.force_close_at_end if args.force_close_at_end is None else bool(args.force_close_at_end)
        ),
        slippage=SlippageSettings(
            base_points=float(args.slippage_base if args.slippage_base is not None else config.slippage.base_points),
            spread_weight=float(
                args.slippage_spread_weight
                if args.slippage_spread_weight is not None
                else config.slippage.spread_weight
            ),
            range_weight=float(
                args.slippage_range_weight
                if args.slippage_range_weight is not None
                else config.slippage.range_weight
            ),
            max_points=float(
                args.slippage_max if args.slippage_max is not None else config.slippage.max_points
            ),
        ),
        commission=CommissionSettings(
            per_lot=float(args.commission_per_lot if args.commission_per_lot is not None else config.commission.per_lot),
            minimum_per_side=float(
                args.commission_minimum
                if args.commission_minimum is not None
                else config.commission.minimum_per_side
            ),
        ),
        walk_forward=walk_forward,
    )


def _validate_script_config(config: ScriptBacktestConfig) -> None:
    if config.bars <= 0 and (config.start is None or config.end is None):
        raise ValueError("bars must be positive when a full start/end range is not provided.")
    if config.start is not None and config.end is not None and config.end <= config.start:
        raise ValueError("end must be later than start.")
    if config.walk_forward.window_size <= 0 or config.walk_forward.step_size <= 0:
        raise ValueError("walk-forward window_size and step_size must be positive.")
    if config.walk_forward.test_window_size <= 0:
        raise ValueError("walk-forward test_window_size must be positive.")


def _resolve_bars(config: ScriptBacktestConfig) -> int:
    if config.start is not None and config.end is not None:
        interval = timeframe_to_timedelta(config.timeframe)
        seconds = (config.end - config.start).total_seconds()
        return max(1, int(seconds // interval.total_seconds()) + 1)
    return config.bars


def _load_runtime_settings(
    *,
    config_dir: Path,
    env_file: Path,
    symbol: str,
    timeframe: str,
) -> AppSettings:
    settings = load_settings(mode="backtest", config_dir=config_dir, env_file=env_file)
    settings.broker.symbol = symbol
    settings.broker.timeframe = timeframe
    return settings


def _load_bars(config: ScriptBacktestConfig, settings: AppSettings) -> list[Any]:
    if config.data_source == "mt5":
        fetcher = MT5RatesFetcher(
            mt5_path=settings.broker.mt5_path,
            quality_checker=MarketDataQualityChecker(),
        )
        request = RatesRequest(
            symbol=config.symbol,
            timeframe=config.timeframe,
            count=max(1, config.bars),
            mode="backtest",
            start=config.start,
            end=config.end,
        )
        return fetcher.fetch(request).bars

    if config.data_source != "synthetic":
        raise ValueError(f"Unsupported backtest data_source: {config.data_source}")

    feed = SyntheticMarketDataFeed(
        symbol=config.symbol,
        timeframe=config.timeframe,
        seed=settings.app.demo_seed,
    )
    bars = feed.generate(
        _resolve_bars(config),
        start_price=config.start_price,
        start_time=config.start,
    )
    if config.end is not None:
        bars = [bar for bar in bars if bar.timestamp <= config.end]
    return bars


def _close_coordinator(coordinator: TradingCoordinator) -> None:
    audit_store = getattr(coordinator, "audit_store", None)
    close = getattr(audit_store, "close", None)
    if callable(close):
        close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the MT5 bot backtest engine and export reports.")
    parser.add_argument("--config-dir", default=str(REPO_ROOT / "config"))
    parser.add_argument("--env-file", default=str(REPO_ROOT / ".env"))
    parser.add_argument("--data-source", choices=["synthetic", "mt5"])
    parser.add_argument("--symbol")
    parser.add_argument("--timeframe")
    parser.add_argument("--bars", type=int)
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--start-price", type=float)
    parser.add_argument("--output-dir")
    parser.add_argument("--parameter-group")
    parser.add_argument("--slippage-base", type=float)
    parser.add_argument("--slippage-spread-weight", type=float)
    parser.add_argument("--slippage-range-weight", type=float)
    parser.add_argument("--slippage-max", type=float)
    parser.add_argument("--commission-per-lot", type=float)
    parser.add_argument("--commission-minimum", type=float)
    parser.add_argument("--walk-forward", action="store_true")
    parser.add_argument("--no-walk-forward", action="store_true")
    parser.add_argument("--window-size", type=int)
    parser.add_argument("--step-size", type=int)
    parser.add_argument("--test-window-size", type=int)
    parser.add_argument(
        "--force-close-at-end",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Force close open positions on the final backtest bar.",
    )
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    config_dir = Path(args.config_dir).resolve()
    env_file = Path(args.env_file).resolve()
    base_settings = load_settings(mode="backtest", config_dir=config_dir, env_file=env_file)
    script_config = _apply_overrides(_load_script_config(config_dir, base_settings), args)
    _validate_script_config(script_config)

    settings = _load_runtime_settings(
        config_dir=config_dir,
        env_file=env_file,
        symbol=script_config.symbol,
        timeframe=script_config.timeframe,
    )
    self_check = run_startup_self_check(
        settings,
        news_config_path=settings.root_path / "config" / "news.yaml",
        failover_policy_path=settings.integrations.failover_policy_file,
    )
    if self_check.has_errors:
        raise RuntimeError(self_check.to_text())
    coordinator = build_coordinator(settings)
    try:
        bars = _load_bars(script_config, settings)
        if not bars:
            raise RuntimeError("No bars available for the requested backtest configuration.")
        if len(bars) < coordinator.minimum_history + 1:
            raise RuntimeError(
                "Backtest requires more history than was loaded. Increase bars or widen the date range."
            )

        engine = BacktestEngine(
            coordinator,
            config=BacktestConfig(
                symbol=script_config.symbol,
                timeframe=script_config.timeframe,
                start=script_config.start,
                end=script_config.end,
                data_source=script_config.data_source,
                parameter_group_name=script_config.parameter_group_name,
                force_close_at_end=script_config.force_close_at_end,
                slippage=script_config.slippage,
                commission=script_config.commission,
            ),
        )
        result = engine.run_detailed(bars)

        walk_forward_result: WalkForwardResult | None = None
        if script_config.walk_forward.enabled:
            walk_forward = WalkForwardValidator(
                coordinator_factory=lambda: build_coordinator(
                    _load_runtime_settings(
                        config_dir=config_dir,
                        env_file=env_file,
                        symbol=script_config.symbol,
                        timeframe=script_config.timeframe,
                    )
                ),
                window_size=script_config.walk_forward.window_size,
                step_size=script_config.walk_forward.step_size,
                test_window_size=script_config.walk_forward.test_window_size,
            )
            walk_forward_result = walk_forward.run_detailed(bars)

        writer = BacktestReportWriter(script_config.output_dir)
        outputs = writer.write(result, walk_forward=walk_forward_result)

        print(
            {
                "symbol": result.symbol,
                "timeframe": result.timeframe,
                "bars": result.summary.total_bars,
                "final_equity": round(result.summary.final_equity, 2),
                "realized_pnl": round(result.summary.realized_pnl, 2),
                "total_trades": result.metrics.total_trades,
                "max_drawdown_pct": round(result.metrics.maximum_drawdown_pct, 6),
                "walk_forward_windows": 0 if walk_forward_result is None else walk_forward_result.windows,
                "outputs": {name: str(path) for name, path in outputs.items()},
            }
        )
        return 0
    finally:
        _close_coordinator(coordinator)


if __name__ == "__main__":
    raise SystemExit(main())
