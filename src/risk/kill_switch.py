"""Emergency kill-switch support for the hard risk layer."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class KillSwitchResult:
    """Outcome of checking the emergency kill switch."""

    engaged: bool
    reason_codes: list[str] = field(default_factory=list)
    audit_payload: dict[str, Any] = field(default_factory=dict)


def evaluate_kill_switch(*, enabled: bool, flag_path: Path) -> KillSwitchResult:
    """Return whether the kill switch is engaged."""

    if not enabled:
        return KillSwitchResult(
            engaged=False,
            reason_codes=["KILL_SWITCH_DISABLED"],
            audit_payload={"flag_path": str(flag_path), "enabled": False},
        )

    if not flag_path.exists():
        return KillSwitchResult(
            engaged=False,
            reason_codes=["KILL_SWITCH_CLEAR"],
            audit_payload={"flag_path": str(flag_path), "enabled": True},
        )

    operator_note = ""
    try:
        operator_note = flag_path.read_text(encoding="utf-8").strip()
    except OSError:
        operator_note = ""

    return KillSwitchResult(
        engaged=True,
        reason_codes=["KILL_SWITCH_ENGAGED"],
        audit_payload={
            "flag_path": str(flag_path),
            "enabled": True,
            "operator_note": operator_note,
        },
    )
