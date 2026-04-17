"""Desired-runtime-state persistence for cross-reboot intent tracking.

The ``DesiredRuntimeStateManager`` writes a single JSON file that survives PC
reboots.  The autostart scripts read this file before starting the bot so that
an operator who stopped the bot via Telegram does not see it restart
automatically after a reboot — unless they explicitly issued a ``/start-demo``
command (or sent a ``/resume``) to signal intent to run again.

State file layout (``data/control_center/desired_runtime_state.json``):
    {
        "desired": "RUNNING",          # or "STOPPED"
        "updated_at": "2026-04-09T…",
        "source": "telegram",          # or "local-cli", "autostart-service"
        "reason": "/start-demo by operator@telegram"
    }

Default (no file / missing key): treat as RUNNING so the bot starts normally
on a fresh install or after the state file is deleted.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any


class DesiredState(StrEnum):
    RUNNING = "RUNNING"
    STOPPED = "STOPPED"


_DEFAULT_STATE = DesiredState.RUNNING


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _read_json_safe(path: Path) -> dict[str, Any] | None:
    try:
        if not path.exists():
            return None
        raw = path.read_text(encoding="utf-8").strip()
        if not raw:
            return None
        return json.loads(raw)
    except Exception:
        return None


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".json.tmp")
    temp.write_text(json.dumps(payload, sort_keys=True, indent=2), encoding="utf-8")
    temp.replace(path)


class DesiredRuntimeStateManager:
    """Read and write the operator's desired runtime state for the bot."""

    def __init__(
        self,
        state_path: Path,
        *,
        logger: logging.Logger | None = None,
    ) -> None:
        self.state_path = state_path
        self.logger = logger or logging.getLogger(__name__)

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    def read(self) -> DesiredState:
        """Return the persisted desired state; defaults to RUNNING if absent."""
        payload = _read_json_safe(self.state_path)
        if payload is None:
            return _DEFAULT_STATE
        raw = str(payload.get("desired", "")).strip().upper()
        try:
            return DesiredState(raw)
        except ValueError:
            self.logger.warning(
                "desired_state: unrecognised value %r in %s — defaulting to %s",
                raw,
                self.state_path,
                _DEFAULT_STATE.value,
            )
            return _DEFAULT_STATE

    def read_full(self) -> dict[str, Any]:
        """Return the full payload dict, or a synthetic default."""
        payload = _read_json_safe(self.state_path)
        if payload is None:
            return {
                "desired": _DEFAULT_STATE.value,
                "updated_at": None,
                "source": "default",
                "reason": "No desired-state file found; defaulting to RUNNING.",
            }
        return payload

    def allows_autostart(self) -> bool:
        """Return True if the persisted state does NOT block autostart."""
        return self.read() != DesiredState.STOPPED

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    def set_running(
        self,
        *,
        source: str = "operator",
        reason: str = "operator requested start",
    ) -> None:
        """Mark the desired state as RUNNING (bot should autostart on reboot)."""
        self._write(DesiredState.RUNNING, source=source, reason=reason)

    def set_stopped(
        self,
        *,
        source: str = "operator",
        reason: str = "operator requested stop",
    ) -> None:
        """Mark the desired state as STOPPED (bot must NOT autostart on reboot)."""
        self._write(DesiredState.STOPPED, source=source, reason=reason)

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _write(
        self,
        state: DesiredState,
        *,
        source: str,
        reason: str,
    ) -> None:
        payload: dict[str, Any] = {
            "desired": state.value,
            "updated_at": _utc_now().isoformat(),
            "source": source,
            "reason": reason,
        }
        _write_json_atomic(self.state_path, payload)
        self.logger.info(
            "desired_state set to %s source=%s path=%s",
            state.value,
            source,
            self.state_path,
        )


def desired_state_path(root_path: Path) -> Path:
    """Canonical state-file location for a given repo root."""
    return root_path / "data" / "control_center" / "desired_runtime_state.json"


__all__ = [
    "DesiredRuntimeStateManager",
    "DesiredState",
    "desired_state_path",
]
