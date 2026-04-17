"""Collectors for approved headline sources used by the bounded news gate."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import json
import logging
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _parse_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return _ensure_utc(value)
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), tz=UTC)
    if isinstance(value, str):
        normalized = value.replace("Z", "+00:00")
        return _ensure_utc(datetime.fromisoformat(normalized))
    raise TypeError(f"Unsupported datetime value: {value!r}")


@dataclass(frozen=True, slots=True)
class CollectedHeadline:
    """Raw headline record fetched from an approved source."""

    source: str
    headline_id: str
    title: str
    published_at: datetime
    url: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "published_at", _ensure_utc(self.published_at))

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "headline_id": self.headline_id,
            "title": self.title,
            "published_at": self.published_at.isoformat(),
            "url": self.url,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True, slots=True)
class HeadlineCollectionStatus:
    """Summary of one collection attempt across all approved sources."""

    collected_at: datetime
    total_sources: int
    successful_sources: int
    failed_sources: int
    collected_headlines: int
    reason_codes: tuple[str, ...] = ()
    failed_source_names: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "collected_at", _ensure_utc(self.collected_at))

    @property
    def available(self) -> bool:
        if self.total_sources <= 0:
            return True
        return self.successful_sources > 0 and self.failed_sources < self.total_sources

    @property
    def fully_unavailable(self) -> bool:
        return self.total_sources > 0 and self.successful_sources == 0 and self.failed_sources > 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "collected_at": self.collected_at.isoformat(),
            "total_sources": self.total_sources,
            "successful_sources": self.successful_sources,
            "failed_sources": self.failed_sources,
            "collected_headlines": self.collected_headlines,
            "reason_codes": list(self.reason_codes),
            "failed_source_names": list(self.failed_source_names),
            "available": self.available,
            "fully_unavailable": self.fully_unavailable,
        }


@dataclass(frozen=True, slots=True)
class HeadlineSourceHealth:
    """Operator-friendly health summary for one configured headline source."""

    source_name: str
    source_type: str
    state: str
    headline_count: int
    newest_headline_at: datetime | None = None
    reason_codes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.newest_headline_at is not None:
            object.__setattr__(self, "newest_headline_at", _ensure_utc(self.newest_headline_at))

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_name": self.source_name,
            "source_type": self.source_type,
            "state": self.state,
            "headline_count": self.headline_count,
            "newest_headline_at": (
                self.newest_headline_at.isoformat() if self.newest_headline_at is not None else None
            ),
            "reason_codes": list(self.reason_codes),
        }


class ApprovedHeadlineSource(ABC):
    """Base contract for one approved headline source."""

    source_name: str

    @abstractmethod
    def fetch_recent(
        self,
        *,
        as_of: datetime,
        lookback_minutes: int,
        limit: int,
    ) -> list[CollectedHeadline]:
        """Return recent headlines from one source."""


class InMemoryHeadlineSource(ApprovedHeadlineSource):
    """Simple source used by tests, demos, and offline validation."""

    def __init__(self, source_name: str, headlines: list[CollectedHeadline] | None = None) -> None:
        self.source_name = source_name
        self._headlines = list(headlines or [])

    def fetch_recent(
        self,
        *,
        as_of: datetime,
        lookback_minutes: int,
        limit: int,
    ) -> list[CollectedHeadline]:
        floor = _ensure_utc(as_of) - timedelta(minutes=lookback_minutes)
        recent = [
            headline
            for headline in self._headlines
            if floor <= headline.published_at <= as_of
        ]
        recent.sort(key=lambda item: item.published_at, reverse=True)
        return recent[:limit]


class JsonFileHeadlineSource(ApprovedHeadlineSource):
    """Reads headline records from a local JSON file."""

    def __init__(self, source_name: str, path: Path) -> None:
        self.source_name = source_name
        self.path = path

    def fetch_recent(
        self,
        *,
        as_of: datetime,
        lookback_minutes: int,
        limit: int,
    ) -> list[CollectedHeadline]:
        if not self.path.exists():
            return []
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(payload, list):
            raise ValueError(f"Headline source file must contain a JSON list: {self.path}")
        floor = _ensure_utc(as_of) - timedelta(minutes=lookback_minutes)
        headlines: list[CollectedHeadline] = []
        for index, record in enumerate(payload):
            if not isinstance(record, dict):
                raise ValueError(f"Headline record at index {index} is not a JSON object.")
            published_at = _parse_datetime(record["published_at"])
            if not (floor <= published_at <= as_of):
                continue
            headlines.append(
                CollectedHeadline(
                    source=self.source_name,
                    headline_id=str(record.get("headline_id") or f"{self.source_name}-{index}"),
                    title=str(record["title"]),
                    published_at=published_at,
                    url=str(record["url"]) if record.get("url") else None,
                    metadata=dict(record.get("metadata", {})),
                )
            )
        headlines.sort(key=lambda item: item.published_at, reverse=True)
        return headlines[:limit]


class HttpJsonHeadlineSource(ApprovedHeadlineSource):
    """Fetches headlines from a JSON endpoint using only the standard library."""

    def __init__(
        self,
        source_name: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout_seconds: float = 5.0,
    ) -> None:
        self.source_name = source_name
        self.url = url
        self.headers = dict(headers or {})
        self.timeout_seconds = timeout_seconds

    def fetch_recent(
        self,
        *,
        as_of: datetime,
        lookback_minutes: int,
        limit: int,
    ) -> list[CollectedHeadline]:
        request = Request(self.url, headers=self.headers)
        with urlopen(request, timeout=self.timeout_seconds) as response:  # noqa: S310
            payload = json.loads(response.read().decode("utf-8"))
        if not isinstance(payload, list):
            raise ValueError("HTTP headline source payload must be a JSON list.")

        floor = _ensure_utc(as_of) - timedelta(minutes=lookback_minutes)
        headlines: list[CollectedHeadline] = []
        for index, record in enumerate(payload):
            if not isinstance(record, dict):
                continue
            published_at = _parse_datetime(record["published_at"])
            if not (floor <= published_at <= as_of):
                continue
            headlines.append(
                CollectedHeadline(
                    source=self.source_name,
                    headline_id=str(record.get("headline_id") or f"{self.source_name}-{index}"),
                    title=str(record["title"]),
                    published_at=published_at,
                    url=str(record["url"]) if record.get("url") else None,
                    metadata=dict(record.get("metadata", {})),
                )
            )
        headlines.sort(key=lambda item: item.published_at, reverse=True)
        return headlines[:limit]


class HeadlineCollector:
    """Collects and deduplicates recent headlines from approved sources."""

    def __init__(
        self,
        sources: list[ApprovedHeadlineSource] | None = None,
        *,
        approved_sources: list[str] | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self.sources = list(sources or [])
        self.approved_sources = {source.lower() for source in approved_sources or []}
        self.logger = logger or logging.getLogger("xm_bot.news.collector")
        self._last_collection_status = HeadlineCollectionStatus(
            collected_at=datetime.now(UTC),
            total_sources=0,
            successful_sources=0,
            failed_sources=0,
            collected_headlines=0,
        )

    def add_source(self, source: ApprovedHeadlineSource) -> None:
        self.sources.append(source)

    def collect_recent(
        self,
        *,
        as_of: datetime,
        lookback_minutes: int,
        per_source_limit: int,
    ) -> list[CollectedHeadline]:
        reference = _ensure_utc(as_of)
        deduped: dict[tuple[str, str], CollectedHeadline] = {}
        total_sources = 0
        successful_sources = 0
        failed_sources = 0
        failed_source_names: list[str] = []
        reason_codes: list[str] = []

        for source in self.sources:
            if self.approved_sources and source.source_name.lower() not in self.approved_sources:
                self.logger.warning("Skipping unapproved headline source: %s", source.source_name)
                continue
            total_sources += 1
            try:
                headlines = source.fetch_recent(
                    as_of=reference,
                    lookback_minutes=lookback_minutes,
                    limit=per_source_limit,
                )
            except Exception as exc:  # pragma: no cover - defensive integration path
                self.logger.warning("Headline source %s failed: %s", source.source_name, exc)
                failed_sources += 1
                failed_source_names.append(source.source_name)
                reason_codes.append("HEADLINE_SOURCE_FAILED")
                continue
            successful_sources += 1

            for headline in headlines:
                key = (headline.source, headline.headline_id)
                current = deduped.get(key)
                if current is None or headline.published_at > current.published_at:
                    deduped[key] = headline

        headlines = sorted(deduped.values(), key=lambda item: item.published_at, reverse=True)
        if total_sources > 0 and successful_sources == 0 and failed_sources > 0:
            reason_codes.append("NEWS_COLLECTOR_UNAVAILABLE")
        self._last_collection_status = HeadlineCollectionStatus(
            collected_at=reference,
            total_sources=total_sources,
            successful_sources=successful_sources,
            failed_sources=failed_sources,
            collected_headlines=len(headlines),
            reason_codes=tuple(dict.fromkeys(reason_codes)),
            failed_source_names=tuple(dict.fromkeys(failed_source_names)),
        )
        return headlines

    @property
    def last_collection_status(self) -> HeadlineCollectionStatus:
        return self._last_collection_status


def assess_headline_source_health(
    source: ApprovedHeadlineSource,
    *,
    as_of: datetime,
    stale_after_minutes: int,
) -> HeadlineSourceHealth:
    """Inspect one source to classify it as empty, stale, healthy, or missing."""

    reference = _ensure_utc(as_of)
    stale_floor = reference - timedelta(minutes=max(stale_after_minutes, 1))
    source_type = type(source).__name__

    def _healthy_state(headlines: list[CollectedHeadline]) -> HeadlineSourceHealth:
        if not headlines:
            return HeadlineSourceHealth(
                source_name=source.source_name,
                source_type=source_type,
                state="EMPTY_HEALTHY",
                headline_count=0,
                reason_codes=("SOURCE_EMPTY",),
            )
        newest = max(item.published_at for item in headlines)
        if newest < stale_floor:
            return HeadlineSourceHealth(
                source_name=source.source_name,
                source_type=source_type,
                state="STALE_SOURCE",
                headline_count=len(headlines),
                newest_headline_at=newest,
                reason_codes=("SOURCE_STALE",),
            )
        return HeadlineSourceHealth(
            source_name=source.source_name,
            source_type=source_type,
            state="POPULATED_HEALTHY",
            headline_count=len(headlines),
            newest_headline_at=newest,
            reason_codes=("SOURCE_POPULATED",),
        )

    try:
        if isinstance(source, JsonFileHeadlineSource):
            if not source.path.exists():
                return HeadlineSourceHealth(
                    source_name=source.source_name,
                    source_type=source_type,
                    state="SOURCE_NOT_POPULATED",
                    headline_count=0,
                    reason_codes=("SOURCE_FILE_MISSING",),
                )
            payload = json.loads(source.path.read_text(encoding="utf-8"))
            if not isinstance(payload, list):
                return HeadlineSourceHealth(
                    source_name=source.source_name,
                    source_type=source_type,
                    state="SOURCE_INVALID",
                    headline_count=0,
                    reason_codes=("SOURCE_PAYLOAD_INVALID",),
                )
            headlines: list[CollectedHeadline] = []
            for index, record in enumerate(payload):
                if not isinstance(record, dict):
                    continue
                try:
                    published_at = _parse_datetime(record["published_at"])
                except Exception:
                    continue
                headlines.append(
                    CollectedHeadline(
                        source=source.source_name,
                        headline_id=str(record.get("headline_id") or f"{source.source_name}-{index}"),
                        title=str(record.get("title") or ""),
                        published_at=published_at,
                        url=str(record["url"]) if record.get("url") else None,
                        metadata=dict(record.get("metadata", {})),
                    )
                )
            return _healthy_state(headlines)

        if isinstance(source, InMemoryHeadlineSource):
            return _healthy_state(list(source._headlines))  # noqa: SLF001
    except Exception:
        return HeadlineSourceHealth(
            source_name=source.source_name,
            source_type=source_type,
            state="SOURCE_INVALID",
            headline_count=0,
            reason_codes=("SOURCE_PAYLOAD_INVALID",),
        )

    return HeadlineSourceHealth(
        source_name=source.source_name,
        source_type=source_type,
        state="REMOTE_UNPROBED",
        headline_count=0,
        reason_codes=("SOURCE_REMOTE_UNPROBED",),
    )
