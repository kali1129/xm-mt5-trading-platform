"""Main application coordinator and CLI entry point."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta
import os
import time
from typing import Any, cast

from analysis.agent_consensus import (
    OpportunityAssessment,
    OpportunityDirective,
    OpportunityRankingSnapshot,
    OpportunitySelection,
)
from analysis.market_universe_manager import MarketUniverseManager
from analysis.opportunity_ranker import OpportunityInput, OpportunityRanker
from analysis.opportunity_state_store import OpportunityStateStore
from analysis.symbol_rotation import RotationState, SymbolRotationPolicy
from backtest.engine import BacktestEngine
from brokers.base import Broker
from brokers.mt5_connector import MT5ExecutionBridge
from common.clock import ensure_utc, utc_now
from common.enums import GateState, OrderStatus, RuntimeMode
from common.ids import new_trace_id
from common.jsonl import read_jsonl_records
from common.models import (
    BacktestSummary,
    ExecutionReport,
    FeatureSnapshot,
    MarketBar,
    NewsEvent,
    NewsGateDecision,
    RiskDecision,
    Signal,
    TradePerformanceSummary,
)
from execution.bridge import MT5FileBridge
from execution.reconciliation import BridgeReconciliationStore
from execution.service import ExecutionService
from features.pipeline import FeaturePipeline
from filters.session_filter import SessionFilter
from control.local_runtime import (
    default_local_control_config_path,
    load_local_command_center_config,
    probe_local_control_plane,
)
from integrations.codex_adapter import CodexMaintenanceAdapter
from integrations.codex_auth_monitor import CodexAuthMonitor
from integrations.codex_enhanced_functions import (
    CodexSpreadRegimeGate,
    CodexRegimeClassifier,
    CodexPostTradeDebrief,
    CodexStopTpAdvisor,
    CodexTradeSizingReview,
)
from integrations.codex_function_slots import CodexFunctionSlotStore
from integrations.codex_guardrails import CodexLiveDecision
from integrations.codex_slot_failover import (
    CodexSlotFailoverController,
    load_codex_slot_policy,
)
from integrations.llm_failover import (
    LLMFailoverController,
    LLMRequestContext,
    OperationalFailoverSnapshot,
    load_failover_policy,
)
from logger.setup import configure_logging
from market_data.feed import SyntheticMarketDataFeed
from monitoring.alerts import AlertManager
from monitoring.audit_logger import AuditLogger, AuditSeverity
from monitoring.dashboards import DashboardBuilder
from monitoring.healthcheck import HealthCheckResult, HealthChecker
from monitoring.performance_tracker import DailyPnLManager, DailyPnLStatus, PerformanceTracker
from monitoring.service import MonitoringService
from monitoring.news_audit_log import NewsAuditLogger
from monitoring.telegram_notifier import (
    TelegramNotificationConfig,
    TelegramNotifier,
    default_telegram_publisher_lease_path,
    process_is_alive,
    resolve_telegram_runtime_root,
)
from news.collector import CollectedHeadline, assess_headline_source_health
from news.gate import CollectorNewsProvider, NewsGate, StaticNewsProvider
from paper.broker import PaperBroker
from persistence.sqlite_store import SQLiteAuditStore
from monitoring.memory_layer import write_daily_summary as _write_daily_summary
from monitoring.memory_layer import write_trade_memory as _write_trade_memory
from risk.conviction_sizing import compute_conviction_multiplier
from risk.engine import RiskEngine
from risk.setup_memory import SetupMemory
from risk.trailing_stop import TrailingStopManager
from settings.loader import load_settings
from settings.models import AppSettings
from settings.startup_self_check import (
    extract_nonblocking_startup_reason_codes,
    extract_runtime_failover_startup_reason_codes,
    list_runtime_processes,
    run_startup_self_check,
)
from strategies import build_strategy
from strategies.base import SignalGeneratingStrategy


@dataclass(frozen=True, slots=True)
class CycleEvaluation:
    """One fully evaluated strategy and risk cycle for a single bar."""

    trace_id: str
    bar: MarketBar
    snapshot: FeatureSnapshot
    signal: Signal
    gate: NewsGateDecision
    risk_decision: RiskDecision
    daily_pnl_status: DailyPnLStatus | None = None
    context_payload: dict[str, Any] | None = None
    failover_payload: dict[str, Any] | None = None
    conviction_label: str = "MEDIUM"
    size_label: str = "estándar"
    conviction_multiplier: float = 1.0
    setup_history_note: str = ""


class TradingCoordinator:
    """Coordinates market data, features, strategy, filters, risk, and execution."""

    def __init__(
        self,
        settings: AppSettings,
        broker: Broker,
        audit_store: SQLiteAuditStore,
        execution_service: ExecutionService,
        feature_pipeline: FeaturePipeline,
        strategy: SignalGeneratingStrategy,
        session_filter: SessionFilter,
        news_gate: NewsGate,
        news_provider: StaticNewsProvider | CollectorNewsProvider,
        monitoring_service: MonitoringService,
        codex_adapter: CodexMaintenanceAdapter | None = None,
        codex_auth_monitor: CodexAuthMonitor | None = None,
        failover_controller: LLMFailoverController | None = None,
        codex_slot_controller: CodexSlotFailoverController | None = None,
        codex_function_slot_store: CodexFunctionSlotStore | None = None,
    ) -> None:
        self.settings = settings
        self.broker = broker
        self.audit_store = audit_store
        self.execution_service = execution_service
        self.feature_pipeline = feature_pipeline
        self.strategy = strategy
        self.session_filter = session_filter
        self.news_gate = news_gate
        self.news_provider = news_provider
        self.monitoring_service = monitoring_service
        self.codex_adapter = codex_adapter
        self.codex_auth_monitor = codex_auth_monitor
        self.failover_controller = failover_controller
        self.codex_slot_controller = codex_slot_controller
        # --- Enhanced Codex function integrations ---
        self._spread_gate = CodexSpreadRegimeGate(slot_store=codex_function_slot_store)
        self._regime_classifier = CodexRegimeClassifier(slot_store=codex_function_slot_store)
        self._post_trade_debrief = CodexPostTradeDebrief(slot_store=codex_function_slot_store)
        self._stop_tp_advisor = CodexStopTpAdvisor(slot_store=codex_function_slot_store)
        self._sizing_reviewer = CodexTradeSizingReview(slot_store=codex_function_slot_store)
        self.risk_engine = RiskEngine(
            settings.risk,
            audit_hook=self._record_audit_payload,
        )
        self.market_universe_manager = MarketUniverseManager()
        self.opportunity_ranker = OpportunityRanker(settings.opportunity)
        self.symbol_rotation_policy = SymbolRotationPolicy(settings.opportunity)
        self.opportunity_state_store = OpportunityStateStore(
            settings.root_path / "data" / "control_center" / "opportunity_state.json"
        )
        self._last_rank_scan_at: datetime | None = None
        self._symbol_performance_cache: dict[str, tuple[datetime, TradePerformanceSummary | None]] = {}
        self._trailing_stop_manager = TrailingStopManager()
        self.setup_memory = SetupMemory(settings.root_path / "data" / "setup_memory.json")

    @property
    def minimum_history(self) -> int:
        return self.feature_pipeline.minimum_history

    def _record_audit_payload(self, event_type: str, trace_id: str, payload: dict[str, object]) -> None:
        self.audit_store.record_payload(event_type, trace_id, payload)

    def _prepare_run(self) -> None:
        self.broker.connect()
        self._observe_codex_auth_state()
        daily_pnl_status = self.monitoring_service.load_persisted_daily_pnl_status()
        daily_trading_enabled = bool(daily_pnl_status is None or daily_pnl_status.daily_trading_enabled)
        self.execution_service.set_control_flags(
            allow_new_entries=not bool(
                daily_pnl_status
                and (daily_pnl_status.trading_stopped_for_day or not daily_trading_enabled)
            ),
            close_only=bool(
                daily_pnl_status
                and (
                    daily_pnl_status.trading_stopped_for_day or not daily_trading_enabled
                )
                and daily_pnl_status.close_only_mode
            ),
            kill_switch=False,
            operator_note=(
                f"mode={self.settings.app.mode.value}"
                if daily_pnl_status is None
                or (not daily_pnl_status.trading_stopped_for_day and daily_trading_enabled)
                else (
                    f"mode={self.settings.app.mode.value};daily_stop={str(daily_pnl_status.trading_stopped_for_day).lower()};"
                    f"daily_enabled={str(daily_trading_enabled).lower()};"
                    f"daily_reason={daily_pnl_status.stop_reason_code or ('DAILY_TRADING_DISABLED' if not daily_trading_enabled else 'DAILY_TRADING_STOPPED')}"
                )
            ),
        )

    def _advance_broker(self, bar: MarketBar) -> None:
        on_bar = getattr(self.broker, "on_bar", None)
        if callable(on_bar):
            on_bar(bar)

    def _observe_codex_auth_state(self, *, reference_time: datetime | None = None) -> None:
        if (
            self.settings.app.mode != RuntimeMode.LIVE
            or not self.settings.integrations.codex_maintenance_enabled
            or self.codex_auth_monitor is None
        ):
            return
        observation = self.codex_auth_monitor.observe(reference_time=reference_time)
        if observation.used_cached and observation.notification_state is None:
            return
        self.monitoring_service.record_codex_auth_state(
            payload=observation.snapshot.to_dict(),
            notification_state=observation.notification_state,
        )

    def _build_live_trace_id(self, bar: MarketBar) -> str:
        timestamp = bar.timestamp.strftime("%Y%m%dT%H%M%SZ")
        return (
            f"cycle-{self.settings.app.mode.value}-"
            f"{bar.symbol.lower()}-{bar.timeframe.lower()}-{timestamp}"
        )

    def _call_news_provider(self, method_name: str, symbol: str, bar: MarketBar) -> Any:
        method = getattr(self.news_provider, method_name, None)
        if not callable(method):
            return None
        try:
            return method(symbol, as_of=bar.timestamp)
        except TypeError:
            return method(symbol)

    @staticmethod
    def _normalize_reasons(*reason_values: str) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()
        for raw_value in reason_values:
            for item in str(raw_value).split(";"):
                candidate = item.strip()
                if not candidate or candidate in seen:
                    continue
                seen.add(candidate)
                normalized.append(candidate)
        return normalized

    @staticmethod
    def _gate_rank(state: GateState) -> int:
        return {
            GateState.ALLOW: 0,
            GateState.REDUCE_SIZE: 1,
            GateState.REVIEW_REQUIRED: 2,
            GateState.BLOCK_NEW_ENTRIES: 3,
        }[state]

    def _merge_gate_decisions(
        self,
        primary: NewsGateDecision,
        secondary: NewsGateDecision | None,
    ) -> NewsGateDecision:
        if secondary is None:
            return primary
        if self._gate_rank(secondary.state) > self._gate_rank(primary.state):
            chosen_state = secondary.state
        else:
            chosen_state = primary.state
        reasons = self._normalize_reasons(primary.reason, secondary.reason)
        reduce_factor = 1.0
        if chosen_state == GateState.REDUCE_SIZE:
            primary_factor = primary.reduce_factor if primary.state == GateState.REDUCE_SIZE else 1.0
            secondary_factor = secondary.reduce_factor if secondary.state == GateState.REDUCE_SIZE else 1.0
            reduce_factor = min(primary_factor, secondary_factor)
        elif chosen_state != GateState.ALLOW:
            reduce_factor = 0.0
        return NewsGateDecision(
            state=chosen_state,
            reason=";".join(reasons) if reasons else chosen_state.value,
            reduce_factor=reduce_factor,
        )

    def _build_analysis_context(
        self,
        *,
        bar: MarketBar,
        state: Any | None,
        account: Any,
        session_allowed: bool,
        session_reason: str,
    ) -> dict[str, Any]:
        reconciliation = self.execution_service.router.reconciliation
        self._refresh_reconciliation_state()
        news_context_state, source_state_counts = self._describe_news_context_state(as_of=bar.timestamp)
        configured_block_spread_points = float(
            self.settings.risk.max_spread_points_by_symbol.get(
                bar.symbol,
                self.settings.risk.max_spread_points_by_symbol.get(
                    "default",
                    self.settings.filters.max_spread_points,
                ),
            )
        )
        configured_reduce_spread_points = self._derive_analysis_reduce_spread_threshold(
            configured_block_spread_points
        )
        market_data = {
            "symbol": bar.symbol,
            "timeframe": bar.timeframe,
            "timestamp": bar.timestamp.isoformat(),
            "close": bar.close,
            "spread_points": bar.spread_points,
            "configured_block_spread_points": configured_block_spread_points,
            "configured_reduce_spread_points": configured_reduce_spread_points,
        }
        if state is not None:
            market_data.update(
                {
                    "bid": getattr(state, "bid", None),
                    "ask": getattr(state, "ask", None),
                    "quote_age_seconds": getattr(state.terminal_status, "quote_age_seconds", None),
                    "terminal_connected": getattr(state.terminal_status, "connected", None),
                    "trade_allowed": getattr(state.terminal_status, "trade_allowed", None),
                    "session_status": getattr(state.terminal_status, "session_status", None),
                }
            )

        operational_state = {
            "session_allowed": session_allowed,
            "session_reason": session_reason,
            "open_positions": getattr(account, "open_positions", 0),
            "max_open_positions": self.settings.risk.max_open_positions,
            "consecutive_losses": getattr(account, "consecutive_losses", 0),
            "reduced_risk_mode_active": self.settings.risk.reduced_risk_mode,
            "reconciliation_pending_count": reconciliation.count_unreconciled_decisions(),
            "reconciliation_deferred_count": reconciliation.count_reconciliation_results_by_status(
                "RECONCILIATION_DEFERRED"
            ),
            "reconciliation_mismatch_count": reconciliation.count_reconciliation_results_by_status(
                "RECONCILIATION_MISMATCH"
            ),
            "news_context_state": news_context_state,
            "source_state_counts": source_state_counts,
        }
        anomaly_signals: list[str] = []
        if state is not None and not bool(getattr(state.terminal_status, "connected", True)):
            anomaly_signals.append("MT5_DISCONNECTED")
        if state is not None and getattr(state.terminal_status, "quote_age_seconds", 0) > max(
            30,
            int(self.settings.app.loop_interval_seconds) + 30,
        ):
            anomaly_signals.append("BRIDGE_STALE")
        if not session_allowed:
            anomaly_signals.append("SESSION_NOT_ALLOWED")
        return {
            "timeframe": bar.timeframe,
            "market_data": market_data,
            "operational_state": operational_state,
            "anomaly_signals": anomaly_signals,
            "log_lines": [],
            "metadata": {
                "news_context_state": news_context_state,
                "source_state_counts": source_state_counts,
            },
        }

    def _refresh_reconciliation_state(self) -> None:
        resolver = getattr(
            self.execution_service.router.reconciliation,
            "resolve_latest_reconciliation_issues",
            None,
        )
        if not callable(resolver):
            return
        try:
            resolved = int(resolver(limit=10))
        except Exception as exc:
            self.monitoring_service.logger.debug("reconciliation refresh failed: %s", exc)
            return
        if resolved > 0:
            self.monitoring_service.logger.info(
                "Resolved %s late reconciliation issue(s) from stored bridge states.",
                resolved,
            )

    def _describe_news_context_state(self, *, as_of: datetime) -> tuple[str, dict[str, int]]:
        collector = self.news_gate.collector
        collector_status = collector.last_collection_status
        if not collector.sources:
            return "NO_SOURCES_CONFIGURED", {}

        source_state_counts: dict[str, int] = {}
        for source in collector.sources:
            health = assess_headline_source_health(
                source,
                as_of=as_of,
                stale_after_minutes=self.news_gate.config.headline_stale_after_minutes,
            )
            state = str(health.state).upper()
            source_state_counts[state] = source_state_counts.get(state, 0) + 1

        if collector_status.fully_unavailable:
            return "UNAVAILABLE", source_state_counts
        if source_state_counts.get("SOURCE_NOT_POPULATED", 0) > 0:
            return "SOURCE_NOT_POPULATED", source_state_counts
        if source_state_counts.get("STALE_SOURCE", 0) > 0:
            return "STALE_SOURCE", source_state_counts
        if collector_status.collected_headlines > 0:
            return "POPULATED_HEALTHY", source_state_counts
        if collector_status.available:
            return "EMPTY_HEALTHY", source_state_counts
        return "UNAVAILABLE", source_state_counts

    @staticmethod
    def _derive_analysis_reduce_spread_threshold(block_spread_points: float) -> float:
        if block_spread_points <= 1.0:
            return max(block_spread_points, 1.0)
        return max(1.0, min(block_spread_points - 1.0, block_spread_points * 0.8))

    def _gate_from_codex_decision(self, decision: CodexLiveDecision) -> NewsGateDecision:
        mapping = {
            "ALLOW": (GateState.ALLOW, 1.0),
            "BLOCK": (GateState.BLOCK_NEW_ENTRIES, 0.0),
            "REDUCE_RISK": (GateState.REDUCE_SIZE, 0.5),
            "REVIEW": (GateState.REVIEW_REQUIRED, 0.0),
        }
        state, reduce_factor = mapping.get(decision.decision_gate, (GateState.REVIEW_REQUIRED, 0.0))
        reason = ";".join(self._normalize_reasons(*decision.reasons)) or decision.decision_gate
        return NewsGateDecision(state=state, reason=reason, reduce_factor=reduce_factor)

    def _gate_from_failover(self, payload: dict[str, Any]) -> NewsGateDecision | None:
        allow_new_trades = bool(payload.get("allow_new_trades", True))
        review_required = bool(payload.get("review_required", False))
        pause_service = bool(payload.get("pause_service", False))
        if allow_new_trades and not review_required:
            return None
        reason = ";".join(
            self._normalize_reasons(
                f"LLM_FAILOVER_{payload.get('mode', 'UNKNOWN')}",
                str(payload.get("reason_code", "UNKNOWN_ERROR")),
            )
        )
        state = GateState.REVIEW_REQUIRED if review_required or pause_service else GateState.BLOCK_NEW_ENTRIES
        return NewsGateDecision(state=state, reason=reason, reduce_factor=0.0)

    def _telegram_control_available(self) -> bool | None:
        enabled = os.getenv("TELEGRAM_CONTROL_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
        if not enabled:
            return None
        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        operator_ids = os.getenv("TELEGRAM_OPERATOR_CHAT_IDS", "").strip()
        fallback_chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
        values = [token, operator_ids or fallback_chat_id]
        try:
            control_config = load_local_command_center_config(
                default_local_control_config_path(self.settings.root_path),
                root_path=self.settings.root_path,
            )
        except Exception:
            return False
        if control_config.auth_required:
            control_token = os.getenv("LOCAL_CONTROL_TOKEN", "").strip() or os.getenv(
                "LOCAL_CONTROL_TOKEN_SHA256",
                "",
            ).strip()
            values.append(control_token)
        if not all(values):
            return False
        if any("<" in value or ">" in value for value in values):
            return False
        pid_path = self.settings.root_path / "logs" / "control_center" / "telegram_control_bot.pid"
        if not pid_path.exists():
            return False
        try:
            pid = int(pid_path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return False
        return process_is_alive(pid)

    def _evaluate_operational_failover(
        self,
        *,
        trace_id: str,
        bar: MarketBar,
        state: Any | None,
        account: Any,
    ) -> dict[str, Any] | None:
        if self.settings.app.mode != RuntimeMode.LIVE or self.failover_controller is None:
            return None

        collector_status = getattr(self.news_gate.collector, "last_collection_status", None)
        startup_payload = self._load_latest_startup_self_check_payload()
        startup_runtime_reason_codes = extract_runtime_failover_startup_reason_codes(startup_payload)
        startup_nonblocking_reason_codes = extract_nonblocking_startup_reason_codes(startup_payload)
        startup_degraded = bool(startup_runtime_reason_codes)
        bridge_age_seconds = None
        max_bridge_age_seconds = None
        mt5_connected = None
        if state is not None:
            bridge_age_seconds = max(0.0, (utc_now() - state.timestamp).total_seconds())
            max_bridge_age_seconds = max(30, int(self.settings.app.loop_interval_seconds) + 30)
            mt5_connected = bool(state.terminal_status.connected)

        local_control_status = None
        local_control_available = None
        local_control_auth_configured = None
        if self.settings.integrations.local_control_enabled:
            local_control_status = probe_local_control_plane(
                default_local_control_config_path(self.settings.root_path),
                root_path=self.settings.root_path,
                enabled=self.settings.integrations.local_control_enabled,
            )
            local_control_available = local_control_status.available
            local_control_auth_configured = (
                local_control_status.auth_token_configured
                if local_control_status.auth_required or local_control_status.gateway_enabled
                else None
            )

        reconciliation = self.execution_service.router.reconciliation
        runtime_processes = list_runtime_processes(self.settings.root_path)
        snapshot = OperationalFailoverSnapshot(
            correlation_id=trace_id,
            timestamp=bar.timestamp,
            symbol=bar.symbol,
            requested_new_trade=True,
            has_open_positions=bool(getattr(account, "open_positions", 0)),
            news_collector_available=(
                None
                if collector_status is None
                else not bool(getattr(collector_status, "fully_unavailable", False))
            ),
            mt5_connected=mt5_connected,
            bridge_message_age_seconds=bridge_age_seconds,
            max_bridge_message_age_seconds=max_bridge_age_seconds,
            reconciliation_pending_count=reconciliation.count_unreconciled_decisions(),
            reconciliation_deferred_count=reconciliation.count_reconciliation_results_by_status(
                "RECONCILIATION_DEFERRED"
            ),
            telegram_control_available=self._telegram_control_available(),
            startup_degraded=startup_degraded,
            startup_reason_codes=startup_runtime_reason_codes,
            duplicate_runtime_processes=len(runtime_processes),
            local_control_plane_available=local_control_available,
            local_control_auth_configured=local_control_auth_configured,
            metadata={
                "timeframe": bar.timeframe,
                "runtime_process_count": len(runtime_processes),
                "runtime_processes": runtime_processes[:5],
                "startup_runtime_reason_codes": list(startup_runtime_reason_codes),
                "startup_nonblocking_reason_codes": list(startup_nonblocking_reason_codes),
                "local_control_reason_codes": (
                    []
                    if local_control_status is None
                    else list(local_control_status.reason_codes)
                ),
                "startup_payload": startup_payload,
                "collector_status": (
                    {}
                    if collector_status is None
                    else collector_status.to_dict()
                ),
            },
        )
        decision = self.failover_controller.evaluate_operational_snapshot(snapshot)
        if decision is None:
            return None
        return {
            "snapshot": snapshot.to_dict(),
            "decision": decision.to_dict(),
        }

    def _load_latest_startup_self_check_payload(self) -> dict[str, Any]:
        audit_path = self.settings.monitoring.logs_dir / "audit_events.jsonl"
        records = read_jsonl_records(audit_path)
        for record in reversed(records):
            if str(record.get("event_type")) == "startup_self_check":
                payload = record.get("payload")
                return payload if isinstance(payload, dict) else {}
        return {}

    def _evaluate_runtime_context(
        self,
        *,
        trace_id: str,
        bar: MarketBar,
        signal: Signal,
        account: Any,
        base_gate: NewsGateDecision,
        headlines: list[CollectedHeadline] | None,
    ) -> tuple[NewsGateDecision, dict[str, Any] | None, dict[str, Any] | None]:
        if (
            self.settings.app.mode != RuntimeMode.LIVE
            or self.codex_adapter is None
            or not getattr(self.codex_adapter, "transport_configured", True)
            or self.failover_controller is None
            or signal.action.value == "hold"
            or base_gate.state in {GateState.BLOCK_NEW_ENTRIES, GateState.REVIEW_REQUIRED}
        ):
            return base_gate, None, None

        request_context = LLMRequestContext(
            correlation_id=trace_id,
            request_id=f"{trace_id}:live-context",
            task_type="live_context_review",
            created_at=bar.timestamp,
            symbol=bar.symbol,
            requested_new_trade=True,
            has_open_positions=bool(getattr(account, "open_positions", 0)),
            metadata={
                "timeframe": bar.timeframe,
                "spread_points": bar.spread_points,
                "base_gate": base_gate.state.value,
            },
        )
        headline_payload = [headline.to_dict() for headline in headlines or []]
        if not headline_payload:
            headline_payload = [
                headline.to_dict()
                for headline in self.news_gate.collector.collect_recent(
                    as_of=bar.timestamp,
                    lookback_minutes=self.news_gate.config.collector_lookback_minutes,
                    per_source_limit=self.news_gate.config.collector_per_source_limit,
                )
            ]
        news_context_state, source_state_counts = self._describe_news_context_state(as_of=bar.timestamp)
        market_context = {
            "symbol": bar.symbol,
            "timeframe": bar.timeframe,
            "timestamp": bar.timestamp.isoformat(),
            "close": bar.close,
            "spread_points": bar.spread_points,
            "news_context_state": news_context_state,
            "source_state_counts": source_state_counts,
            "pretrade_gate": {
                "state": base_gate.state.value,
                "reason": base_gate.reason,
                "reduce_factor": base_gate.reduce_factor,
            },
            "headline_count": len(headline_payload),
            "open_positions": getattr(account, "open_positions", 0),
        }
        if self.codex_slot_controller is not None:
            # Slot-pool path: rotates across N slots, queues to disk when all
            # slots are exhausted, returns LLMInvocationOutcome either way.
            outcome = self.codex_slot_controller.execute_with_slots(
                lambda attempt, slot_id: self.codex_adapter.review_live_context(
                    symbol=bar.symbol,
                    headlines=headline_payload,
                    anomaly_signals=[],
                    log_lines=[],
                    market_context=market_context,
                    correlation_id=f"{trace_id}:{slot_id}",
                    allow_fallback=False,
                ),
                context=request_context,
                queue_payload={
                    "headlines": headline_payload,
                    "market_context": market_context,
                },
            )
        else:
            # Legacy single-slot path via LLMFailoverController.
            outcome = self.failover_controller.execute_with_failover(
                lambda _attempt: self.codex_adapter.review_live_context(
                    symbol=bar.symbol,
                    headlines=headline_payload,
                    anomaly_signals=[],
                    log_lines=[],
                    market_context=market_context,
                    correlation_id=trace_id,
                    allow_fallback=False,
                ),
                context=request_context,
            )

        if outcome.success:
            decision = cast(CodexLiveDecision, outcome.response)
            payload = {
                "llm_outcome": outcome.to_dict(),
                "decision": decision.to_dict(),
                "headline_count": len(headline_payload),
                "pretrade_gate": {
                    "state": base_gate.state.value,
                    "reason": base_gate.reason,
                    "reduce_factor": base_gate.reduce_factor,
                },
            }
            return self._merge_gate_decisions(base_gate, self._gate_from_codex_decision(decision)), payload, None

        failover_decision = outcome.failover_decision
        if failover_decision is None:
            return base_gate, None, None
        failover_payload = {
            "llm_outcome": outcome.to_dict(),
            "decision": failover_decision.to_dict(),
        }
        failover_gate = self._gate_from_failover(failover_payload["decision"])
        return self._merge_gate_decisions(base_gate, failover_gate), None, failover_payload

    def _symbol_performance_summary(self, symbol: str, *, as_of: datetime) -> TradePerformanceSummary | None:
        normalized_symbol = str(symbol).upper()
        cached = self._symbol_performance_cache.get(normalized_symbol)
        if cached is not None:
            cached_at, summary = cached
            if (ensure_utc(as_of) - cached_at).total_seconds() < 60:
                return summary
        getter = getattr(self.broker, "get_trade_performance_summary", None)
        summary = None
        if callable(getter):
            try:
                summary = getter(symbol=normalized_symbol)
            except TypeError:
                summary = getter()
            except Exception as exc:  # pragma: no cover - live/runtime dependent
                self.monitoring_service.logger.debug(
                    "trade performance summary failed for %s: %s",
                    normalized_symbol,
                    exc,
                )
        self._symbol_performance_cache[normalized_symbol] = (ensure_utc(as_of), summary)
        return summary

    def _current_rotation_state(self) -> RotationState | None:
        payload = self.opportunity_state_store.load()
        if not isinstance(payload, dict):
            return None
        selection = payload.get("selection")
        if not isinstance(selection, dict):
            return None
        last_rotation_at_raw = payload.get("last_rotation_at")
        last_rotation_at = None
        if isinstance(last_rotation_at_raw, str) and last_rotation_at_raw.strip():
            try:
                last_rotation_at = ensure_utc(
                    datetime.fromisoformat(last_rotation_at_raw.replace("Z", "+00:00"))
                )
            except ValueError:
                last_rotation_at = None
        return RotationState(
            primary_focus_symbol=(
                str(selection.get("primary_focus_symbol")).upper()
                if selection.get("primary_focus_symbol")
                else None
            ),
            last_rotation_at=last_rotation_at,
            last_rotation_reason=(
                str(payload.get("last_rotation_reason"))
                if payload.get("last_rotation_reason") is not None
                else None
            ),
        )

    def _effective_market_universe(
        self,
        *,
        daily_pnl_status: DailyPnLStatus | None,
    ) -> tuple[str, ...]:
        universe = self.market_universe_manager.build(
            configured_symbols=self.settings.risk.allowed_symbols,
            allowed_symbols_today=(
                []
                if daily_pnl_status is None
                else list(daily_pnl_status.allowed_symbols_today)
            ),
        )
        return universe.entry_eligible_symbols or universe.configured_universe

    def _latest_states_snapshot(
        self,
        *,
        bridge: Broker,
        states: list[Any],
        effective_universe: tuple[str, ...],
    ) -> dict[str, Any]:
        receive_by_symbol = getattr(bridge, "receive_latest_states_by_symbol", None)
        if callable(receive_by_symbol):
            return receive_by_symbol(
                symbols=list(effective_universe),
                accept_processed=True,
            )
        snapshot: dict[str, Any] = {}
        allowed = {str(symbol).upper() for symbol in effective_universe}
        for state in states:
            symbol = str(getattr(state, "symbol", "") or "").upper()
            if not symbol or (allowed and symbol not in allowed):
                continue
            snapshot[symbol] = state
        return snapshot

    def _build_opportunity_input(
        self,
        *,
        state: Any,
        bar: MarketBar,
        cycle: CycleEvaluation,
        watermark_timestamp: datetime | None,
    ) -> OpportunityInput:
        spread_block_threshold = float(
            self.settings.risk.max_spread_points_by_symbol.get(
                bar.symbol,
                self.settings.risk.max_spread_points_by_symbol.get(
                    "default",
                    self.settings.filters.max_spread_points,
                ),
            )
        )
        spread_reduce_threshold = self._derive_analysis_reduce_spread_threshold(spread_block_threshold)
        session_allowed, session_reason = self.session_filter.evaluate(bar)
        symbol_allowed_today = True
        daily_stop_active = False
        if cycle.daily_pnl_status is not None:
            symbol_allowed_today = (
                not cycle.daily_pnl_status.allowed_symbols_today
                or bar.symbol.upper() in cycle.daily_pnl_status.allowed_symbols_today
            )
            daily_stop_active = bool(cycle.daily_pnl_status.trading_stopped_for_day)
        reconciliation = self.execution_service.router.reconciliation
        performance = self._symbol_performance_summary(bar.symbol, as_of=bar.timestamp)
        recent_closed_trades = 0 if performance is None else int(performance.closed_trades)
        recent_win_rate = None if performance is None else float(performance.win_rate)
        recent_realized_pnl = None if performance is None else float(performance.realized_pnl)
        news_context_state, source_state_counts = self._describe_news_context_state(as_of=bar.timestamp)
        bridge_age_seconds = max(0.0, (utc_now() - state.timestamp).total_seconds())
        max_bridge_age = max(30, int(self.settings.app.loop_interval_seconds) + 30)
        return OpportunityInput(
            symbol=bar.symbol.upper(),
            timeframe=bar.timeframe,
            signal_action=cycle.signal.action.value,
            signal_strength=float(cycle.signal.strength),
            gate_state=cycle.gate.state.value,
            gate_reason=cycle.gate.reason,
            risk_disposition=cycle.risk_decision.disposition.value,
            risk_approved=bool(cycle.risk_decision.approved),
            risk_reason_codes=tuple(cycle.risk_decision.reason_codes),
            spread_points=float(bar.spread_points),
            spread_block_threshold=spread_block_threshold,
            spread_reduce_threshold=spread_reduce_threshold,
            session_allowed=session_allowed,
            session_reason=session_reason,
            quote_age_seconds=getattr(state.terminal_status, "quote_age_seconds", None),
            terminal_connected=bool(getattr(state.terminal_status, "connected", True)),
            trade_allowed=bool(getattr(state.terminal_status, "trade_allowed", True)),
            bridge_stale=bridge_age_seconds > max_bridge_age,
            reconciliation_mismatch_count=reconciliation.count_reconciliation_results_by_status(
                "RECONCILIATION_MISMATCH"
            ),
            reconciliation_pending_count=reconciliation.count_unreconciled_decisions(),
            daily_stop_active=daily_stop_active,
            symbol_allowed_today=symbol_allowed_today,
            open_positions_on_symbol=int(
                cycle.risk_decision.audit_payload.get("exposure", {}).get("open_positions_on_symbol", 0)
                or cycle.risk_decision.audit_payload.get("open_positions_on_symbol", 0)
                or 0
            ),
            recent_closed_trades=recent_closed_trades,
            recent_win_rate=recent_win_rate,
            recent_realized_pnl=recent_realized_pnl,
            news_context_state=news_context_state,
            source_state_counts=source_state_counts,
            bar_timestamp=bar.timestamp.isoformat(),
            state_timestamp=state.timestamp.isoformat(),
            entry_bar_is_new=watermark_timestamp is None or bar.timestamp > watermark_timestamp,
            setup_score=self.setup_memory.setup_score(
                bar.symbol,
                str(cycle.signal.reason or "generic").split(";")[0].strip()[:32],
            ),
            consecutive_symbol_losses=self.setup_memory.symbol_consecutive_losses(bar.symbol),
        )

    def _persist_opportunity_snapshot(
        self,
        *,
        generated_at: datetime,
        configured_universe: tuple[str, ...],
        active_watchlist: tuple[str, ...],
        disabled_symbols_today: tuple[str, ...],
        selection: OpportunitySelection,
        rankings: list[OpportunityAssessment],
        current_context_summary: str,
        current_execution_summary: str,
        previous_state: RotationState | None,
    ) -> None:
        snapshot = OpportunityRankingSnapshot(
            generated_at=ensure_utc(generated_at).isoformat(),
            runtime_mode=self.settings.app.mode.value.upper(),
            configured_universe=configured_universe,
            active_watchlist=active_watchlist,
            disabled_symbols_today=disabled_symbols_today,
            selection=selection,
            rankings=tuple(rankings),
            current_context_summary=current_context_summary,
            current_execution_summary=current_execution_summary,
            no_trade=selection.primary_focus_symbol is None
            or selection.action == OpportunityDirective.HOLD_OFF,
            last_rotation_reason=selection.reason if selection.changed else (
                None if previous_state is None else previous_state.last_rotation_reason
            ),
            last_rotation_at=(
                ensure_utc(generated_at).isoformat()
                if selection.changed
                else (
                    None
                    if previous_state is None or previous_state.last_rotation_at is None
                    else ensure_utc(previous_state.last_rotation_at).isoformat()
                )
            ),
        )
        self.opportunity_state_store.write(snapshot)

    def _rank_live_opportunities(
        self,
        *,
        latest_states_by_symbol: dict[str, Any],
        daily_pnl_status: DailyPnLStatus | None,
        reference_time: datetime,
    ) -> tuple[OpportunitySelection, list[OpportunityAssessment], tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
        universe = self.market_universe_manager.build(
            configured_symbols=self.settings.risk.allowed_symbols,
            allowed_symbols_today=(
                []
                if daily_pnl_status is None
                else list(daily_pnl_status.allowed_symbols_today)
            ),
        )
        assessments: list[OpportunityAssessment] = []
        bridge = cast(MT5ExecutionBridge, self.broker)
        for symbol in universe.active_watchlist:
            state = latest_states_by_symbol.get(symbol)
            if state is None:
                continue
            bars = bridge.state_to_market_bars(state)
            if len(bars) < self.minimum_history:
                continue
            bar = bars[-1]
            watermark = self.execution_service.router.reconciliation.get_bar_watermark(
                bar.symbol,
                bar.timeframe,
            )
            watermark_timestamp = None if watermark is None else watermark[0]
            cycle = self._evaluate_cycle(
                list(bars),
                bar,
                trace_id=self._build_live_trace_id(bar),
                state=state,
                include_runtime_context=False,
                record_market_bar=False,
            )
            if cycle is None:
                continue
            item = self._build_opportunity_input(
                state=state,
                bar=bar,
                cycle=cycle,
                watermark_timestamp=watermark_timestamp,
            )
            assessments.append(self.opportunity_ranker.assess(item))
        rankings = sorted(
            assessments,
            key=lambda item: (item.entry_candidate, item.opportunity_score, item.execution_feasibility),
            reverse=True,
        )
        selection = self.symbol_rotation_policy.select(
            rankings=rankings,
            current_state=self._current_rotation_state(),
            as_of=reference_time,
        )
        context_summary = "sin contexto suficiente"
        execution_summary = "sin datos de ejecucion"
        if rankings:
            context_summary = rankings[0].operator_summary
            execution_summary = rankings[0].operator_action
        return (
            selection,
            rankings,
            universe.configured_universe,
            universe.active_watchlist,
            universe.disabled_symbols_today,
        )

    def _evaluate_cycle(
        self,
        history: list[MarketBar],
        bar: MarketBar,
        *,
        trace_id: str | None = None,
        state: Any | None = None,
        include_runtime_context: bool = True,
        record_market_bar: bool = True,
    ) -> CycleEvaluation | None:
        cycle_trace_id = trace_id or new_trace_id("cycle")
        if record_market_bar:
            self.audit_store.record_payload("market_bar", cycle_trace_id, {"bar": bar})
        if len(history) < self.minimum_history:
            return None

        snapshot = self.feature_pipeline.build_snapshot(history)
        signal = self.strategy.generate(snapshot, cycle_trace_id)
        session_allowed, session_reason = self.session_filter.evaluate(bar)
        account = self.broker.get_account_snapshot(bar.symbol, mark_price=bar.close)
        events = self._call_news_provider("events_for_symbol", bar.symbol, bar) or []
        headlines_result = self._call_news_provider("headlines_for_symbol", bar.symbol, bar)
        headlines = list(headlines_result) if headlines_result else None
        context_timestamp = self._call_news_provider("context_timestamp_for_symbol", bar.symbol, bar)
        analysis_context = self._build_analysis_context(
            bar=bar,
            state=state,
            account=account,
            session_allowed=session_allowed,
            session_reason=session_reason,
        )
        gate = self.news_gate.evaluate(
            as_of=bar.timestamp,
            symbol=bar.symbol,
            events=events,
            context_timestamp=context_timestamp,
            headlines=headlines,
            analysis_context=analysis_context,
        )

        # --- Codex spread regime gate (per-bar, advisory) ---
        from common.enums import SignalAction as _SignalAction
        _configured_block_spread_points = float(
            self.settings.risk.max_spread_points_by_symbol.get(
                bar.symbol,
                self.settings.risk.max_spread_points_by_symbol.get(
                    "default",
                    self.settings.filters.max_spread_points,
                ),
            )
        )
        if signal.action != _SignalAction.HOLD:
            try:
                _spread_class = self._spread_gate.classify_spread(
                    symbol=bar.symbol,
                    spread_points=float(bar.spread_points),
                    atr_points=float(snapshot.values.get("atr", 0.0)) if snapshot else 0.0,
                    configured_max_points=_configured_block_spread_points,
                    bar_timestamp=bar.timestamp.isoformat(),
                    correlation_id=cycle_trace_id,
                )
                # Only apply spread regime gate when Codex responded (not fallback) to avoid
                # spurious blocks on synthetic/test spread values.
                if not _spread_class.fallback_used and _spread_class.gate_state != GateState.ALLOW:
                    _spread_gate_decision = NewsGateDecision(
                        state=_spread_class.gate_state,
                        reason=f"spread_regime:{_spread_class.regime} — {_spread_class.reason}",
                        reduce_factor=_spread_class.reduce_factor,
                    )
                    gate = self._merge_gate_decisions(gate, _spread_gate_decision)
            except Exception as _exc:
                self.monitoring_service.logger.debug("spread_gate error: %s", _exc)

        # --- Codex regime classification (per-bar, advisory) ---
        _regime_result = None
        if snapshot is not None:
            try:
                _recent_bars = history[-20:] if len(history) >= 20 else history
                _regime_result = self._regime_classifier.classify_regime(
                    symbol=bar.symbol,
                    timeframe=bar.timeframe,
                    close=bar.close,
                    ema_fast=float(snapshot.values.get("ema_fast", bar.close)),
                    ema_slow=float(snapshot.values.get("ema_slow", bar.close)),
                    rsi=float(snapshot.values.get("rsi", 50.0)),
                    atr=float(snapshot.values.get("atr", 1.0)),
                    bar_count_in_direction=0,
                    recent_highs=[b.high for b in _recent_bars],
                    recent_lows=[b.low for b in _recent_bars],
                    correlation_id=cycle_trace_id,
                )
                # Only apply regime gate when Codex responded (not fallback) to avoid
                # spurious blocks when indicators are unavailable.
                if (
                    _regime_result
                    and not _regime_result.fallback_used
                    and not _regime_result.allow_trend_entries
                ):
                    if signal.action in (_SignalAction.BUY, _SignalAction.SELL):
                        _regime_gate = NewsGateDecision(
                            state=GateState.BLOCK_NEW_ENTRIES,
                            reason=f"regime:{_regime_result.regime} — {_regime_result.reason}",
                            reduce_factor=0.0,
                        )
                        gate = self._merge_gate_decisions(gate, _regime_gate)
            except Exception as _exc:
                self.monitoring_service.logger.debug("regime_classifier error: %s", _exc)

        failover_payload = self._evaluate_operational_failover(
            trace_id=cycle_trace_id,
            bar=bar,
            state=state,
            account=account,
        )
        if failover_payload is not None or not include_runtime_context:
            gate = self._merge_gate_decisions(
                gate,
                None if failover_payload is None else self._gate_from_failover(failover_payload["decision"]),
            )
            context_payload = None
        else:
            gate, context_payload, failover_payload = self._evaluate_runtime_context(
                trace_id=cycle_trace_id,
                bar=bar,
                signal=signal,
                account=account,
                base_gate=gate,
                headlines=headlines,
            )
        # Always use coordinator wall-clock (utc_now) for day-boundary tracking.
        # bar.timestamp comes from the broker/MT5 and may carry a server-timezone
        # offset that places it a full day ahead of UTC, causing spurious
        # TRADING_DAY_RESET events mid-session.
        daily_pnl_status = self.monitoring_service.current_daily_pnl_status(reference_time=utc_now())

        # --- Codex trade sizing review (advisory) — multiplier passed into RiskEngine below ---
        _sizing_multiplier = 1.0
        try:
            _sizing_review = self._sizing_reviewer.review_sizing(
                symbol=bar.symbol,
                daily_pnl_usd=float(getattr(account, "daily_pnl", 0.0)),
                daily_pnl_pct=float(getattr(account, "daily_pnl_pct", 0.0)),
                consecutive_losses=int(getattr(account, "consecutive_losses", 0)),
                consecutive_wins=int(getattr(account, "consecutive_wins", 0)),
                open_positions=int(getattr(account, "open_positions", 0)),
                regime=_regime_result.regime if _regime_result is not None else None,
                current_risk_pct=float(self.settings.risk.max_risk_per_trade_pct),
                equity=float(getattr(account, "equity", 0.0)),
                correlation_id=cycle_trace_id,
            )
            _sizing_multiplier = min(1.0, max(0.2, _sizing_review.risk_multiplier))
        except Exception as _exc:
            self.monitoring_service.logger.debug("sizing_reviewer error: %s", _exc)

        # --- Conviction-based dynamic sizing ---
        _driver = (signal.reason or "generic").split(";")[0].strip()[:32]
        _setup_score = self.setup_memory.setup_score(bar.symbol, _driver)
        _consec_losses = self.setup_memory.symbol_consecutive_losses(bar.symbol)
        _spread_ratio = float(bar.spread_points) / max(1.0, _configured_block_spread_points)
        _conviction = compute_conviction_multiplier(
            signal_strength=float(signal.strength),
            spread_ratio=_spread_ratio,
            session_quality=1.0 if session_allowed else 0.0,
            setup_score=_setup_score,
            consecutive_symbol_losses=_consec_losses,
        )
        # Most conservative of Codex reviewer + conviction sizing
        _effective_sizing = min(_sizing_multiplier, _conviction.multiplier)

        risk_decision = self.risk_engine.evaluate(
            signal=signal,
            bar=bar,
            account=account,
            gate=gate,
            session_allowed=session_allowed,
            session_reason=session_reason,
            snapshot=snapshot,
            daily_pnl_status=daily_pnl_status,
            codex_risk_multiplier=_effective_sizing,
        )

        # --- Codex stop/TP advisor (applied after risk evaluation, advisory) ---
        import dataclasses as _dataclasses
        if risk_decision.approved and risk_decision.stop_loss is not None and risk_decision.take_profit is not None:
            try:
                _stop_review = self._stop_tp_advisor.review_stop_levels(
                    symbol=bar.symbol,
                    side=signal.action.value,
                    entry_price=bar.close,
                    stop_loss=risk_decision.stop_loss,
                    take_profit=risk_decision.take_profit,
                    atr=float(snapshot.values.get("atr", 1.0)) if snapshot else 1.0,
                    recent_high=bar.high,
                    recent_low=bar.low,
                    spread_points=float(bar.spread_points),
                    correlation_id=cycle_trace_id,
                )
                if _stop_review.verdict == "DEFER":
                    risk_decision = _dataclasses.replace(
                        risk_decision,
                        approved=False,
                        reason=f"codex_stop_tp_advisor:DEFER — {_stop_review.reason}",
                    )
                elif _stop_review.verdict == "WIDEN_STOP" and _stop_review.adjusted_stop_loss is not None:
                    risk_decision = _dataclasses.replace(
                        risk_decision,
                        stop_loss=_stop_review.adjusted_stop_loss,
                    )
            except Exception as _exc:
                self.monitoring_service.logger.debug("stop_tp_advisor error: %s", _exc)

        return CycleEvaluation(
            trace_id=cycle_trace_id,
            bar=bar,
            snapshot=snapshot,
            signal=signal,
            gate=gate,
            risk_decision=risk_decision,
            daily_pnl_status=daily_pnl_status,
            context_payload=context_payload,
            failover_payload=failover_payload,
            conviction_label=_conviction.conviction_label,
            size_label=_conviction.size_label,
            conviction_multiplier=_conviction.multiplier,
            setup_history_note=self.setup_memory.setup_history_note(bar.symbol, _driver),
        )

    def _record_cycle(self, cycle: CycleEvaluation) -> None:
        self.monitoring_service.record_signal(cycle.signal)
        self.audit_store.record_payload("feature_snapshot", cycle.trace_id, {"snapshot": cycle.snapshot})
        self.audit_store.record_payload("signal", cycle.trace_id, {"signal": cycle.signal})
        self.audit_store.record_payload("news_gate", cycle.trace_id, {"gate": cycle.gate})
        self.audit_store.record_payload("risk_decision", cycle.trace_id, {"risk_decision": cycle.risk_decision})
        if cycle.context_payload is not None:
            self.monitoring_service.record_llm_context_decision(
                trace_id=cycle.trace_id,
                correlation_id=cycle.trace_id,
                payload=cycle.context_payload,
            )
        if cycle.failover_payload is not None:
            self.monitoring_service.record_failover_event(
                trace_id=cycle.trace_id,
                correlation_id=cycle.trace_id,
                payload={
                    **cycle.failover_payload["decision"],
                    "timestamp": cycle.bar.timestamp.isoformat(),
                },
            )
        self.monitoring_service.record_risk_decision(cycle.risk_decision)

    def _apply_runtime_control_flags(self, cycle: CycleEvaluation) -> None:
        pause_service = bool(
            cycle.failover_payload is not None
            and cycle.failover_payload["decision"].get("pause_service", False)
        )
        daily_stop_close_only = bool(
            cycle.daily_pnl_status is not None
            and cycle.daily_pnl_status.trading_stopped_for_day
            and cycle.daily_pnl_status.close_only_mode
        )
        daily_operator_close_only = bool(
            cycle.daily_pnl_status is not None
            and cycle.daily_pnl_status.close_only_mode
            and (
                not cycle.daily_pnl_status.daily_trading_enabled
                or (
                    bool(cycle.daily_pnl_status.allowed_symbols_today)
                    and cycle.bar.symbol.upper() not in cycle.daily_pnl_status.allowed_symbols_today
                )
            )
        )
        close_only = bool(
            cycle.failover_payload is not None
            and (
                cycle.failover_payload["decision"].get("manage_open_positions_only", False)
                or pause_service
            )
        ) or daily_stop_close_only or daily_operator_close_only
        allow_new_entries = not pause_service and cycle.gate.state not in {
            GateState.BLOCK_NEW_ENTRIES,
            GateState.REVIEW_REQUIRED,
        }
        if cycle.daily_pnl_status is not None and (
            cycle.daily_pnl_status.trading_stopped_for_day
            or not cycle.daily_pnl_status.daily_trading_enabled
            or (
                bool(cycle.daily_pnl_status.allowed_symbols_today)
                and cycle.bar.symbol.upper() not in cycle.daily_pnl_status.allowed_symbols_today
            )
        ):
            allow_new_entries = False
        operator_note_parts = [f"mode={self.settings.app.mode.value}", f"gate={cycle.gate.state.value}"]
        if cycle.failover_payload is not None:
            operator_note_parts.append(
                f"failover={cycle.failover_payload['decision'].get('mode', 'UNKNOWN')}"
            )
        if cycle.daily_pnl_status is not None:
            operator_note_parts.append(
                f"daily_enabled={str(cycle.daily_pnl_status.daily_trading_enabled).lower()}"
            )
            operator_note_parts.append(
                f"daily_stop={str(cycle.daily_pnl_status.trading_stopped_for_day).lower()}"
            )
            if cycle.daily_pnl_status.allowed_symbols_today:
                operator_note_parts.append(
                    "allowed_symbols=" + ",".join(cycle.daily_pnl_status.allowed_symbols_today)
                )
            if cycle.daily_pnl_status.stop_reason_code:
                operator_note_parts.append(f"daily_reason={cycle.daily_pnl_status.stop_reason_code}")
        self.execution_service.set_control_flags(
            allow_new_entries=allow_new_entries,
            close_only=close_only,
            kill_switch=pause_service,
            operator_note=";".join(operator_note_parts),
        )

    def _refresh_live_control_flags(self, state: Any, *, reason: str) -> None:
        """Refresh inbound bridge heartbeat without changing the current control posture."""

        state_message_id = getattr(state, "message_id", None)
        note_parts = [f"live_sync={reason}"]
        if state_message_id:
            note_parts.append(f"state_message_id={state_message_id}")
        self.execution_service.refresh_control_flags(
            operator_note_suffix=";".join(note_parts),
        )

    def _execute_cycle(self, cycle: CycleEvaluation) -> tuple[ExecutionReport, bool]:
        if cycle.risk_decision.approved:
            return self.execution_service.execute(cycle.risk_decision), True

        report = ExecutionReport(
            status=OrderStatus.SKIPPED,
            trace_id=cycle.trace_id,
            timestamp=utc_now(),
            message=cycle.risk_decision.reason,
        )
        self.audit_store.record_payload(
            "execution_skipped",
            cycle.trace_id,
            {"reason": cycle.risk_decision.reason, "status": report.status.value},
        )
        self.monitoring_service.record_blocked_trade(
            trace_id=cycle.trace_id,
            payload={
                "timestamp": cycle.bar.timestamp.isoformat(),
                "symbol": cycle.bar.symbol,
                "timeframe": cycle.bar.timeframe,
                "reason": cycle.risk_decision.reason,
                "reason_codes": list(cycle.risk_decision.reason_codes),
                "gate_state": cycle.gate.state.value,
                "gate_reason": cycle.gate.reason,
                "contextual_reason_codes": self._normalize_reasons(cycle.gate.reason),
                "spread_points": cycle.bar.spread_points,
                "monitoring_only": (
                    cycle.gate.state in {
                        GateState.BLOCK_NEW_ENTRIES,
                        GateState.REVIEW_REQUIRED,
                    }
                    or bool(
                        cycle.daily_pnl_status is not None
                        and cycle.daily_pnl_status.trading_stopped_for_day
                    )
                ),
                "operational_reason_codes": (
                    []
                    if cycle.failover_payload is None
                    else list(cycle.failover_payload["decision"].get("reason_codes", []))
                ),
                "failover_mode": (
                    None
                    if cycle.failover_payload is None
                    else cycle.failover_payload["decision"].get("mode")
                ),
                "daily_stop_active": (
                    False
                    if cycle.daily_pnl_status is None
                    else cycle.daily_pnl_status.trading_stopped_for_day
                ),
                "daily_trading_enabled": (
                    True
                    if cycle.daily_pnl_status is None
                    else cycle.daily_pnl_status.daily_trading_enabled
                ),
                "allowed_symbols_today": (
                    []
                    if cycle.daily_pnl_status is None
                    else list(cycle.daily_pnl_status.allowed_symbols_today)
                ),
                "symbol_allowed_today": (
                    True
                    if cycle.daily_pnl_status is None
                    else (
                        not cycle.daily_pnl_status.allowed_symbols_today
                        or cycle.bar.symbol.upper() in cycle.daily_pnl_status.allowed_symbols_today
                    )
                ),
                "daily_stop_reason_code": (
                    None if cycle.daily_pnl_status is None else cycle.daily_pnl_status.stop_reason_code
                ),
            },
        )
        return report, False

    def _process_cycle(self, cycle: CycleEvaluation) -> tuple[ExecutionReport, bool]:
        self._record_cycle(cycle)
        self._apply_runtime_control_flags(cycle)
        report, executed = self._execute_cycle(cycle)
        if cycle.risk_decision.approved:
            reconciliation_payload = None
            decision_id = cycle.risk_decision.decision_id
            if decision_id:
                reconciliation_payload = self.execution_service.router.reconciliation.get_latest_reconciliation_result(
                    decision_id
                )
            self.monitoring_service.notify_execution_decision(
                mode=self.settings.app.mode.value,
                bar=cycle.bar,
                snapshot=cycle.snapshot,
                signal=cycle.signal,
                gate=cycle.gate,
                risk_decision=cycle.risk_decision,
                report=report,
                reconciliation_payload=reconciliation_payload,
                conviction_label=cycle.conviction_label,
                size_label=cycle.size_label,
                setup_history_note=cycle.setup_history_note,
            )
        # --- Register trailing stop for approved live trades ---
        if cycle.risk_decision.approved and executed:
            if (
                cycle.risk_decision.entry_price is not None
                and cycle.risk_decision.stop_loss is not None
                and cycle.risk_decision.take_profit is not None
            ):
                ticket = str(
                    report.broker_order_id
                    or cycle.risk_decision.decision_id
                    or cycle.trace_id
                )
                try:
                    self._trailing_stop_manager.register_position(
                        ticket=ticket,
                        symbol=cycle.bar.symbol,
                        direction=cycle.risk_decision.action.value.upper(),
                        entry_price=cycle.risk_decision.entry_price,
                        stop_loss=cycle.risk_decision.stop_loss,
                        take_profit=cycle.risk_decision.take_profit,
                    )
                except Exception as _exc:
                    self.monitoring_service.logger.debug(
                        "trailing_stop register_position failed: %s", _exc
                    )
        self.monitoring_service.emit_heartbeat(
            self.settings.app.mode.value,
            cycle.bar,
            cycle.gate,
            report,
        )
        return report, executed

    def _record_live_closed_trades(self, *, symbols: list[str] | tuple[str, ...] | None = None) -> None:
        poller = getattr(self.broker, "poll_closed_trade_events", None)
        if not callable(poller):
            return
        summary_getter = getattr(self.broker, "get_trade_performance_summary", None)
        effective_symbols = list(symbols or self.settings.risk.allowed_symbols or [self.settings.broker.symbol])
        seen: set[str] = set()
        for raw_symbol in effective_symbols:
            symbol = str(raw_symbol).upper()
            if not symbol or symbol in seen:
                continue
            seen.add(symbol)
            try:
                events = poller(
                    symbol=symbol,
                    timeframe=self.settings.broker.timeframe,
                )
            except TypeError:
                events = poller(symbol=symbol)
            except Exception as exc:  # pragma: no cover - live/runtime dependent
                self.monitoring_service.logger.warning("closed trade polling failed for %s: %s", symbol, exc)
                continue
            if not events:
                continue
            summary = None
            if callable(summary_getter):
                try:
                    summary = summary_getter(symbol=symbol)
                except TypeError:
                    summary = summary_getter()
                except Exception as exc:  # pragma: no cover - live/runtime dependent
                    self.monitoring_service.logger.warning(
                        "trade performance summary failed for %s: %s",
                        symbol,
                        exc,
                    )
            self._symbol_performance_cache[symbol] = (utc_now(), summary)
            for event in events:
                self.monitoring_service.record_closed_trade(
                    mode=self.settings.app.mode.value,
                    event=event,
                    summary=summary,
                )
                # --- Codex post-trade debrief (out-of-band, non-blocking) ---
                try:
                    _debrief = self._post_trade_debrief.debrief_closed_trade(
                        deal_id=event.deal_id,
                        symbol=event.symbol,
                        side=event.side,
                        entry_price=0.0,  # not always available in ClosedTradeEvent
                        exit_price=event.exit_price,
                        stop_loss=None,
                        take_profit=None,
                        net_pnl=event.net_pnl,
                        volume=event.volume,
                        opened_at="",
                        closed_at=event.closed_at.isoformat(),
                        session_label=event.session_label,
                        decision_ref=event.decision_ref,
                    )
                    self.monitoring_service.logger.info(
                        "codex_debrief deal=%s outcome=%s driver=%s summary=%s",
                        event.deal_id,
                        _debrief.outcome,
                        _debrief.primary_driver,
                        _debrief.summary[:80],
                    )
                except Exception as _exc:
                    self.monitoring_service.logger.debug("post_trade_debrief error: %s", _exc)
                # --- Memory layer: record trade + close trailing stop slot ---
                try:
                    _write_trade_memory(
                        self.settings.root_path,
                        symbol=event.symbol,
                        direction=event.side.upper(),
                        entry_price=0.0,
                        exit_price=event.exit_price,
                        stop_loss=0.0,
                        take_profit=0.0,
                        pnl_usd=event.net_pnl,
                        signal_reason=event.decision_ref or "",
                    )
                    self._trailing_stop_manager.close_position(
                        str(event.position_id or event.deal_id)
                    )
                except Exception as _exc:
                    self.monitoring_service.logger.debug("memory_layer trade write failed: %s", _exc)
                # --- Setup memory: update per-setup win/loss stats ---
                try:
                    _signal_driver = str(event.decision_ref or "generic").split(";")[0].strip()[:32]
                    self.setup_memory.record_trade(
                        symbol=event.symbol,
                        driver=_signal_driver,
                        won=float(event.net_pnl) > 0,
                        pnl=float(event.net_pnl),
                    )
                except Exception as _exc:
                    self.monitoring_service.logger.debug("setup_memory record_trade failed: %s", _exc)

    def _build_health_checks(self, last_bar: MarketBar) -> list[HealthCheckResult]:
        max_spread_points = float(
            self.settings.risk.max_spread_points_by_symbol.get(
                last_bar.symbol,
                self.settings.risk.max_spread_points_by_symbol.get(
                    "default",
                    self.settings.filters.max_spread_points,
                ),
            )
        )
        return [
            self.monitoring_service.health_checker.check_runtime_mode(
                mode=self.settings.app.mode.value
            ),
            self.monitoring_service.health_checker.check_market_data(
                market_timestamp=last_bar.timestamp,
                max_stale_seconds=max(self.settings.app.loop_interval_seconds * 5, 1),
                spread_points=float(last_bar.spread_points),
                max_spread_points=max_spread_points,
                mode=self.settings.app.mode.value,
                now=last_bar.timestamp,
            ),
        ]

    def _build_summary(
        self,
        *,
        bars: list[MarketBar],
        decisions: int,
        approved_trades: int,
    ) -> BacktestSummary:
        final_price = bars[-1].close if bars else None
        try:
            account = self.broker.get_account_snapshot(self.settings.broker.symbol, mark_price=final_price)
            final_equity = account.equity
        except Exception:
            final_equity = 0.0
        return BacktestSummary(
            total_bars=len(bars),
            decisions=decisions,
            approved_trades=approved_trades,
            closed_trades=int(getattr(self.broker, "closed_trades", 0)),
            final_equity=final_equity,
            realized_pnl=float(getattr(self.broker, "realized_pnl", 0.0)),
        )

    def _finalize_run(self, last_bar: MarketBar | None) -> None:
        if last_bar is None:
            return
        health_checks = self._build_health_checks(last_bar)
        self.monitoring_service.write_daily_artifacts(
            mode=self.settings.app.mode.value,
            health_checks=health_checks,
        )
        # --- Daily summary to CLAUDE.md ---
        try:
            total_trades = 0
            wins = 0
            total_pnl = 0.0
            for _ts, _summary in self._symbol_performance_cache.values():
                if _summary is not None:
                    total_trades += _summary.closed_trades
                    wins += _summary.wins
                    total_pnl += _summary.realized_pnl
            kill_switch_fired = self.settings.risk.kill_switch_file.exists()
            _write_daily_summary(
                self.settings.root_path,
                total_trades=total_trades,
                wins=wins,
                total_pnl_usd=total_pnl,
                avg_rr=0.0,
                max_single_loss_usd=0.0,
                kill_switch_triggered=kill_switch_fired,
            )
        except Exception as _exc:
            self.monitoring_service.logger.debug("memory_layer daily_summary failed: %s", _exc)

    def run_bars(self, bars: list[MarketBar]) -> BacktestSummary:
        history: list[MarketBar] = []
        approved_trades = 0
        decisions = 0
        self._prepare_run()

        try:
            for bar in bars:
                self._advance_broker(bar)
                history.append(bar)
                cycle = self._evaluate_cycle(history, bar)
                if cycle is None:
                    continue

                decisions += 1
                _report, executed = self._process_cycle(cycle)
                if executed:
                    approved_trades += 1
            self._finalize_run(bars[-1] if bars else None)
            return self._build_summary(
                bars=bars,
                decisions=decisions,
                approved_trades=approved_trades,
            )
        finally:
            self.broker.shutdown()

    def _process_live_state(
        self,
        state: Any,
        *,
        approved_trades: int,
        decisions: int,
        processed_bars: list[MarketBar],
    ) -> tuple[int, int, MarketBar | None]:
        del approved_trades, decisions, processed_bars
        self._refresh_live_control_flags(state, reason="legacy_live_state_path_unused")
        return 0, 0, None

    def _process_selected_live_opportunity(
        self,
        *,
        bridge: MT5ExecutionBridge,
        state: Any,
        approved_trades: int,
        decisions: int,
        processed_bars: list[MarketBar],
    ) -> tuple[int, int, MarketBar | None]:
        bars = bridge.state_to_market_bars(state)
        if len(bars) < self.minimum_history:
            self._refresh_live_control_flags(state, reason="focus_without_history")
            return approved_trades, decisions, None
        bar = bars[-1]
        watermark = self.execution_service.router.reconciliation.get_bar_watermark(
            bar.symbol,
            bar.timeframe,
        )
        last_processed_timestamp = watermark[0] if watermark is not None else None
        if last_processed_timestamp is not None and bar.timestamp <= last_processed_timestamp:
            self._refresh_live_control_flags(state, reason="dedupe_skip")
            return approved_trades, decisions, None
        cycle = self._evaluate_cycle(
            list(bars),
            bar,
            trace_id=self._build_live_trace_id(bar),
            state=state,
            include_runtime_context=True,
            record_market_bar=True,
        )
        if cycle is None:
            self._refresh_live_control_flags(state, reason="focus_cycle_unavailable")
            return approved_trades, decisions, None
        decisions += 1
        _report, executed = self._process_cycle(cycle)
        if executed:
            approved_trades += 1
        processed_bars.append(bar)
        self.execution_service.router.reconciliation.set_bar_watermark(
            symbol=bar.symbol,
            timeframe=bar.timeframe,
            timestamp=bar.timestamp,
            state_message_id=getattr(state, "message_id", None),
            trace_id=cycle.trace_id,
            decision_id=cycle.risk_decision.decision_id,
        )
        return approved_trades, decisions, bar

    def run_live_service(
        self,
        *,
        max_idle_cycles: int | None = None,
        max_state_messages: int | None = None,
    ) -> BacktestSummary:
        if not hasattr(self.broker, "iter_new_state_messages"):
            raise RuntimeError("Live mode requires a broker that exposes iter_new_state_messages().")

        bridge = cast(MT5ExecutionBridge, self.broker)
        approved_trades = 0
        decisions = 0
        idle_cycles = 0
        state_messages_processed = 0
        processed_bars: list[MarketBar] = []
        last_bar: MarketBar | None = None
        self._prepare_run()

        try:
            while True:
                states = bridge.iter_new_state_messages()
                if not states:
                    idle_cycles += 1
                    if max_idle_cycles is not None and idle_cycles >= max_idle_cycles:
                        break
                    time.sleep(max(float(self.settings.app.loop_interval_seconds), 0.1))
                    continue

                idle_cycles = 0
                for state in states:
                    self._observe_codex_auth_state(reference_time=getattr(state, "timestamp", None))
                reference_time = max(
                    (
                        ensure_utc(getattr(state, "timestamp"))
                        for state in states
                        if getattr(state, "timestamp", None) is not None
                    ),
                    default=utc_now(),
                )
                # Use coordinator wall-clock for day tracking: MT5 server timestamps
                # may be hours ahead of coordinator UTC, causing spurious day-resets.
                daily_pnl_status = self.monitoring_service.current_daily_pnl_status(reference_time=utc_now())
                effective_universe = self._effective_market_universe(daily_pnl_status=daily_pnl_status)
                latest_states_by_symbol = self._latest_states_snapshot(
                    bridge=bridge,
                    states=states,
                    effective_universe=effective_universe,
                )
                selection, rankings, configured_universe, active_watchlist, disabled_symbols_today = (
                    self._rank_live_opportunities(
                        latest_states_by_symbol=latest_states_by_symbol,
                        daily_pnl_status=daily_pnl_status,
                        reference_time=reference_time,
                    )
                )
                previous_rotation_state = self._current_rotation_state()
                self._persist_opportunity_snapshot(
                    generated_at=reference_time,
                    configured_universe=configured_universe,
                    active_watchlist=active_watchlist,
                    disabled_symbols_today=disabled_symbols_today,
                    selection=selection,
                    rankings=rankings,
                    current_context_summary=(
                        rankings[0].operator_summary if rankings else "sin datos frescos en el universo activo"
                    ),
                    current_execution_summary=(
                        rankings[0].operator_action if rankings else "espera nuevos estados del bridge"
                    ),
                    previous_state=previous_rotation_state,
                )
                selected_state = (
                    None
                    if selection.primary_focus_symbol is None
                    else latest_states_by_symbol.get(selection.primary_focus_symbol)
                )
                if selection.changed:
                    self.monitoring_service.record_market_focus_change(
                        selection=selection.to_dict(),
                        rankings=[item.to_dict() for item in rankings[:3]],
                        occurred_at=reference_time,
                    )
                if selected_state is None:
                    if latest_states_by_symbol:
                        freshest_state = max(
                            latest_states_by_symbol.values(),
                            key=lambda item: ensure_utc(item.timestamp),
                        )
                        self._refresh_live_control_flags(freshest_state, reason="no_focus_symbol")
                else:
                    approved_trades, decisions, processed_bar = self._process_selected_live_opportunity(
                        bridge=bridge,
                        state=selected_state,
                        approved_trades=approved_trades,
                        decisions=decisions,
                        processed_bars=processed_bars,
                    )
                    if processed_bar is not None:
                        last_bar = processed_bar
                        # --- Trailing stop: advance each tracked position ---
                        for _upd in self._trailing_stop_manager.process_tick(
                            current_price=processed_bar.close,
                            symbol=processed_bar.symbol,
                        ):
                            self.monitoring_service.logger.info(
                                "trailing_stop: MODIFY ticket=%s symbol=%s new_sl=%.5f",
                                _upd["ticket"], _upd["symbol"], _upd["new_sl"],
                            )
                self._record_live_closed_trades(symbols=configured_universe)
                state_messages_processed += len(states)
                if max_state_messages is not None and state_messages_processed >= max_state_messages:
                    self._finalize_run(last_bar)
                    return self._build_summary(
                        bars=processed_bars,
                        decisions=decisions,
                        approved_trades=approved_trades,
                    )

            self._finalize_run(last_bar)
            return self._build_summary(
                bars=processed_bars,
                decisions=decisions,
                approved_trades=approved_trades,
            )
        finally:
            self.broker.shutdown()


def build_coordinator(
    settings: AppSettings,
    *,
    broker_override: Broker | None = None,
    news_provider_override: StaticNewsProvider | CollectorNewsProvider | None = None,
    codex_adapter_override: CodexMaintenanceAdapter | None = None,
    failover_controller_override: LLMFailoverController | None = None,
    codex_slot_controller_override: CodexSlotFailoverController | None = None,
) -> TradingCoordinator:
    """Build a fully wired coordinator for a given runtime mode."""

    logger = configure_logging(settings.monitoring)
    audit_store = SQLiteAuditStore(settings.monitoring.audit_db_path)
    reconciliation = BridgeReconciliationStore(settings.monitoring.audit_db_path)
    bridge = MT5FileBridge(settings.execution.bridge_inbound_dir, settings.execution.bridge_outbound_dir)
    audit_logger = AuditLogger(settings.monitoring.logs_dir / "audit_events.jsonl")
    alert_manager = AlertManager(
        settings.monitoring.logs_dir / "alerts.jsonl",
        audit_logger=audit_logger,
    )
    performance_tracker = PerformanceTracker()
    health_checker = HealthChecker()
    dashboard_builder = DashboardBuilder()
    news_audit_logger = NewsAuditLogger(settings.monitoring.logs_dir / "news_gate_audit.jsonl")
    daily_pnl_manager = DailyPnLManager.from_settings(settings)
    telegram_runtime_root = resolve_telegram_runtime_root(
        root_path=settings.root_path,
        logs_dir=settings.monitoring.logs_dir,
    )
    telegram_runtime_mode_state_path = None
    control_config_path = default_local_control_config_path(settings.root_path)
    if control_config_path.exists():
        try:
            telegram_runtime_mode_state_path = load_local_command_center_config(
                control_config_path,
                root_path=settings.root_path,
            ).runtime_mode_state_file
        except Exception:
            telegram_runtime_mode_state_path = None
    telegram_notifier = TelegramNotifier(
        TelegramNotificationConfig(
            enabled=settings.integrations.telegram_enabled,
            bot_token=settings.integrations.telegram_bot_token,
            chat_id=settings.integrations.telegram_chat_id,
            heartbeat_interval_seconds=settings.integrations.telegram_heartbeat_interval_seconds,
            notification_mode=settings.integrations.telegram_notification_mode,
            max_messages_per_hour_per_chat=settings.integrations.telegram_max_messages_per_hour_per_chat,
            failover_cooldown_seconds=settings.integrations.telegram_failover_cooldown_seconds,
            blocked_trade_cooldown_seconds=settings.integrations.telegram_blocked_trade_cooldown_seconds,
            summary_cooldown_seconds=settings.integrations.telegram_summary_cooldown_seconds,
            live_summary_cooldown_seconds=settings.integrations.telegram_live_summary_cooldown_seconds,
            demo_summary_cooldown_seconds=settings.integrations.telegram_demo_summary_cooldown_seconds,
            paper_summary_cooldown_seconds=settings.integrations.telegram_paper_summary_cooldown_seconds,
            reconciliation_cooldown_seconds=settings.integrations.telegram_reconciliation_cooldown_seconds,
            panel_refresh_cooldown_seconds=settings.integrations.telegram_panel_refresh_cooldown_seconds,
            governor_state_path=settings.monitoring.logs_dir / "telegram_notification_state.json",
            runtime_mode=settings.app.mode.value,
            runtime_mode_state_path=telegram_runtime_mode_state_path,
            single_runtime_publisher=settings.integrations.telegram_single_runtime_publisher,
            publisher_lease_seconds=settings.integrations.telegram_publisher_lease_seconds,
            publisher_lease_path=default_telegram_publisher_lease_path(telegram_runtime_root),
            event_max_age_seconds=settings.integrations.telegram_event_max_age_seconds,
        ),
        logger=logger,
    )
    news_gate = NewsGate(
        settings.news,
        config_path=settings.root_path / "config" / "news.yaml",
        audit_logger=news_audit_logger,
    )
    configured_events = [
        NewsEvent(
            timestamp=event.timestamp,
            title=event.title,
            impact=event.impact_level,
            symbols=list(event.symbols),
        )
        for event in news_gate.config.calendar_events
    ]
    news_provider = news_provider_override or CollectorNewsProvider(
        news_gate.collector,
        lookback_minutes=news_gate.config.collector_lookback_minutes,
        per_source_limit=news_gate.config.collector_per_source_limit,
        events=configured_events,
    )
    feature_pipeline = FeaturePipeline(settings.strategy.fast_period, settings.strategy.slow_period)
    strategy = build_strategy(settings.strategy)
    session_filter = SessionFilter(settings.filters)
    monitoring_service = MonitoringService(
        audit_store,
        logger,
        audit_logger=audit_logger,
        alert_manager=alert_manager,
        performance_tracker=performance_tracker,
        health_checker=health_checker,
        dashboard_builder=dashboard_builder,
        max_spread_points=float(settings.filters.max_spread_points),
        max_spread_points_by_symbol=settings.risk.max_spread_points_by_symbol,
        max_daily_loss_pct=float(settings.risk.max_daily_loss_pct),
        dashboard_dir=settings.monitoring.logs_dir / "dashboards",
        news_audit_logger=news_audit_logger,
        telegram_notifier=telegram_notifier,
        daily_pnl_manager=daily_pnl_manager,
        runtime_mode=settings.app.mode.value,
    )

    if broker_override is not None:
        broker = broker_override
    elif settings.app.mode == RuntimeMode.LIVE:
        broker = MT5ExecutionBridge(
            inbound_dir=settings.execution.bridge_inbound_dir,
            outbound_dir=settings.execution.bridge_outbound_dir,
            reconciliation=reconciliation,
            mt5_path=settings.broker.mt5_path,
            contract_size_by_symbol=settings.risk.contract_size_by_symbol,
            logger=logger,
        )
    else:
        broker = PaperBroker()

    execution_service = ExecutionService(
        broker=broker,
        broker_settings=settings.broker,
        execution_settings=settings.execution,
        audit_store=audit_store,
        bridge=bridge,
        reconciliation=reconciliation,
        logger=logger,
        audit_logger=audit_logger,
        performance_tracker=performance_tracker,
        alert_manager=alert_manager,
    )

    codex_adapter = codex_adapter_override
    codex_auth_monitor: CodexAuthMonitor | None = None
    failover_controller = failover_controller_override
    codex_slot_controller = codex_slot_controller_override
    if settings.app.mode == RuntimeMode.LIVE and settings.integrations.codex_maintenance_enabled:
        if codex_adapter is None:
            codex_adapter = CodexMaintenanceAdapter(
                interaction_log_path=settings.monitoring.logs_dir / "codex_interactions.jsonl",
            )
        codex_auth_monitor = CodexAuthMonitor(
            state_path=settings.monitoring.logs_dir / "codex_auth_state.json",
            interaction_log_path=settings.monitoring.logs_dir / "codex_interactions.jsonl",
        )
        if failover_controller is None:
            failover_policy = load_failover_policy(
                settings.integrations.failover_policy_file,
                root_path=settings.root_path,
            )
            failover_controller = LLMFailoverController(
                failover_policy,
                logger=logger,
            )
        if codex_slot_controller is None:
            codex_slot_policy = load_codex_slot_policy(
                settings.integrations.failover_policy_file,
                root_path=settings.root_path,
            )
            codex_slot_controller = CodexSlotFailoverController(
                codex_slot_policy,
                logger=logger,
            )

    if settings.integrations.codex_maintenance_enabled:
        prompt = CodexMaintenanceAdapter().build_prompt(
            ["Startup completed.", f"Runtime mode: {settings.app.mode.value}."]
        )
        logger.info("Codex maintenance adapter ready: %s", prompt.splitlines()[0])

    if settings.integrations.local_control_enabled:
        control_plane_status = probe_local_control_plane(
            default_local_control_config_path(settings.root_path),
            root_path=settings.root_path,
            enabled=settings.integrations.local_control_enabled,
        )
        audit_logger.record(
            event_type="local_control_plane",
            trace_id="local-control-plane",
            correlation_id="local-control-plane",
            payload=control_plane_status.to_dict(),
            severity=AuditSeverity.INFO if control_plane_status.available else AuditSeverity.WARNING,
            summary="Local control-plane availability evaluated during startup.",
        )
        if control_plane_status.available:
            logger.info("Local command center available for workspace=%s", control_plane_status.workspace)
        else:
            logger.warning(
                "Local control plane unavailable; degraded mode %s active with reasons=%s",
                control_plane_status.degraded_mode,
                list(control_plane_status.reason_codes),
            )
        logger.info(
            "Local control-plane status recorded with repo_root=%s",
            control_plane_status.repo_root,
        )

    return TradingCoordinator(
        settings=settings,
        broker=broker,
        audit_store=audit_store,
        execution_service=execution_service,
        feature_pipeline=feature_pipeline,
        strategy=strategy,
        session_filter=session_filter,
        news_gate=news_gate,
        news_provider=news_provider,
        monitoring_service=monitoring_service,
        codex_adapter=codex_adapter,
        codex_auth_monitor=codex_auth_monitor,
        failover_controller=failover_controller,
        codex_slot_controller=codex_slot_controller,
    )


def _run_mode(settings: AppSettings, bars: int) -> BacktestSummary:
    coordinator = build_coordinator(settings)
    if settings.app.mode == RuntimeMode.LIVE:
        return coordinator.run_live_service()
    else:
        feed = SyntheticMarketDataFeed(
            symbol=settings.broker.symbol,
            timeframe=settings.broker.timeframe,
            seed=settings.app.demo_seed,
        )
        series = feed.generate(max(bars, coordinator.minimum_history + 5))

    if settings.app.mode == RuntimeMode.BACKTEST:
        return BacktestEngine(coordinator).run(series)
    return coordinator.run_bars(series)


def main() -> int:
    """Console entry point used by scripts and local runs."""

    parser = argparse.ArgumentParser(description="XM MT5 trading bot starter.")
    parser.add_argument("--mode", default="demo", choices=[mode.value for mode in RuntimeMode])
    parser.add_argument("--config-dir", default="config")
    parser.add_argument("--env-file", default=None)
    parser.add_argument("--bars", type=int, default=150)
    parser.add_argument("--self-check-only", action="store_true")
    parser.add_argument("--skip-self-check", action="store_true")
    args = parser.parse_args()

    settings = load_settings(mode=args.mode, config_dir=args.config_dir, env_file=args.env_file)
    if not args.skip_self_check:
        self_check = run_startup_self_check(
            settings,
            news_config_path=settings.root_path / "config" / "news.yaml",
            failover_policy_path=settings.integrations.failover_policy_file,
        )
        if self_check.has_errors or args.self_check_only:
            print(self_check.to_text())
        if self_check.has_errors:
            return 2
        if args.self_check_only:
            return 0
    summary = _run_mode(settings=settings, bars=args.bars)
    print(
        {
            "mode": settings.app.mode.value,
            "generated_at": utc_now().isoformat(),
            "total_bars": summary.total_bars,
            "decisions": summary.decisions,
            "approved_trades": summary.approved_trades,
            "closed_trades": summary.closed_trades,
            "final_equity": round(summary.final_equity, 2),
            "realized_pnl": round(summary.realized_pnl, 2),
        }
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["TradingCoordinator", "build_coordinator", "main"]
