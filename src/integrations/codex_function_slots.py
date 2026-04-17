"""Per-function Codex credential slot store.

Each trading function (news research, live analysis, market decision) has its
own pool of N Codex credential slots.  When a slot in one pool hits a rate
limit the pool rotates to the next slot, without affecting the other pools.

Credentials are never written to disk in plain-text.  The store only persists:
  - which env-var name holds each slot's API key
  - rate-limit / cooldown metadata

Actual secrets stay in environment variables (or a Windows credential store).

Slot lifecycle (same as CodexSlotFailoverController):
  AVAILABLE → RATE_LIMITED → (cooldown expires) → AVAILABLE

Usage::

    from integrations.codex_function_slots import (
        CodexFunction,
        CodexFunctionSlotStore,
        default_function_slot_store_path,
    )

    store = CodexFunctionSlotStore(
        default_function_slot_store_path(settings.root_path)
    )
    credential = store.acquire_slot(CodexFunction.NEWS)
    if credential:
        api_key = os.getenv(credential.api_key_env)
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

from common.clock import ensure_utc, utc_now


# ---------------------------------------------------------------------------
# Function types
# ---------------------------------------------------------------------------

class CodexFunction(StrEnum):
    """Named Codex usage functions, each with its own credential slot pool."""

    NEWS = "news"
    LIVE_ANALYSIS = "live_analysis"
    MARKET_DECISION = "market_decision"
    # --- Profit/accuracy enhancement functions ---
    SPREAD_REGIME_GATE = "spread_regime_gate"
    REGIME_CLASSIFIER = "regime_classifier"
    POST_TRADE_DEBRIEF = "post_trade_debrief"
    STOP_TP_ADVISOR = "stop_tp_advisor"
    TRADE_SIZING_REVIEW = "trade_sizing_review"


CODEX_FUNCTION_LABELS: dict[CodexFunction, str] = {
    CodexFunction.NEWS: "Investigar noticias",
    CodexFunction.LIVE_ANALYSIS: "Análisis en vivo",
    CodexFunction.MARKET_DECISION: "Decisiones de mercado IA",
    CodexFunction.SPREAD_REGIME_GATE: "Gate de spread/régimen",
    CodexFunction.REGIME_CLASSIFIER: "Clasificador de régimen",
    CodexFunction.POST_TRADE_DEBRIEF: "Debrief post-operación",
    CodexFunction.STOP_TP_ADVISOR: "Asesor Stop/TP",
    CodexFunction.TRADE_SIZING_REVIEW: "Revisión de tamaño de posición",
}

# Default env-var prefix per function, e.g. CODEX_NEWS_KEY_0, CODEX_NEWS_KEY_1
_FUNCTION_ENV_PREFIX: dict[CodexFunction, str] = {
    CodexFunction.NEWS: "CODEX_NEWS_KEY",
    CodexFunction.LIVE_ANALYSIS: "CODEX_ANALYSIS_KEY",
    CodexFunction.MARKET_DECISION: "CODEX_DECISION_KEY",
    CodexFunction.SPREAD_REGIME_GATE: "CODEX_SPREAD_KEY",
    CodexFunction.REGIME_CLASSIFIER: "CODEX_REGIME_KEY",
    CodexFunction.POST_TRADE_DEBRIEF: "CODEX_DEBRIEF_KEY",
    CodexFunction.STOP_TP_ADVISOR: "CODEX_STOPTP_KEY",
    CodexFunction.TRADE_SIZING_REVIEW: "CODEX_SIZING_KEY",
}

DEFAULT_SLOTS_PER_FUNCTION = 5
DEFAULT_COOLDOWN_SECONDS = 60.0

# CODEX_HOME paths for each slot (WSL/Linux paths used by the codex CLI)
# Each slot maps to an isolated ~/.codex-xmbot-<function>-slot<n> directory
_FUNCTION_CODEX_HOMES: dict[CodexFunction, list[str]] = {
    CodexFunction.NEWS: [
        "/mnt/c/Users/${USER}/.codex-xmbot-news-slot1",
        "/mnt/c/Users/${USER}/.codex-xmbot-news-slot2",
        "/mnt/c/Users/${USER}/.codex-xmbot-news-slot3",
        "/mnt/c/Users/${USER}/.codex-xmbot-news-slot4",
        "/mnt/c/Users/${USER}/.codex-xmbot-news-slot5",
    ],
    CodexFunction.LIVE_ANALYSIS: [
        "/mnt/c/Users/${USER}/.codex-xmbot-analysis-slot1",
        "/mnt/c/Users/${USER}/.codex-xmbot-analysis-slot2",
        "/mnt/c/Users/${USER}/.codex-xmbot-analysis-slot3",
        "/mnt/c/Users/${USER}/.codex-xmbot-analysis-slot4",
        "/mnt/c/Users/${USER}/.codex-xmbot-analysis-slot5",
    ],
    CodexFunction.MARKET_DECISION: [
        "/mnt/c/Users/${USER}/.codex-xmbot-decision-slot1",
        "/mnt/c/Users/${USER}/.codex-xmbot-decision-slot2",
        "/mnt/c/Users/${USER}/.codex-xmbot-decision-slot3",
        "/mnt/c/Users/${USER}/.codex-xmbot-decision-slot4",
        "/mnt/c/Users/${USER}/.codex-xmbot-decision-slot5",
    ],
    CodexFunction.SPREAD_REGIME_GATE: [
        "/mnt/c/Users/${USER}/.codex-xmbot-spread-slot1",
        "/mnt/c/Users/${USER}/.codex-xmbot-spread-slot2",
        "/mnt/c/Users/${USER}/.codex-xmbot-spread-slot3",
        "/mnt/c/Users/${USER}/.codex-xmbot-spread-slot4",
        "/mnt/c/Users/${USER}/.codex-xmbot-spread-slot5",
    ],
    CodexFunction.REGIME_CLASSIFIER: [
        "/mnt/c/Users/${USER}/.codex-xmbot-regime-slot1",
        "/mnt/c/Users/${USER}/.codex-xmbot-regime-slot2",
        "/mnt/c/Users/${USER}/.codex-xmbot-regime-slot3",
        "/mnt/c/Users/${USER}/.codex-xmbot-regime-slot4",
        "/mnt/c/Users/${USER}/.codex-xmbot-regime-slot5",
    ],
    CodexFunction.POST_TRADE_DEBRIEF: [
        "/mnt/c/Users/${USER}/.codex-xmbot-debrief-slot1",
        "/mnt/c/Users/${USER}/.codex-xmbot-debrief-slot2",
        "/mnt/c/Users/${USER}/.codex-xmbot-debrief-slot3",
        "/mnt/c/Users/${USER}/.codex-xmbot-debrief-slot4",
        "/mnt/c/Users/${USER}/.codex-xmbot-debrief-slot5",
    ],
    CodexFunction.STOP_TP_ADVISOR: [
        "/mnt/c/Users/${USER}/.codex-xmbot-stoptp-slot1",
        "/mnt/c/Users/${USER}/.codex-xmbot-stoptp-slot2",
        "/mnt/c/Users/${USER}/.codex-xmbot-stoptp-slot3",
        "/mnt/c/Users/${USER}/.codex-xmbot-stoptp-slot4",
        "/mnt/c/Users/${USER}/.codex-xmbot-stoptp-slot5",
    ],
    CodexFunction.TRADE_SIZING_REVIEW: [
        "/mnt/c/Users/${USER}/.codex-xmbot-sizing-slot1",
        "/mnt/c/Users/${USER}/.codex-xmbot-sizing-slot2",
        "/mnt/c/Users/${USER}/.codex-xmbot-sizing-slot3",
        "/mnt/c/Users/${USER}/.codex-xmbot-sizing-slot4",
        "/mnt/c/Users/${USER}/.codex-xmbot-sizing-slot5",
    ],
}


# ---------------------------------------------------------------------------
# Slot entry
# ---------------------------------------------------------------------------

class CodexFunctionSlotState(StrEnum):
    AVAILABLE = "AVAILABLE"
    RATE_LIMITED = "RATE_LIMITED"


@dataclass
class CodexFunctionSlot:
    """One credential slot inside a function's pool."""

    slot_id: str
    function: CodexFunction
    slot_index: int
    api_key_env: str
    label: str = ""
    state: CodexFunctionSlotState = CodexFunctionSlotState.AVAILABLE
    rate_limited_at: datetime | None = None
    cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS
    use_count: int = 0
    last_used_at: datetime | None = None

    # -----------------------------------------------------------------------
    # Computed helpers
    # -----------------------------------------------------------------------

    @property
    def api_key_configured(self) -> bool:
        """True when the env-var has a non-empty value."""
        return bool(os.getenv(self.api_key_env, "").strip())

    @property
    def api_key(self) -> str | None:
        """Return the live API key or None if not set."""
        value = os.getenv(self.api_key_env, "").strip()
        return value or None

    def is_available(self, *, now: datetime) -> bool:
        if self.state == CodexFunctionSlotState.AVAILABLE:
            return True
        if self.rate_limited_at is None:
            self.state = CodexFunctionSlotState.AVAILABLE
            return True
        elapsed = (ensure_utc(now) - ensure_utc(self.rate_limited_at)).total_seconds()
        if elapsed >= self.cooldown_seconds:
            self.state = CodexFunctionSlotState.AVAILABLE
            self.rate_limited_at = None
            return True
        return False

    def mark_rate_limited(self, *, now: datetime, cooldown_seconds: float | None = None) -> None:
        self.state = CodexFunctionSlotState.RATE_LIMITED
        self.rate_limited_at = ensure_utc(now)
        if cooldown_seconds is not None:
            self.cooldown_seconds = max(1.0, cooldown_seconds)

    def mark_used(self, *, now: datetime) -> None:
        self.use_count += 1
        self.last_used_at = ensure_utc(now)

    def cooldown_remaining(self, *, now: datetime) -> float:
        if self.state != CodexFunctionSlotState.RATE_LIMITED or self.rate_limited_at is None:
            return 0.0
        elapsed = (ensure_utc(now) - ensure_utc(self.rate_limited_at)).total_seconds()
        return max(0.0, self.cooldown_seconds - elapsed)

    def to_dict(self, *, now: datetime | None = None) -> dict[str, Any]:
        reference = now or utc_now()
        return {
            "slot_id": self.slot_id,
            "function": self.function.value,
            "slot_index": self.slot_index,
            "api_key_env": self.api_key_env,
            "api_key_configured": self.api_key_configured,
            "label": self.label,
            "state": self.state.value,
            "rate_limited_at": self.rate_limited_at.isoformat() if self.rate_limited_at else None,
            "cooldown_seconds": self.cooldown_seconds,
            "cooldown_remaining": round(self.cooldown_remaining(now=reference), 1),
            "use_count": self.use_count,
            "last_used_at": self.last_used_at.isoformat() if self.last_used_at else None,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CodexFunctionSlot":
        slot = cls(
            slot_id=str(data["slot_id"]),
            function=CodexFunction(str(data["function"])),
            slot_index=int(data.get("slot_index", 0)),
            api_key_env=str(data.get("api_key_env", "")),
            label=str(data.get("label", "")),
            state=CodexFunctionSlotState(str(data.get("state", "AVAILABLE"))),
            cooldown_seconds=float(data.get("cooldown_seconds", DEFAULT_COOLDOWN_SECONDS)),
            use_count=int(data.get("use_count", 0)),
        )
        raw_rl = data.get("rate_limited_at")
        if raw_rl:
            try:
                slot.rate_limited_at = ensure_utc(datetime.fromisoformat(str(raw_rl).replace("Z", "+00:00")))
            except (ValueError, TypeError):
                slot.rate_limited_at = None
        raw_lu = data.get("last_used_at")
        if raw_lu:
            try:
                slot.last_used_at = ensure_utc(datetime.fromisoformat(str(raw_lu).replace("Z", "+00:00")))
            except (ValueError, TypeError):
                slot.last_used_at = None
        return slot


# ---------------------------------------------------------------------------
# Function slot pool (one per CodexFunction)
# ---------------------------------------------------------------------------

@dataclass
class CodexFunctionPool:
    """Rotating credential pool for one Codex function."""

    function: CodexFunction
    slots: list[CodexFunctionSlot] = field(default_factory=list)
    _round_robin_index: int = field(default=0, repr=False, compare=False)

    def acquire(self, *, now: datetime | None = None) -> CodexFunctionSlot | None:
        """Return the next available slot (round-robin) or None if all rate-limited."""
        reference = now or utc_now()
        if not self.slots:
            return None
        n = len(self.slots)
        for _ in range(n):
            candidate = self.slots[self._round_robin_index % n]
            self._round_robin_index = (self._round_robin_index + 1) % n
            if candidate.is_available(now=reference):
                if candidate.api_key_configured:
                    return candidate
        return None

    @property
    def available_count(self) -> int:
        now = utc_now()
        return sum(1 for s in self.slots if s.is_available(now=now) and s.api_key_configured)

    @property
    def configured_count(self) -> int:
        return sum(1 for s in self.slots if s.api_key_configured)

    @property
    def all_rate_limited(self) -> bool:
        return self.configured_count > 0 and self.available_count == 0

    def soonest_recovery_seconds(self, *, now: datetime | None = None) -> float | None:
        reference = now or utc_now()
        times = [s.cooldown_remaining(now=reference) for s in self.slots if s.state == CodexFunctionSlotState.RATE_LIMITED]
        return min(times) if times else None

    def to_dict(self, *, now: datetime | None = None) -> dict[str, Any]:
        reference = now or utc_now()
        return {
            "function": self.function.value,
            "label": CODEX_FUNCTION_LABELS.get(self.function, self.function.value),
            "total_slots": len(self.slots),
            "configured_slots": self.configured_count,
            "available_slots": self.available_count,
            "all_rate_limited": self.all_rate_limited,
            "soonest_recovery_seconds": self.soonest_recovery_seconds(now=reference),
            "slots": [s.to_dict(now=reference) for s in self.slots],
        }


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------

class CodexFunctionSlotStore:
    """Persistent store for per-function Codex credential slot metadata.

    The store loads slot config from a JSON file and saves runtime state
    (rate-limit timers, use counts) back to disk on every mutating operation.
    API keys are NEVER stored here — they stay in environment variables.
    """

    def __init__(
        self,
        store_path: Path,
        *,
        slots_per_function: int = DEFAULT_SLOTS_PER_FUNCTION,
        logger: logging.Logger | None = None,
    ) -> None:
        self.store_path = Path(store_path)
        self.slots_per_function = max(1, slots_per_function)
        self.logger = logger or logging.getLogger("xm_bot.codex_function_slots")
        self._pools: dict[CodexFunction, CodexFunctionPool] = {}
        self._load()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def acquire_slot(
        self,
        function: CodexFunction,
        *,
        now: datetime | None = None,
    ) -> CodexFunctionSlot | None:
        """Return the next available slot for *function* or None."""
        pool = self._pools.get(function)
        if pool is None:
            return None
        slot = pool.acquire(now=now)
        if slot is not None:
            slot.mark_used(now=now or utc_now())
            self._save()
        return slot

    def mark_rate_limited(
        self,
        function: CodexFunction,
        slot_id: str,
        *,
        now: datetime | None = None,
        cooldown_seconds: float | None = None,
    ) -> None:
        pool = self._pools.get(function)
        if pool is None:
            return
        for slot in pool.slots:
            if slot.slot_id == slot_id:
                slot.mark_rate_limited(now=now or utc_now(), cooldown_seconds=cooldown_seconds)
                self.logger.info(
                    "codex_function_slots rate_limited function=%s slot=%s cooldown=%.0f",
                    function.value,
                    slot_id,
                    slot.cooldown_seconds,
                )
                self._save()
                return
        self.logger.warning("codex_function_slots mark_rate_limited: unknown slot_id=%s", slot_id)

    def set_slot_env_var(
        self,
        function: CodexFunction,
        slot_index: int,
        api_key_env: str,
        *,
        label: str = "",
    ) -> None:
        """Update the env-var name for a slot (e.g. from Telegram /codex-set-slot-key)."""
        pool = self._get_or_create_pool(function)
        if slot_index >= len(pool.slots):
            # Extend the pool up to the requested index
            while len(pool.slots) <= slot_index:
                idx = len(pool.slots)
                pool.slots.append(self._make_default_slot(function, idx))
        slot = pool.slots[slot_index]
        slot.api_key_env = str(api_key_env).strip()
        if label:
            slot.label = label.strip()
        self.logger.info(
            "codex_function_slots set_env_var function=%s slot_index=%d env=%s",
            function.value,
            slot_index,
            api_key_env,
        )
        self._save()

    def reset_rate_limits(self, function: CodexFunction | None = None) -> None:
        """Clear rate-limit state for one function or all functions."""
        targets = [function] if function else list(self._pools.keys())
        for fn in targets:
            pool = self._pools.get(fn)
            if pool is None:
                continue
            for slot in pool.slots:
                slot.state = CodexFunctionSlotState.AVAILABLE
                slot.rate_limited_at = None
        self._save()

    def slot_status(self, *, now: datetime | None = None) -> dict[str, Any]:
        """Return a snapshot of all function pools for Telegram display."""
        reference = now or utc_now()
        return {
            "generated_at": reference.isoformat(),
            "functions": {
                fn.value: pool.to_dict(now=reference)
                for fn, pool in self._pools.items()
            },
        }

    def function_status(
        self,
        function: CodexFunction,
        *,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        pool = self._pools.get(function)
        if pool is None:
            return None
        return pool.to_dict(now=now or utc_now())

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def _load(self) -> None:
        self._pools = {fn: CodexFunctionPool(function=fn) for fn in CodexFunction}
        if not self.store_path.exists():
            # Build defaults from env
            self._build_defaults()
            return
        try:
            raw = json.loads(self.store_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            self.logger.warning("codex_function_slots load failed path=%s error=%s", self.store_path, exc)
            self._build_defaults()
            return

        functions_raw = raw.get("functions", {})
        for fn in CodexFunction:
            fn_data = functions_raw.get(fn.value, {})
            pool = self._pools[fn]
            slots_raw = fn_data.get("slots", [])
            for slot_data in slots_raw:
                try:
                    slot = CodexFunctionSlot.from_dict(slot_data)
                    pool.slots.append(slot)
                except (KeyError, ValueError) as exc:
                    self.logger.warning("codex_function_slots slot parse error: %s", exc)
            # Fill remaining slots up to slots_per_function
            while len(pool.slots) < self.slots_per_function:
                pool.slots.append(self._make_default_slot(fn, len(pool.slots)))

    def _build_defaults(self) -> None:
        for fn in CodexFunction:
            pool = self._get_or_create_pool(fn)
            while len(pool.slots) < self.slots_per_function:
                pool.slots.append(self._make_default_slot(fn, len(pool.slots)))

    def _get_or_create_pool(self, function: CodexFunction) -> CodexFunctionPool:
        if function not in self._pools:
            self._pools[function] = CodexFunctionPool(function=function)
        return self._pools[function]

    def _make_default_slot(self, function: CodexFunction, index: int) -> CodexFunctionSlot:
        prefix = _FUNCTION_ENV_PREFIX.get(function, f"CODEX_{function.value.upper()}_KEY")
        env_var = f"{prefix}_{index}"
        homes = _FUNCTION_CODEX_HOMES.get(function, [])
        codex_home = homes[index] if index < len(homes) else f"/mnt/c/Users/${USER}/.codex-xmbot-{function.value}-slot{index + 1}"
        return CodexFunctionSlot(
            slot_id=f"{function.value}-slot-{index}",
            function=function,
            slot_index=index,
            api_key_env=env_var,
            label=codex_home,
        )

    def _save(self) -> None:
        payload: dict[str, Any] = {
            "updated_at": utc_now().isoformat(),
            "note": "API keys are NOT stored here. Set env vars listed in api_key_env.",
            "functions": {
                fn.value: pool.to_dict()
                for fn, pool in self._pools.items()
            },
        }
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.store_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(self.store_path)


# ---------------------------------------------------------------------------
# Path helper
# ---------------------------------------------------------------------------

def default_function_slot_store_path(root_path: Path) -> Path:
    return Path(root_path) / "data" / "codex_function_slots.json"


# ---------------------------------------------------------------------------
# Formatting helpers for Telegram
# ---------------------------------------------------------------------------

def format_function_slot_status_text(
    status: dict[str, Any],
    *,
    mode: str = "SIMPLE",
) -> str:
    """Render the slot status snapshot as a human-readable Telegram message."""
    lines: list[str] = []
    generated_at = str(status.get("generated_at", ""))[:19].replace("T", " ")
    lines.append(f"🤖 Codex Slots — {generated_at} UTC")
    lines.append("")

    functions_data = status.get("functions", {})
    for fn_key, fn_data in functions_data.items():
        label = fn_data.get("label", fn_key)
        configured = int(fn_data.get("configured_slots", 0))
        available = int(fn_data.get("available_slots", 0))
        total = int(fn_data.get("total_slots", 0))
        all_rl = bool(fn_data.get("all_rate_limited", False))

        if configured == 0:
            icon = "⚠️"
            summary = "sin clave configurada"
        elif all_rl:
            icon = "🔴"
            recovery = fn_data.get("soonest_recovery_seconds")
            if recovery is not None:
                summary = f"rate-limit, recupera en {int(recovery)}s"
            else:
                summary = "rate-limit"
        elif available == configured:
            icon = "🟢"
            summary = f"{available}/{total} disponibles"
        else:
            icon = "🟡"
            summary = f"{available}/{total} disponibles"

        lines.append(f"{icon} {label}")
        lines.append(f"   {summary}")

        if mode == "VERBOSE":
            for slot_data in fn_data.get("slots", []):
                env = slot_data.get("api_key_env", "?")
                state = slot_data.get("state", "UNKNOWN")
                configured_flag = "✓" if slot_data.get("api_key_configured") else "✗"
                remaining = slot_data.get("cooldown_remaining", 0)
                slot_line = f"   [{configured_flag}] {env} — {state}"
                if remaining > 0:
                    slot_line += f" (recup. {int(remaining)}s)"
                lines.append(slot_line)

        lines.append("")

    if not functions_data:
        lines.append("Sin funciones configuradas.")

    lines.append("Para configurar: /codex-set-slot-key <funcion> <n> <ENV_VAR>")
    return "\n".join(lines).strip()


# ---------------------------------------------------------------------------
# Exports
# ---------------------------------------------------------------------------

__all__ = [
    "CodexFunction",
    "CodexFunctionLabels",
    "CodexFunctionPool",
    "CodexFunctionSlot",
    "CodexFunctionSlotState",
    "CodexFunctionSlotStore",
    "CODEX_FUNCTION_LABELS",
    "DEFAULT_SLOTS_PER_FUNCTION",
    "default_function_slot_store_path",
    "format_function_slot_status_text",
]
