"""Static launcher registry for local bounded analysis agents."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True, slots=True)
class AgentRuntimeConfig:
    """Resolved runtime config for local analysis agents."""

    loop_interval_seconds: int
    heartbeat_stale_after_seconds: int
    state_dir: Path
    control_dir: Path
    event_bus_path: Path
    audit_log_path: Path
    log_sample_limit: int
    launcher_dir: Path

    def to_dict(self) -> dict[str, Any]:
        return {
            "loop_interval_seconds": self.loop_interval_seconds,
            "heartbeat_stale_after_seconds": self.heartbeat_stale_after_seconds,
            "state_dir": str(self.state_dir),
            "control_dir": str(self.control_dir),
            "event_bus_path": str(self.event_bus_path),
            "audit_log_path": str(self.audit_log_path),
            "log_sample_limit": self.log_sample_limit,
            "launcher_dir": str(self.launcher_dir),
        }


@dataclass(frozen=True, slots=True)
class LocalAnalysisAgentSpec:
    """One local analysis agent launcher target."""

    agent_name: str
    profile_name: str
    display_name: str
    description: str
    launcher_filename: str

    def stdout_log_path(self, root_path: Path) -> Path:
        return root_path / "logs" / "control_center" / "local_agents" / f"{self.agent_name}.stdout.log"

    def stderr_log_path(self, root_path: Path) -> Path:
        return root_path / "logs" / "control_center" / "local_agents" / f"{self.agent_name}.stderr.log"

    def status_label(self) -> str:
        return f"{self.display_name} ({self.profile_name})"


class AgentLaunchRegistry:
    """Lookup and metadata registry for local bounded analysis agents."""

    def __init__(self, *, root_path: Path, runtime: AgentRuntimeConfig, specs: tuple[LocalAnalysisAgentSpec, ...]) -> None:
        self.root_path = root_path
        self.runtime = runtime
        self.specs = specs
        self._by_name = {spec.agent_name: spec for spec in specs}

    @classmethod
    def from_yaml(
        cls,
        path: str | Path,
        *,
        root_path: Path,
    ) -> "AgentLaunchRegistry":
        config_path = Path(path).resolve()
        with config_path.open("r", encoding="utf-8") as handle:
            raw = yaml.safe_load(handle) or {}
        runtime_raw = dict(raw.get("analysis_profiles", {}).get("runtime", {}))
        runtime = AgentRuntimeConfig(
            loop_interval_seconds=int(runtime_raw.get("loop_interval_seconds", 30)),
            heartbeat_stale_after_seconds=int(runtime_raw.get("heartbeat_stale_after_seconds", 120)),
            state_dir=(root_path / str(runtime_raw.get("state_dir", "data/analysis_agents/state"))).resolve(),
            control_dir=(root_path / str(runtime_raw.get("control_dir", "data/analysis_agents/control"))).resolve(),
            event_bus_path=(root_path / str(runtime_raw.get("event_bus_path", "data/analysis_agents/agent_events.jsonl"))).resolve(),
            audit_log_path=(root_path / str(runtime_raw.get("audit_log_path", "logs/control_center/local_agents_audit.jsonl"))).resolve(),
            log_sample_limit=int(runtime_raw.get("log_sample_limit", 50)),
            launcher_dir=(root_path / str(runtime_raw.get("launcher_dir", ".codex-agents"))).resolve(),
        )
        return cls(root_path=root_path, runtime=runtime, specs=cls.default_specs())

    @staticmethod
    def default_specs() -> tuple[LocalAnalysisAgentSpec, ...]:
        return (
            LocalAnalysisAgentSpec(
                agent_name="market_watch",
                profile_name="market_watch",
                display_name="Local Analysis Agent 01",
                description="Monitors quote freshness, connectivity, and spread context.",
                launcher_filename="Local Analysis Agent 01 - market_watch.cmd",
            ),
            LocalAnalysisAgentSpec(
                agent_name="news_scan",
                profile_name="news_scan",
                display_name="Local Analysis Agent 02",
                description="Scans approved local news inputs and relevance context.",
                launcher_filename="Local Analysis Agent 02 - news_scan.cmd",
            ),
            LocalAnalysisAgentSpec(
                agent_name="macro_window",
                profile_name="macro_window",
                display_name="Local Analysis Agent 03",
                description="Tracks active macro-event windows for bounded gating.",
                launcher_filename="Local Analysis Agent 03 - macro_window.cmd",
            ),
            LocalAnalysisAgentSpec(
                agent_name="anomaly_check",
                profile_name="anomaly_check",
                display_name="Local Analysis Agent 04",
                description="Evaluates operational anomalies and bridge drift signals.",
                launcher_filename="Local Analysis Agent 04 - anomaly_check.cmd",
            ),
            LocalAnalysisAgentSpec(
                agent_name="log_review",
                profile_name="log_review",
                display_name="Local Analysis Agent 05",
                description="Summarizes bounded log-review findings from recent runtime logs.",
                launcher_filename="Local Analysis Agent 05 - log_review.cmd",
            ),
            LocalAnalysisAgentSpec(
                agent_name="pretrade_context",
                profile_name="pretrade_context",
                display_name="Local Analysis Agent 06",
                description="Tracks bounded context freshness before new entries.",
                launcher_filename="Local Analysis Agent 06 - pretrade_context.cmd",
            ),
            LocalAnalysisAgentSpec(
                agent_name="spread_watch",
                profile_name="spread_watch",
                display_name="Local Analysis Agent 07",
                description="Evaluates symbol-aware spread thresholds and elevated spread risk.",
                launcher_filename="Local Analysis Agent 07 - spread_watch.cmd",
            ),
            LocalAnalysisAgentSpec(
                agent_name="reconcile_watch",
                profile_name="reconcile_watch",
                display_name="Local Analysis Agent 08",
                description="Monitors reconciliation backlog and mismatch conditions.",
                launcher_filename="Local Analysis Agent 08 - reconcile_watch.cmd",
            ),
            LocalAnalysisAgentSpec(
                agent_name="risk_review",
                profile_name="risk_review",
                display_name="Local Analysis Agent 09",
                description="Tracks bounded reduced-risk and open-position context.",
                launcher_filename="Local Analysis Agent 09 - risk_review.cmd",
            ),
            LocalAnalysisAgentSpec(
                agent_name="session_watch",
                profile_name="session_watch",
                display_name="Local Analysis Agent 10",
                description="Tracks session admissibility and session-end timing context.",
                launcher_filename="Local Analysis Agent 10 - session_watch.cmd",
            ),
        )

    def names(self) -> tuple[str, ...]:
        return tuple(spec.agent_name for spec in self.specs)

    def get(self, agent_name: str) -> LocalAnalysisAgentSpec | None:
        return self._by_name.get(agent_name)

    def require(self, agent_name: str) -> LocalAnalysisAgentSpec:
        spec = self.get(agent_name)
        if spec is None:
            raise KeyError(f"Unknown local analysis agent: {agent_name}")
        return spec

    def launcher_paths(self) -> tuple[Path, ...]:
        return tuple(self.runtime.launcher_dir / spec.launcher_filename for spec in self.specs)

    def to_dict(self) -> dict[str, Any]:
        return {
            "root_path": str(self.root_path),
            "runtime": self.runtime.to_dict(),
            "agents": [
                {
                    "agent_name": spec.agent_name,
                    "profile_name": spec.profile_name,
                    "display_name": spec.display_name,
                    "description": spec.description,
                    "launcher_filename": spec.launcher_filename,
                    "stdout_log_path": str(spec.stdout_log_path(self.root_path)),
                    "stderr_log_path": str(spec.stderr_log_path(self.root_path)),
                }
                for spec in self.specs
            ],
        }


__all__ = ["AgentLaunchRegistry", "AgentRuntimeConfig", "LocalAnalysisAgentSpec"]
