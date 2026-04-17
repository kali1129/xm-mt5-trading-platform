"""Deterministic event-calendar helpers for pre-trade gating."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Iterable

from common.enums import ImpactLevel
from common.models import NewsEvent


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class CalendarEvent:
    """One scheduled macro event relevant to one or more assets."""

    event_id: str
    title: str
    timestamp: datetime
    impact_level: ImpactLevel
    symbols: tuple[str, ...] = ()
    asset_classes: tuple[str, ...] = ()
    macro_theme: str | None = None
    source: str = "calendar"
    window_before_minutes: int = 30
    window_after_minutes: int = 30

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", _ensure_utc(self.timestamp))

    def applies_to(self, symbol: str, *, asset_class: str | None = None) -> bool:
        normalized_symbol = symbol.upper()
        if self.symbols and normalized_symbol in self.symbols:
            return True
        if self.asset_classes and asset_class is not None and asset_class.upper() in self.asset_classes:
            return True
        return not self.symbols and not self.asset_classes

    def to_dict(self) -> dict[str, object]:
        return {
            "event_id": self.event_id,
            "title": self.title,
            "timestamp": self.timestamp.isoformat(),
            "impact_level": self.impact_level.value,
            "symbols": list(self.symbols),
            "asset_classes": list(self.asset_classes),
            "macro_theme": self.macro_theme,
            "source": self.source,
            "window_before_minutes": self.window_before_minutes,
            "window_after_minutes": self.window_after_minutes,
        }


@dataclass(frozen=True, slots=True)
class EventWindow:
    """Active or upcoming gating window around a scheduled event."""

    event: CalendarEvent
    starts_at: datetime
    ends_at: datetime
    minutes_until_event: float
    active: bool

    def __post_init__(self) -> None:
        object.__setattr__(self, "starts_at", _ensure_utc(self.starts_at))
        object.__setattr__(self, "ends_at", _ensure_utc(self.ends_at))

    def to_dict(self) -> dict[str, object]:
        return {
            "event": self.event.to_dict(),
            "starts_at": self.starts_at.isoformat(),
            "ends_at": self.ends_at.isoformat(),
            "minutes_until_event": self.minutes_until_event,
            "active": self.active,
        }


class EventCalendar:
    """Filters scheduled events into actionable windows for one symbol."""

    def __init__(self, events: Iterable[CalendarEvent] | None = None) -> None:
        self.events = list(events or [])

    @classmethod
    def from_news_events(
        cls,
        events: Iterable[NewsEvent],
        *,
        default_before_minutes: int,
        default_after_minutes: int,
    ) -> "EventCalendar":
        calendar_events = [
            CalendarEvent(
                event_id=f"event-{index:04d}",
                title=event.title,
                timestamp=event.timestamp,
                impact_level=event.impact,
                symbols=tuple(symbol.upper() for symbol in event.symbols),
                source="news_event",
                window_before_minutes=default_before_minutes,
                window_after_minutes=default_after_minutes,
            )
            for index, event in enumerate(events)
        ]
        return cls(calendar_events)

    def extend(self, events: Iterable[CalendarEvent]) -> None:
        self.events.extend(events)

    def windows_for_symbol(
        self,
        *,
        as_of: datetime,
        symbol: str,
        asset_class: str | None = None,
    ) -> list[EventWindow]:
        reference = _ensure_utc(as_of)
        windows: list[EventWindow] = []
        for event in self.events:
            if not event.applies_to(symbol, asset_class=asset_class):
                continue
            starts_at = event.timestamp - timedelta(minutes=event.window_before_minutes)
            ends_at = event.timestamp + timedelta(minutes=event.window_after_minutes)
            minutes_until_event = (event.timestamp - reference).total_seconds() / 60.0
            active = starts_at <= reference <= ends_at
            if reference > ends_at:
                continue
            windows.append(
                EventWindow(
                    event=event,
                    starts_at=starts_at,
                    ends_at=ends_at,
                    minutes_until_event=minutes_until_event,
                    active=active,
                )
            )
        windows.sort(key=lambda item: (not item.active, abs(item.minutes_until_event)))
        return windows
