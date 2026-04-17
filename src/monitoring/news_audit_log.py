"""Append-only audit logging and daily summaries for pre-trade news gating."""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, is_dataclass
from datetime import date, datetime
from enum import Enum
import json
from pathlib import Path
from typing import Any

from common.clock import ensure_utc, utc_now
from common.jsonl import append_jsonl, read_jsonl_records


def _json_default(value: Any) -> Any:
    if isinstance(value, datetime):
        return ensure_utc(value).isoformat()
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"Unsupported audit value: {type(value)!r}")


@dataclass(frozen=True, slots=True)
class NewsAuditSummary:
    """Rolling daily summary for news-gate decisions."""

    summary_date: date
    generated_at: datetime
    total_records: int
    decisions_by_gate: dict[str, int]
    reason_counters: dict[str, int]

    def __post_init__(self) -> None:
        object.__setattr__(self, "generated_at", ensure_utc(self.generated_at))

    def to_dict(self) -> dict[str, Any]:
        return {
            "summary_date": self.summary_date.isoformat(),
            "generated_at": self.generated_at.isoformat(),
            "total_records": self.total_records,
            "decisions_by_gate": dict(self.decisions_by_gate),
            "reason_counters": dict(self.reason_counters),
        }

    def to_text(self) -> str:
        lines = [
            f"News audit summary for {self.summary_date.isoformat()}",
            f"Generated at: {self.generated_at.isoformat()}",
            f"Total records: {self.total_records}",
            "Decisions by gate:",
        ]
        for gate, count in sorted(self.decisions_by_gate.items()):
            lines.append(f"- {gate}: {count}")
        if self.reason_counters:
            lines.append("Reason counters:")
            for reason, count in sorted(self.reason_counters.items()):
                lines.append(f"- {reason}: {count}")
        return "\n".join(lines)


class NewsAuditLogger:
    """Writes one JSON line per news-gate evaluation and supports daily summaries."""

    def __init__(self, path: Path, *, summary_dir: Path | None = None) -> None:
        self.path = path
        self.summary_dir = summary_dir or self.path.parent / "daily_summaries"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.summary_dir.mkdir(parents=True, exist_ok=True)

    def record(self, payload: dict[str, Any]) -> None:
        append_jsonl(self.path, payload, default=_json_default)

    def iter_records(self) -> list[dict[str, Any]]:
        return read_jsonl_records(self.path)

    def build_daily_summary(self, summary_date: date | None = None) -> NewsAuditSummary:
        target_date = summary_date or utc_now().date()
        relevant: list[dict[str, Any]] = []
        for record in self.iter_records():
            decision = record.get("decision")
            if not isinstance(decision, dict):
                continue
            timestamp_raw = decision.get("timestamp")
            if timestamp_raw is None:
                continue
            timestamp = datetime.fromisoformat(str(timestamp_raw))
            if timestamp.date() == target_date:
                relevant.append(record)

        decisions_by_gate = Counter()
        reason_counters = Counter()
        for record in relevant:
            decision = dict(record.get("decision", {}))
            gate = str(decision.get("decision_gate", "UNKNOWN"))
            decisions_by_gate.update([gate])
            reasons = decision.get("reasons", [])
            if isinstance(reasons, list):
                reason_counters.update(str(reason) for reason in reasons)

        return NewsAuditSummary(
            summary_date=target_date,
            generated_at=utc_now(),
            total_records=len(relevant),
            decisions_by_gate=dict(decisions_by_gate),
            reason_counters=dict(reason_counters),
        )

    def write_daily_summary(self, summary_date: date | None = None) -> tuple[Path, Path]:
        summary = self.build_daily_summary(summary_date)
        json_path = self.summary_dir / f"news-audit-summary-{summary.summary_date.isoformat()}.json"
        text_path = self.summary_dir / f"news-audit-summary-{summary.summary_date.isoformat()}.txt"
        json_path.write_text(json.dumps(summary.to_dict(), sort_keys=True), encoding="utf-8")
        text_path.write_text(summary.to_text(), encoding="utf-8")
        return json_path, text_path


__all__ = ["NewsAuditLogger", "NewsAuditSummary"]
