"""Shared operator-facing Telegram presentation helpers."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from typing import Any

from common.clock import utc_now


DEFAULT_OPERATOR_MESSAGE_MODE = "SIMPLE"
VALID_OPERATOR_MESSAGE_MODES = ("SIMPLE", "NORMAL", "VERBOSE")

_SIMPLE_REASON_MAP = {
    "AUTH_INVALID": "Codex necesita volver a iniciar sesion",
    "BRIDGE_STALE": "el puente con MT5 esta atrasado",
    "CODEX_UNAVAILABLE": "analisis externo no disponible por ahora",
    "CONTEXT_INCOMPLETE": "faltan datos para operar con confianza",
    "DAILY_LOSS_LIMIT_REACHED": "limite diario de perdida alcanzado",
    "DAILY_PROFIT_TARGET_REACHED": "objetivo diario ya alcanzado",
    "DUPLICATE_RUNTIME_PROCESSES": "hay mas de un runtime activo",
    "EMPTY_HEALTHY": "esperando mejor contexto",
    "EMPTY_NEWS_FALLBACK": "esperando mejor contexto",
    "LLM_FAILOVER_NO_NEW_TRADES": "esperando mejor contexto",
    "LOT_SIZE_BELOW_MINIMUM": "el tamano actual queda por debajo del minimo",
    "MARKET_SPREAD_ELEVATED": "spread demasiado alto",
    "MT5_DISCONNECTED": "MT5 esta desconectado",
    "NO_ACTIVE_MACRO_WINDOW": "esperando mejor contexto",
    "NO_NEW_TRADES": "las entradas nuevas siguen en revision",
    "NO_RELEVANT_HEADLINES": "sin contexto claro todavia",
    "NO_SIGNAL": "sin senal valida todavia",
    "NO_SIGNAL_VALID": "sin senal valida todavia",
    "ORDER_FILLED": "operacion abierta correctamente",
    "ORDER_REJECTED": "la orden fue rechazada",
    "PUBLICATION_HYGIENE": "hay una advertencia operativa menor",
    "RATE_LIMITED": "Codex llego a un limite temporal",
    "RECONCILIATION_DRIFT": "la ejecucion sigue en revision",
    "RECONCILIATION_MISMATCH": "la ejecucion sigue en revision",
    "RECONCILIATION_MISMATCH_PRESENT": "la ejecucion sigue en revision",
    "REVIEW_REQUIRED": "la ejecucion sigue en revision",
    "SPREAD_BLOCK_THRESHOLD_EXCEEDED": "spread demasiado alto",
    "SPREAD_REDUCE_THRESHOLD_EXCEEDED": "spread demasiado alto",
    "STALE_BRIDGE_MESSAGES": "el puente con MT5 esta atrasado",
    "STARTUP_SELF_CHECK_DEGRADED": "el arranque sigue en revision",
    "TELEGRAM_CONTROL_UNAVAILABLE": "Telegram esta bien, pero la ejecucion sigue en revision",
    "USAGE_EXHAUSTED": "Codex agoto el uso disponible",
    # conviction / setup memory
    "SIGNAL_CONVICTION_TOO_LOW": "baja convicción en la señal",
    "LOW_CONVICTION": "baja convicción en la señal",
    "SYMBOL_CONSECUTIVE_LOSSES": "racha negativa en el símbolo",
    "SYMBOL_BLOCKED_CONSECUTIVE_LOSSES": "símbolo bloqueado por pérdidas consecutivas",
    "SETUP_SCORE_PENALTY": "setup con mal historial",
}


def normalize_operator_message_mode(value: str | None) -> str:
    normalized = str(value or "").strip().upper()
    if normalized in VALID_OPERATOR_MESSAGE_MODES:
        return normalized
    return DEFAULT_OPERATOR_MESSAGE_MODE


def select_operator_message_text(
    *,
    mode: str | None,
    simple_text: str,
    technical_text: str,
    normal_text: str | None = None,
) -> str:
    normalized_mode = normalize_operator_message_mode(mode)
    if normalized_mode == "VERBOSE":
        return technical_text
    if normalized_mode == "NORMAL" and normal_text:
        return normal_text
    return simple_text


def simplify_reason_text(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return "sin limitaciones importantes"
    normalized = raw.upper()
    if normalized in _SIMPLE_REASON_MAP:
        return _SIMPLE_REASON_MAP[normalized]
    for key, mapped in _SIMPLE_REASON_MAP.items():
        if key in normalized:
            return mapped
    compact = raw.replace("_", " ").strip().lower()
    return compact or "sin limitaciones importantes"


def summarize_reason_codes(values: Any, *, fallback: str = "sin limitaciones importantes") -> str:
    if isinstance(values, str):
        candidates = [item.strip() for item in values.replace(";", ",").split(",")]
    elif isinstance(values, (list, tuple, set)):
        candidates = [str(item).strip() for item in values]
    elif values is None:
        candidates = []
    else:
        candidates = [str(values).strip()]
    mapped: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        if not candidate:
            continue
        simplified = simplify_reason_text(candidate)
        if simplified in seen:
            continue
        seen.add(simplified)
        mapped.append(simplified)
    if not mapped:
        return fallback
    if len(mapped) == 1:
        return mapped[0]
    return " + ".join(mapped[:2])


def operator_status_emoji(
    *,
    hard_block_active: bool,
    new_entries_allowed: bool,
    monitoring_only: bool,
    soft_context_active: bool,
) -> str:
    if hard_block_active:
        return "🔴"
    if monitoring_only or not new_entries_allowed or soft_context_active:
        return "🟡"
    return "🟢"


class TelegramOperatorStateStore:
    """Persists per-chat Telegram presentation preferences and last detail."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = Path(state_dir)
        self.preference_path = self.state_dir / "telegram_operator_preferences.json"
        self.detail_path = self.state_dir / "telegram_operator_last_detail.json"

    def read_mode(self, chat_id: str | None) -> str:
        if not chat_id:
            return DEFAULT_OPERATOR_MESSAGE_MODE
        payload = self._read_json(self.preference_path)
        per_chat = payload.get("by_chat", {})
        if isinstance(per_chat, dict):
            return normalize_operator_message_mode(per_chat.get(str(chat_id)))
        return DEFAULT_OPERATOR_MESSAGE_MODE

    def set_mode(self, chat_id: str | None, mode: str | None) -> str:
        normalized_mode = normalize_operator_message_mode(mode)
        if not chat_id:
            return normalized_mode
        payload = self._read_json(self.preference_path)
        by_chat = payload.get("by_chat")
        if not isinstance(by_chat, dict):
            by_chat = {}
        by_chat[str(chat_id)] = normalized_mode
        payload["by_chat"] = by_chat
        payload["updated_at"] = utc_now().isoformat()
        self._write_json(self.preference_path, payload)
        return normalized_mode

    def read_last_detail(self, chat_id: str | None) -> dict[str, Any] | None:
        if not chat_id:
            return None
        payload = self._read_json(self.detail_path)
        per_chat = payload.get("by_chat")
        if not isinstance(per_chat, dict):
            return None
        item = per_chat.get(str(chat_id))
        if not isinstance(item, dict):
            return None
        return dict(item)

    def write_last_detail(
        self,
        chat_id: str | None,
        *,
        simple_text: str,
        technical_text: str,
        normal_text: str | None = None,
        title: str | None = None,
        source: str,
        command: str | None = None,
        correlation_id: str | None = None,
    ) -> None:
        if not chat_id:
            return
        payload = self._read_json(self.detail_path)
        by_chat = payload.get("by_chat")
        if not isinstance(by_chat, dict):
            by_chat = {}
        by_chat[str(chat_id)] = {
            "updated_at": utc_now().isoformat(),
            "title": title or "",
            "source": source,
            "command": command,
            "correlation_id": correlation_id,
            "simple_text": simple_text,
            "normal_text": normal_text or simple_text,
            "technical_text": technical_text,
        }
        payload["by_chat"] = by_chat
        payload["updated_at"] = utc_now().isoformat()
        self._write_json(self.detail_path, payload)

    def _read_json(self, path: Path) -> dict[str, Any]:
        try:
            if not path.exists():
                return {}
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def _write_json(self, path: Path, payload: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")


__all__ = [
    "DEFAULT_OPERATOR_MESSAGE_MODE",
    "TelegramOperatorStateStore",
    "normalize_operator_message_mode",
    "operator_status_emoji",
    "select_operator_message_text",
    "simplify_reason_text",
    "summarize_reason_codes",
]
