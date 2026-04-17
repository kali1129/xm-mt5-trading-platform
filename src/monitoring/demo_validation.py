"""Operational validation helpers for supervised XM demo runs."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
import json
from pathlib import Path
from typing import Any

from common.clock import ensure_utc, utc_now
from decision.decision_contract import ExecutionResultMessage, StateMessage
from execution.reconciliation import BridgeReconciliationStore
from settings.models import AppSettings
from settings.startup_self_check import StartupSelfCheckResult, run_startup_self_check


def _file_age_seconds(path: Path, *, as_of: datetime) -> float:
    modified_at = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
    return max(0.0, (as_of - modified_at).total_seconds())


def _latest_matching_file(directory: Path, pattern: str) -> Path | None:
    candidates = [path for path in directory.glob(pattern) if path.is_file()]
    if not candidates:
        return None
    return max(candidates, key=lambda path: path.stat().st_mtime)


def _count_audit_events(audit_path: Path, *, trace_id: str) -> Counter[str]:
    counts: Counter[str] = Counter()
    if not audit_path.exists():
        return counts
    for raw_line in audit_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if str(payload.get("trace_id")) != trace_id:
            continue
        event_type = str(payload.get("event_type", "unknown"))
        counts[event_type] += 1
    return counts


def _load_latest_jsonl_record(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    for raw_line in reversed(path.read_text(encoding="utf-8").splitlines()):
        line = raw_line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            return payload
    return None


def _load_latest_jsonl_record_by_event_type(path: Path, *, event_type: str) -> dict[str, Any] | None:
    if not path.exists():
        return None
    for raw_line in reversed(path.read_text(encoding="utf-8").splitlines()):
        line = raw_line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict) and str(payload.get("event_type")) == event_type:
            return payload
    return None


def _load_latest_state(outbound_dir: Path, *, as_of: datetime) -> tuple[StateMessage, Path, float] | None:
    path = _latest_matching_file(outbound_dir, "state_*.json")
    if path is None:
        return None
    state = StateMessage.from_json(path.read_text(encoding="utf-8"))
    return state, path, _file_age_seconds(path, as_of=as_of)


def _load_latest_result(
    outbound_dir: Path,
    *,
    as_of: datetime,
) -> tuple[ExecutionResultMessage, Path, float] | None:
    path = _latest_matching_file(outbound_dir, "execution_*.json")
    if path is None:
        return None
    result = ExecutionResultMessage.from_json(path.read_text(encoding="utf-8"))
    return result, path, _file_age_seconds(path, as_of=as_of)


@dataclass(frozen=True, slots=True)
class DemoValidationItem:
    """One supervised-demo validation finding."""

    name: str
    ok: bool
    severity: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "ok": self.ok,
            "severity": self.severity,
            "message": self.message,
            "details": dict(self.details),
        }


@dataclass(frozen=True, slots=True)
class DemoValidationBaseline:
    """Captured state used to confirm restart dedupe behavior."""

    captured_at: datetime
    symbol: str
    timeframe: str
    latest_bar_timestamp: datetime | None
    watermark_timestamp: datetime | None
    watermark_trace_id: str | None
    watermark_decision_id: str | None
    state_message_id: str | None
    signal_count: int
    risk_decision_count: int
    execution_attempt_count: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "captured_at", ensure_utc(self.captured_at))
        if self.latest_bar_timestamp is not None:
            object.__setattr__(self, "latest_bar_timestamp", ensure_utc(self.latest_bar_timestamp))
        if self.watermark_timestamp is not None:
            object.__setattr__(self, "watermark_timestamp", ensure_utc(self.watermark_timestamp))

    def to_dict(self) -> dict[str, Any]:
        return {
            "captured_at": self.captured_at.isoformat(),
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "latest_bar_timestamp": (
                self.latest_bar_timestamp.isoformat() if self.latest_bar_timestamp is not None else None
            ),
            "watermark_timestamp": (
                self.watermark_timestamp.isoformat() if self.watermark_timestamp is not None else None
            ),
            "watermark_trace_id": self.watermark_trace_id,
            "watermark_decision_id": self.watermark_decision_id,
            "state_message_id": self.state_message_id,
            "signal_count": self.signal_count,
            "risk_decision_count": self.risk_decision_count,
            "execution_attempt_count": self.execution_attempt_count,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "DemoValidationBaseline":
        latest_bar_timestamp = payload.get("latest_bar_timestamp")
        watermark_timestamp = payload.get("watermark_timestamp")
        return cls(
            captured_at=datetime.fromisoformat(str(payload["captured_at"]).replace("Z", "+00:00")),
            symbol=str(payload["symbol"]),
            timeframe=str(payload["timeframe"]),
            latest_bar_timestamp=(
                datetime.fromisoformat(str(latest_bar_timestamp).replace("Z", "+00:00"))
                if latest_bar_timestamp
                else None
            ),
            watermark_timestamp=(
                datetime.fromisoformat(str(watermark_timestamp).replace("Z", "+00:00"))
                if watermark_timestamp
                else None
            ),
            watermark_trace_id=str(payload["watermark_trace_id"]) if payload.get("watermark_trace_id") else None,
            watermark_decision_id=(
                str(payload["watermark_decision_id"]) if payload.get("watermark_decision_id") else None
            ),
            state_message_id=str(payload["state_message_id"]) if payload.get("state_message_id") else None,
            signal_count=int(payload.get("signal_count", 0)),
            risk_decision_count=int(payload.get("risk_decision_count", 0)),
            execution_attempt_count=int(payload.get("execution_attempt_count", 0)),
        )

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2, sort_keys=True), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> "DemoValidationBaseline":
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Baseline file must contain a JSON object.")
        return cls.from_dict(payload)


@dataclass(slots=True)
class DemoValidationReport:
    """Structured supervised-demo readiness report."""

    mode: str
    symbol: str
    timeframe: str
    checked_at: datetime = field(default_factory=utc_now)
    items: list[DemoValidationItem] = field(default_factory=list)

    @property
    def has_errors(self) -> bool:
        return any(item.severity == "ERROR" and not item.ok for item in self.items)

    @property
    def has_warnings(self) -> bool:
        return any(item.severity == "WARNING" and not item.ok for item in self.items)

    def add_item(
        self,
        *,
        name: str,
        ok: bool,
        severity: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.items.append(
            DemoValidationItem(
                name=name,
                ok=ok,
                severity=severity,
                message=message,
                details=dict(details or {}),
            )
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "checked_at": self.checked_at.isoformat(),
            "has_errors": self.has_errors,
            "has_warnings": self.has_warnings,
            "items": [item.to_dict() for item in self.items],
        }

    def to_text(self) -> str:
        lines = [
            f"Supervised demo validation for mode={self.mode} symbol={self.symbol} timeframe={self.timeframe}",
            f"Checked at: {self.checked_at.isoformat()}",
            f"Errors: {sum(1 for item in self.items if item.severity == 'ERROR' and not item.ok)}",
            f"Warnings: {sum(1 for item in self.items if item.severity == 'WARNING' and not item.ok)}",
            "Checks:",
        ]
        for item in self.items:
            prefix = "PASS" if item.ok else item.severity
            lines.append(f"- {prefix} {item.name}: {item.message}")
        return "\n".join(lines)


def capture_demo_validation_baseline(
    settings: AppSettings,
    *,
    startup_check: StartupSelfCheckResult | None = None,
) -> DemoValidationBaseline:
    """Capture current watermark and audit counters for restart-dedupe verification."""

    del startup_check
    outbound_dir = settings.execution.bridge_outbound_dir
    audit_path = settings.monitoring.logs_dir / "audit_events.jsonl"
    state_snapshot = _load_latest_state(outbound_dir, as_of=utc_now())
    latest_state = state_snapshot[0] if state_snapshot is not None else None

    store = BridgeReconciliationStore(settings.monitoring.audit_db_path)
    try:
        watermark = store.get_bar_watermark(settings.broker.symbol, settings.broker.timeframe)
        watermark_timestamp = watermark[0] if watermark is not None else None
        metadata = dict(watermark[1]) if watermark is not None else {}
        trace_id = str(metadata.get("trace_id")) if metadata.get("trace_id") else None
        decision_id = str(metadata.get("decision_id")) if metadata.get("decision_id") else None
        audit_counts = _count_audit_events(audit_path, trace_id=trace_id) if trace_id else Counter()
        execution_attempt_count = store.count_execution_attempts(decision_id) if decision_id else 0
    finally:
        store.close()

    latest_bar_timestamp = None
    state_message_id = None
    if latest_state is not None and latest_state.recent_bars:
        latest_bar_timestamp = latest_state.recent_bars[-1].timestamp
        state_message_id = latest_state.message_id

    return DemoValidationBaseline(
        captured_at=utc_now(),
        symbol=settings.broker.symbol,
        timeframe=settings.broker.timeframe,
        latest_bar_timestamp=latest_bar_timestamp,
        watermark_timestamp=watermark_timestamp,
        watermark_trace_id=trace_id,
        watermark_decision_id=decision_id,
        state_message_id=state_message_id,
        signal_count=int(audit_counts.get("signal", 0)),
        risk_decision_count=int(audit_counts.get("risk_decision", 0)),
        execution_attempt_count=execution_attempt_count,
    )


def validate_supervised_demo(
    settings: AppSettings,
    *,
    startup_check: StartupSelfCheckResult | None = None,
    freshness_seconds: int = 90,
    baseline: DemoValidationBaseline | None = None,
) -> DemoValidationReport:
    """Validate live supervised-demo readiness and runtime safety artifacts."""

    report = DemoValidationReport(
        mode=settings.app.mode.value,
        symbol=settings.broker.symbol,
        timeframe=settings.broker.timeframe,
    )
    current_time = report.checked_at
    effective_startup_check = startup_check or run_startup_self_check(
        settings,
        news_config_path=settings.root_path / "config" / "news.yaml",
        failover_policy_path=settings.integrations.failover_policy_file,
        write_audit=False,
    )
    report.add_item(
        name="startup_self_check",
        ok=not effective_startup_check.has_errors,
        severity="ERROR" if effective_startup_check.has_errors else "INFO",
        message=(
            "Startup self-check passed."
            if not effective_startup_check.has_errors
            else "Startup self-check reported blocking errors."
        ),
        details=effective_startup_check.to_dict(),
    )
    mt5_item = next(
        (item for item in effective_startup_check.items if item.name == "mt5_connectivity"),
        None,
    )
    if mt5_item is not None:
        report.add_item(
            name="mt5_connectivity",
            ok=mt5_item.ok,
            severity=mt5_item.severity,
            message=mt5_item.message,
            details=dict(mt5_item.details),
        )
    for item_name in (
        "mt5_login_mode",
        "telegram_control",
        "codex_availability",
        "news_collector_status",
        "failover_mode",
        "reconciliation_health",
        "duplicate_runtime_processes",
        "local_control_health",
    ):
        startup_item = next((item for item in effective_startup_check.items if item.name == item_name), None)
        if startup_item is None:
            continue
        report.add_item(
            name=item_name,
            ok=startup_item.ok,
            severity=startup_item.severity,
            message=startup_item.message,
            details=dict(startup_item.details),
        )

    state_snapshot = _load_latest_state(settings.execution.bridge_outbound_dir, as_of=current_time)
    latest_state: StateMessage | None = None
    latest_bar_timestamp: datetime | None = None
    state_is_fresh = False
    if state_snapshot is None:
        report.add_item(
            name="bridge_outbound_state",
            ok=False,
            severity="ERROR",
            message="No state_*.json files were found. The EA is not emitting market/account state.",
            details={"path": str(settings.execution.bridge_outbound_dir)},
        )
    else:
        latest_state, state_path, state_age = state_snapshot
        latest_bar_timestamp = latest_state.recent_bars[-1].timestamp if latest_state.recent_bars else None
        state_is_fresh = state_age <= float(freshness_seconds) and not latest_state.is_stale(freshness_seconds)
        report.add_item(
            name="bridge_outbound_state",
            ok=state_is_fresh,
            severity="INFO" if state_is_fresh else "ERROR",
            message=(
                f"Latest state file is fresh ({state_age:.1f}s old) for {latest_state.symbol}/{latest_state.timeframe}."
                if state_is_fresh
                else f"Latest state file is stale or expired ({state_age:.1f}s old)."
            ),
            details={
                "path": str(state_path),
                "age_seconds": round(state_age, 3),
                "message_id": latest_state.message_id,
                "state_timestamp": latest_state.timestamp.isoformat(),
                "latest_bar_timestamp": (
                    latest_bar_timestamp.isoformat() if latest_bar_timestamp is not None else None
                ),
                "quote_age_seconds": latest_state.terminal_status.quote_age_seconds,
            },
        )

    control_flags_path = settings.execution.bridge_inbound_dir / "control_flags.txt"
    if not control_flags_path.exists():
        report.add_item(
            name="bridge_inbound_activity",
            ok=False,
            severity="ERROR",
            message="Control flags file is missing; the Python service does not appear to be writing inbound state.",
            details={"path": str(control_flags_path)},
        )
    else:
        control_age = _file_age_seconds(control_flags_path, as_of=current_time)
        control_is_fresh = control_age <= float(freshness_seconds)
        stale_due_to_dedupe = not control_is_fresh and state_is_fresh
        report.add_item(
            name="bridge_inbound_activity",
            ok=control_is_fresh or stale_due_to_dedupe,
            severity=(
                "INFO"
                if control_is_fresh
                else "WARNING"
                if stale_due_to_dedupe
                else "ERROR"
            ),
            message=(
                f"Control flags file is fresh ({control_age:.1f}s old)."
                if control_is_fresh
                else (
                    f"Control flags file is older ({control_age:.1f}s old), but outbound bridge state is fresh. "
                    "This can happen on a no-op or dedupe-skip cycle."
                )
                if stale_due_to_dedupe
                else f"Control flags file is stale ({control_age:.1f}s old)."
            ),
            details={
                "path": str(control_flags_path),
                "age_seconds": round(control_age, 3),
                "outbound_state_fresh": state_is_fresh,
            },
        )

    terminal_status_path = settings.execution.bridge_outbound_dir / "terminal_status.txt"
    if terminal_status_path.exists():
        terminal_age = _file_age_seconds(terminal_status_path, as_of=current_time)
        report.add_item(
            name="ea_terminal_status",
            ok=terminal_age <= float(freshness_seconds),
            severity="INFO" if terminal_age <= float(freshness_seconds) else "WARNING",
            message=(
                f"EA terminal status file is fresh ({terminal_age:.1f}s old)."
                if terminal_age <= float(freshness_seconds)
                else f"EA terminal status file is stale ({terminal_age:.1f}s old)."
            ),
            details={"path": str(terminal_status_path), "age_seconds": round(terminal_age, 3)},
        )

    latest_result_snapshot = _load_latest_result(settings.execution.bridge_outbound_dir, as_of=current_time)
    if latest_result_snapshot is not None:
        latest_result, result_path, result_age = latest_result_snapshot
        report.add_item(
            name="bridge_execution_result",
            ok=result_age <= float(freshness_seconds),
            severity="INFO" if result_age <= float(freshness_seconds) else "WARNING",
            message=(
                f"Latest execution result is fresh ({result_age:.1f}s old)."
                if result_age <= float(freshness_seconds)
                else f"Latest execution result is stale ({result_age:.1f}s old)."
            ),
            details={
                "path": str(result_path),
                "age_seconds": round(result_age, 3),
                "decision_id": latest_result.decision_id,
                "status": latest_result.status.value,
            },
        )

    audit_path = settings.monitoring.logs_dir / "audit_events.jsonl"
    latest_failover_event = _load_latest_jsonl_record_by_event_type(audit_path, event_type="failover_event")
    if latest_failover_event is not None:
        failover_payload = latest_failover_event.get("payload", {})
        report.add_item(
            name="failover_visibility",
            ok=True,
            severity="INFO",
            message="Latest failover event is visible in audit logs.",
            details={
                "mode": failover_payload.get("mode"),
                "reason_code": failover_payload.get("reason_code"),
                "reason_codes": failover_payload.get("reason_codes"),
                "operator_summary": failover_payload.get("operator_summary"),
            },
        )
    else:
        report.add_item(
            name="failover_visibility",
            ok=True,
            severity="INFO",
            message="No failover event is active in the latest audit snapshot.",
            details={},
        )

    latest_news_gate_record = _load_latest_jsonl_record(settings.monitoring.logs_dir / "news_gate_audit.jsonl")
    if latest_news_gate_record is None:
        report.add_item(
            name="latest_analysis_chain",
            ok=False,
            severity="WARNING",
            message="No news gate audit records were found yet; bounded analysis is not visible yet.",
            details={},
        )
    else:
        decision = latest_news_gate_record.get("decision", {})
        analysis_chain = latest_news_gate_record.get("analysis_chain")
        news_collector_status = next(
            (item for item in effective_startup_check.items if item.name == "news_collector_status"),
            None,
        )
        source_state_counts = (
            dict(news_collector_status.details.get("source_state_counts", {}))
            if news_collector_status is not None
            else {}
        )
        if not isinstance(analysis_chain, dict) and isinstance(decision, dict):
            candidate = decision.get("analysis_chain")
            analysis_chain = candidate if isinstance(candidate, dict) else None
        if isinstance(analysis_chain, dict):
            report.add_item(
                name="latest_analysis_chain",
                ok=True,
                severity="INFO",
                message="Latest bounded analysis chain result is visible.",
                details={
                    "decision_gate": analysis_chain.get("decision_gate"),
                    "impact_level": analysis_chain.get("impact_level"),
                    "summary": analysis_chain.get("summary"),
                    "executed_profiles": analysis_chain.get("executed_profiles"),
                    "completed_profiles": analysis_chain.get("completed_profiles"),
                    "timed_out_profiles": analysis_chain.get("timed_out_profiles"),
                    "fallback_profiles": analysis_chain.get("fallback_profiles"),
                    "timing_window": analysis_chain.get("timing_window"),
                    "decision_timestamp": decision.get("timestamp") if isinstance(decision, dict) else None,
                },
            )
        else:
            detail_message = "Latest news gate audit record does not include an analysis-chain result yet."
            if isinstance(decision, dict):
                reasons = decision.get("reasons")
                if isinstance(reasons, list) and "MISSING_CONTEXT_TIMESTAMP" in [str(item) for item in reasons]:
                    if source_state_counts.get("EMPTY_HEALTHY", 0) > 0:
                        detail_message = (
                            "Latest news gate decision skipped the analysis chain because the live context timestamp is missing even though configured sources are healthy but empty."
                        )
                    elif source_state_counts.get("SOURCE_NOT_POPULATED", 0) > 0:
                        detail_message = (
                            "Latest news gate decision skipped the analysis chain because configured local news sources are not populated yet."
                        )
                    elif source_state_counts.get("STALE_SOURCE", 0) > 0:
                        detail_message = (
                            "Latest news gate decision skipped the analysis chain because configured news sources are stale."
                        )
                    elif news_collector_status is not None and not news_collector_status.ok:
                        detail_message = (
                            "Latest news gate decision skipped the analysis chain because the news collector is degraded or unavailable."
                        )
                    else:
                        detail_message = (
                            "Latest news gate decision skipped the analysis chain because the live context timestamp was missing."
                        )
            report.add_item(
                name="latest_analysis_chain",
                ok=False,
                severity="WARNING",
                message=detail_message,
                details={
                    "decision": decision if isinstance(decision, dict) else {},
                    "source_state_counts": source_state_counts,
                },
            )

    store = BridgeReconciliationStore(settings.monitoring.audit_db_path)
    try:
        watermark = store.get_bar_watermark(settings.broker.symbol, settings.broker.timeframe)
        if watermark is None:
            report.add_item(
                name="runtime_watermark",
                ok=False,
                severity="WARNING",
                message="No persisted bar watermark exists yet for the configured symbol/timeframe.",
                details={"symbol": settings.broker.symbol, "timeframe": settings.broker.timeframe},
            )
        else:
            watermark_timestamp, metadata = watermark
            report.add_item(
                name="runtime_watermark",
                ok=True,
                severity="INFO",
                message="Persisted bar watermark is present.",
                details={
                    "watermark_timestamp": watermark_timestamp.isoformat(),
                    "metadata": metadata,
                    "latest_bar_timestamp": (
                        latest_bar_timestamp.isoformat() if latest_bar_timestamp is not None else None
                    ),
                },
            )

            decision_id = str(metadata.get("decision_id")) if metadata.get("decision_id") else None
            trace_id = str(metadata.get("trace_id")) if metadata.get("trace_id") else None
            if decision_id is not None and trace_id is not None:
                audit_counts = _count_audit_events(audit_path, trace_id=trace_id)
                bridge_decision = store.get_bridge_decision(decision_id)
                execution_outcome = store.get_execution_outcome(decision_id)
                reconciliation = store.get_latest_reconciliation_result(decision_id)
                continuity_ok = True
                if int(audit_counts.get("signal", 0)) <= 0 or int(audit_counts.get("risk_decision", 0)) <= 0:
                    continuity_ok = False
                if store.count_execution_attempts(decision_id) > 0 and bridge_decision is None:
                    continuity_ok = False
                report.add_item(
                    name="decision_id_continuity",
                    ok=continuity_ok,
                    severity="INFO" if continuity_ok else "ERROR",
                    message=(
                        "Decision trace is visible across audit and reconciliation artifacts."
                        if continuity_ok
                        else "Decision trace is incomplete across audit and reconciliation artifacts."
                    ),
                    details={
                        "decision_id": decision_id,
                        "trace_id": trace_id,
                        "audit_counts": dict(audit_counts),
                        "bridge_decision_present": bridge_decision is not None,
                        "execution_outcome_present": execution_outcome is not None,
                        "reconciliation_present": reconciliation is not None,
                        "reconciliation_status": reconciliation.get("status") if reconciliation else None,
                    },
                )

                if baseline is not None:
                    if baseline.latest_bar_timestamp is None or latest_bar_timestamp is None:
                        report.add_item(
                            name="restart_dedupe_check",
                            ok=False,
                            severity="WARNING",
                            message="Restart dedupe comparison is inconclusive because a latest bar timestamp is missing.",
                            details={"baseline": baseline.to_dict()},
                        )
                    elif latest_bar_timestamp != baseline.latest_bar_timestamp:
                        report.add_item(
                            name="restart_dedupe_check",
                            ok=False,
                            severity="WARNING",
                            message="A new bar arrived after baseline capture; restart dedupe comparison is inconclusive.",
                            details={
                                "baseline": baseline.to_dict(),
                                "current_latest_bar_timestamp": latest_bar_timestamp.isoformat(),
                            },
                        )
                    else:
                        current_signal_count = int(audit_counts.get("signal", 0))
                        current_risk_count = int(audit_counts.get("risk_decision", 0))
                        current_execution_attempts = store.count_execution_attempts(decision_id)
                        unchanged = (
                            watermark_timestamp == baseline.watermark_timestamp
                            and current_signal_count == baseline.signal_count
                            and current_risk_count == baseline.risk_decision_count
                            and current_execution_attempts == baseline.execution_attempt_count
                        )
                        report.add_item(
                            name="restart_dedupe_check",
                            ok=unchanged,
                            severity="INFO" if unchanged else "ERROR",
                            message=(
                                "Watermark and audit counters remained stable across restart; duplicate processing was not detected."
                                if unchanged
                                else "Watermark or audit counters changed without a new bar; duplicate processing may have occurred."
                            ),
                            details={
                                "baseline": baseline.to_dict(),
                                "current_watermark_timestamp": watermark_timestamp.isoformat(),
                                "current_signal_count": current_signal_count,
                                "current_risk_decision_count": current_risk_count,
                                "current_execution_attempt_count": current_execution_attempts,
                            },
                        )
    finally:
        store.close()

    return report
