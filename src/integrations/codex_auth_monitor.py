"""Monitor the single global Codex login used by the local runtime."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from common.clock import ensure_utc, utc_now
from common.jsonl import read_jsonl_records


CommandRunner = Callable[[list[str], float], subprocess.CompletedProcess[str]]

CODEX_MANUAL_LOGIN_FILENAME = "Codex Manual Login.cmd"
CODEX_SWITCH_ACCOUNT_FILENAME = "Codex Switch Account.cmd"
CODEX_LOGIN_STATUS_FILENAME = "Codex Login Status.cmd"


def _default_windows_codex_home() -> Path:
    return Path.home() / ".codex"


def default_codex_launcher_root(repo_root: Path | None = None) -> Path:
    if repo_root is not None:
        return Path(repo_root).resolve().parent
    resolved = Path(__file__).resolve()
    if len(resolved.parents) >= 4:
        return resolved.parents[3]
    return Path.home()


def codex_launcher_paths(repo_root: Path | None = None) -> dict[str, Any]:
    root = default_codex_launcher_root(repo_root)
    manual_login = root / CODEX_MANUAL_LOGIN_FILENAME
    switch_account = root / CODEX_SWITCH_ACCOUNT_FILENAME
    login_status = root / CODEX_LOGIN_STATUS_FILENAME
    return {
        "launcher_root": str(root),
        "launchers": {
            "manual_login": {
                "name": manual_login.name,
                "path": str(manual_login),
                "exists": manual_login.exists(),
            },
            "switch_account": {
                "name": switch_account.name,
                "path": str(switch_account),
                "exists": switch_account.exists(),
            },
            "login_status": {
                "name": login_status.name,
                "path": str(login_status),
                "exists": login_status.exists(),
            },
        },
    }


def build_codex_operator_help(
    *,
    auth_status: str,
    limit_status: str,
    last_error: str | None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    launcher_info = codex_launcher_paths(repo_root)
    launchers = dict(launcher_info["launchers"])
    normalized_auth = str(auth_status or "UNKNOWN").upper()
    normalized_limit = str(limit_status or "UNKNOWN").upper()
    recommended_key = "login_status"
    recommended_action = "Double-click Codex Login Status.cmd to verify the current global Codex session."
    recovery_summary = "Codex access is healthy."

    if normalized_auth == "LOGGED_OUT":
        recommended_key = "manual_login"
        recommended_action = "Double-click Codex Manual Login.cmd to authenticate."
        recovery_summary = "Codex is logged out and needs manual authentication."
    elif normalized_auth == "AUTH_INVALID":
        recommended_key = "switch_account"
        recommended_action = "Double-click Codex Switch Account.cmd to change account manually."
        recovery_summary = "Codex authentication is invalid and needs a fresh manual login."
    elif normalized_limit == "RATE_LIMITED":
        recommended_key = "login_status"
        recommended_action = "Double-click Codex Login Status.cmd to confirm the active login, then wait for the rate limit to clear."
        recovery_summary = "Codex is authenticated but currently rate limited."
    elif normalized_limit == "USAGE_EXHAUSTED":
        recommended_key = "switch_account"
        recommended_action = "Double-click Codex Switch Account.cmd to change account manually if another authorized account is available."
        recovery_summary = "Codex usage is exhausted for the active account."

    recommended_launcher = dict(launchers[recommended_key])
    return {
        **launcher_info,
        "recommended_launcher_key": recommended_key,
        "recommended_launcher_name": recommended_launcher["name"],
        "recommended_launcher_path": recommended_launcher["path"],
        "recommended_action": recommended_action,
        "recovery_summary": recovery_summary,
        "last_error_summary": str(last_error or "N/A"),
        "manual_login_message": "Double-click Codex Manual Login.cmd to authenticate.",
        "switch_account_message": "Double-click Codex Switch Account.cmd to change account manually.",
        "login_status_message": "Double-click Codex Login Status.cmd to verify the active login.",
    }


def _windows_path_to_wsl(path: Path) -> str:
    raw = str(path)
    if raw.startswith("/"):
        return raw
    drive = path.drive.rstrip(":").lower()
    if not drive:
        return path.as_posix()
    tail = raw[len(path.drive) :].lstrip("\\/").replace("\\", "/")
    return f"/mnt/{drive}/{tail}"


def _default_command_runner(command: list[str], timeout_seconds: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=max(float(timeout_seconds), 1.0),
        check=False,
    )


@dataclass(frozen=True, slots=True)
class CodexAuthSnapshot:
    checked_at: datetime
    codex_auth_status: str
    codex_auth_mode: str
    codex_limit_status: str
    codex_last_error: str | None = None
    codex_model: str | None = None
    codex_budget_state: str = "UNKNOWN"
    codex_tokens_remaining: int | None = None
    codex_budget_source: str | None = None
    codex_budget_summary: str | None = None
    last_transition_state: str | None = None
    last_transition_at: datetime | None = None
    latest_interaction_status: str | None = None
    latest_interaction_reason_code: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "checked_at", ensure_utc(self.checked_at))
        if self.last_transition_at is not None:
            object.__setattr__(self, "last_transition_at", ensure_utc(self.last_transition_at))

    def to_dict(self) -> dict[str, Any]:
        return {
            "checked_at": self.checked_at.isoformat(),
            "codex_auth_status": self.codex_auth_status,
            "codex_auth_mode": self.codex_auth_mode,
            "codex_limit_status": self.codex_limit_status,
            "codex_last_error": self.codex_last_error,
            "codex_model": self.codex_model,
            "codex_budget_state": self.codex_budget_state,
            "codex_tokens_remaining": self.codex_tokens_remaining,
            "codex_budget_source": self.codex_budget_source,
            "codex_budget_summary": self.codex_budget_summary,
            "last_transition_state": self.last_transition_state,
            "last_transition_at": (
                self.last_transition_at.isoformat() if self.last_transition_at is not None else None
            ),
            "latest_interaction_status": self.latest_interaction_status,
            "latest_interaction_reason_code": self.latest_interaction_reason_code,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "CodexAuthSnapshot":
        checked_at_raw = payload.get("checked_at")
        checked_at = (
            ensure_utc(datetime.fromisoformat(str(checked_at_raw)))
            if isinstance(checked_at_raw, str) and checked_at_raw
            else utc_now()
        )
        return cls(
            checked_at=checked_at,
            codex_auth_status=str(payload.get("codex_auth_status", "UNKNOWN") or "UNKNOWN"),
            codex_auth_mode=str(payload.get("codex_auth_mode", "UNKNOWN") or "UNKNOWN"),
            codex_limit_status=str(payload.get("codex_limit_status", "UNKNOWN") or "UNKNOWN"),
            codex_last_error=(
                str(payload["codex_last_error"])
                if payload.get("codex_last_error") not in {None, ""}
                else None
            ),
            codex_model=(
                str(payload["codex_model"])
                if payload.get("codex_model") not in {None, ""}
                else None
            ),
            codex_budget_state=str(payload.get("codex_budget_state", "UNKNOWN") or "UNKNOWN"),
            codex_tokens_remaining=(
                int(payload["codex_tokens_remaining"])
                if payload.get("codex_tokens_remaining") not in {None, ""}
                else None
            ),
            codex_budget_source=(
                str(payload["codex_budget_source"])
                if payload.get("codex_budget_source") not in {None, ""}
                else None
            ),
            codex_budget_summary=(
                str(payload["codex_budget_summary"])
                if payload.get("codex_budget_summary") not in {None, ""}
                else None
            ),
            last_transition_state=(
                str(payload["last_transition_state"])
                if payload.get("last_transition_state") not in {None, ""}
                else None
            ),
            last_transition_at=(
                datetime.fromisoformat(str(payload["last_transition_at"]).replace("Z", "+00:00"))
                if payload.get("last_transition_at") not in {None, ""}
                else None
            ),
            latest_interaction_status=(
                str(payload["latest_interaction_status"])
                if payload.get("latest_interaction_status") not in {None, ""}
                else None
            ),
            latest_interaction_reason_code=(
                str(payload["latest_interaction_reason_code"])
                if payload.get("latest_interaction_reason_code") not in {None, ""}
                else None
            ),
        )


@dataclass(frozen=True, slots=True)
class CodexAuthObservation:
    snapshot: CodexAuthSnapshot
    notification_state: str | None
    used_cached: bool


class CodexAuthMonitor:
    """Observes the single global Codex login from WSL/Kali."""

    def __init__(
        self,
        *,
        state_path: Path,
        interaction_log_path: Path,
        codex_home_windows_path: Path | None = None,
        wsl_distro: str = "Kali",
        wsl_user: str = "root",
        status_timeout_seconds: float = 10.0,
        min_check_interval_seconds: float = 60.0,
        command_runner: CommandRunner | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.state_path = state_path
        self.interaction_log_path = interaction_log_path
        self.codex_home_windows_path = codex_home_windows_path or _default_windows_codex_home()
        self.wsl_distro = wsl_distro
        self.wsl_user = wsl_user
        self.status_timeout_seconds = status_timeout_seconds
        self.min_check_interval_seconds = min_check_interval_seconds
        self.command_runner = command_runner or _default_command_runner
        self.now_fn = now_fn or utc_now

    def cached_snapshot(self) -> CodexAuthSnapshot | None:
        if not self.state_path.exists():
            return None
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(payload, dict):
            return None
        return CodexAuthSnapshot.from_dict(payload)

    def observe(self, *, reference_time: datetime | None = None, force: bool = False) -> CodexAuthObservation:
        reference = ensure_utc(reference_time or self.now_fn())
        previous = self.cached_snapshot()
        if (
            previous is not None
            and not force
            and (reference - previous.checked_at).total_seconds() < max(self.min_check_interval_seconds, 1.0)
        ):
            return CodexAuthObservation(snapshot=previous, notification_state=None, used_cached=True)

        snapshot = self._probe(reference)
        notification_state = self._derive_notification_state(previous, snapshot)
        if notification_state is not None:
            snapshot = CodexAuthSnapshot(
                checked_at=snapshot.checked_at,
                codex_auth_status=snapshot.codex_auth_status,
                codex_auth_mode=snapshot.codex_auth_mode,
                codex_limit_status=snapshot.codex_limit_status,
                codex_last_error=snapshot.codex_last_error,
                codex_model=snapshot.codex_model,
                codex_budget_state=snapshot.codex_budget_state,
                codex_tokens_remaining=snapshot.codex_tokens_remaining,
                codex_budget_source=snapshot.codex_budget_source,
                codex_budget_summary=snapshot.codex_budget_summary,
                last_transition_state=notification_state,
                last_transition_at=reference,
                latest_interaction_status=snapshot.latest_interaction_status,
                latest_interaction_reason_code=snapshot.latest_interaction_reason_code,
            )
        elif previous is not None:
            snapshot = CodexAuthSnapshot(
                checked_at=snapshot.checked_at,
                codex_auth_status=snapshot.codex_auth_status,
                codex_auth_mode=snapshot.codex_auth_mode,
                codex_limit_status=snapshot.codex_limit_status,
                codex_last_error=snapshot.codex_last_error,
                codex_model=snapshot.codex_model,
                codex_budget_state=snapshot.codex_budget_state,
                codex_tokens_remaining=snapshot.codex_tokens_remaining,
                codex_budget_source=snapshot.codex_budget_source,
                codex_budget_summary=snapshot.codex_budget_summary,
                last_transition_state=previous.last_transition_state,
                last_transition_at=previous.last_transition_at,
                latest_interaction_status=snapshot.latest_interaction_status,
                latest_interaction_reason_code=snapshot.latest_interaction_reason_code,
            )
        self._persist(snapshot)
        return CodexAuthObservation(
            snapshot=snapshot,
            notification_state=notification_state,
            used_cached=False,
        )

    def _probe(self, reference: datetime) -> CodexAuthSnapshot:
        result = self.command_runner(self._status_command(), float(self.status_timeout_seconds))
        combined_output = "\n".join(
            part.strip()
            for part in (result.stdout or "", result.stderr or "")
            if part and part.strip()
        ).strip()
        auth_status, auth_mode, auth_error = self._parse_auth_status(
            output=combined_output,
            returncode=int(getattr(result, "returncode", 1)),
        )
        interaction_status, interaction_reason_code, interaction_error = self._latest_interaction_state()
        limit_status = self._derive_limit_status(interaction_reason_code, interaction_error)
        if limit_status == "UNKNOWN" and auth_status == "LOGGED_IN":
            limit_status = "OK"
        codex_model = self._parse_codex_model(combined_output)
        budget_payload = self._parse_codex_budget(combined_output)
        last_error = auth_error or interaction_error
        if auth_status == "LOGGED_IN" and limit_status == "OK" and auth_error is None and interaction_error is None:
            last_error = None
        return CodexAuthSnapshot(
            checked_at=reference,
            codex_auth_status=auth_status,
            codex_auth_mode=auth_mode,
            codex_limit_status=limit_status,
            codex_last_error=last_error,
            codex_model=codex_model,
            codex_budget_state=str(budget_payload["state"]),
            codex_tokens_remaining=budget_payload["tokens_remaining"],
            codex_budget_source=budget_payload["source"],
            codex_budget_summary=budget_payload["summary"],
            latest_interaction_status=interaction_status,
            latest_interaction_reason_code=interaction_reason_code,
        )

    def _status_command(self) -> list[str]:
        codex_home_wsl = _windows_path_to_wsl(self.codex_home_windows_path)
        return [
            "wsl",
            "-u",
            self.wsl_user,
            "-d",
            self.wsl_distro,
            "--",
            "bash",
            "-lc",
            f'CODEX_HOME="{codex_home_wsl}" codex login status',
        ]

    @staticmethod
    def _parse_auth_status(*, output: str, returncode: int) -> tuple[str, str, str | None]:
        normalized = " ".join(output.strip().split())
        lowered = normalized.lower()
        if "logged in using" in lowered:
            mode = normalized.split("using", maxsplit=1)[-1].strip() or "UNKNOWN"
            return "LOGGED_IN", mode.upper().replace(" ", "_"), None
        if "not logged in" in lowered or "logged out" in lowered:
            return "LOGGED_OUT", "NONE", normalized or "Codex is logged out."
        if any(token in lowered for token in ("auth invalid", "authentication failed", "token expired", "session expired", "invalid credentials")):
            return "AUTH_INVALID", "UNKNOWN", normalized or "Codex authentication is invalid."
        if returncode == 0 and not normalized:
            return "UNKNOWN", "UNKNOWN", "Codex login status returned no output."
        if returncode == 0:
            return "UNKNOWN", "UNKNOWN", normalized or None
        return "UNKNOWN", "UNKNOWN", normalized or f"Codex login status exited with code {returncode}."

    def _latest_interaction_state(self) -> tuple[str | None, str | None, str | None]:
        records = read_jsonl_records(self.interaction_log_path)
        for record in reversed(records):
            if not isinstance(record, dict):
                continue
            error_payload = record.get("error")
            error_message = None
            error_reason_code = None
            if isinstance(error_payload, dict):
                raw_error_message = error_payload.get("message")
                raw_reason_code = error_payload.get("reason_code")
                error_message = str(raw_error_message) if raw_error_message else None
                error_reason_code = str(raw_reason_code) if raw_reason_code else None
            status = str(record.get("status", "") or "") or None
            if status == "incomplete_context" or error_reason_code == "CONTEXT_INCOMPLETE":
                error_message = None
                error_reason_code = None
            return status, error_reason_code, error_message
        return None, None, None

    @staticmethod
    def _derive_limit_status(reason_code: str | None, error_message: str | None) -> str:
        normalized_reason = str(reason_code or "").upper()
        normalized_message = str(error_message or "").upper()
        if "RATE_LIMIT" in normalized_reason or "RATE LIMIT" in normalized_message:
            return "RATE_LIMITED"
        if any(token in normalized_reason for token in ("USAGE_EXHAUSTED", "QUOTA_EXCEEDED")):
            return "USAGE_EXHAUSTED"
        if any(token in normalized_message for token in ("USAGE EXHAUSTED", "QUOTA EXCEEDED", "USAGE LIMIT", "LIMIT REACHED", "OUT OF CREDITS")):
            return "USAGE_EXHAUSTED"
        if not normalized_reason and not normalized_message:
            return "UNKNOWN"
        return "OK"

    @staticmethod
    def _parse_codex_model(output: str) -> str | None:
        patterns = (
            r"(?im)^model\s*[:=]\s*([A-Za-z0-9._:-]+)\s*$",
            r"(?im)^active model\s*[:=]\s*([A-Za-z0-9._:-]+)\s*$",
        )
        for pattern in patterns:
            match = re.search(pattern, output)
            if match:
                return match.group(1).strip()
        return None

    @staticmethod
    def _parse_codex_budget(output: str) -> dict[str, Any]:
        normalized = output.strip()
        if not normalized:
            return {
                "state": "UNKNOWN",
                "tokens_remaining": None,
                "source": "status_output_empty",
                "summary": "UNKNOWN: Codex login status returned no budget details.",
            }
        exact_match = re.search(
            r"(?im)(?:tokens?\s+remaining|remaining\s+tokens?)\s*[:=]?\s*([0-9][0-9,]*)",
            normalized,
        )
        if exact_match:
            tokens_remaining = int(exact_match.group(1).replace(",", ""))
            return {
                "state": "EXACT",
                "tokens_remaining": tokens_remaining,
                "source": "status_output_exact",
                "summary": f"EXACT: {tokens_remaining} tokens remaining.",
            }
        estimated_match = re.search(
            r"(?im)(?:tokens?\s+used|usage)\s*[:=]?\s*([0-9][0-9,]*)\s*/\s*([0-9][0-9,]*)",
            normalized,
        )
        if estimated_match:
            used = int(estimated_match.group(1).replace(",", ""))
            total = int(estimated_match.group(2).replace(",", ""))
            remaining = max(total - used, 0)
            return {
                "state": "ESTIMATED",
                "tokens_remaining": remaining,
                "source": "status_output_ratio",
                "summary": f"ESTIMATED: about {remaining} tokens remaining from {used}/{total} used.",
            }
        return {
            "state": "UNKNOWN",
            "tokens_remaining": None,
            "source": "status_output_unavailable",
            "summary": "UNKNOWN: the current Codex status output does not expose remaining tokens.",
        }

    @classmethod
    def _alert_state(cls, snapshot: CodexAuthSnapshot | None) -> str | None:
        if snapshot is None:
            return None
        if snapshot.codex_auth_status in {"LOGGED_OUT", "AUTH_INVALID"}:
            return snapshot.codex_auth_status
        if snapshot.codex_limit_status in {"RATE_LIMITED", "USAGE_EXHAUSTED"}:
            return snapshot.codex_limit_status
        if snapshot.codex_auth_status == "LOGGED_IN" and snapshot.codex_limit_status == "OK":
            return "HEALTHY"
        return None

    @classmethod
    def _derive_notification_state(
        cls,
        previous: CodexAuthSnapshot | None,
        current: CodexAuthSnapshot,
    ) -> str | None:
        previous_state = cls._alert_state(previous)
        current_state = cls._alert_state(current)
        if current_state == previous_state:
            return None
        if current_state == "HEALTHY" and previous_state in {
            "LOGGED_OUT",
            "AUTH_INVALID",
            "RATE_LIMITED",
            "USAGE_EXHAUSTED",
        }:
            return "RECOVERED"
        if current_state in {"LOGGED_OUT", "AUTH_INVALID", "RATE_LIMITED", "USAGE_EXHAUSTED"}:
            return current_state
        return None

    def _persist(self, snapshot: CodexAuthSnapshot) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.state_path.with_suffix(".tmp")
        temp_path.write_text(json.dumps(snapshot.to_dict(), indent=2, sort_keys=True), encoding="utf-8")
        temp_path.replace(self.state_path)


__all__ = [
    "build_codex_operator_help",
    "codex_launcher_paths",
    "CodexAuthMonitor",
    "CodexAuthObservation",
    "CodexAuthSnapshot",
    "default_codex_launcher_root",
]
