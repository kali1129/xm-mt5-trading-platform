"""Bounded exponential backoff policy for degraded LLM operations."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class RetrySchedule:
    """One deterministic retry schedule entry."""

    attempt: int
    delay_seconds: float
    retry_at: datetime

    def __post_init__(self) -> None:
        normalized = self.retry_at.astimezone(UTC) if self.retry_at.tzinfo is not None else self.retry_at.replace(tzinfo=UTC)
        object.__setattr__(self, "retry_at", normalized)

    def to_dict(self) -> dict[str, object]:
        return {
            "attempt": self.attempt,
            "delay_seconds": self.delay_seconds,
            "retry_at": self.retry_at.isoformat(),
        }


@dataclass(frozen=True, slots=True)
class BoundedExponentialBackoffPolicy:
    """Retry policy with bounded exponential delays and explicit retryable reasons."""

    max_attempts: int = 2
    initial_delay_seconds: float = 1.0
    multiplier: float = 2.0
    max_delay_seconds: float = 8.0
    retryable_reason_codes: tuple[str, ...] = field(
        default_factory=lambda: ("RATE_LIMIT", "TIMEOUT")
    )

    def __post_init__(self) -> None:
        if self.max_attempts <= 0:
            raise ValueError("max_attempts must be positive.")
        if self.initial_delay_seconds < 0:
            raise ValueError("initial_delay_seconds must be zero or positive.")
        if self.multiplier < 1.0:
            raise ValueError("multiplier must be at least 1.0.")
        if self.max_delay_seconds < 0:
            raise ValueError("max_delay_seconds must be zero or positive.")

    def should_retry(self, reason_code: str, *, attempt: int) -> bool:
        if attempt >= self.max_attempts:
            return False
        return reason_code in self.retryable_reason_codes

    def delay_for_attempt(self, attempt: int) -> float:
        if attempt <= 0:
            return 0.0
        delay = self.initial_delay_seconds * (self.multiplier ** (attempt - 1))
        return min(delay, self.max_delay_seconds)

    def schedule(self, attempt: int, *, now: datetime | None = None) -> RetrySchedule:
        timestamp = now or _utc_now()
        delay_seconds = self.delay_for_attempt(attempt)
        retry_at = timestamp + timedelta(seconds=delay_seconds)
        return RetrySchedule(
            attempt=attempt,
            delay_seconds=delay_seconds,
            retry_at=retry_at.astimezone(UTC),
        )
