"""SQLite-based audit store."""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import asdict, is_dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any

from common.clock import utc_now
from common.models import AuditEvent


def _json_default(value: Any) -> Any:
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"Object of type {type(value)!r} is not JSON serializable")


class SQLiteAuditStore:
    """Small, append-only SQLite store used for audits and replay."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._connection = sqlite3.connect(self.db_path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        with self._connection:
            self._connection.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    trace_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    level TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )

    def record_event(self, event: AuditEvent) -> None:
        """Persist one audit event."""

        payload_json = json.dumps(event.payload, default=_json_default, sort_keys=True)
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO audit_events (created_at, trace_id, event_type, level, payload_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    event.created_at.isoformat(),
                    event.trace_id,
                    event.event_type,
                    event.level,
                    payload_json,
                ),
            )

    def record_payload(
        self,
        event_type: str,
        trace_id: str,
        payload: dict[str, Any],
        level: str = "INFO",
    ) -> None:
        """Convenience wrapper for generic payload storage."""

        self.record_event(
            AuditEvent(
                event_type=event_type,
                trace_id=trace_id,
                payload=payload,
                created_at=utc_now(),
                level=level,
            )
        )

    def list_recent(self, limit: int = 50) -> list[sqlite3.Row]:
        """Fetch recent audit events for debugging and tests."""

        cursor = self._connection.execute(
            """
            SELECT created_at, trace_id, event_type, level, payload_json
            FROM audit_events
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        )
        return list(cursor.fetchall())

    def close(self) -> None:
        self._connection.close()
