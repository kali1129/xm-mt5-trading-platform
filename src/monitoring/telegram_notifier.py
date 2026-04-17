"""Best-effort Telegram notifications for live operational updates."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
import json
import logging
import os
import ctypes
from pathlib import Path
from typing import Any, Callable
from urllib import error, request

from common.clock import ensure_utc, utc_now


TransportResult = tuple[int, dict[str, Any]]
TransportCallable = Callable[[str, dict[str, Any], float], TransportResult]
_RUNTIME_MODE_ALIASES = {
    "live_demo": "live",
    "demo_live": "live",
    "real": "live",
}
_SELECTED_OPERATOR_MODE_TO_RUNTIME = {
    "PAPER": "paper",
    "DEMO": "live",
    "REAL": "live",
}
_REPLAY_SENSITIVE_EVENT_CLASSES = {
    "blocked_trade",
    "closed_trade",
    "daily_pnl_state",
    "demo_summary",
    "execution_decision",
    "failover",
    "live_summary",
    "market_focus",
    "paper_summary",
    "summary",
    "trade",
}


def normalize_runtime_mode_label(value: str | None) -> str:
    normalized = str(value or "").strip().lower()
    if not normalized:
        return "unknown"
    return _RUNTIME_MODE_ALIASES.get(normalized, normalized)


def selected_operator_mode_to_runtime(selected_mode: str | None) -> str | None:
    normalized = str(selected_mode or "").strip().upper()
    if not normalized:
        return None
    return _SELECTED_OPERATOR_MODE_TO_RUNTIME.get(normalized)


def runtime_mode_allowed_for_operator_mode(*, runtime_mode: str | None, selected_mode: str | None) -> bool:
    expected_runtime_mode = selected_operator_mode_to_runtime(selected_mode)
    if expected_runtime_mode is None:
        return True
    return normalize_runtime_mode_label(runtime_mode) == expected_runtime_mode


def event_class_requires_freshness_gate(event_class: str | None) -> bool:
    normalized = str(event_class or "").strip().lower()
    if not normalized:
        return False
    return normalized in _REPLAY_SENSITIVE_EVENT_CLASSES


def parse_telegram_datetime(raw_value: Any) -> datetime | None:
    if not isinstance(raw_value, str) or not raw_value:
        return None
    try:
        return ensure_utc(datetime.fromisoformat(raw_value))
    except ValueError:
        return None


def read_selected_operator_mode(state_path: Path | None) -> str | None:
    if state_path is None or not state_path.exists():
        return None
    try:
        payload = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    for key in ("current_mode", "requested_mode"):
        raw_value = payload.get(key)
        normalized = str(raw_value or "").strip().upper()
        if normalized in _SELECTED_OPERATOR_MODE_TO_RUNTIME:
            return normalized
    return None


def process_is_alive(pid: int | None) -> bool:
    if pid is None or pid <= 0:
        return False
    if os.name == "nt":
        process_query_limited_information = 0x1000
        still_active = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(process_query_limited_information, False, int(pid))
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)) == 0:
                return False
            return int(exit_code.value) == still_active
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def inspect_telegram_publisher_lease(
    *,
    lease_path: Path | None,
    reference: datetime,
    selected_mode: str | None,
    current_chat_id: str | None,
) -> dict[str, Any] | None:
    if lease_path is None or not lease_path.exists():
        return None
    try:
        payload = json.loads(lease_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    normalized_reference = ensure_utc(reference)
    owner_pid_raw = payload.get("pid")
    owner_pid = int(owner_pid_raw) if isinstance(owner_pid_raw, int) else None
    owner_runtime_mode = normalize_runtime_mode_label(payload.get("runtime_mode"))
    last_seen_at = parse_telegram_datetime(payload.get("last_seen_at"))
    lease_seconds_raw = payload.get("lease_seconds")
    lease_seconds = int(lease_seconds_raw) if isinstance(lease_seconds_raw, int) else 0
    owner_process_alive = process_is_alive(owner_pid)
    selected_runtime_mode = selected_operator_mode_to_runtime(selected_mode)
    owner_mode_selected = runtime_mode_allowed_for_operator_mode(
        runtime_mode=owner_runtime_mode,
        selected_mode=selected_mode,
    )
    stored_chat_id = str(payload.get("chat_id") or "").strip() or None
    chat_eligible = current_chat_id is None or stored_chat_id in {None, "", current_chat_id}
    publisher_active = False
    stale_reason = None
    lease_expires_at = None
    event_age_seconds = None
    if last_seen_at is None:
        stale_reason = "LEASE_TIMESTAMP_INVALID"
    else:
        event_age_seconds = max(0.0, (normalized_reference - last_seen_at).total_seconds())
        if lease_seconds > 0:
            lease_expires_at = (last_seen_at + timedelta(seconds=lease_seconds)).isoformat()
        if lease_seconds <= 0:
            stale_reason = "LEASE_DURATION_INVALID"
        elif event_age_seconds >= lease_seconds:
            stale_reason = "LEASE_EXPIRED"
        elif not owner_process_alive:
            stale_reason = "LEASE_OWNER_DEAD"
        elif not owner_mode_selected:
            stale_reason = "LEASE_RUNTIME_MODE_INELIGIBLE"
        elif not chat_eligible:
            stale_reason = "LEASE_CHAT_MISMATCH"
        else:
            publisher_active = True
    return {
        "runtime_mode": owner_runtime_mode,
        "pid": owner_pid,
        "chat_id": stored_chat_id,
        "lease_seconds": lease_seconds,
        "last_seen_at": None if last_seen_at is None else last_seen_at.isoformat(),
        "lease_expires_at": lease_expires_at,
        "publisher_active": publisher_active,
        "owner_process_alive": owner_process_alive,
        "owner_mode_selected": owner_mode_selected,
        "selected_operator_mode": selected_mode,
        "selected_runtime_mode": selected_runtime_mode,
        "chat_eligible": chat_eligible,
        "stale_reason": stale_reason,
        "event_age_seconds": event_age_seconds,
    }


def default_telegram_notification_state_path(root_path: Path) -> Path:
    return root_path / "logs" / "telegram_notification_state.json"


def default_telegram_publisher_lease_path(root_path: Path) -> Path:
    return root_path / "data" / "telegram_notification_publisher.json"


def resolve_telegram_runtime_root(*, root_path: Path, logs_dir: Path) -> Path:
    normalized_root = root_path.resolve()
    normalized_logs = logs_dir.resolve()
    root_logs = (normalized_root / "logs").resolve()
    try:
        normalized_logs.relative_to(root_logs)
    except ValueError:
        return normalized_logs.parent
    return normalized_root


def _default_transport(url: str, payload: dict[str, Any], timeout_seconds: float) -> TransportResult:
    data = json.dumps(payload).encode("utf-8")
    http_request = request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with request.urlopen(http_request, timeout=timeout_seconds) as response:  # noqa: S310
        status_code = int(getattr(response, "status", 200))
        body = response.read().decode("utf-8") or "{}"
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError:
        parsed = {"raw_response": body}
    return status_code, parsed


@dataclass(frozen=True, slots=True)
class TelegramNotificationConfig:
    """Runtime configuration for Telegram delivery."""

    enabled: bool
    bot_token: str | None
    chat_id: str | None
    heartbeat_interval_seconds: int = 900
    timeout_seconds: float = 5.0
    notification_mode: str = "NORMAL"
    max_messages_per_hour_per_chat: int = 24
    failover_cooldown_seconds: int = 1800
    blocked_trade_cooldown_seconds: int = 1800
    summary_cooldown_seconds: int = 1800
    live_summary_cooldown_seconds: int | None = None
    demo_summary_cooldown_seconds: int | None = None
    paper_summary_cooldown_seconds: int | None = None
    reconciliation_cooldown_seconds: int = 1800
    panel_refresh_cooldown_seconds: int = 120
    governor_state_path: Path | None = None
    runtime_mode: str = "unknown"
    runtime_mode_state_path: Path | None = None
    single_runtime_publisher: bool = True
    publisher_lease_seconds: int = 120
    publisher_lease_path: Path | None = None
    event_max_age_seconds: int = 1800
    suppress_replay_events: bool = True

    @property
    def configured(self) -> bool:
        return bool(self.bot_token and self.chat_id)


@dataclass(frozen=True, slots=True)
class TelegramSendResult:
    """Result of one attempted Telegram delivery."""

    event_type: str
    correlation_id: str | None
    attempted_at: datetime
    delivered: bool
    suppressed: bool
    chat_id: str | None
    status_code: int | None = None
    error: str | None = None
    response_payload: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "attempted_at", ensure_utc(self.attempted_at))

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_type": self.event_type,
            "correlation_id": self.correlation_id,
            "attempted_at": self.attempted_at.isoformat(),
            "delivered": self.delivered,
            "suppressed": self.suppressed,
            "chat_id": self.chat_id,
            "status_code": self.status_code,
            "error": self.error,
            "response_payload": dict(self.response_payload),
        }


class TelegramNotifier:
    """Sends concise operational messages without affecting trading flow."""

    def __init__(
        self,
        config: TelegramNotificationConfig,
        *,
        logger: logging.Logger | None = None,
        transport: TransportCallable | None = None,
    ) -> None:
        self.config = config
        self.logger = logger or logging.getLogger("xm_bot.telegram")
        self.transport = transport or _default_transport
        self._last_heartbeat_at: datetime | None = None
        self._cleanup_stale_publisher_lease(reference=utc_now())

    def send_event(
        self,
        *,
        event_type: str,
        correlation_id: str | None,
        text: str,
        occurred_at: datetime | None = None,
        event_class: str | None = None,
        event_origin: str = "live",
        source_runtime_mode: str | None = None,
    ) -> TelegramSendResult:
        attempted_at = utc_now()
        occurred_reference = ensure_utc(occurred_at or attempted_at)
        normalized_runtime_mode = normalize_runtime_mode_label(source_runtime_mode or self.config.runtime_mode)
        selected_mode = self._selected_operator_mode()
        delivery_gate = self._evaluate_delivery_gate(
            event_type=event_type,
            event_class=event_class,
            event_origin=event_origin,
            source_runtime_mode=normalized_runtime_mode,
            occurred_at=occurred_reference,
            attempted_at=attempted_at,
            selected_mode=selected_mode,
        )
        if not self.config.enabled:
            return TelegramSendResult(
                event_type=event_type,
                correlation_id=correlation_id,
                attempted_at=attempted_at,
                delivered=False,
                suppressed=True,
                chat_id=self.config.chat_id,
                error="TELEGRAM_DISABLED",
                response_payload={"delivery_gate": delivery_gate},
            )
        if not self.config.configured:
            return TelegramSendResult(
                event_type=event_type,
                correlation_id=correlation_id,
                attempted_at=attempted_at,
                delivered=False,
                suppressed=True,
                chat_id=self.config.chat_id,
                error="TELEGRAM_NOT_CONFIGURED",
                response_payload={"delivery_gate": delivery_gate},
            )
        if not delivery_gate["allowed"]:
            return TelegramSendResult(
                event_type=event_type,
                correlation_id=correlation_id,
                attempted_at=attempted_at,
                delivered=False,
                suppressed=True,
                chat_id=self.config.chat_id,
                error=str(delivery_gate["reason_code"]),
                response_payload={"delivery_gate": delivery_gate},
            )

        publisher_status = self._claim_publisher(
            reference=attempted_at,
            event_type=event_type,
            selected_mode=selected_mode,
        )
        if not publisher_status["allowed"]:
            return TelegramSendResult(
                event_type=event_type,
                correlation_id=correlation_id,
                attempted_at=attempted_at,
                delivered=False,
                suppressed=True,
                chat_id=self.config.chat_id,
                error="NOT_TELEGRAM_PUBLISHER",
                response_payload={
                    "delivery_gate": delivery_gate,
                    "publisher": publisher_status,
                },
            )

        payload = {
            "chat_id": self.config.chat_id,
            "text": text[:3500],
            "disable_web_page_preview": True,
        }
        url = f"https://api.telegram.org/bot{self.config.bot_token}/sendMessage"
        try:
            status_code, response_payload = self.transport(
                url,
                payload,
                float(self.config.timeout_seconds),
            )
        except error.HTTPError as exc:
            self.logger.warning("telegram delivery failed event=%s status=%s", event_type, exc.code)
            return TelegramSendResult(
                event_type=event_type,
                correlation_id=correlation_id,
                attempted_at=attempted_at,
                delivered=False,
                suppressed=False,
                chat_id=self.config.chat_id,
                status_code=int(exc.code),
                error=str(exc),
                response_payload={"publisher": publisher_status, "delivery_gate": delivery_gate},
            )
        except Exception as exc:  # pragma: no cover - network/runtime dependent
            self.logger.warning("telegram delivery failed event=%s error=%s", event_type, exc)
            return TelegramSendResult(
                event_type=event_type,
                correlation_id=correlation_id,
                attempted_at=attempted_at,
                delivered=False,
                suppressed=False,
                chat_id=self.config.chat_id,
                error=str(exc),
                response_payload={"publisher": publisher_status, "delivery_gate": delivery_gate},
            )

        delivered = bool(response_payload.get("ok", False)) and 200 <= status_code < 300
        if delivered:
            self.logger.info("telegram delivered event=%s correlation=%s", event_type, correlation_id)
        else:
            self.logger.warning(
                "telegram response not ok event=%s status=%s payload=%s",
                event_type,
                status_code,
                response_payload,
            )
        return TelegramSendResult(
            event_type=event_type,
            correlation_id=correlation_id,
            attempted_at=attempted_at,
            delivered=delivered,
            suppressed=False,
            chat_id=self.config.chat_id,
            status_code=status_code,
            error=None if delivered else "TELEGRAM_RESPONSE_NOT_OK",
            response_payload={
                **response_payload,
                "publisher": publisher_status,
                "delivery_gate": delivery_gate,
            },
        )

    def should_emit_heartbeat(self, *, now: datetime | None = None) -> bool:
        reference = ensure_utc(now or utc_now())
        if self._last_heartbeat_at is None:
            return True
        elapsed = (reference - self._last_heartbeat_at).total_seconds()
        return elapsed >= max(self.config.heartbeat_interval_seconds, 1)

    def mark_heartbeat_sent(self, *, now: datetime | None = None) -> None:
        self._last_heartbeat_at = ensure_utc(now or utc_now())

    def publisher_status(self, *, now: datetime | None = None) -> dict[str, Any]:
        reference = ensure_utc(now or utc_now())
        selected_mode = self._selected_operator_mode()
        selected_runtime_mode = selected_operator_mode_to_runtime(selected_mode)
        if not self.config.single_runtime_publisher:
            return {
                "single_runtime_publisher": False,
                "publisher_active": True,
                "runtime_mode": normalize_runtime_mode_label(self.config.runtime_mode),
                "pid": os.getpid(),
                "lease_seconds": 0,
                "last_seen_at": reference.isoformat(),
                "lease_expires_at": reference.isoformat(),
                "owned_by_current_process": True,
                "selected_operator_mode": selected_mode,
                "selected_runtime_mode": selected_runtime_mode,
            }
        lease_status = inspect_telegram_publisher_lease(
            lease_path=self.config.publisher_lease_path,
            reference=reference,
            selected_mode=selected_mode,
            current_chat_id=self.config.chat_id,
        )
        if lease_status is None:
            return {
                "single_runtime_publisher": True,
                "publisher_active": False,
                "runtime_mode": None,
                "pid": None,
                "lease_seconds": int(max(self.config.publisher_lease_seconds, 1)),
                "last_seen_at": None,
                "lease_expires_at": None,
                "owned_by_current_process": False,
                "selected_operator_mode": selected_mode,
                "selected_runtime_mode": selected_runtime_mode,
            }
        return {
            "single_runtime_publisher": True,
            "publisher_active": bool(lease_status["publisher_active"]),
            "runtime_mode": lease_status["runtime_mode"],
            "pid": lease_status["pid"],
            "lease_seconds": lease_status["lease_seconds"],
            "last_seen_at": lease_status["last_seen_at"],
            "lease_expires_at": lease_status["lease_expires_at"],
            "owned_by_current_process": bool(
                lease_status["publisher_active"]
                and lease_status["pid"] == os.getpid()
                and lease_status["runtime_mode"] == normalize_runtime_mode_label(self.config.runtime_mode)
            ),
            "selected_operator_mode": lease_status["selected_operator_mode"],
            "selected_runtime_mode": lease_status["selected_runtime_mode"],
            "owner_process_alive": lease_status["owner_process_alive"],
            "owner_mode_selected": lease_status["owner_mode_selected"],
            "chat_eligible": lease_status["chat_eligible"],
            "stale_reason": lease_status["stale_reason"],
        }

    def _claim_publisher(self, *, reference: datetime, event_type: str, selected_mode: str | None) -> dict[str, Any]:
        normalized_reference = ensure_utc(reference)
        current_mode = normalize_runtime_mode_label(self.config.runtime_mode)
        if not self.config.single_runtime_publisher:
            return {
                "allowed": True,
                "single_runtime_publisher": False,
                "runtime_mode": current_mode,
                "pid": os.getpid(),
                "event_type": event_type,
            }
        lease_status = inspect_telegram_publisher_lease(
            lease_path=self.config.publisher_lease_path,
            reference=normalized_reference,
            selected_mode=selected_mode,
            current_chat_id=self.config.chat_id,
        )
        if lease_status is not None and not lease_status["publisher_active"]:
            self._remove_stale_publisher_lease()
            lease_status = None
        if (
            lease_status is not None
            and lease_status["publisher_active"]
            and lease_status["pid"] == os.getpid()
            and lease_status["runtime_mode"] == current_mode
        ):
            self._write_publisher_lease(
                reference=normalized_reference,
                event_type=event_type,
            )
            return {
                "allowed": True,
                "single_runtime_publisher": True,
                "runtime_mode": current_mode,
                "pid": os.getpid(),
                "event_type": event_type,
                "owned_by_current_process": True,
            }
        if lease_status is not None and lease_status["publisher_active"]:
            return {
                "allowed": False,
                "single_runtime_publisher": True,
                "runtime_mode": lease_status["runtime_mode"],
                "pid": lease_status["pid"],
                "event_type": event_type,
                "last_seen_at": lease_status["last_seen_at"],
                "lease_expires_at": lease_status["lease_expires_at"],
                "owned_by_current_process": False,
                "selected_operator_mode": lease_status["selected_operator_mode"],
                "selected_runtime_mode": lease_status["selected_runtime_mode"],
            }
        self._write_publisher_lease(
            reference=normalized_reference,
            event_type=event_type,
        )
        return {
            "allowed": True,
            "single_runtime_publisher": True,
            "runtime_mode": current_mode,
            "pid": os.getpid(),
            "event_type": event_type,
            "owned_by_current_process": True,
            "selected_operator_mode": selected_mode,
            "selected_runtime_mode": selected_operator_mode_to_runtime(selected_mode),
        }

    def _write_publisher_lease(self, *, reference: datetime, event_type: str) -> None:
        path = self.config.publisher_lease_path
        if path is None:
            return
        payload = {
            "runtime_mode": normalize_runtime_mode_label(self.config.runtime_mode),
            "pid": os.getpid(),
            "chat_id": self.config.chat_id,
            "lease_seconds": int(max(self.config.publisher_lease_seconds, 1)),
            "last_seen_at": ensure_utc(reference).isoformat(),
            "last_event_type": event_type,
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = path.with_suffix(".tmp")
        temp_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        temp_path.replace(path)

    def _read_publisher_lease(self) -> dict[str, Any] | None:
        path = self.config.publisher_lease_path
        if path is None or not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return payload if isinstance(payload, dict) else None

    def _selected_operator_mode(self) -> str | None:
        return read_selected_operator_mode(self.config.runtime_mode_state_path)

    def _evaluate_delivery_gate(
        self,
        *,
        event_type: str,
        event_class: str | None,
        event_origin: str,
        source_runtime_mode: str,
        occurred_at: datetime,
        attempted_at: datetime,
        selected_mode: str | None,
    ) -> dict[str, Any]:
        selected_runtime_mode = selected_operator_mode_to_runtime(selected_mode)
        event_age_seconds = max(0.0, (attempted_at - occurred_at).total_seconds())
        gate = {
            "allowed": True,
            "reason_code": "DELIVERY_ALLOWED",
            "event_type": event_type,
            "event_class": event_class or event_type,
            "event_origin": str(event_origin or "live"),
            "source_runtime_mode": source_runtime_mode,
            "selected_operator_mode": selected_mode,
            "selected_runtime_mode": selected_runtime_mode,
            "event_age_seconds": round(event_age_seconds, 3),
            "event_timestamp": occurred_at.isoformat(),
            "chat_eligibility": "AUTHORIZED_OPERATOR_CHAT" if self.config.configured else "CHAT_NOT_CONFIGURED",
        }
        if (
            self.config.suppress_replay_events
            and event_class_requires_freshness_gate(event_class or event_type)
            and event_age_seconds > float(max(self.config.event_max_age_seconds, 1))
        ):
            gate["allowed"] = False
            gate["reason_code"] = "EVENT_TOO_OLD_FOR_TELEGRAM"
            gate["event_origin"] = "stale_or_replay"
            return gate
        if selected_mode is not None and not runtime_mode_allowed_for_operator_mode(
            runtime_mode=source_runtime_mode,
            selected_mode=selected_mode,
        ):
            gate["allowed"] = False
            gate["reason_code"] = "RUNTIME_MODE_NOT_SELECTED"
            return gate
        return gate

    def _cleanup_stale_publisher_lease(self, *, reference: datetime) -> None:
        lease_status = inspect_telegram_publisher_lease(
            lease_path=self.config.publisher_lease_path,
            reference=ensure_utc(reference),
            selected_mode=self._selected_operator_mode(),
            current_chat_id=self.config.chat_id,
        )
        if lease_status is None or lease_status["publisher_active"]:
            return
        self._remove_stale_publisher_lease()

    def _remove_stale_publisher_lease(self) -> None:
        path = self.config.publisher_lease_path
        if path is None or not path.exists():
            return
        try:
            path.unlink()
        except OSError:
            return


__all__ = [
    "default_telegram_notification_state_path",
    "default_telegram_publisher_lease_path",
    "event_class_requires_freshness_gate",
    "inspect_telegram_publisher_lease",
    "normalize_runtime_mode_label",
    "parse_telegram_datetime",
    "process_is_alive",
    "read_selected_operator_mode",
    "resolve_telegram_runtime_root",
    "runtime_mode_allowed_for_operator_mode",
    "selected_operator_mode_to_runtime",
    "TelegramNotificationConfig",
    "TelegramNotifier",
    "TelegramSendResult",
    "TransportCallable",
]
