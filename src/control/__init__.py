"""Local internal control package with lazy exports."""

from __future__ import annotations

from importlib import import_module
from typing import Any


_EXPORTS = {
    "LocalAllowedCommandClass": ("control.local_command_models", "LocalAllowedCommandClass"),
    "LocalCommandApproval": ("control.local_command_models", "LocalCommandApproval"),
    "LocalCommandAuditRecord": ("control.local_command_models", "LocalCommandAuditRecord"),
    "LocalCommandCenter": ("control.local_command_center", "LocalCommandCenter"),
    "LocalCommandCenterConfig": ("control.local_command_models", "LocalCommandCenterConfig"),
    "LocalCommandName": ("control.local_command_models", "LocalCommandName"),
    "LocalCommandRequest": ("control.local_command_models", "LocalCommandRequest"),
    "LocalCommandResponse": ("control.local_command_models", "LocalCommandResponse"),
    "LocalCommandRouter": ("control.local_command_router", "LocalCommandRouter"),
    "LocalCommandSensitivity": ("control.local_command_models", "LocalCommandSensitivity"),
    "LocalCommandStatus": ("control.local_command_models", "LocalCommandStatus"),
    "LocalControlPlaneStatus": ("control.local_command_models", "LocalControlPlaneStatus"),
    "LocalForbiddenCommandClass": ("control.local_command_models", "LocalForbiddenCommandClass"),
    "LocalManagedCommand": ("control.local_command_models", "LocalManagedCommand"),
    "LocalManagedProcessState": ("control.local_command_models", "LocalManagedProcessState"),
    "LocalManagedProcessStatus": ("control.local_command_models", "LocalManagedProcessStatus"),
    "LocalParsedCommand": ("control.local_command_models", "LocalParsedCommand"),
    "LocalPolicyDecision": ("control.local_command_models", "LocalPolicyDecision"),
    "LocalPolicyGuard": ("control.local_policy_guard", "LocalPolicyGuard"),
    "default_local_control_config_path": ("control.local_runtime", "default_local_control_config_path"),
    "load_local_command_center_config": ("control.local_runtime", "load_local_command_center_config"),
    "probe_local_control_plane": ("control.local_runtime", "probe_local_control_plane"),
}

__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = _EXPORTS[name]
    module = import_module(module_name)
    value = getattr(module, attr_name)
    globals()[name] = value
    return value
