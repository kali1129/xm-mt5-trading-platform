"""SQLite-backed reconciliation for MT5 bridge messages and execution attempts."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from decision.decision_contract import DecisionMessage, ExecutionResultMessage, StateMessage


class BridgeReconciliationStore:
    """Persists bridge state, decisions, and execution results for idempotent processing."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(self.db_path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        with self._connection:
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS bridge_states (
                    message_id TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    message_timestamp TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    file_path TEXT
                );

                CREATE TABLE IF NOT EXISTS bridge_decisions (
                    decision_id TEXT PRIMARY KEY,
                    message_id TEXT NOT NULL UNIQUE,
                    state_message_id TEXT,
                    symbol TEXT NOT NULL,
                    action TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    valid_until TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    file_path TEXT
                );

                CREATE TABLE IF NOT EXISTS bridge_results (
                    message_id TEXT PRIMARY KEY,
                    decision_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    file_path TEXT,
                    UNIQUE(decision_id, status, created_at)
                );

                CREATE INDEX IF NOT EXISTS idx_bridge_results_decision_id
                ON bridge_results (decision_id);

                CREATE TABLE IF NOT EXISTS execution_attempts (
                    attempt_id TEXT PRIMARY KEY,
                    decision_id TEXT NOT NULL,
                    trace_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    action TEXT NOT NULL,
                    phase TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_execution_attempts_decision_id
                ON execution_attempts (decision_id);

                CREATE TABLE IF NOT EXISTS execution_outcomes (
                    decision_id TEXT PRIMARY KEY,
                    trace_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS execution_reconciliation (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    decision_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_execution_reconciliation_decision_id
                ON execution_reconciliation (decision_id);

                CREATE TABLE IF NOT EXISTS runtime_watermarks (
                    scope TEXT PRIMARY KEY,
                    watermark_timestamp TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    metadata_json TEXT NOT NULL
                );
                """
            )

    @staticmethod
    def _parse_timestamp(value: str) -> datetime:
        normalized = value.replace("Z", "+00:00")
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)

    @staticmethod
    def _bar_scope(symbol: str, timeframe: str) -> str:
        return f"bar:{symbol.upper()}:{timeframe.upper()}"

    def has_state(self, message_id: str) -> bool:
        cursor = self._connection.execute(
            "SELECT 1 FROM bridge_states WHERE message_id = ? LIMIT 1",
            (message_id,),
        )
        return cursor.fetchone() is not None

    def has_decision(self, decision_id: str) -> bool:
        cursor = self._connection.execute(
            "SELECT 1 FROM bridge_decisions WHERE decision_id = ? LIMIT 1",
            (decision_id,),
        )
        return cursor.fetchone() is not None

    def has_result_message(self, message_id: str) -> bool:
        cursor = self._connection.execute(
            "SELECT 1 FROM bridge_results WHERE message_id = ? LIMIT 1",
            (message_id,),
        )
        return cursor.fetchone() is not None

    def has_execution_decision(self, decision_id: str) -> bool:
        cursor = self._connection.execute(
            "SELECT 1 FROM execution_attempts WHERE decision_id = ? LIMIT 1",
            (decision_id,),
        )
        return cursor.fetchone() is not None

    def record_state(self, message: StateMessage, file_path: str | None = None) -> None:
        payload_json = json.dumps(message.to_dict(), sort_keys=True)
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT OR IGNORE INTO bridge_states (
                    message_id, symbol, timeframe, message_timestamp, created_at, payload_json, file_path
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    message.message_id,
                    message.symbol,
                    message.timeframe,
                    message.timestamp.isoformat(),
                    message.created_at.isoformat(),
                    payload_json,
                    file_path,
                ),
            )

    def record_decision(self, decision: DecisionMessage, file_path: str | None = None) -> None:
        payload_json = json.dumps(decision.to_dict(), sort_keys=True)
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT OR IGNORE INTO bridge_decisions (
                    decision_id, message_id, state_message_id, symbol, action, created_at,
                    valid_until, payload_json, file_path
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    decision.decision_id,
                    decision.message_id,
                    decision.state_message_id,
                    decision.symbol,
                    decision.action.value,
                    decision.created_at.isoformat(),
                    decision.valid_until.isoformat(),
                    payload_json,
                    file_path,
                ),
            )

    def record_result(self, result: ExecutionResultMessage, file_path: str | None = None) -> None:
        payload_json = json.dumps(result.to_dict(), sort_keys=True)
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT OR IGNORE INTO bridge_results (
                    message_id, decision_id, symbol, status, created_at, payload_json, file_path
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    result.message_id,
                    result.decision_id,
                    result.symbol,
                    result.status.value,
                    result.created_at.isoformat(),
                    payload_json,
                    file_path,
                ),
            )

    def get_result_for_decision(self, decision_id: str) -> ExecutionResultMessage | None:
        cursor = self._connection.execute(
            """
            SELECT payload_json
            FROM bridge_results
            WHERE decision_id = ?
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (decision_id,),
        )
        row = cursor.fetchone()
        if row is None:
            return None
        return ExecutionResultMessage.from_dict(json.loads(str(row["payload_json"])))

    def record_execution_attempt(
        self,
        *,
        attempt_id: str,
        decision_id: str,
        trace_id: str,
        symbol: str,
        action: str,
        phase: str,
        created_at: str,
        payload: dict[str, object],
    ) -> None:
        payload_json = json.dumps(payload, sort_keys=True)
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT OR IGNORE INTO execution_attempts (
                    attempt_id, decision_id, trace_id, symbol, action, phase, created_at, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    attempt_id,
                    decision_id,
                    trace_id,
                    symbol,
                    action,
                    phase,
                    created_at,
                    payload_json,
                ),
            )

    def count_execution_attempts(self, decision_id: str) -> int:
        cursor = self._connection.execute(
            "SELECT COUNT(*) AS total FROM execution_attempts WHERE decision_id = ?",
            (decision_id,),
        )
        row = cursor.fetchone()
        return int(row["total"]) if row is not None else 0

    def record_execution_outcome(
        self,
        *,
        decision_id: str,
        trace_id: str,
        symbol: str,
        status: str,
        created_at: str,
        payload: dict[str, object],
    ) -> None:
        payload_json = json.dumps(payload, sort_keys=True)
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT OR REPLACE INTO execution_outcomes (
                    decision_id, trace_id, symbol, status, created_at, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    decision_id,
                    trace_id,
                    symbol,
                    status,
                    created_at,
                    payload_json,
                ),
            )

    def get_execution_outcome(self, decision_id: str) -> dict[str, object] | None:
        cursor = self._connection.execute(
            """
            SELECT payload_json
            FROM execution_outcomes
            WHERE decision_id = ?
            LIMIT 1
            """,
            (decision_id,),
        )
        row = cursor.fetchone()
        if row is None:
            return None
        return json.loads(str(row["payload_json"]))

    def update_execution_outcome_reconciliation(
        self,
        decision_id: str,
        *,
        reconciliation_status: str,
    ) -> bool:
        cursor = self._connection.execute(
            """
            SELECT payload_json
            FROM execution_outcomes
            WHERE decision_id = ?
            LIMIT 1
            """,
            (decision_id,),
        )
        row = cursor.fetchone()
        if row is None:
            return False
        payload = json.loads(str(row["payload_json"]))
        payload["reconciliation_status"] = reconciliation_status
        reason_codes = [
            str(item)
            for item in list(payload.get("reason_codes", []))
            if str(item)
            not in {
                "RECONCILIATION_CONFIRMED",
                "RECONCILIATION_DEFERRED",
                "RECONCILIATION_MISMATCH",
            }
        ]
        reason_codes.append(reconciliation_status)
        payload["reason_codes"] = reason_codes
        payload_json = json.dumps(payload, sort_keys=True)
        with self._lock, self._connection:
            self._connection.execute(
                """
                UPDATE execution_outcomes
                SET payload_json = ?
                WHERE decision_id = ?
                """,
                (
                    payload_json,
                    decision_id,
                ),
            )
        return True

    def get_bridge_decision(self, decision_id: str) -> dict[str, object] | None:
        cursor = self._connection.execute(
            """
            SELECT payload_json
            FROM bridge_decisions
            WHERE decision_id = ?
            LIMIT 1
            """,
            (decision_id,),
        )
        row = cursor.fetchone()
        if row is None:
            return None
        return json.loads(str(row["payload_json"]))

    def record_reconciliation_result(
        self,
        *,
        decision_id: str,
        symbol: str,
        status: str,
        created_at: str,
        payload: dict[str, object],
    ) -> None:
        payload_json = json.dumps({"status": status, **payload}, sort_keys=True)
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO execution_reconciliation (
                    decision_id, symbol, status, created_at, payload_json
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    decision_id,
                    symbol,
                    status,
                    created_at,
                    payload_json,
                ),
            )

    @staticmethod
    def _positions_for_symbol(payload: dict[str, Any], symbol: str) -> tuple[list[dict[str, Any]], set[int], float]:
        positions = [
            position
            for position in list(payload.get("open_positions", []))
            if str(position.get("symbol", "")).upper() == symbol.upper()
        ]
        tickets = {
            int(position.get("ticket", 0))
            for position in positions
            if int(position.get("ticket", 0) or 0) > 0
        }
        total_volume = round(
            sum(float(position.get("volume", 0.0) or 0.0) for position in positions),
            8,
        )
        return positions, tickets, total_volume

    def list_latest_reconciliation_results(
        self,
        *,
        limit: int = 20,
        statuses: tuple[str, ...] | None = None,
    ) -> list[sqlite3.Row]:
        filters = ""
        params: list[object] = []
        if statuses:
            placeholders = ", ".join("?" for _ in statuses)
            filters = f"WHERE r.status IN ({placeholders})"
            params.extend(statuses)
        params.append(limit)
        cursor = self._connection.execute(
            f"""
            WITH latest AS (
                SELECT decision_id, MAX(id) AS latest_id
                FROM execution_reconciliation
                GROUP BY decision_id
            )
            SELECT r.id, r.decision_id, r.symbol, r.status, r.created_at, r.payload_json
            FROM execution_reconciliation AS r
            JOIN latest ON latest.latest_id = r.id
            {filters}
            ORDER BY r.created_at DESC, r.id DESC
            LIMIT ?
            """,
            tuple(params),
        )
        return list(cursor.fetchall())

    def resolve_latest_reconciliation_issues(
        self,
        *,
        limit: int = 20,
        lookahead_seconds: float = 300.0,
    ) -> int:
        resolved = 0
        for row in self.list_latest_reconciliation_results(
            limit=limit,
            statuses=("RECONCILIATION_MISMATCH", "RECONCILIATION_DEFERRED"),
        ):
            if self._resolve_reconciliation_row(row, lookahead_seconds=lookahead_seconds):
                resolved += 1
        return resolved

    def _resolve_reconciliation_row(
        self,
        row: sqlite3.Row,
        *,
        lookahead_seconds: float,
    ) -> bool:
        latest_payload = json.loads(str(row["payload_json"]))
        decision_id = str(row["decision_id"])
        symbol = str(row["symbol"])
        outcome = self.get_execution_outcome(decision_id)
        if outcome is None:
            return False
        if str(outcome.get("status", "")).lower() not in {"filled", "simulated"}:
            return False

        broker_order_id = str(
            outcome.get("broker_order_id")
            or latest_payload.get("broker_order_id")
            or ""
        ).strip() or None
        after_timestamp_raw = str(row["created_at"])
        post_state_message_id = latest_payload.get("post_state_message_id")
        if isinstance(post_state_message_id, str) and post_state_message_id:
            cursor = self._connection.execute(
                """
                SELECT message_timestamp
                FROM bridge_states
                WHERE message_id = ?
                LIMIT 1
                """,
                (post_state_message_id,),
            )
            state_row = cursor.fetchone()
            if state_row is not None:
                after_timestamp_raw = str(state_row["message_timestamp"])

        after_timestamp = self._parse_timestamp(after_timestamp_raw)
        until_timestamp = after_timestamp.replace(tzinfo=UTC) if after_timestamp.tzinfo is None else after_timestamp
        until_timestamp = until_timestamp + timedelta(seconds=max(float(lookahead_seconds), 1.0))
        baseline_volume = float(
            latest_payload.get(
                "post_symbol_volume",
                latest_payload.get("pre_symbol_volume", 0.0),
            )
            or 0.0
        )
        cursor = self._connection.execute(
            """
            SELECT message_id, message_timestamp, payload_json
            FROM bridge_states
            WHERE symbol = ?
              AND message_timestamp > ?
              AND message_timestamp <= ?
            ORDER BY message_timestamp ASC
            """,
            (
                symbol,
                after_timestamp.isoformat(),
                until_timestamp.isoformat(),
            ),
        )
        for state_row in cursor.fetchall():
            state_payload = json.loads(str(state_row["payload_json"]))
            _positions, tickets, total_volume = self._positions_for_symbol(state_payload, symbol)
            broker_order_match = False
            if broker_order_id is not None and broker_order_id.isdigit():
                broker_order_match = int(broker_order_id) in tickets
            volume_match = total_volume > baseline_volume
            if not broker_order_match and not volume_match:
                continue
            status = "RECONCILIATION_CONFIRMED"
            self.record_reconciliation_result(
                decision_id=decision_id,
                symbol=symbol,
                status=status,
                created_at=str(state_row["message_timestamp"]),
                payload={
                    "resolved_from_status": str(row["status"]),
                    "matched_state_message_id": str(state_row["message_id"]),
                    "matched_state_timestamp": str(state_row["message_timestamp"]),
                    "broker_order_id": broker_order_id,
                    "broker_order_match": broker_order_match,
                    "post_symbol_tickets": sorted(tickets),
                    "post_symbol_volume": total_volume,
                    "baseline_symbol_volume": baseline_volume,
                    "resolution": "late_state_match",
                },
            )
            self.update_execution_outcome_reconciliation(
                decision_id,
                reconciliation_status=status,
            )
            return True
        return False

    def list_unreconciled_decisions(self) -> list[sqlite3.Row]:
        cursor = self._connection.execute(
            """
            SELECT d.decision_id, d.symbol, d.action, d.created_at, d.valid_until
            FROM bridge_decisions AS d
            LEFT JOIN bridge_results AS r ON r.decision_id = d.decision_id
            WHERE r.decision_id IS NULL
            ORDER BY d.created_at ASC
            """
        )
        return list(cursor.fetchall())

    def count_unreconciled_decisions(self) -> int:
        cursor = self._connection.execute(
            """
            SELECT COUNT(*) AS total
            FROM bridge_decisions AS d
            LEFT JOIN bridge_results AS r ON r.decision_id = d.decision_id
            WHERE r.decision_id IS NULL
            """
        )
        row = cursor.fetchone()
        return int(row["total"]) if row is not None else 0

    def list_runtime_watermarks(self, limit: int = 50) -> list[sqlite3.Row]:
        cursor = self._connection.execute(
            """
            SELECT scope, watermark_timestamp, updated_at, metadata_json
            FROM runtime_watermarks
            ORDER BY updated_at DESC
            LIMIT ?
            """,
            (limit,),
        )
        return list(cursor.fetchall())

    def list_recent_bridge_decisions(self, limit: int = 20) -> list[sqlite3.Row]:
        cursor = self._connection.execute(
            """
            SELECT decision_id, message_id, state_message_id, symbol, action, created_at, valid_until, payload_json
            FROM bridge_decisions
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (limit,),
        )
        return list(cursor.fetchall())

    def list_recent_reconciliation_results(self, limit: int = 20) -> list[sqlite3.Row]:
        cursor = self._connection.execute(
            """
            SELECT decision_id, symbol, status, created_at, payload_json
            FROM execution_reconciliation
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (limit,),
        )
        return list(cursor.fetchall())

    def count_reconciliation_results_by_status(self, status: str) -> int:
        cursor = self._connection.execute(
            """
            WITH latest AS (
                SELECT decision_id, MAX(id) AS latest_id
                FROM execution_reconciliation
                GROUP BY decision_id
            )
            SELECT COUNT(*) AS total
            FROM execution_reconciliation AS r
            JOIN latest ON latest.latest_id = r.id
            WHERE r.status = ?
            """,
            (status,),
        )
        row = cursor.fetchone()
        return int(row["total"]) if row is not None else 0

    def get_latest_reconciliation_result(self, decision_id: str) -> dict[str, object] | None:
        cursor = self._connection.execute(
            """
            SELECT payload_json
            FROM execution_reconciliation
            WHERE decision_id = ?
            ORDER BY created_at DESC, id DESC
            LIMIT 1
            """,
            (decision_id,),
        )
        row = cursor.fetchone()
        if row is None:
            return None
        return json.loads(str(row["payload_json"]))

    def get_runtime_watermark(self, scope: str) -> tuple[datetime, dict[str, object]] | None:
        cursor = self._connection.execute(
            """
            SELECT watermark_timestamp, metadata_json
            FROM runtime_watermarks
            WHERE scope = ?
            LIMIT 1
            """,
            (scope,),
        )
        row = cursor.fetchone()
        if row is None:
            return None
        metadata = json.loads(str(row["metadata_json"]))
        return self._parse_timestamp(str(row["watermark_timestamp"])), dict(metadata)

    def set_runtime_watermark(
        self,
        scope: str,
        *,
        watermark_timestamp: datetime,
        metadata: dict[str, object] | None = None,
    ) -> None:
        payload_json = json.dumps(metadata or {}, sort_keys=True)
        timestamp = watermark_timestamp.astimezone(UTC).isoformat()
        updated_at = datetime.now(UTC).isoformat()
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO runtime_watermarks (
                    scope, watermark_timestamp, updated_at, metadata_json
                ) VALUES (?, ?, ?, ?)
                ON CONFLICT(scope) DO UPDATE SET
                    watermark_timestamp = excluded.watermark_timestamp,
                    updated_at = excluded.updated_at,
                    metadata_json = excluded.metadata_json
                """,
                (scope, timestamp, updated_at, payload_json),
            )

    def get_bar_watermark(self, symbol: str, timeframe: str) -> tuple[datetime, dict[str, object]] | None:
        return self.get_runtime_watermark(self._bar_scope(symbol, timeframe))

    def set_bar_watermark(
        self,
        *,
        symbol: str,
        timeframe: str,
        timestamp: datetime,
        state_message_id: str | None = None,
        trace_id: str | None = None,
        decision_id: str | None = None,
    ) -> None:
        metadata = {
            key: value
            for key, value in {
                "symbol": symbol.upper(),
                "timeframe": timeframe.upper(),
                "state_message_id": state_message_id,
                "trace_id": trace_id,
                "decision_id": decision_id,
            }.items()
            if value is not None
        }
        self.set_runtime_watermark(
            self._bar_scope(symbol, timeframe),
            watermark_timestamp=timestamp,
            metadata=metadata,
        )

    def close(self) -> None:
        self._connection.close()
