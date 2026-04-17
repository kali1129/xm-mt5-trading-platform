from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from integrations.codex_auth_monitor import CodexAuthMonitor, build_codex_operator_help


def _result(*, stdout: str = "", stderr: str = "", returncode: int = 0) -> SimpleNamespace:
    return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=returncode)


def test_codex_auth_monitor_reports_logged_in_status(tmp_path: Path) -> None:
    monitor = CodexAuthMonitor(
        state_path=tmp_path / "codex_auth_state.json",
        interaction_log_path=tmp_path / "codex_interactions.jsonl",
        command_runner=lambda command, timeout: _result(stdout="Logged in using ChatGPT"),
        now_fn=lambda: datetime(2026, 4, 6, 10, 0, tzinfo=UTC),
    )

    observation = monitor.observe(force=True)

    assert observation.used_cached is False
    assert observation.notification_state is None
    assert observation.snapshot.codex_auth_status == "LOGGED_IN"
    assert observation.snapshot.codex_auth_mode == "CHATGPT"
    assert observation.snapshot.codex_limit_status == "OK"
    persisted = json.loads((tmp_path / "codex_auth_state.json").read_text(encoding="utf-8"))
    assert persisted["codex_auth_status"] == "LOGGED_IN"


def test_codex_auth_monitor_detects_rate_limit_from_latest_interaction(tmp_path: Path) -> None:
    interaction_log = tmp_path / "codex_interactions.jsonl"
    interaction_log.write_text(
        json.dumps(
            {
                "timestamp": "2026-04-06T10:01:00+00:00",
                "status": "fallback",
                "error": {
                    "reason_code": "CODEX_RATE_LIMIT",
                    "message": "rate limit reached",
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    monitor = CodexAuthMonitor(
        state_path=tmp_path / "codex_auth_state.json",
        interaction_log_path=interaction_log,
        command_runner=lambda command, timeout: _result(stdout="Logged in using ChatGPT"),
        now_fn=lambda: datetime(2026, 4, 6, 10, 2, tzinfo=UTC),
    )

    observation = monitor.observe(force=True)

    assert observation.snapshot.codex_auth_status == "LOGGED_IN"
    assert observation.snapshot.codex_limit_status == "RATE_LIMITED"
    assert observation.snapshot.codex_last_error == "rate limit reached"
    assert observation.notification_state == "RATE_LIMITED"


def test_codex_auth_monitor_detects_logout_and_recovery(tmp_path: Path) -> None:
    state_path = tmp_path / "codex_auth_state.json"
    interaction_log = tmp_path / "codex_interactions.jsonl"
    monitor = CodexAuthMonitor(
        state_path=state_path,
        interaction_log_path=interaction_log,
        command_runner=lambda command, timeout: _result(stdout="Logged out"),
        now_fn=lambda: datetime(2026, 4, 6, 10, 0, tzinfo=UTC),
    )

    first = monitor.observe(force=True)
    assert first.notification_state == "LOGGED_OUT"
    assert first.snapshot.codex_auth_status == "LOGGED_OUT"

    recovered_monitor = CodexAuthMonitor(
        state_path=state_path,
        interaction_log_path=interaction_log,
        command_runner=lambda command, timeout: _result(stdout="Logged in using ChatGPT"),
        now_fn=lambda: datetime(2026, 4, 6, 10, 5, tzinfo=UTC),
    )

    second = recovered_monitor.observe(force=True)
    assert second.snapshot.codex_auth_status == "LOGGED_IN"
    assert second.notification_state == "RECOVERED"


def test_codex_auth_monitor_uses_cached_snapshot_inside_check_interval(tmp_path: Path) -> None:
    calls: list[int] = []

    def runner(command: list[str], timeout: float) -> SimpleNamespace:
        calls.append(1)
        return _result(stdout="Logged in using ChatGPT")

    initial_time = datetime(2026, 4, 6, 10, 0, tzinfo=UTC)
    monitor = CodexAuthMonitor(
        state_path=tmp_path / "codex_auth_state.json",
        interaction_log_path=tmp_path / "codex_interactions.jsonl",
        command_runner=runner,
        now_fn=lambda: initial_time,
    )
    first = monitor.observe(force=True)
    assert first.used_cached is False

    cached_monitor = CodexAuthMonitor(
        state_path=tmp_path / "codex_auth_state.json",
        interaction_log_path=tmp_path / "codex_interactions.jsonl",
        command_runner=runner,
        now_fn=lambda: initial_time + timedelta(seconds=20),
        min_check_interval_seconds=60.0,
    )
    second = cached_monitor.observe()

    assert calls == [1]
    assert second.used_cached is True
    assert second.snapshot.codex_auth_status == "LOGGED_IN"


def test_codex_auth_monitor_detects_usage_exhausted_from_latest_interaction(tmp_path: Path) -> None:
    interaction_log = tmp_path / "codex_interactions.jsonl"
    interaction_log.write_text(
        json.dumps(
            {
                "timestamp": "2026-04-06T10:01:00+00:00",
                "status": "fallback",
                "error": {
                    "reason_code": "USAGE_EXHAUSTED",
                    "message": "usage exhausted for active account",
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    monitor = CodexAuthMonitor(
        state_path=tmp_path / "codex_auth_state.json",
        interaction_log_path=interaction_log,
        command_runner=lambda command, timeout: _result(stdout="Logged in using ChatGPT"),
        now_fn=lambda: datetime(2026, 4, 6, 10, 2, tzinfo=UTC),
    )

    observation = monitor.observe(force=True)

    assert observation.snapshot.codex_auth_status == "LOGGED_IN"
    assert observation.snapshot.codex_limit_status == "USAGE_EXHAUSTED"
    assert observation.snapshot.codex_last_error == "usage exhausted for active account"
    assert observation.notification_state == "USAGE_EXHAUSTED"


def test_build_codex_operator_help_exposes_launcher_paths(tmp_path: Path) -> None:
    repo_root = tmp_path / "xm-mt5-trading-platform"
    repo_root.mkdir(parents=True, exist_ok=True)

    help_payload = build_codex_operator_help(
        auth_status="LOGGED_OUT",
        limit_status="UNKNOWN",
        last_error="Codex is logged out.",
        repo_root=repo_root,
    )

    assert help_payload["recommended_launcher_name"] == "Codex Manual Login.cmd"
    assert help_payload["recommended_action"] == "Double-click Codex Manual Login.cmd to authenticate."
    assert help_payload["launchers"]["manual_login"]["path"] == str(tmp_path / "Codex Manual Login.cmd")
    assert help_payload["launchers"]["switch_account"]["path"] == str(tmp_path / "Codex Switch Account.cmd")
    assert help_payload["launchers"]["login_status"]["path"] == str(tmp_path / "Codex Login Status.cmd")


def test_codex_auth_monitor_parses_exact_budget_from_status_output(tmp_path: Path) -> None:
    monitor = CodexAuthMonitor(
        state_path=tmp_path / "codex_auth_state.json",
        interaction_log_path=tmp_path / "codex_interactions.jsonl",
        command_runner=lambda command, timeout: _result(
            stdout="Logged in using ChatGPT\nModel: gpt-5.4\nTokens remaining: 12,345"
        ),
        now_fn=lambda: datetime(2026, 4, 6, 10, 0, tzinfo=UTC),
    )

    observation = monitor.observe(force=True)

    assert observation.snapshot.codex_model == "gpt-5.4"
    assert observation.snapshot.codex_budget_state == "EXACT"
    assert observation.snapshot.codex_tokens_remaining == 12345
    assert observation.snapshot.codex_budget_source == "status_output_exact"
    assert observation.snapshot.codex_budget_summary == "EXACT: 12345 tokens remaining."


def test_codex_auth_monitor_reports_unknown_budget_when_status_has_no_budget_fields(tmp_path: Path) -> None:
    monitor = CodexAuthMonitor(
        state_path=tmp_path / "codex_auth_state.json",
        interaction_log_path=tmp_path / "codex_interactions.jsonl",
        command_runner=lambda command, timeout: _result(stdout="Logged in using ChatGPT\nModel: gpt-5.4"),
        now_fn=lambda: datetime(2026, 4, 6, 10, 0, tzinfo=UTC),
    )

    observation = monitor.observe(force=True)

    assert observation.snapshot.codex_budget_state == "UNKNOWN"
    assert observation.snapshot.codex_tokens_remaining is None
    assert observation.snapshot.codex_budget_source == "status_output_unavailable"
    assert "does not expose remaining tokens" in str(observation.snapshot.codex_budget_summary)
