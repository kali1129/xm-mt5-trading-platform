"""State persistence for local bounded analysis agents."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
import json
from pathlib import Path
from typing import Any, Callable

from common.clock import ensure_utc, utc_now

from analysis.agent_launch_registry import AgentLaunchRegistry
from analysis.profile_models import AnalysisChainResult, AnalysisGate, AnalysisProfileResult, AnalysisTimingWindow


class AgentProcessStatus(StrEnum):
    """Lifecycle state for one local analysis agent."""

    STARTING = "STARTING"
    RUNNING = "RUNNING"
    STOP_REQUESTED = "STOP_REQUESTED"
    STOPPED = "STOPPED"
    ERROR = "ERROR"
    STALE = "STALE"


@dataclass(frozen=True, slots=True)
class AgentStateRecord:
    """Persisted state snapshot for one local analysis agent."""

    agent_name: str
    profile_name: str
    pid: int | None
    status: AgentProcessStatus
    started_at: datetime
    updated_at: datetime
    last_correlation_id: str | None = None
    last_decision_gate: AnalysisGate | None = None
    last_reason_codes: tuple[str, ...] = ()
    last_summary: str = ""
    timing_window: AnalysisTimingWindow | None = None
    last_error: str | None = None
    cycle_count: int = 0
    last_result_at: datetime | None = None
    last_context_timestamp: datetime | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "started_at", ensure_utc(self.started_at))
        object.__setattr__(self, "updated_at", ensure_utc(self.updated_at))
        if self.last_result_at is not None:
            object.__setattr__(self, "last_result_at", ensure_utc(self.last_result_at))
        if self.last_context_timestamp is not None:
            object.__setattr__(self, "last_context_timestamp", ensure_utc(self.last_context_timestamp))

    def to_dict(self) -> dict[str, Any]:
        return {
            "agent_name": self.agent_name,
            "profile_name": self.profile_name,
            "pid": self.pid,
            "status": self.status.value,
            "started_at": self.started_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "last_correlation_id": self.last_correlation_id,
            "last_decision_gate": None if self.last_decision_gate is None else self.last_decision_gate.value,
            "last_reason_codes": list(self.last_reason_codes),
            "last_summary": self.last_summary,
            "timing_window": None if self.timing_window is None else self.timing_window.to_dict(),
            "last_error": self.last_error,
            "cycle_count": self.cycle_count,
            "last_result_at": None if self.last_result_at is None else self.last_result_at.isoformat(),
            "last_context_timestamp": (
                None if self.last_context_timestamp is None else self.last_context_timestamp.isoformat()
            ),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "AgentStateRecord":
        return cls(
            agent_name=str(payload["agent_name"]),
            profile_name=str(payload["profile_name"]),
            pid=int(payload["pid"]) if payload.get("pid") is not None else None,
            status=AgentProcessStatus(str(payload["status"])),
            started_at=datetime.fromisoformat(str(payload["started_at"]).replace("Z", "+00:00")),
            updated_at=datetime.fromisoformat(str(payload["updated_at"]).replace("Z", "+00:00")),
            last_correlation_id=(
                str(payload["last_correlation_id"]) if payload.get("last_correlation_id") is not None else None
            ),
            last_decision_gate=(
                AnalysisGate(str(payload["last_decision_gate"]))
                if payload.get("last_decision_gate") is not None
                else None
            ),
            last_reason_codes=tuple(str(item) for item in payload.get("last_reason_codes", [])),
            last_summary=str(payload.get("last_summary", "")),
            timing_window=AnalysisTimingWindow.from_dict(payload.get("timing_window")),
            last_error=str(payload["last_error"]) if payload.get("last_error") is not None else None,
            cycle_count=int(payload.get("cycle_count", 0)),
            last_result_at=(
                datetime.fromisoformat(str(payload["last_result_at"]).replace("Z", "+00:00"))
                if payload.get("last_result_at") is not None
                else None
            ),
            last_context_timestamp=(
                datetime.fromisoformat(str(payload["last_context_timestamp"]).replace("Z", "+00:00"))
                if payload.get("last_context_timestamp") is not None
                else None
            ),
        )


def _default_process_exists(_pid: int | None) -> bool:
    return False


class AgentStateStore:
    """Reads and writes local analysis-agent state and stop requests."""

    def __init__(
        self,
        state_dir: Path,
        control_dir: Path,
        *,
        process_exists_fn: Callable[[int | None], bool] | None = None,
    ) -> None:
        self.state_dir = state_dir
        self.control_dir = control_dir
        self.process_exists_fn = process_exists_fn or _default_process_exists
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.control_dir.mkdir(parents=True, exist_ok=True)

    def state_path(self, agent_name: str) -> Path:
        return self.state_dir / f"{agent_name}.json"

    def stop_flag_path(self, agent_name: str) -> Path:
        return self.control_dir / f"{agent_name}.stop"

    def write_state(self, record: AgentStateRecord) -> None:
        path = self.state_path(record.agent_name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record.to_dict(), indent=2, sort_keys=True), encoding="utf-8")

    def load_state(self, agent_name: str) -> AgentStateRecord | None:
        path = self.state_path(agent_name)
        if not path.exists():
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            return None
        return AgentStateRecord.from_dict(payload)

    def list_states(self) -> list[AgentStateRecord]:
        records: list[AgentStateRecord] = []
        for path in sorted(self.state_dir.glob("*.json")):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                records.append(AgentStateRecord.from_dict(payload))
        return records

    def request_stop(self, agent_name: str) -> Path:
        target = self.stop_flag_path(agent_name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(utc_now().isoformat(), encoding="utf-8")
        current = self.load_state(agent_name)
        if current is not None:
            self.write_state(
                AgentStateRecord(
                    agent_name=current.agent_name,
                    profile_name=current.profile_name,
                    pid=current.pid,
                    status=AgentProcessStatus.STOP_REQUESTED,
                    started_at=current.started_at,
                    updated_at=utc_now(),
                    last_correlation_id=current.last_correlation_id,
                    last_decision_gate=current.last_decision_gate,
                    last_reason_codes=current.last_reason_codes,
                    last_summary=current.last_summary,
                    timing_window=current.timing_window,
                    last_error=current.last_error,
                    cycle_count=current.cycle_count,
                    last_result_at=current.last_result_at,
                    last_context_timestamp=current.last_context_timestamp,
                )
            )
        return target

    def clear_stop_request(self, agent_name: str) -> None:
        path = self.stop_flag_path(agent_name)
        if path.exists():
            path.unlink()

    def is_stop_requested(self, agent_name: str) -> bool:
        return self.stop_flag_path(agent_name).exists()

    def summarize(
        self,
        registry: AgentLaunchRegistry,
        *,
        as_of: datetime | None = None,
        stale_after_seconds: int | None = None,
    ) -> dict[str, Any]:
        reference = ensure_utc(as_of or utc_now())
        stale_after = max(1, stale_after_seconds or registry.runtime.heartbeat_stale_after_seconds)
        states_by_name = {record.agent_name: record for record in self.list_states()}
        agents: list[dict[str, Any]] = []
        active_count = 0
        stale_count = 0
        stop_requested_count = 0
        for spec in registry.specs:
            record = states_by_name.get(spec.agent_name)
            active = False
            stale = False
            process_alive = False
            if record is not None:
                process_alive = self.process_exists_fn(record.pid)
                age_seconds = max(0.0, (reference - record.updated_at).total_seconds())
                stale = age_seconds > stale_after or (
                    record.status in {AgentProcessStatus.RUNNING, AgentProcessStatus.STARTING}
                    and record.pid is not None
                    and not process_alive
                )
                active = (
                    record.status in {AgentProcessStatus.RUNNING, AgentProcessStatus.STARTING}
                    and not stale
                )
            if active:
                active_count += 1
            if stale:
                stale_count += 1
            if record is not None and record.status == AgentProcessStatus.STOP_REQUESTED:
                stop_requested_count += 1
            agents.append(
                {
                    "agent_name": spec.agent_name,
                    "profile_name": spec.profile_name,
                    "display_name": spec.display_name,
                    "status": (
                        AgentProcessStatus.STALE.value
                        if stale
                        else (record.status.value if record is not None else AgentProcessStatus.STOPPED.value)
                    ),
                    "active": active,
                    "process_alive": process_alive,
                    "pid": None if record is None else record.pid,
                    "updated_at": None if record is None else record.updated_at.isoformat(),
                    "last_decision_gate": (
                        None
                        if record is None or record.last_decision_gate is None
                        else record.last_decision_gate.value
                    ),
                    "last_reason_codes": [] if record is None else list(record.last_reason_codes),
                    "last_summary": "" if record is None else record.last_summary,
                    "timing_window": (
                        None
                        if record is None or record.timing_window is None
                        else record.timing_window.to_dict()
                    ),
                    "last_error": None if record is None else record.last_error,
                }
            )
        return {
            "generated_at": reference.isoformat(),
            "active_count": active_count,
            "stale_count": stale_count,
            "stop_requested_count": stop_requested_count,
            "total_agents": len(registry.specs),
            "agents": agents,
        }

    @staticmethod
    def record_from_profile_result(
        *,
        agent_name: str,
        profile_name: str,
        pid: int | None,
        started_at: datetime,
        updated_at: datetime,
        correlation_id: str,
        result: AnalysisProfileResult,
        cycle_count: int,
        context_timestamp: datetime | None,
    ) -> AgentStateRecord:
        return AgentStateRecord(
            agent_name=agent_name,
            profile_name=profile_name,
            pid=pid,
            status=AgentProcessStatus.RUNNING,
            started_at=started_at,
            updated_at=updated_at,
            last_correlation_id=correlation_id,
            last_decision_gate=result.decision_gate,
            last_reason_codes=result.reasons,
            last_summary=result.summary,
            timing_window=result.timing_window,
            cycle_count=cycle_count,
            last_result_at=updated_at,
            last_context_timestamp=context_timestamp,
        )

    @staticmethod
    def record_from_chain_result(
        *,
        agent_name: str,
        profile_name: str,
        pid: int | None,
        started_at: datetime,
        updated_at: datetime,
        correlation_id: str,
        result: AnalysisChainResult,
        cycle_count: int,
        context_timestamp: datetime | None,
    ) -> AgentStateRecord:
        return AgentStateRecord(
            agent_name=agent_name,
            profile_name=profile_name,
            pid=pid,
            status=AgentProcessStatus.RUNNING,
            started_at=started_at,
            updated_at=updated_at,
            last_correlation_id=correlation_id,
            last_decision_gate=result.decision_gate,
            last_reason_codes=result.reason_codes,
            last_summary=result.summary,
            timing_window=result.timing_window,
            cycle_count=cycle_count,
            last_result_at=updated_at,
            last_context_timestamp=context_timestamp,
        )


__all__ = ["AgentProcessStatus", "AgentStateRecord", "AgentStateStore"]
