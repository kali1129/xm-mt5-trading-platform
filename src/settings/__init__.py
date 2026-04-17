"""Configuration loading helpers."""

from __future__ import annotations

from importlib import import_module
from typing import Any


_EXPORTS = {
    "AppSettings": ("settings.models", "AppSettings"),
    "ConfigValidationResult": ("settings.validation", "ConfigValidationResult"),
    "StartupSelfCheckResult": ("settings.startup_self_check", "StartupSelfCheckResult"),
    "load_settings": ("settings.loader", "load_settings"),
    "run_startup_self_check": ("settings.startup_self_check", "run_startup_self_check"),
    "validate_settings": ("settings.validation", "validate_settings"),
}


def __getattr__(name: str) -> Any:
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = _EXPORTS[name]
    module = import_module(module_name)
    value = getattr(module, attr_name)
    globals()[name] = value
    return value


__all__ = list(_EXPORTS)
