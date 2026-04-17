"""Trace ID helpers."""

from __future__ import annotations

from uuid import uuid4


def new_trace_id(prefix: str = "trace") -> str:
    """Create a short trace identifier for audit and routing."""

    return f"{prefix}-{uuid4().hex[:12]}"
