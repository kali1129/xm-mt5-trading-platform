"""Local bounded analysis profiles for pre-trade context."""

from importlib import import_module
from typing import Any

from analysis.profile_models import (
    AnalysisChainConfig,
    AnalysisChainResult,
    AnalysisGate,
    AnalysisProfileContext,
    AnalysisProfileDefinition,
    AnalysisProfileExecutionStatus,
    AnalysisProfileResult,
    AnalysisTimingWindow,
)
from analysis.profile_registry import ProfileRegistry
from analysis.profile_runner import ProfileRunner

__all__ = [
    "AgentCoordinator",
    "AgentEventBus",
    "AgentEventRecord",
    "AgentEventType",
    "AgentLaunchRegistry",
    "AgentProcessStatus",
    "AgentRuntimeConfig",
    "AgentStateRecord",
    "AgentStateStore",
    "AnalysisChainConfig",
    "AnalysisChainResult",
    "AnalysisGate",
    "AnalysisProfileContext",
    "AnalysisProfileDefinition",
    "AnalysisProfileExecutionStatus",
    "AnalysisProfileResult",
    "AnalysisTimingWindow",
    "BuiltAgentContext",
    "LocalAnalysisAgentSpec",
    "ProfileRegistry",
    "ProfileRunner",
]

_LAZY_EXPORTS = {
    "AgentCoordinator": ("analysis.agent_coordinator", "AgentCoordinator"),
    "BuiltAgentContext": ("analysis.agent_coordinator", "BuiltAgentContext"),
    "AgentEventBus": ("analysis.agent_event_bus", "AgentEventBus"),
    "AgentEventRecord": ("analysis.agent_event_bus", "AgentEventRecord"),
    "AgentEventType": ("analysis.agent_event_bus", "AgentEventType"),
    "AgentLaunchRegistry": ("analysis.agent_launch_registry", "AgentLaunchRegistry"),
    "AgentProcessStatus": ("analysis.agent_state_store", "AgentProcessStatus"),
    "AgentRuntimeConfig": ("analysis.agent_launch_registry", "AgentRuntimeConfig"),
    "AgentStateRecord": ("analysis.agent_state_store", "AgentStateRecord"),
    "AgentStateStore": ("analysis.agent_state_store", "AgentStateStore"),
    "LocalAnalysisAgentSpec": ("analysis.agent_launch_registry", "LocalAnalysisAgentSpec"),
}


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module 'analysis' has no attribute {name!r}")
    module_name, attribute_name = target
    module = import_module(module_name)
    value = getattr(module, attribute_name)
    globals()[name] = value
    return value
