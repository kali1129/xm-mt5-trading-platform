"""Invoke one bounded local-control command from the workstation."""

from __future__ import annotations

import argparse
import json
import os
from datetime import UTC, datetime

from control.local_command_center import LocalCommandCenter
from control.local_command_models import (
    LocalCommandApproval,
    LocalCommandRequest,
    LocalCommandStatus,
)
from control.local_runtime import load_local_command_center_config
from settings.loader import load_settings


def _build_request(
    *,
    command_text: str,
    requested_by: str,
    source_channel: str,
    auto_approve: bool,
) -> LocalCommandRequest:
    approval = None
    if auto_approve:
        approval = LocalCommandApproval.approved_now(
            approved_by=requested_by,
            approval_reason="scheduled autostart orchestration",
            ttl_minutes=15,
            now=datetime.now(UTC),
        )
    correlation = f"local-control-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')}"
    token = os.getenv("LOCAL_CONTROL_TOKEN")
    return LocalCommandRequest(
        command_text=command_text,
        requested_by=requested_by,
        source_channel=source_channel,
        correlation_id=correlation,
        requested_at=datetime.now(UTC),
        auth_token=token,
        approval=approval,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Run one bounded local-control command.")
    parser.add_argument("--command", required=True)
    parser.add_argument("--mode", default="live")
    parser.add_argument("--config-dir", default="config")
    parser.add_argument("--env-file", default=None)
    parser.add_argument("--requested-by", default="autostart-service")
    parser.add_argument("--source-channel", default="local-cli")
    parser.add_argument("--auto-approve", action="store_true")
    args = parser.parse_args()

    settings = load_settings(mode=args.mode, config_dir=args.config_dir, env_file=args.env_file)
    config = load_local_command_center_config(
        settings.root_path / "config" / "control-center.yaml",
        root_path=settings.root_path,
    )
    center = LocalCommandCenter(settings, config)
    try:
        request = _build_request(
            command_text=args.command,
            requested_by=args.requested_by,
            source_channel=args.source_channel,
            auto_approve=args.auto_approve,
        )
        response = center.handle_request(request)
        print(json.dumps(response.to_dict(), indent=2, sort_keys=True))
        if response.allowed and response.status not in {LocalCommandStatus.FAILED, LocalCommandStatus.REJECTED}:
            return 0
        return 1
    finally:
        center.close()


if __name__ == "__main__":
    raise SystemExit(main())
