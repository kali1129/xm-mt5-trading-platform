"""Run paper trading with the live decision pipeline and no real broker orders."""

from __future__ import annotations

import argparse
import csv
import json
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

from backtest.slippage import CommissionSettings, SlippageSettings
from common.clock import utc_now
from common.enums import OrderStatus
from common.ids import new_trace_id
from common.models import ExecutionReport, MarketBar
from decision.coordinator import TradingCoordinator, build_coordinator
from market_data.fetch_rates import MT5RatesFetcher, RatesRequest
from market_data.feed import SyntheticMarketDataFeed
from paper.simulator import PaperBlockedTrade, PaperBroker, PaperRunResult, PaperStrategyLogEntry
from settings.loader import load_settings
from settings.models import AppSettings
from settings.startup_self_check import run_startup_self_check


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


def _csv_rows(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def _json_write(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")


@dataclass(frozen=True, slots=True)
class PaperScriptConfig:
    data_source: str
    symbols: list[str]
    timeframe: str
    bars: int
    start: datetime | None
    end: datetime | None
    output_dir: Path
    initial_balance: float
    start_prices: dict[str, float] = field(default_factory=dict)
    slippage: SlippageSettings = field(default_factory=SlippageSettings)
    commission: CommissionSettings = field(default_factory=CommissionSettings)


def _load_script_config(config_dir: Path, settings: AppSettings) -> PaperScriptConfig:
    raw = _read_yaml(config_dir / "paper.yaml").get("paper", {})
    symbols_raw = raw.get("symbols", [settings.broker.symbol])
    symbols = [str(symbol).upper() for symbol in symbols_raw] if isinstance(symbols_raw, list) else [str(symbols_raw).upper()]
    output_dir = _resolve_path(raw.get("output_dir"), root=settings.root_path) or (
        settings.root_path / "reports" / "paper" / "_".join(symbol.lower() for symbol in symbols)
    )
    slippage_raw = raw.get("slippage", {})
    commission_raw = raw.get("commission", {})
    start_prices_raw = raw.get("start_prices", {})
    start_prices = {
        symbol.upper(): float(price)
        for symbol, price in start_prices_raw.items()
    } if isinstance(start_prices_raw, dict) else {}
    return PaperScriptConfig(
        data_source=str(raw.get("data_source", "synthetic")).lower(),
        symbols=symbols,
        timeframe=str(raw.get("timeframe", settings.broker.timeframe)).upper(),
        bars=int(raw.get("bars", 240)),
        start=_parse_datetime(raw.get("start")),
        end=_parse_datetime(raw.get("end")),
        output_dir=output_dir,
        initial_balance=float(raw.get("initial_balance", 10_000.0)),
        start_prices=start_prices,
        slippage=SlippageSettings(
            base_points=float(slippage_raw.get("base_points", 1.0)),
            spread_weight=float(slippage_raw.get("spread_weight", 0.5)),
            range_weight=float(slippage_raw.get("range_weight", 0.2)),
            max_points=float(slippage_raw.get("max_points", 10.0)),
        ),
        commission=CommissionSettings(
            per_lot=float(commission_raw.get("per_lot", 0.0)),
            minimum_per_side=float(commission_raw.get("minimum_per_side", 0.0)),
        ),
    )


def _apply_overrides(config: PaperScriptConfig, args: argparse.Namespace) -> PaperScriptConfig:
    symbols = (
        [part.strip().upper() for part in args.symbols.split(",") if part.strip()]
        if args.symbols
        else config.symbols
    )
    return PaperScriptConfig(
        data_source=str(args.data_source or config.data_source).lower(),
        symbols=symbols,
        timeframe=str(args.timeframe or config.timeframe).upper(),
        bars=int(args.bars if args.bars is not None else config.bars),
        start=_parse_datetime(args.start) if args.start is not None else config.start,
        end=_parse_datetime(args.end) if args.end is not None else config.end,
        output_dir=_resolve_path(args.output_dir, root=REPO_ROOT) or config.output_dir,
        initial_balance=float(args.initial_balance if args.initial_balance is not None else config.initial_balance),
        start_prices=dict(config.start_prices),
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
            max_points=float(args.slippage_max if args.slippage_max is not None else config.slippage.max_points),
        ),
        commission=CommissionSettings(
            per_lot=float(args.commission_per_lot if args.commission_per_lot is not None else config.commission.per_lot),
            minimum_per_side=float(
                args.commission_minimum
                if args.commission_minimum is not None
                else config.commission.minimum_per_side
            ),
        ),
    )


def _validate_script_config(config: PaperScriptConfig) -> None:
    if not config.symbols:
        raise ValueError("At least one symbol is required for paper trading.")
    if config.bars <= 0 and (config.start is None or config.end is None):
        raise ValueError("bars must be positive when a start/end range is not provided.")
    if config.start is not None and config.end is not None and config.end <= config.start:
        raise ValueError("end must be later than start.")


def _load_runtime_settings(*, config_dir: Path, env_file: Path, symbol: str, timeframe: str) -> AppSettings:
    settings = load_settings(mode="paper", config_dir=config_dir, env_file=env_file)
    settings.broker.symbol = symbol
    settings.broker.timeframe = timeframe
    return settings


def _load_bars_for_symbol(config: PaperScriptConfig, settings: AppSettings, symbol: str) -> list[MarketBar]:
    if config.data_source == "mt5":
        fetcher = MT5RatesFetcher(mt5_path=settings.broker.mt5_path)
        request = RatesRequest(
            symbol=symbol,
            timeframe=config.timeframe,
            count=config.bars,
            mode="paper",
            start=config.start,
            end=config.end,
        )
        return fetcher.fetch(request).bars

    if config.data_source != "synthetic":
        raise ValueError(f"Unsupported paper data_source: {config.data_source}")

    feed = SyntheticMarketDataFeed(
        symbol=symbol,
        timeframe=config.timeframe,
        seed=settings.app.demo_seed + len(symbol),
    )
    bars = feed.generate(
        config.bars,
        start_price=config.start_prices.get(symbol, _default_start_price(symbol)),
        start_time=config.start,
    )
    if config.end is not None:
        bars = [bar for bar in bars if bar.timestamp <= config.end]
    return bars


def _merge_bars(series_by_symbol: dict[str, list[MarketBar]]) -> list[MarketBar]:
    merged: list[MarketBar] = []
    for symbol, bars in series_by_symbol.items():
        del symbol
        merged.extend(bars)
    return sorted(merged, key=lambda item: (item.timestamp, item.symbol))


def _install_paper_broker(coordinator: TradingCoordinator, broker: PaperBroker) -> None:
    coordinator.broker = broker
    coordinator.execution_service.broker = broker
    coordinator.execution_service.router.broker = broker
    coordinator.execution_service.router.max_state_age_seconds = broker.state_max_age_seconds
    coordinator.execution_service.router.max_quote_age_seconds = broker.state_max_age_seconds


def _strategy_log_entry(
    *,
    bar: MarketBar,
    trace_id: str,
    signal: Any,
    session_allowed: bool,
    session_reason: str,
    gate: Any,
    risk_decision: Any,
) -> PaperStrategyLogEntry:
    return PaperStrategyLogEntry(
        timestamp=bar.timestamp,
        trace_id=trace_id,
        symbol=bar.symbol,
        timeframe=bar.timeframe,
        signal_action=signal.action.value,
        signal_strength=float(signal.strength),
        signal_reason=str(signal.reason),
        session_allowed=session_allowed,
        session_reason=session_reason,
        gate_state=gate.state.value,
        gate_reason=gate.reason,
        risk_approved=bool(risk_decision.approved),
        risk_disposition=risk_decision.disposition.value,
        risk_reason_codes=list(risk_decision.reason_codes),
        units=int(risk_decision.units),
        lots=risk_decision.lots,
        metadata=dict(signal.metadata),
    )


def run_paper_session(
    *,
    settings: AppSettings,
    bars_by_symbol: dict[str, list[MarketBar]],
    simulator: PaperBroker,
) -> PaperRunResult:
    coordinator = build_coordinator(settings)
    _install_paper_broker(coordinator, simulator)
    history_by_symbol: dict[str, list[MarketBar]] = {symbol: [] for symbol in bars_by_symbol}
    merged_bars = _merge_bars(bars_by_symbol)

    simulator.connect()
    try:
        coordinator.execution_service.bridge.write_control_flags(
            allow_new_entries=True,
            close_only=False,
            kill_switch=False,
            operator_note=f"mode={settings.app.mode.value}",
        )

        for bar in merged_bars:
            simulator.on_bar(bar)
            history = history_by_symbol.setdefault(bar.symbol, [])
            history.append(bar)

            trace_id = new_trace_id("paper")
            coordinator.audit_store.record_payload("market_bar", trace_id, {"bar": bar})

            if len(history) < coordinator.minimum_history:
                continue

            snapshot = coordinator.feature_pipeline.build_snapshot(history)
            signal = coordinator.strategy.generate(snapshot, trace_id)
            session_allowed, session_reason = coordinator.session_filter.evaluate(bar)
            events = coordinator.news_provider.events_for_symbol(bar.symbol)
            gate = coordinator.news_gate.evaluate(
                as_of=bar.timestamp,
                symbol=bar.symbol,
                events=events,
                context_timestamp=bar.timestamp,
            )
            account = simulator.get_account_snapshot(bar.symbol, mark_price=bar.close)
            risk_decision = coordinator.risk_engine.evaluate(
                signal=signal,
                bar=bar,
                account=account,
                gate=gate,
                session_allowed=session_allowed,
                session_reason=session_reason,
                snapshot=snapshot,
            )

            simulator.record_strategy_rationale(
                _strategy_log_entry(
                    bar=bar,
                    trace_id=trace_id,
                    signal=signal,
                    session_allowed=session_allowed,
                    session_reason=session_reason,
                    gate=gate,
                    risk_decision=risk_decision,
                )
            )

            coordinator.audit_store.record_payload("feature_snapshot", trace_id, {"snapshot": snapshot})
            coordinator.audit_store.record_payload("signal", trace_id, {"signal": signal})
            coordinator.audit_store.record_payload("news_gate", trace_id, {"gate": gate})
            coordinator.audit_store.record_payload("risk_decision", trace_id, {"risk_decision": risk_decision})

            if risk_decision.approved:
                report = coordinator.execution_service.execute(risk_decision)
                if report.status in {OrderStatus.REJECTED, OrderStatus.ERROR, OrderStatus.SKIPPED}:
                    simulator.record_blocked_trade(
                        PaperBlockedTrade(
                            timestamp=report.timestamp,
                            trace_id=trace_id,
                            decision_id=risk_decision.decision_id,
                            symbol=bar.symbol,
                            timeframe=bar.timeframe,
                            stage="execution",
                            action=risk_decision.action.value,
                            message=report.message,
                            reason_codes=list(risk_decision.reason_codes),
                            audit_payload={"status": report.status.value},
                        )
                    )
            else:
                report = ExecutionReport(
                    status=OrderStatus.SKIPPED,
                    trace_id=trace_id,
                    timestamp=utc_now(),
                    message=risk_decision.reason,
                )
                if signal.action.value != "hold":
                    simulator.record_blocked_trade(
                        PaperBlockedTrade(
                            timestamp=bar.timestamp,
                            trace_id=trace_id,
                            decision_id=risk_decision.decision_id,
                            symbol=bar.symbol,
                            timeframe=bar.timeframe,
                            stage="risk",
                            action=risk_decision.action.value,
                            message=risk_decision.reason,
                            reason_codes=list(risk_decision.reason_codes),
                            audit_payload=dict(risk_decision.audit_payload),
                        )
                    )
                coordinator.audit_store.record_payload(
                    "execution_skipped",
                    trace_id,
                    {"reason": risk_decision.reason, "status": report.status.value},
                )

            coordinator.monitoring_service.emit_heartbeat(settings.app.mode.value, bar, gate, report)
    finally:
        simulator.shutdown()
        close = getattr(coordinator.audit_store, "close", None)
        if callable(close):
            close()

    return simulator.snapshot_result()


def write_outputs(result: PaperRunResult, output_dir: Path) -> dict[str, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    summary_json = output_dir / "summary.json"
    trade_ledger_csv = output_dir / "virtual_trade_ledger.csv"
    positions_json = output_dir / "position_states.json"
    blocked_json = output_dir / "blocked_trades.json"
    rationale_json = output_dir / "strategy_rationale.json"
    full_run_json = output_dir / "paper_run.json"

    _json_write(summary_json, result.summary.to_dict())
    _csv_rows(trade_ledger_csv, [entry.to_dict() for entry in result.trade_ledger])
    _json_write(positions_json, {"positions": [state.to_dict() for state in result.position_states]})
    _json_write(blocked_json, {"blocked_trades": [entry.to_dict() for entry in result.blocked_trades]})
    _json_write(
        rationale_json,
        {"strategy_rationale_log": [entry.to_dict() for entry in result.strategy_rationale_log]},
    )
    _json_write(full_run_json, result.to_dict())

    return {
        "summary_json": summary_json,
        "trade_ledger_csv": trade_ledger_csv,
        "positions_json": positions_json,
        "blocked_trades_json": blocked_json,
        "strategy_rationale_json": rationale_json,
        "paper_run_json": full_run_json,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run paper mode without placing real trades.")
    parser.add_argument("--config-dir", default=str(REPO_ROOT / "config"))
    parser.add_argument("--env-file", default=str(REPO_ROOT / ".env"))
    parser.add_argument("--data-source", choices=["synthetic", "mt5"])
    parser.add_argument("--symbols")
    parser.add_argument("--timeframe")
    parser.add_argument("--bars", type=int)
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--output-dir")
    parser.add_argument("--initial-balance", type=float)
    parser.add_argument("--slippage-base", type=float)
    parser.add_argument("--slippage-spread-weight", type=float)
    parser.add_argument("--slippage-range-weight", type=float)
    parser.add_argument("--slippage-max", type=float)
    parser.add_argument("--commission-per-lot", type=float)
    parser.add_argument("--commission-minimum", type=float)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    config_dir = Path(args.config_dir).resolve()
    env_file = Path(args.env_file).resolve()
    base_settings = load_settings(mode="paper", config_dir=config_dir, env_file=env_file)
    script_config = _apply_overrides(_load_script_config(config_dir, base_settings), args)
    _validate_script_config(script_config)

    settings = _load_runtime_settings(
        config_dir=config_dir,
        env_file=env_file,
        symbol=script_config.symbols[0],
        timeframe=script_config.timeframe,
    )
    self_check = run_startup_self_check(
        settings,
        news_config_path=settings.root_path / "config" / "news.yaml",
        failover_policy_path=settings.integrations.failover_policy_file,
    )
    if self_check.has_errors:
        raise RuntimeError(self_check.to_text())

    bars_by_symbol = {
        symbol: _load_bars_for_symbol(script_config, settings, symbol)
        for symbol in script_config.symbols
    }
    if any(len(bars) == 0 for bars in bars_by_symbol.values()):
        missing = [symbol for symbol, bars in bars_by_symbol.items() if not bars]
        raise RuntimeError(f"No bars were loaded for symbols: {', '.join(missing)}")

    simulator = PaperBroker(
        initial_balance=script_config.initial_balance,
        slippage_settings=script_config.slippage,
        commission_settings=script_config.commission,
    )
    result = run_paper_session(settings=settings, bars_by_symbol=bars_by_symbol, simulator=simulator)
    outputs = write_outputs(result, script_config.output_dir)

    print(
        {
            "mode": settings.app.mode.value,
            "symbols": list(script_config.symbols),
            "timeframe": script_config.timeframe,
            "total_trades": result.summary.total_trades,
            "open_positions": result.summary.open_positions,
            "blocked_trades": result.summary.blocked_trades,
            "equity": round(result.summary.equity, 2),
            "realized_pnl": round(result.summary.realized_pnl, 2),
            "generated_at": utc_now().isoformat(),
            "outputs": {name: str(path) for name, path in outputs.items()},
        }
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
