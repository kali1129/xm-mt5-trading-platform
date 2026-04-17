"""Local bounded analysis agent runtime and launcher helpers."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from typing import Any

from analysis.agent_event_bus import AgentEventBus, AgentEventType
from analysis.agent_launch_registry import AgentLaunchRegistry, LocalAnalysisAgentSpec
from analysis.agent_state_store import AgentProcessStatus, AgentStateRecord, AgentStateStore
from analysis.profile_models import AnalysisChainResult, AnalysisProfileContext, AnalysisProfileResult
from analysis.profile_runner import ProfileRunner
from common.clock import ensure_utc, utc_now
from common.models import MarketBar, NewsEvent
from decision.decision_contract import StateMessage
from decision.pretrade_gate import PreTradeGate
from execution.reconciliation import BridgeReconciliationStore
from filters.session_filter import SessionFilter
from monitoring.audit_logger import AuditLogger, AuditSeverity
from settings.loader import load_settings
from settings.models import AppSettings


REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_DIR = REPO_ROOT / "config"
DEFAULT_ENV_FILE = REPO_ROOT / ".env"
DEFAULT_ANALYSIS_CONFIG = DEFAULT_CONFIG_DIR / "analysis-profiles.yaml"
DEFAULT_NEWS_CONFIG = DEFAULT_CONFIG_DIR / "news.yaml"


@dataclass(frozen=True, slots=True)
class BuiltAgentContext:
    """Runtime context prepared for one local bounded analysis agent."""

    context: AnalysisProfileContext
    context_timestamp: datetime | None
    source_count: int


def _process_exists(pid: int | None) -> bool:
    if pid is None or pid <= 0:
        return False
    if os.name == "nt":
        result = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                f"$null = Get-Process -Id {pid} -ErrorAction Stop",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return result.returncode == 0
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _terminate_process(pid: int | None) -> bool:
    if pid is None or pid <= 0:
        return False
    if os.name == "nt":
        result = subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return result.returncode == 0
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return False
    return True


def _tail_lines(path: Path, *, limit: int) -> tuple[str, ...]:
    if not path.exists():
        return ()
    lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    if limit <= 0:
        return ()
    return tuple(lines[-limit:])


class AgentCoordinator:
    """Runs local bounded analysis agents against the current repo runtime."""

    def __init__(
        self,
        settings: AppSettings,
        *,
        registry: AgentLaunchRegistry | None = None,
        profile_runner: ProfileRunner | None = None,
        state_store: AgentStateStore | None = None,
        event_bus: AgentEventBus | None = None,
        audit_logger: AuditLogger | None = None,
    ) -> None:
        self.settings = settings
        self.registry = registry or AgentLaunchRegistry.from_yaml(
            DEFAULT_ANALYSIS_CONFIG,
            root_path=settings.root_path,
        )
        self.profile_runner = profile_runner or ProfileRunner.from_yaml(DEFAULT_ANALYSIS_CONFIG)
        self.state_store = state_store or AgentStateStore(
            self.registry.runtime.state_dir,
            self.registry.runtime.control_dir,
            process_exists_fn=_process_exists,
        )
        self.event_bus = event_bus or AgentEventBus(self.registry.runtime.event_bus_path)
        self.audit_logger = audit_logger or AuditLogger(self.registry.runtime.audit_log_path)
        self.session_filter = SessionFilter(self.settings.filters)
        self.reconciliation = BridgeReconciliationStore(self.settings.monitoring.audit_db_path)
        self.context_gate = PreTradeGate.from_yaml(
            self.settings.news,
            config_path=DEFAULT_NEWS_CONFIG,
        )
        self.context_gate.profile_runner = None

    def close(self) -> None:
        self.reconciliation.close()

    def status_summary(self) -> dict[str, Any]:
        return self.state_store.summarize(self.registry)

    def start_agent(self, agent_name: str) -> dict[str, Any]:
        spec = self.registry.require(agent_name)
        self.state_store.clear_stop_request(agent_name)
        summary = self.state_store.summarize(self.registry)
        existing = next((item for item in summary["agents"] if item["agent_name"] == agent_name), None)
        if isinstance(existing, dict) and bool(existing.get("active")):
            return {
                "agent_name": agent_name,
                "started": False,
                "reason": "ALREADY_RUNNING",
                "state": existing,
            }

        log_dir = self.settings.root_path / "logs" / "control_center" / "local_agents"
        log_dir.mkdir(parents=True, exist_ok=True)
        stdout_path = spec.stdout_log_path(self.settings.root_path)
        stderr_path = spec.stderr_log_path(self.settings.root_path)
        command = [
            sys.executable,
            "-m",
            "analysis.agent_coordinator",
            "--mode",
            self.settings.app.mode.value,
            "--config-dir",
            str(DEFAULT_CONFIG_DIR),
            "--env-file",
            str(DEFAULT_ENV_FILE),
            "run-agent",
            "--agent",
            agent_name,
        ]
        environment = dict(os.environ)
        source_path = str((self.settings.root_path / "src").resolve())
        existing_pythonpath = environment.get("PYTHONPATH", "").strip()
        environment["PYTHONPATH"] = (
            source_path
            if not existing_pythonpath
            else f"{source_path}{os.pathsep}{existing_pythonpath}"
        )
        environment.setdefault("PYTHONUNBUFFERED", "1")
        creationflags = 0
        for attr in ("DETACHED_PROCESS", "CREATE_NEW_PROCESS_GROUP", "CREATE_NO_WINDOW"):
            creationflags |= int(getattr(subprocess, attr, 0))
        with stdout_path.open("a", encoding="utf-8") as stdout_handle, stderr_path.open(
            "a",
            encoding="utf-8",
        ) as stderr_handle:
            process = subprocess.Popen(  # noqa: S603
                command,
                cwd=self.settings.root_path,
                stdout=stdout_handle,
                stderr=stderr_handle,
                env=environment,
                creationflags=creationflags,
            )
        self.audit_logger.record(
            event_type="local_analysis_agent_start",
            trace_id=f"local-agent-start:{agent_name}",
            correlation_id=f"local-agent-start:{agent_name}:{process.pid}",
            severity=AuditSeverity.INFO,
            payload={
                "agent_name": agent_name,
                "profile_name": spec.profile_name,
                "pid": process.pid,
                "stdout_log_path": str(stdout_path),
                "stderr_log_path": str(stderr_path),
            },
            summary=f"Local analysis agent launcher started: {agent_name}",
        )
        return {
            "agent_name": agent_name,
            "started": True,
            "pid": process.pid,
            "stdout_log_path": str(stdout_path),
            "stderr_log_path": str(stderr_path),
        }

    def start_all(self) -> dict[str, Any]:
        results = [self.start_agent(spec.agent_name) for spec in self.registry.specs]
        return {
            "started_count": sum(1 for item in results if item.get("started")),
            "results": results,
        }

    def stop_all(self, *, force: bool = False) -> dict[str, Any]:
        states = self.state_store.list_states()
        results: list[dict[str, Any]] = []
        for state in states:
            self.state_store.request_stop(state.agent_name)
            stopped = False
            if force and state.pid is not None:
                stopped = _terminate_process(state.pid)
            self.event_bus.publish(
                event_type=AgentEventType.AGENT_STOP_REQUESTED,
                agent_name=state.agent_name,
                profile_name=state.profile_name,
                correlation_id=f"local-agent-stop:{state.agent_name}:{utc_now().strftime('%Y%m%dT%H%M%S%fZ')}",
                payload={"force": force, "pid": state.pid},
            )
            results.append(
                {
                    "agent_name": state.agent_name,
                    "pid": state.pid,
                    "stop_requested": True,
                    "force_terminated": stopped,
                }
            )
        return {"requested_count": len(results), "results": results}

    def run_agent_loop(
        self,
        agent_name: str,
        *,
        once: bool = False,
        max_cycles: int | None = None,
    ) -> int:
        spec = self.registry.require(agent_name)
        self.state_store.clear_stop_request(spec.agent_name)
        started_at = utc_now()
        pid = os.getpid()
        cycle_count = 0
        starting_state = AgentStateRecord(
            agent_name=spec.agent_name,
            profile_name=spec.profile_name,
            pid=pid,
            status=AgentProcessStatus.STARTING,
            started_at=started_at,
            updated_at=started_at,
            cycle_count=0,
        )
        self.state_store.write_state(starting_state)
        self.event_bus.publish(
            event_type=AgentEventType.AGENT_STARTED,
            agent_name=spec.agent_name,
            profile_name=spec.profile_name,
            correlation_id=f"local-agent-start:{spec.agent_name}:{started_at.strftime('%Y%m%dT%H%M%S%fZ')}",
            payload={"pid": pid, "runtime_config": self.registry.runtime.to_dict()},
            timestamp=started_at,
        )

        final_status = AgentProcessStatus.STOPPED
        last_state = starting_state
        try:
            while True:
                cycle_count += 1
                built_context = self._build_profile_context(spec)
                result = self.profile_runner.run_profile(spec.profile_name, context=built_context.context)
                now = utc_now()
                correlation_id = (
                    f"local-agent-{spec.agent_name}-{now.strftime('%Y%m%dT%H%M%S%fZ')}"
                )
                last_state = self.state_store.record_from_profile_result(
                    agent_name=spec.agent_name,
                    profile_name=spec.profile_name,
                    pid=pid,
                    started_at=started_at,
                    updated_at=now,
                    correlation_id=correlation_id,
                    result=result,
                    cycle_count=cycle_count,
                    context_timestamp=built_context.context_timestamp,
                )
                self.state_store.write_state(last_state)
                self.event_bus.publish(
                    event_type=AgentEventType.AGENT_RESULT,
                    agent_name=spec.agent_name,
                    profile_name=spec.profile_name,
                    correlation_id=correlation_id,
                    payload={
                        "result": result.to_dict(),
                        "context_timestamp": (
                            None
                            if built_context.context_timestamp is None
                            else built_context.context_timestamp.isoformat()
                        ),
                        "source_count": built_context.source_count,
                    },
                    timestamp=now,
                )
                self.audit_logger.record(
                    event_type="local_analysis_agent_result",
                    trace_id=correlation_id,
                    correlation_id=correlation_id,
                    severity=AuditSeverity.INFO,
                    payload={
                        "agent_name": spec.agent_name,
                        "profile_name": spec.profile_name,
                        "result": result.to_dict(),
                    },
                    summary=f"Local analysis agent completed one cycle: {spec.agent_name}",
                )
                if once:
                    break
                if max_cycles is not None and cycle_count >= max_cycles:
                    break
                if self.state_store.is_stop_requested(spec.agent_name):
                    final_status = AgentProcessStatus.STOP_REQUESTED
                    break
                time.sleep(max(1, self.registry.runtime.loop_interval_seconds))
        except Exception as exc:
            final_status = AgentProcessStatus.ERROR
            error_state = AgentStateRecord(
                agent_name=spec.agent_name,
                profile_name=spec.profile_name,
                pid=pid,
                status=AgentProcessStatus.ERROR,
                started_at=started_at,
                updated_at=utc_now(),
                last_correlation_id=last_state.last_correlation_id,
                last_decision_gate=last_state.last_decision_gate,
                last_reason_codes=last_state.last_reason_codes,
                last_summary=last_state.last_summary,
                timing_window=last_state.timing_window,
                last_error=str(exc),
                cycle_count=cycle_count,
                last_result_at=last_state.last_result_at,
                last_context_timestamp=last_state.last_context_timestamp,
            )
            self.state_store.write_state(error_state)
            self.event_bus.publish(
                event_type=AgentEventType.AGENT_ERROR,
                agent_name=spec.agent_name,
                profile_name=spec.profile_name,
                correlation_id=f"local-agent-error:{spec.agent_name}:{utc_now().strftime('%Y%m%dT%H%M%S%fZ')}",
                payload={"error_type": type(exc).__name__, "error_message": str(exc)},
            )
            self.audit_logger.record(
                event_type="local_analysis_agent_error",
                trace_id=f"local-agent-error:{spec.agent_name}",
                severity=AuditSeverity.WARNING,
                payload={"agent_name": spec.agent_name, "error_type": type(exc).__name__, "error_message": str(exc)},
                summary=f"Local analysis agent failed: {spec.agent_name}",
            )
            raise
        finally:
            stopped_at = utc_now()
            self.state_store.clear_stop_request(spec.agent_name)
            stopped_state = AgentStateRecord(
                agent_name=spec.agent_name,
                profile_name=spec.profile_name,
                pid=pid,
                status=final_status,
                started_at=started_at,
                updated_at=stopped_at,
                last_correlation_id=last_state.last_correlation_id,
                last_decision_gate=last_state.last_decision_gate,
                last_reason_codes=last_state.last_reason_codes,
                last_summary=last_state.last_summary,
                timing_window=last_state.timing_window,
                last_error=last_state.last_error,
                cycle_count=cycle_count,
                last_result_at=last_state.last_result_at,
                last_context_timestamp=last_state.last_context_timestamp,
            )
            self.state_store.write_state(stopped_state)
            self.event_bus.publish(
                event_type=AgentEventType.AGENT_STOPPED,
                agent_name=spec.agent_name,
                profile_name=spec.profile_name,
                correlation_id=f"local-agent-stop:{spec.agent_name}:{stopped_at.strftime('%Y%m%dT%H%M%S%fZ')}",
                payload={"status": final_status.value, "cycle_count": cycle_count},
                timestamp=stopped_at,
            )
        return 0

    def run_chain_once(self, *, chain_name: str = "default") -> AnalysisChainResult:
        built_context = self._build_profile_context(self.registry.specs[0])
        if chain_name == "default":
            result = self.profile_runner.run_default_chain(context=built_context.context)
        else:
            result = self.profile_runner.run_chain(
                context=built_context.context,
                profile_names=list(self.profile_runner.config.default_chain),
                chain_name=chain_name,
            )
        correlation_id = f"local-analysis-chain-{chain_name}-{utc_now().strftime('%Y%m%dT%H%M%S%fZ')}"
        self.event_bus.publish(
            event_type=AgentEventType.CHAIN_RESULT,
            agent_name=f"chain:{chain_name}",
            profile_name=chain_name,
            correlation_id=correlation_id,
            payload={
                "result": result.to_dict(),
                "context_timestamp": (
                    None
                    if built_context.context_timestamp is None
                    else built_context.context_timestamp.isoformat()
                ),
                "source_count": built_context.source_count,
            },
        )
        self.audit_logger.record(
            event_type="local_analysis_agent_chain_result",
            trace_id=correlation_id,
            correlation_id=correlation_id,
            payload={"chain_name": chain_name, "result": result.to_dict()},
            severity=AuditSeverity.INFO,
            summary=f"Local analysis chain completed: {chain_name}",
        )
        return result

    def _build_profile_context(self, spec: LocalAnalysisAgentSpec) -> BuiltAgentContext:
        state = self._load_latest_state()
        reference = utc_now() if state is None else state.timestamp
        symbol = self.settings.broker.symbol if state is None else state.symbol
        timeframe = self.settings.broker.timeframe if state is None else state.timeframe
        headlines = self.context_gate.collector.collect_recent(
            as_of=reference,
            lookback_minutes=self.context_gate.config.collector_lookback_minutes,
            per_source_limit=self.context_gate.config.collector_per_source_limit,
        )
        context_timestamp = None
        if headlines:
            context_timestamp = max(headline.published_at for headline in headlines)
        else:
            collector_status = self.context_gate.collector.last_collection_status
            if collector_status.total_sources > 0 and collector_status.available:
                context_timestamp = collector_status.collected_at
        events = [
            NewsEvent(
                timestamp=event.timestamp,
                title=event.title,
                impact=event.impact_level,
                symbols=list(event.symbols),
            )
            for event in self.context_gate.config.calendar_events
        ]
        base_decision = self.context_gate.evaluate(
            as_of=reference,
            symbol=symbol,
            events=events,
            context_timestamp=context_timestamp,
            headlines=headlines,
            analysis_context=None,
        )

        market_data: dict[str, Any] | None = None
        operational_state: dict[str, Any] | None = None
        anomaly_signals: tuple[str, ...] | None = None
        if state is not None and state.recent_bars:
            latest_bar = state.recent_bars[-1]
            market_bar = MarketBar(
                symbol=state.symbol,
                timeframe=state.timeframe,
                timestamp=latest_bar.timestamp,
                open=latest_bar.open,
                high=latest_bar.high,
                low=latest_bar.low,
                close=latest_bar.close,
                volume=latest_bar.volume,
                spread_points=int(round(state.spread)),
            )
            session_allowed, session_reason = self.session_filter.evaluate(market_bar)
            market_data = {
                "symbol": state.symbol,
                "timeframe": state.timeframe,
                "timestamp": latest_bar.timestamp.isoformat(),
                "close": latest_bar.close,
                "spread_points": int(round(state.spread)),
                "bid": state.bid,
                "ask": state.ask,
                "quote_age_seconds": state.terminal_status.quote_age_seconds,
                "terminal_connected": state.terminal_status.connected,
                "trade_allowed": state.terminal_status.trade_allowed,
                "session_status": state.terminal_status.session_status,
                "configured_block_spread_points": float(
                    self.settings.risk.max_spread_points_by_symbol.get(
                        state.symbol,
                        self.settings.risk.max_spread_points_by_symbol.get(
                            "default",
                            self.settings.filters.max_spread_points,
                        ),
                    )
                ),
                "configured_reduce_spread_points": self._derive_reduce_spread_threshold(state.symbol),
            }
            operational_state = {
                "session_allowed": session_allowed,
                "session_reason": session_reason,
                "open_positions": len(state.open_positions),
                "max_open_positions": self.settings.risk.max_open_positions,
                "reconciliation_pending_count": self.reconciliation.count_unreconciled_decisions(),
                "reconciliation_deferred_count": self.reconciliation.count_reconciliation_results_by_status(
                    "RECONCILIATION_DEFERRED"
                ),
                "reconciliation_mismatch_count": self.reconciliation.count_reconciliation_results_by_status(
                    "RECONCILIATION_MISMATCH"
                ),
                "consecutive_losses": 0,
                "reduced_risk_mode_active": self.settings.risk.reduced_risk_mode,
                "min_holding_minutes": self._holding_window_value(spec.profile_name, "min_holding_minutes"),
                "max_holding_minutes": self._holding_window_value(spec.profile_name, "max_holding_minutes"),
                "preferred_holding_window_minutes": self._holding_window_value(
                    spec.profile_name,
                    "preferred_holding_window_minutes",
                ),
                "time_based_exit_enabled": bool(
                    self._holding_window_value(spec.profile_name, "time_based_exit_enabled")
                ),
                "session_end_exit_enabled": bool(
                    self._holding_window_value(spec.profile_name, "session_end_exit_enabled")
                ),
                "volatility_exit_enabled": bool(
                    self._holding_window_value(spec.profile_name, "volatility_exit_enabled")
                ),
            }
            anomalies: list[str] = []
            if not state.terminal_status.connected:
                anomalies.append("MT5_DISCONNECTED")
            if state.terminal_status.quote_age_seconds > max(30, int(self.settings.app.loop_interval_seconds) + 30):
                anomalies.append("BRIDGE_STALE")
            anomaly_signals = tuple(anomalies)

        log_path = self.settings.monitoring.logs_dir / "xm_bot.log"
        log_lines = _tail_lines(log_path, limit=self.registry.runtime.log_sample_limit)
        context = AnalysisProfileContext(
            symbol=symbol,
            timestamp=reference,
            timeframe=timeframe,
            context_age_seconds=(
                None if context_timestamp is None else max(0.0, (reference - ensure_utc(context_timestamp)).total_seconds())
            ),
            collected_headlines=tuple(headline.to_dict() for headline in headlines),
            relevant_headlines=tuple(headline.to_dict() for headline in base_decision.relevant_headlines),
            stale_headlines=tuple(headline.to_dict() for headline in base_decision.stale_headlines),
            active_events=tuple(event.to_dict() for event in base_decision.active_events),
            market_data=market_data,
            operational_state=operational_state,
            anomaly_signals=anomaly_signals,
            log_lines=log_lines,
            metadata={
                "agent_name": spec.agent_name,
                "collector_source_count": self.context_gate.collector.last_collection_status.total_sources,
                "base_gate": base_decision.decision_gate,
                "base_gate_reasons": list(base_decision.reasons),
            },
        )
        return BuiltAgentContext(
            context=context,
            context_timestamp=context_timestamp,
            source_count=base_decision.source_count,
        )

    def _load_latest_state(self) -> StateMessage | None:
        candidates = sorted(
            self.settings.execution.bridge_outbound_dir.glob("state_*.json"),
            key=lambda item: item.stat().st_mtime,
        )
        if not candidates:
            return None
        return StateMessage.from_json(candidates[-1].read_text(encoding="utf-8"))

    def _derive_reduce_spread_threshold(self, symbol: str) -> float:
        block = float(
            self.settings.risk.max_spread_points_by_symbol.get(
                symbol,
                self.settings.risk.max_spread_points_by_symbol.get(
                    "default",
                    self.settings.filters.max_spread_points,
                ),
            )
        )
        if block <= 1.0:
            return max(block, 1.0)
        return max(1.0, min(block - 1.0, block * 0.8))

    def _holding_window_value(self, profile_name: str, key: str) -> Any:
        definition = self.profile_runner.config.profiles.get(profile_name)
        timing_window = None if definition is None else definition.timing_window
        if timing_window is None:
            return None
        return getattr(timing_window, key)


def _build_coordinator(args: argparse.Namespace) -> AgentCoordinator:
    settings = load_settings(
        mode=args.mode,
        config_dir=Path(args.config_dir).resolve(),
        env_file=Path(args.env_file).resolve(),
    )
    return AgentCoordinator(settings)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Local bounded analysis agent launcher.")
    parser.add_argument("--mode", default="live")
    parser.add_argument("--config-dir", default=str(DEFAULT_CONFIG_DIR))
    parser.add_argument("--env-file", default=str(DEFAULT_ENV_FILE))
    subparsers = parser.add_subparsers(dest="command", required=True)

    start_agent = subparsers.add_parser("start-agent")
    start_agent.add_argument("--agent", required=True)

    run_agent = subparsers.add_parser("run-agent")
    run_agent.add_argument("--agent", required=True)
    run_agent.add_argument("--once", action="store_true")
    run_agent.add_argument("--max-cycles", type=int, default=None)

    start_all = subparsers.add_parser("start-all")
    del start_all

    stop_all = subparsers.add_parser("stop-all")
    stop_all.add_argument("--force", action="store_true")

    status = subparsers.add_parser("status")
    status.add_argument("--json", action="store_true")

    run_chain = subparsers.add_parser("run-chain")
    run_chain.add_argument("--chain", default="default")

    return parser


def _print_status(summary: dict[str, Any]) -> None:
    print(
        "Local analysis agents: "
        f"{summary['active_count']}/{summary['total_agents']} active, "
        f"{summary['stale_count']} stale, "
        f"{summary['stop_requested_count']} stop-requested"
    )
    for agent in summary["agents"]:
        print(
            f"- {agent['display_name']}: {agent['status']} "
            f"gate={agent.get('last_decision_gate') or 'N/A'} "
            f"pid={agent.get('pid')}"
        )


def main() -> int:
    parser = _build_parser()
    args = parser.parse_args()
    coordinator = _build_coordinator(args)
    try:
        if args.command == "start-agent":
            result = coordinator.start_agent(args.agent)
            print(json.dumps(result, indent=2, sort_keys=True))
            return 0
        if args.command == "run-agent":
            return coordinator.run_agent_loop(
                args.agent,
                once=bool(args.once),
                max_cycles=args.max_cycles,
            )
        if args.command == "start-all":
            print(json.dumps(coordinator.start_all(), indent=2, sort_keys=True))
            return 0
        if args.command == "stop-all":
            print(json.dumps(coordinator.stop_all(force=bool(args.force)), indent=2, sort_keys=True))
            return 0
        if args.command == "status":
            summary = coordinator.status_summary()
            if args.json:
                print(json.dumps(summary, indent=2, sort_keys=True))
            else:
                _print_status(summary)
            return 0
        if args.command == "run-chain":
            result = coordinator.run_chain_once(chain_name=args.chain)
            print(json.dumps(result.to_dict(), indent=2, sort_keys=True))
            return 0
    finally:
        coordinator.close()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["AgentCoordinator", "BuiltAgentContext", "main"]
