"""Simple file bridge shared with the MQL5 terminal watchdog EA."""

from __future__ import annotations

from pathlib import Path

from common.clock import utc_now


class MT5FileBridge:
    """Writes control flags and reads terminal heartbeat files."""

    def __init__(self, inbound_dir: Path, outbound_dir: Path) -> None:
        self.inbound_dir = inbound_dir
        self.outbound_dir = outbound_dir
        self.inbound_dir.mkdir(parents=True, exist_ok=True)
        self.outbound_dir.mkdir(parents=True, exist_ok=True)

    def write_control_flags(
        self,
        allow_new_entries: bool,
        close_only: bool,
        kill_switch: bool,
        operator_note: str,
    ) -> Path:
        target = self.inbound_dir / "control_flags.txt"
        content = "\n".join(
            [
                f"timestamp={utc_now().isoformat()}",
                f"allow_new_entries={str(allow_new_entries).lower()}",
                f"close_only={str(close_only).lower()}",
                f"kill_switch={str(kill_switch).lower()}",
                f"operator_note={operator_note}",
            ]
        )
        target.write_text(content, encoding="utf-8")
        return target

    def read_terminal_status(self) -> dict[str, str]:
        target = self.outbound_dir / "terminal_status.txt"
        if not target.exists():
            return {}

        values: dict[str, str] = {}
        for line in target.read_text(encoding="utf-8").splitlines():
            if "=" not in line:
                continue
            key, raw_value = line.split("=", 1)
            values[key.strip()] = raw_value.strip()
        return values
