"""Deterministic Telegram notification throttling and status state."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
import json
from pathlib import Path

from common.clock import ensure_utc, utc_now


class NotificationMode(StrEnum):
    QUIET = "QUIET"
    NORMAL = "NORMAL"
    VERBOSE = "VERBOSE"


@dataclass(frozen=True, slots=True)
class NotificationGovernorConfig:
    mode: NotificationMode = NotificationMode.NORMAL
    max_messages_per_hour_per_chat: int = 24
    summary_event_classes: tuple[str, ...] = ("live_summary",)
    cooldown_seconds_by_class: dict[str, int] = field(
        default_factory=lambda: {
            "failover": 1800,
            "blocked_trade": 1800,
            "live_summary": 3600,
            "demo_summary": 14400,
            "paper_summary": 14400,
            "summary": 3600,
            "panel_refresh": 120,
            "reconciliation": 1800,
            "codex_auth": 60,
            "market_focus": 300,
        }
    )
    state_path: Path | None = None

    def cooldown_for_class(self, event_class: str, override_seconds: float | None = None) -> float:
        if override_seconds is not None:
            return max(float(override_seconds), 1.0)
        return float(self.cooldown_seconds_by_class.get(event_class, 300))


@dataclass(slots=True)
class NotificationClassState:
    current_fingerprint: str | None = None
    current_severity: str | None = None
    last_sent_fingerprint: str | None = None
    last_sent_severity: str | None = None
    last_sent_at: datetime | None = None
    suppressed_count: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "current_fingerprint": self.current_fingerprint,
            "current_severity": self.current_severity,
            "last_sent_fingerprint": self.last_sent_fingerprint,
            "last_sent_severity": self.last_sent_severity,
            "last_sent_at": None if self.last_sent_at is None else self.last_sent_at.isoformat(),
            "suppressed_count": self.suppressed_count,
        }


@dataclass(frozen=True, slots=True)
class NotificationDecision:
    should_send: bool
    event_class: str
    fingerprint: str
    severity: str
    reason_code: str
    suppressed_count: int = 0


class TelegramNotificationGovernor:
    """Keeps Telegram notifications useful and bounded for operators."""

    _PRIORITY_CLASSES = {"trade"}

    def __init__(self, config: NotificationGovernorConfig) -> None:
        self.config = config
        self._states: dict[str, NotificationClassState] = {}
        self._sent_timestamps: deque[datetime] = deque()
        self._suppressed_total = 0
        self._suppressed_by_class: dict[str, int] = {}
        self._suppressed_since_digest = 0
        self._suppressed_by_class_since_digest: dict[str, int] = {}
        self._last_notification_reason = "INITIALIZED"
        self._last_notification_at: datetime | None = None
        self._load_state()

    def evaluate(
        self,
        *,
        event_class: str,
        fingerprint: str,
        severity: str,
        reference: datetime,
        cooldown_seconds: float | None = None,
        priority: bool = False,
    ) -> NotificationDecision:
        normalized_reference = ensure_utc(reference)
        normalized_severity = str(severity or "INFO").upper()
        state = self._states.setdefault(event_class, NotificationClassState())
        state_changed = (
            state.current_fingerprint != fingerprint or state.current_severity != normalized_severity
        )
        if state_changed:
            state.current_fingerprint = fingerprint
            state.current_severity = normalized_severity
            state.suppressed_count = 0

        if not self._mode_allows(event_class=event_class, severity=normalized_severity, priority=priority):
            self._record_suppression(event_class=event_class, state=state, reason_code="MODE_SUPPRESSED")
            return NotificationDecision(
                should_send=False,
                event_class=event_class,
                fingerprint=fingerprint,
                severity=normalized_severity,
                reason_code="MODE_SUPPRESSED",
                suppressed_count=state.suppressed_count,
            )

        if not priority and self._hits_message_cap(normalized_reference):
            self._record_suppression(event_class=event_class, state=state, reason_code="MESSAGE_CAP_REACHED")
            return NotificationDecision(
                should_send=False,
                event_class=event_class,
                fingerprint=fingerprint,
                severity=normalized_severity,
                reason_code="MESSAGE_CAP_REACHED",
                suppressed_count=state.suppressed_count,
            )

        cooldown = self.config.cooldown_for_class(event_class, override_seconds=cooldown_seconds)
        last_sent_at = state.last_sent_at
        identical_to_last_sent = (
            state.last_sent_fingerprint == fingerprint and state.last_sent_severity == normalized_severity
        )
        if identical_to_last_sent and last_sent_at is not None:
            elapsed = (normalized_reference - last_sent_at).total_seconds()
            if elapsed < cooldown:
                self._record_suppression(
                    event_class=event_class,
                    state=state,
                    reason_code="DUPLICATE_NOTIFICATION_COOLDOWN",
                )
                return NotificationDecision(
                    should_send=False,
                    event_class=event_class,
                    fingerprint=fingerprint,
                    severity=normalized_severity,
                    reason_code="DUPLICATE_NOTIFICATION_COOLDOWN",
                    suppressed_count=state.suppressed_count,
                )

        reason_code = "STATE_CHANGED" if state_changed or not identical_to_last_sent else "COOLDOWN_EXPIRED"
        self._last_notification_reason = reason_code
        self._persist_state()
        return NotificationDecision(
            should_send=True,
            event_class=event_class,
            fingerprint=fingerprint,
            severity=normalized_severity,
            reason_code=reason_code,
            suppressed_count=state.suppressed_count,
        )

    def mark_sent(
        self,
        *,
        event_class: str,
        fingerprint: str,
        severity: str,
        sent_at: datetime,
        digest_event: bool = False,
    ) -> None:
        normalized_sent_at = ensure_utc(sent_at)
        normalized_severity = str(severity or "INFO").upper()
        state = self._states.setdefault(event_class, NotificationClassState())
        state.current_fingerprint = fingerprint
        state.current_severity = normalized_severity
        state.last_sent_fingerprint = fingerprint
        state.last_sent_severity = normalized_severity
        state.last_sent_at = normalized_sent_at
        state.suppressed_count = 0
        self._sent_timestamps.append(normalized_sent_at)
        self._trim_sent_window(normalized_sent_at)
        self._last_notification_reason = "DELIVERED"
        self._last_notification_at = normalized_sent_at
        if digest_event:
            self._suppressed_since_digest = 0
            self._suppressed_by_class_since_digest = {}
        self._persist_state()

    def build_digest_snapshot(self) -> dict[str, object]:
        return {
            "suppressed_notifications_count": self._suppressed_total,
            "suppressed_since_last_digest": self._suppressed_since_digest,
            "suppressed_by_class_since_last_digest": dict(self._suppressed_by_class_since_digest),
            "suppressed_by_class_total": dict(self._suppressed_by_class),
            "last_notification_reason": self._last_notification_reason,
            "notification_mode": self.config.mode.value,
            "messages_last_hour": len(self._sent_timestamps),
            "max_messages_per_hour_per_chat": self.config.max_messages_per_hour_per_chat,
        }

    def record_suppression(self, *, event_class: str, reason_code: str) -> None:
        state = self._states.setdefault(event_class, NotificationClassState())
        self._record_suppression(event_class=event_class, state=state, reason_code=reason_code)

    def status(self) -> dict[str, object]:
        return {
            **self.build_digest_snapshot(),
            "last_notification_at": (
                None if self._last_notification_at is None else self._last_notification_at.isoformat()
            ),
            "cooldowns_seconds": dict(self.config.cooldown_seconds_by_class),
            "classes": {key: value.to_dict() for key, value in self._states.items()},
        }

    def _mode_allows(self, *, event_class: str, severity: str, priority: bool) -> bool:
        if priority or event_class in self._PRIORITY_CLASSES:
            return True
        if self.config.mode == NotificationMode.VERBOSE:
            return True
        if self.config.mode == NotificationMode.QUIET:
            return event_class == "failover" and severity in {"ERROR", "CRITICAL"}
        allowed = {"failover", "blocked_trade", "reconciliation", "codex_auth"}
        allowed.update(str(item) for item in self.config.summary_event_classes)
        return event_class in allowed

    def _hits_message_cap(self, reference: datetime) -> bool:
        self._trim_sent_window(reference)
        limit = max(int(self.config.max_messages_per_hour_per_chat), 1)
        return len(self._sent_timestamps) >= limit

    def _trim_sent_window(self, reference: datetime) -> None:
        cutoff = reference - timedelta(hours=1)
        while self._sent_timestamps and self._sent_timestamps[0] < cutoff:
            self._sent_timestamps.popleft()

    def _record_suppression(
        self,
        *,
        event_class: str,
        state: NotificationClassState,
        reason_code: str,
    ) -> None:
        state.suppressed_count += 1
        self._suppressed_total += 1
        self._suppressed_since_digest += 1
        self._suppressed_by_class[event_class] = self._suppressed_by_class.get(event_class, 0) + 1
        self._suppressed_by_class_since_digest[event_class] = (
            self._suppressed_by_class_since_digest.get(event_class, 0) + 1
        )
        self._last_notification_reason = reason_code
        self._persist_state()

    def _load_state(self) -> None:
        path = self.config.state_path
        if path is None or not path.exists():
            return
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        self._suppressed_total = int(payload.get("suppressed_notifications_count", 0))
        self._suppressed_since_digest = int(payload.get("suppressed_since_last_digest", 0))
        self._suppressed_by_class = {
            str(key): int(value) for key, value in dict(payload.get("suppressed_by_class_total", {})).items()
        }
        self._suppressed_by_class_since_digest = {
            str(key): int(value)
            for key, value in dict(payload.get("suppressed_by_class_since_digest", {})).items()
        }
        self._last_notification_reason = str(payload.get("last_notification_reason", "INITIALIZED"))
        last_notification_at = payload.get("last_notification_at")
        if isinstance(last_notification_at, str) and last_notification_at:
            self._last_notification_at = ensure_utc(datetime.fromisoformat(last_notification_at))
        for key, raw_value in dict(payload.get("classes", {})).items():
            if not isinstance(raw_value, dict):
                continue
            last_sent_at = raw_value.get("last_sent_at")
            parsed_last_sent_at = (
                ensure_utc(datetime.fromisoformat(str(last_sent_at)))
                if isinstance(last_sent_at, str) and last_sent_at
                else None
            )
            self._states[str(key)] = NotificationClassState(
                current_fingerprint=raw_value.get("current_fingerprint"),
                current_severity=raw_value.get("current_severity"),
                last_sent_fingerprint=raw_value.get("last_sent_fingerprint"),
                last_sent_severity=raw_value.get("last_sent_severity"),
                last_sent_at=parsed_last_sent_at,
                suppressed_count=int(raw_value.get("suppressed_count", 0)),
            )
        for raw_timestamp in list(payload.get("sent_timestamps", [])):
            if not isinstance(raw_timestamp, str) or not raw_timestamp:
                continue
            try:
                self._sent_timestamps.append(ensure_utc(datetime.fromisoformat(raw_timestamp)))
            except ValueError:
                continue
        if self._cleanup_stale_state(utc_now()):
            self._persist_state()

    def _cleanup_stale_state(self, reference: datetime) -> bool:
        normalized_reference = ensure_utc(reference)
        self._trim_sent_window(normalized_reference)
        max_cooldown_seconds = max(self.config.cooldown_seconds_by_class.values(), default=3600)
        stale_cutoff = normalized_reference - timedelta(seconds=max(max_cooldown_seconds * 2, 21600))
        changed = False
        stale_classes = [
            event_class
            for event_class, state in self._states.items()
            if state.last_sent_at is not None and state.last_sent_at < stale_cutoff
        ]
        for event_class in stale_classes:
            del self._states[event_class]
            changed = True
        if self._last_notification_at is not None and self._last_notification_at < stale_cutoff:
            self._last_notification_at = None
            self._last_notification_reason = "STALE_STATE_CLEARED"
            self._suppressed_since_digest = 0
            self._suppressed_by_class_since_digest = {}
            changed = True
        return changed

    def _persist_state(self) -> None:
        path = self.config.state_path
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = self.status()
        payload["sent_timestamps"] = [item.isoformat() for item in self._sent_timestamps]
        temp_path = path.with_suffix(".tmp")
        temp_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        temp_path.replace(path)


__all__ = [
    "NotificationDecision",
    "NotificationGovernorConfig",
    "NotificationMode",
    "TelegramNotificationGovernor",
]
