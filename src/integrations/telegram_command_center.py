"""Telegram button panel for the bounded local command center."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import subprocess
import time
from typing import Any, Callable
from urllib import error, parse, request

from common.clock import utc_now
from control.local_command_center import LocalCommandCenter
from control.local_command_models import LocalCommandApproval, LocalCommandRequest
from monitoring.audit_logger import AuditLogger, AuditSeverity
from monitoring.telegram_operator_output import (
    DEFAULT_OPERATOR_MESSAGE_MODE,
    TelegramOperatorStateStore,
    normalize_operator_message_mode,
    operator_status_emoji,
    select_operator_message_text,
    simplify_reason_text,
    summarize_reason_codes,
)


TelegramTransportResult = tuple[int, dict[str, Any]]
TelegramTransport = Callable[[str, dict[str, Any], float], TelegramTransportResult]


def _default_transport(url: str, payload: dict[str, Any], timeout_seconds: float) -> TelegramTransportResult:
    data = json.dumps(payload).encode("utf-8")
    http_request = request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with request.urlopen(http_request, timeout=timeout_seconds) as response:  # noqa: S310
        status_code = int(getattr(response, "status", 200))
        body = response.read().decode("utf-8") or "{}"
    return status_code, json.loads(body)


@dataclass(frozen=True, slots=True)
class TelegramControlConfig:
    """Local config for the Telegram command panel."""

    enabled: bool
    bot_token: str | None
    control_auth_token: str | None
    operator_chat_ids: tuple[str, ...]
    control_auth_required: bool = False
    requested_by: str = "telegram-operator"
    source_channel: str = "telegram-bot"
    poll_interval_seconds: float = 3.0
    long_poll_timeout_seconds: int = 20
    api_timeout_seconds: float = 10.0
    panel_refresh_cooldown_seconds: int = 120

    @classmethod
    def from_env(
        cls,
        *,
        control_auth_required: bool = False,
        panel_refresh_cooldown_seconds: int = 120,
    ) -> "TelegramControlConfig":
        operator_chat_ids_raw = os.getenv("TELEGRAM_OPERATOR_CHAT_IDS", "").strip()
        fallback_chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
        operator_ids = tuple(
            item.strip()
            for item in operator_chat_ids_raw.split(",")
            if item.strip()
        )
        if not operator_ids and fallback_chat_id:
            operator_ids = (fallback_chat_id,)
        return cls(
            enabled=os.getenv("TELEGRAM_CONTROL_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"},
            bot_token=os.getenv("TELEGRAM_BOT_TOKEN"),
            control_auth_token=os.getenv("LOCAL_CONTROL_TOKEN"),
            operator_chat_ids=operator_ids,
            control_auth_required=control_auth_required,
            requested_by=os.getenv("TELEGRAM_OPERATOR_NAME", "telegram-operator").strip() or "telegram-operator",
            poll_interval_seconds=float(os.getenv("TELEGRAM_CONTROL_POLL_INTERVAL_SECONDS", "3")),
            panel_refresh_cooldown_seconds=int(
                os.getenv("TELEGRAM_PANEL_REFRESH_COOLDOWN_SECONDS", str(panel_refresh_cooldown_seconds))
            ),
        )

    @property
    def configured(self) -> bool:
        has_control_auth = bool(self.control_auth_token) if self.control_auth_required else True
        return bool(self.bot_token and has_control_auth and self.operator_chat_ids)

    @property
    def long_poll_request_timeout_seconds(self) -> float:
        return max(float(self.api_timeout_seconds), float(self.long_poll_timeout_seconds) + 5.0)


class TelegramCommandCenterBot:
    """Telegram long-poll bot exposing bounded operational buttons."""

    MENU_RESTORE_DEDUPE_SECONDS = 5
    INCOMING_TEXT_LOG_LIMIT = 120
    AUTOSTART_TASK_NAMES: tuple[str, str] = (
        "XM MT5 Bot - Telegram Control",
        "XM MT5 Bot - Runtime Autostart",
    )
    MENU_LAYOUTS: dict[str, list[list[str]]] = {
        "main": [
            ["Operacion", "Estado y cuenta"],
            ["Riesgo y objetivos", "Mercado y activos"],
            ["Codex y sistema"],
            ["Menu principal", "Back"],
        ],
        "operation": [
            ["Iniciar bot", "Pausar"],
            ["Reanudar", "Detener"],
            ["Modo actual"],
            ["Modo PAPER", "Modo DEMO"],
            ["Ver modo REAL", "Activar real"],
            ["Habilitar hoy", "Deshabilitar hoy"],
            ["Back", "Menu principal"],
        ],
        "status_account": [
            ["Estado", "Cuenta"],
            ["Rendimiento"],
            ["Ultimas operaciones"],
            ["Back", "Menu principal"],
        ],
        "risk_goals": [
            ["Riesgo hoy", "PnL hoy"],
            ["Meta actual", "Loss actual"],
            ["Set meta USD", "Set loss USD"],
            ["Stop diario"],
            ["Back", "Menu principal"],
        ],
        "markets_assets": [
            ["Activos", "Universo de mercados"],
            ["Mercado elegido ahora", "Ranking actual"],
            ["Por que cambio", "Estado contexto"],
            ["Symbols hoy", "Set symbols"],
            ["Ventana recomendada", "Ver detalle tecnico"],
            ["Back", "Menu principal"],
        ],
        "codex_system": [
            ["Codex status", "Tokens Codex"],
            ["Codex ayuda", "Codex slots"],
            ["Estado autostart", "Estado tareas"],
            ["Ver detalle tecnico"],
            ["Modo simple", "Modo normal"],
            ["Modo verbose"],
            ["Back", "Menu principal"],
        ],
    }
    MENU_INPUT_PLACEHOLDERS: dict[str, str] = {
        "main": "Elige una seccion XM MT5",
        "operation": "Operacion segura XM MT5",
        "status_account": "Estado y cuenta XM MT5",
        "risk_goals": "Riesgo y objetivos XM MT5",
        "markets_assets": "Mercado y activos XM MT5",
        "codex_system": "Codex y sistema XM MT5",
    }
    MENU_SECTION_TEXT_ACTIONS: dict[str, str] = {
        "operacion": "operation",
        "estado y cuenta": "status_account",
        "riesgo y objetivos": "risk_goals",
        "mercado y activos": "markets_assets",
        "codex y sistema": "codex_system",
    }
    READ_ONLY_CALLBACKS: dict[str, str] = {
        "status": "/status",
        "account": "/show-account",
        "performance": "/show-performance",
        "risk": "/show-risk",
        "symbols": "/show-symbols",
        "market_universe": "/show-market-universe",
        "market_focus": "/show-market-focus",
        "opportunity_ranking": "/show-opportunity-ranking",
        "market_rotation": "/show-market-rotation",
        "context_state": "/show-context-state",
        "recent_trades": "/show-recent-trades",
        "health": "/health",
        "validate": "/validate-demo",
        "watermarks": "/show-watermarks",
        "decisions": "/show-recent-decisions",
        "failover": "/show-failover-state",
        "news": "/show-news-gate",
        "reconcile": "/show-reconciliation",
        "daily_pnl": "/show-daily-pnl",
        "daily_target": "/show-daily-target",
        "daily_loss_limit": "/show-daily-loss-limit",
        "daily_stop": "/show-daily-stop-state",
        "allowed_symbols_today": "/show-allowed-symbols-today",
        "codex_status": "/show-codex-status",
        "codex_budget": "/show-codex-budget",
        "codex_help": "/show-codex-login-help",
        "codex_slots": "/show-codex-slots",
        "current_mode": "/show-current-mode",
        "real_mode": "/show-real-mode",
        "audit": "/export-audit",
    }
    READ_ONLY_MENU_OWNERS: dict[str, str] = {
        "/status": "status_account",
        "/show-account": "status_account",
        "/show-performance": "status_account",
        "/show-recent-trades": "status_account",
        "/show-risk": "risk_goals",
        "/show-daily-pnl": "risk_goals",
        "/show-daily-target": "risk_goals",
        "/show-daily-loss-limit": "risk_goals",
        "/show-daily-stop-state": "risk_goals",
        "/show-symbols": "markets_assets",
        "/show-market-universe": "markets_assets",
        "/show-market-focus": "markets_assets",
        "/show-opportunity-ranking": "markets_assets",
        "/show-market-rotation": "markets_assets",
        "/show-context-state": "markets_assets",
        "/show-allowed-symbols-today": "markets_assets",
        "/show-current-mode": "operation",
        "/show-real-mode": "operation",
        "/show-codex-status": "codex_system",
        "/show-codex-budget": "codex_system",
        "/show-codex-login-help": "codex_system",
        "/show-codex-slots": "codex_system",
        "/health": "codex_system",
        "/validate-demo": "codex_system",
        "/show-watermarks": "codex_system",
        "/show-recent-decisions": "codex_system",
        "/show-failover-state": "codex_system",
        "/show-news-gate": "codex_system",
        "/show-reconciliation": "codex_system",
        "/export-audit": "codex_system",
    }
    SENSITIVE_CALLBACKS: dict[str, str] = {
        "start_demo": "/start-demo",
        "pause": "/pause",
        "resume": "/resume",
        "stop": "/stop",
        "enable_trading_today": "/enable-trading-today",
        "disable_trading_today": "/disable-trading-today",
        "set_mode_paper": "/set-mode-paper",
        "set_mode_demo": "/set-mode-demo",
        "set_mode_real": "/set-mode-real",
        "export_audit": "/export-audit",
    }
    SENSITIVE_MENU_OWNERS: dict[str, str] = {
        "start_demo": "operation",
        "pause": "operation",
        "resume": "operation",
        "stop": "operation",
        "enable_trading_today": "operation",
        "disable_trading_today": "operation",
        "set_mode_paper": "operation",
        "set_mode_demo": "operation",
        "set_mode_real": "operation",
        "export_audit": "codex_system",
    }
    AMOUNT_COMMANDS: dict[str, str] = {
        "daily_target": "/set-daily-target",
        "daily_loss_limit": "/set-daily-loss-limit",
    }
    SYMBOL_LIST_COMMANDS: dict[str, str] = {
        "allowed_symbols_today": "/set-allowed-symbols-today",
    }
    PROMPT_MENU_OWNERS: dict[str, str] = {
        "daily_target": "risk_goals",
        "daily_loss_limit": "risk_goals",
        "allowed_symbols_today": "markets_assets",
    }
    LOCAL_READ_ONLY_TEXT_ACTIONS: dict[str, str] = {
        "ventana recomendada": "recommended_window",
        "estado autostart": "autostart_status",
        "estado tareas": "task_status",
        "ver detalle tecnico": "technical_detail",
        "modo simple": "set_simple_mode",
        "modo normal": "set_normal_mode",
        "modo verbose": "set_verbose_mode",
    }
    LOCAL_READ_ONLY_MENU_OWNERS: dict[str, str] = {
        "recommended_window": "markets_assets",
        "autostart_status": "codex_system",
        "task_status": "codex_system",
        "technical_detail": "codex_system",
        "set_simple_mode": "codex_system",
        "set_normal_mode": "codex_system",
        "set_verbose_mode": "codex_system",
    }
    MENU_READ_ONLY_TEXT_COMMANDS: dict[str, str] = {
        "estado": "/status",
        "cuenta": "/show-account",
        "rendimiento": "/show-performance",
        "riesgo hoy": "/show-risk",
        "activos": "/show-symbols",
        "universo de mercados": "/show-market-universe",
        "mercado elegido ahora": "/show-market-focus",
        "ranking actual": "/show-opportunity-ranking",
        "por que cambio": "/show-market-rotation",
        "estado contexto": "/show-context-state",
        "ultimas operaciones": "/show-recent-trades",
        "pnl hoy": "/show-daily-pnl",
        "meta actual": "/show-daily-target",
        "loss actual": "/show-daily-loss-limit",
        "symbols hoy": "/show-allowed-symbols-today",
        "stop diario": "/show-daily-stop-state",
        "modo actual": "/show-current-mode",
        "real": "/show-real-mode",
        "ver modo real": "/show-real-mode",
        "codex status": "/show-codex-status",
        "tokens codex": "/show-codex-budget",
        "codex ayuda": "/show-codex-login-help",
        "codex slots": "/show-codex-slots",
    }
    MENU_SENSITIVE_TEXT_ACTIONS: dict[str, str] = {
        "iniciar bot": "start_demo",
        "pausar": "pause",
        "reanudar": "resume",
        "detener": "stop",
        "modo paper": "set_mode_paper",
        "modo demo": "set_mode_demo",
        "activar real": "set_mode_real",
        "habilitar hoy": "enable_trading_today",
        "deshabilitar hoy": "disable_trading_today",
    }
    MENU_PROMPT_TEXT_ACTIONS: dict[str, str] = {
        "set meta usd": "daily_target",
        "set loss usd": "daily_loss_limit",
        "set symbols": "allowed_symbols_today",
    }
    DIRECT_COMMAND_ALIASES: dict[str, str] = {
        "/show_account": "/show-account",
        "/show_performance": "/show-performance",
        "/show_risk": "/show-risk",
        "/show_symbols": "/show-symbols",
        "/show_market_universe": "/show-market-universe",
        "/show_market_focus": "/show-market-focus",
        "/show_opportunity_ranking": "/show-opportunity-ranking",
        "/show_market_rotation": "/show-market-rotation",
        "/show_context_state": "/show-context-state",
        "/show_recent_trades": "/show-recent-trades",
        "/show_daily_pnl": "/show-daily-pnl",
        "/show_daily_target": "/show-daily-target",
        "/show_daily_loss_limit": "/show-daily-loss-limit",
        "/show_daily_stop_state": "/show-daily-stop-state",
        "/show_allowed_symbols_today": "/show-allowed-symbols-today",
        "/show_codex_status": "/show-codex-status",
        "/show_codex_budget": "/show-codex-budget",
        "/show_codex_login_help": "/show-codex-login-help",
        "/show_codex_slots": "/show-codex-slots",
        "/codex_slots": "/show-codex-slots",
        "/codex_set_slot_key": "/codex-set-slot-key",
        "/show_current_mode": "/show-current-mode",
        "/show_real_mode": "/show-real-mode",
        "/estado": "/status",
        "/cuenta": "/show-account",
        "/riesgo": "/show-risk",
        "/activos": "/show-symbols",
        "/universo": "/show-market-universe",
        "/mercado": "/show-market-focus",
        "/ranking": "/show-opportunity-ranking",
        "/contexto": "/show-context-state",
        "/ultimas_operaciones": "/show-recent-trades",
        "/codex": "/show-codex-status",
        "/detalle": "/show-technical-detail",
        "/debug": "/show-technical-detail",
        "/modo_simple": "/set-operator-mode-simple",
        "/modo_normal": "/set-operator-mode-normal",
        "/modo_verbose": "/set-operator-mode-verbose",
    }

    def __init__(
        self,
        config: TelegramControlConfig,
        command_center: LocalCommandCenter,
        *,
        logger: logging.Logger | None = None,
        audit_logger: AuditLogger | None = None,
        transport: TelegramTransport | None = None,
    ) -> None:
        self.config = config
        self.command_center = command_center
        self.logger = logger or logging.getLogger("xm_bot.telegram.control")
        self.audit_logger = audit_logger or AuditLogger(
            command_center.settings.monitoring.logs_dir / "telegram_control_audit.jsonl"
        )
        self.transport = transport or _default_transport
        self._update_offset = 0
        self._panel_state: dict[str, dict[str, Any]] = {}
        self._pending_amount_requests: dict[str, dict[str, Any]] = {}
        self._pending_symbol_requests: dict[str, dict[str, Any]] = {}
        self._operator_state_store = TelegramOperatorStateStore(self._operator_state_dir())

    def run_forever(self) -> None:
        if not self.config.enabled:
            self.logger.info("telegram control panel disabled")
            return
        if not self.config.configured:
            raise RuntimeError("Telegram control panel is enabled but not fully configured.")
        self.ensure_polling_ready()
        self._refresh_bot_commands()
        self.logger.info("telegram control panel started for operators=%s", self.config.operator_chat_ids)
        _consecutive_errors = 0
        _max_backoff = 300.0  # 5 minutes cap
        while True:
            try:
                updates = self.fetch_updates()
                _consecutive_errors = 0
            except TimeoutError:
                _consecutive_errors += 1
                backoff = min(_max_backoff, max(float(self.config.poll_interval_seconds), 1.0) * (2 ** min(_consecutive_errors - 1, 6)))
                if _consecutive_errors == 1 or _consecutive_errors % 10 == 0:
                    self.logger.warning("telegram getUpdates timed out (attempt %d); retrying in %.0fs", _consecutive_errors, backoff)
                time.sleep(backoff)
                continue
            except error.URLError as exc:
                _consecutive_errors += 1
                backoff = min(_max_backoff, max(float(self.config.poll_interval_seconds), 1.0) * (2 ** min(_consecutive_errors - 1, 6)))
                if _consecutive_errors == 1 or _consecutive_errors % 10 == 0:
                    self.logger.warning("telegram getUpdates transport error=%s (attempt %d); retrying in %.0fs", exc, _consecutive_errors, backoff)
                time.sleep(backoff)
                continue
            except OSError as exc:
                _consecutive_errors += 1
                backoff = min(_max_backoff, max(float(self.config.poll_interval_seconds), 1.0) * (2 ** min(_consecutive_errors - 1, 6)))
                if _consecutive_errors == 1 or _consecutive_errors % 10 == 0:
                    self.logger.warning("telegram getUpdates OS error=%s (attempt %d); retrying in %.0fs", exc, _consecutive_errors, backoff)
                time.sleep(backoff)
                continue
            for update in updates:
                try:
                    self.handle_update(update)
                except Exception as exc:  # pragma: no cover - defensive runtime guard
                    self.logger.exception("telegram update handling failed: %s", exc)

    def fetch_updates(self) -> list[dict[str, Any]]:
        payload = {
            "timeout": self.config.long_poll_timeout_seconds,
            "offset": self._update_offset,
            "allowed_updates": ["message", "callback_query"],
        }
        response = self._call_api(
            "getUpdates",
            payload,
            timeout_seconds=self.config.long_poll_request_timeout_seconds,
        )
        updates = list(response.get("result", []))
        if updates:
            update_ids = [int(item.get("update_id", 0) or 0) for item in updates]
            self.logger.info(
                "telegram updates received count=%s first_update_id=%s last_update_id=%s",
                len(updates),
                min(update_ids),
                max(update_ids),
            )
            self._update_offset = max(int(item.get("update_id", 0)) for item in updates) + 1
        return updates

    def handle_update(self, update: dict[str, Any]) -> None:
        if "callback_query" in update:
            self._handle_callback_query(dict(update["callback_query"]))
            return
        if "message" in update:
            self._handle_message(dict(update["message"]))

    def ensure_polling_ready(self) -> dict[str, Any]:
        webhook_info = self._call_api("getWebhookInfo", {})
        result = dict(webhook_info.get("result", {}))
        webhook_url = str(result.get("url", "") or "")
        pending_updates = int(result.get("pending_update_count", 0) or 0)
        self.logger.info(
            "telegram polling preflight webhook_url=%s pending_updates=%s",
            webhook_url or "<empty>",
            pending_updates,
        )
        if webhook_url:
            delete_result = self._call_api("deleteWebhook", {"drop_pending_updates": False})
            self.logger.info(
                "telegram webhook cleared for polling pending_updates_before=%s response_ok=%s",
                pending_updates,
                bool(delete_result.get("ok", False)),
            )
        return result

    def force_main_menu(self, chat_id: str, *, text: str | None = None) -> dict[str, Any]:
        normalized_chat_id = str(chat_id or "").strip()
        if not self._is_authorized_chat(normalized_chat_id):
            raise RuntimeError(f"Chat {normalized_chat_id or '<empty>'} is not authorized for Telegram control.")
        panel_text = text or "Menu principal XM MT5 listo. Usa el teclado inferior."
        self.logger.info("telegram force main menu requested chat_id=%s", normalized_chat_id)
        self._audit_event(
            "telegram_force_main_menu",
            normalized_chat_id,
            {"reason": "LOCAL_RECOVERY", "text": panel_text},
        )
        return self._restore_main_menu(normalized_chat_id, panel_text, preserve_context=False, force=True)

    def send_panel(
        self,
        chat_id: str,
        *,
        text: str | None = None,
        message_id: int | None = None,
        force: bool = False,
    ) -> str:
        del message_id
        panel_text = text or "Menu principal XM MT5 listo. Usa el teclado inferior."
        state = dict(self._panel_state.get(chat_id, {}))
        last_sent_at = state.get("sent_at")
        cooldown_active = False
        if isinstance(last_sent_at, datetime):
            cooldown_active = (
                utc_now() - last_sent_at
            ).total_seconds() < max(self.MENU_RESTORE_DEDUPE_SECONDS, 1)
        if (
            not force
            and cooldown_active
            and state.get("active_menu") == "main"
            and state.get("keyboard_signature") == self._menu_signature("main")
        ):
            self._audit_event(
                "telegram_panel_suppressed",
                chat_id,
                {"reason": "MAIN_MENU_ALREADY_ACTIVE", "message_id": state.get("message_id")},
            )
            return "suppressed"
        self.logger.info(
            "telegram menu restore attempt chat_id=%s force=%s active_menu=%s cooldown_active=%s",
            chat_id,
            force,
            state.get("active_menu"),
            cooldown_active,
        )
        self._restore_main_menu(chat_id, panel_text, preserve_context=True, force=True)
        return "sent"

    def _handle_message(self, message: dict[str, Any]) -> None:
        chat_id = str(message.get("chat", {}).get("id", ""))
        chat_type = str(message.get("chat", {}).get("type", "") or "")
        text = str(message.get("text", "") or "").strip()
        text_preview = text[: self.INCOMING_TEXT_LOG_LIMIT]
        self.logger.info(
            "telegram incoming message chat_id=%s chat_type=%s text=%r",
            chat_id,
            chat_type or "<unknown>",
            text_preview,
        )
        if not self._is_authorized_chat(chat_id):
            self._send_message(chat_id, "No autorizado para este panel.")
            self._audit_event("telegram_control_rejected", chat_id, {"reason": "CHAT_NOT_ALLOWED", "message": message})
            return
        if chat_type and chat_type != "private":
            self.logger.warning(
                "telegram persistent menu requested outside private chat chat_id=%s chat_type=%s",
                chat_id,
                chat_type,
            )
            self._restore_main_menu(
                chat_id,
                "Este panel funciona mejor en el chat privado directo con el bot. Abre el chat privado y usa /menu.",
                preserve_context=False,
                force=True,
            )
            self._audit_event(
                "telegram_control_context_warning",
                chat_id,
                {"reason": "NON_PRIVATE_CHAT", "chat_type": chat_type, "message": message},
            )
            return

        state = self._panel_state_for_chat(chat_id)
        normalized = text.casefold()
        canonical_text = self.DIRECT_COMMAND_ALIASES.get(normalized, text)
        if normalized in {"/cancel", "cancelar", "cancel"}:
            self.logger.info("telegram recognized menu cancel chat_id=%s", chat_id)
            self._clear_pending_inputs(chat_id)
            safe_menu = self._safe_menu_from_state(state)
            self._send_with_menu(
                chat_id,
                "Accion cancelada.",
                active_menu=safe_menu,
                menu_stack=self._menu_stack_for_safe_menu(state, safe_menu),
            )
            return
        if normalized in {"back", "/back", "atras", "atrás"}:
            self.logger.info("telegram recognized menu back chat_id=%s", chat_id)
            self._clear_pending_inputs(chat_id)
            target_menu, target_stack = self._back_navigation(state)
            self._send_with_menu(chat_id, self._menu_restore_text(normalized), active_menu=target_menu, menu_stack=target_stack)
            return
        if normalized in {
            "/start",
            "/menu",
            "/panel",
            "/help",
            "hola",
            "hello",
            "hi",
            "menu",
            "panel",
            "help",
            "menu principal",
        }:
            self.logger.info("telegram recognized menu restore command chat_id=%s text=%r", chat_id, normalized)
            self._clear_pending_inputs(chat_id)
            self._restore_main_menu(
                chat_id,
                self._menu_restore_text(normalized),
                preserve_context=normalized not in {"/start", "hola", "hello", "hi"},
                force=normalized in {"/start", "hola", "hello", "hi"},
            )
            return
        submenu_key = self.MENU_SECTION_TEXT_ACTIONS.get(normalized)
        if submenu_key is not None:
            self.logger.info("telegram recognized submenu open chat_id=%s menu=%s", chat_id, submenu_key)
            self._clear_pending_inputs(chat_id)
            self._send_with_menu(
                chat_id,
                self._menu_open_text(submenu_key),
                active_menu=submenu_key,
                menu_stack=self._stack_for_opening_menu(state, submenu_key),
            )
            return
        local_read_only_key = self.LOCAL_READ_ONLY_TEXT_ACTIONS.get(normalized)
        if local_read_only_key is not None:
            self.logger.info("telegram recognized local read-only action chat_id=%s action=%s", chat_id, local_read_only_key)
            self._clear_pending_inputs(chat_id)
            owner_menu = self.LOCAL_READ_ONLY_MENU_OWNERS.get(local_read_only_key, "main")
            text_response = self._format_local_read_only_action(chat_id=chat_id, action_key=local_read_only_key)
            self._send_with_menu(
                chat_id,
                text_response,
                active_menu=owner_menu,
                menu_stack=self._stack_for_opening_menu(state, owner_menu),
            )
            return
        menu_command_text = self.MENU_READ_ONLY_TEXT_COMMANDS.get(normalized)
        if menu_command_text is not None:
            self.logger.info(
                "telegram recognized read-only menu command chat_id=%s command=%s",
                chat_id,
                menu_command_text,
            )
            self._clear_pending_inputs(chat_id)
            response = self._execute_command(chat_id=chat_id, command_text=menu_command_text)
            owner_menu = self._menu_owner_for_command(menu_command_text)
            self._send_with_menu(
                chat_id,
                self._render_response_for_chat(chat_id=chat_id, response=response),
                active_menu=owner_menu,
                menu_stack=self._stack_for_opening_menu(state, owner_menu),
            )
            return
        menu_sensitive_key = self.MENU_SENSITIVE_TEXT_ACTIONS.get(normalized)
        if menu_sensitive_key is not None:
            command_text = self.SENSITIVE_CALLBACKS[menu_sensitive_key]
            self.logger.info(
                "telegram recognized sensitive menu action chat_id=%s command=%s",
                chat_id,
                command_text,
            )
            self._clear_pending_inputs(chat_id)
            self._send_message(
                chat_id,
                f"Confirmar accion sensible: {command_text}",
                reply_markup=self._confirm_markup(menu_sensitive_key),
            )
            return
        menu_prompt_key = self.MENU_PROMPT_TEXT_ACTIONS.get(normalized)
        if menu_prompt_key is not None:
            self.logger.info(
                "telegram recognized prompt menu action chat_id=%s action=%s",
                chat_id,
                menu_prompt_key,
            )
            self._clear_pending_inputs(chat_id)
            owner_menu = self.PROMPT_MENU_OWNERS.get(menu_prompt_key, "main")
            prompt_stack = self._stack_for_opening_menu(state, owner_menu)
            if menu_prompt_key in self.AMOUNT_COMMANDS:
                self._pending_amount_requests[chat_id] = {
                    "action_key": menu_prompt_key,
                    "requested_at": utc_now().isoformat(),
                }
                prompt = (
                    "Envia la meta diaria en USD, por ejemplo: 25 o 25.50"
                    if menu_prompt_key == "daily_target"
                    else "Envia el limite diario de perdida en USD, por ejemplo: 20 o 20.50"
                )
                self._send_with_menu(chat_id, prompt, active_menu=f"prompt:{menu_prompt_key}", menu_stack=prompt_stack)
                return
            if menu_prompt_key in self.SYMBOL_LIST_COMMANDS:
                self._pending_symbol_requests[chat_id] = {
                    "action_key": menu_prompt_key,
                    "requested_at": utc_now().isoformat(),
                }
                self._send_with_menu(
                    chat_id,
                    "Envia los simbolos permitidos hoy separados por coma o espacio, por ejemplo: BTCUSD o EURUSD,XAUUSD",
                    active_menu=f"prompt:{menu_prompt_key}",
                    menu_stack=prompt_stack,
                )
                return
        if canonical_text in {
            "/status",
            "/show-account",
            "/show-performance",
            "/show-risk",
            "/show-symbols",
            "/show-recent-trades",
            "/health",
            "/validate-demo",
            "/help",
            "/show-daily-pnl",
            "/show-daily-target",
            "/show-daily-loss-limit",
            "/show-daily-stop-state",
            "/show-allowed-symbols-today",
            "/show-codex-status",
            "/show-codex-budget",
            "/show-codex-login-help",
            "/show-codex-slots",
            "/codex-set-slot-key",
            "/show-current-mode",
            "/show-real-mode",
            "/show-technical-detail",
            "/set-operator-mode-simple",
            "/set-operator-mode-normal",
            "/set-operator-mode-verbose",
        }:
            self.logger.info("telegram recognized direct command chat_id=%s command=%s", chat_id, canonical_text)
            if canonical_text == "/help":
                self._clear_pending_inputs(chat_id)
                self._restore_main_menu(chat_id, self._menu_restore_text("/help"), preserve_context=True, force=True)
                return
            if canonical_text == "/show-technical-detail":
                self._clear_pending_inputs(chat_id)
                self._send_with_menu(
                    chat_id,
                    self._technical_detail_text_for_chat(chat_id),
                    active_menu="codex_system",
                    menu_stack=self._stack_for_opening_menu(state, "codex_system"),
                )
                return
            if canonical_text in {
                "/set-operator-mode-simple",
                "/set-operator-mode-normal",
                "/set-operator-mode-verbose",
            }:
                self._clear_pending_inputs(chat_id)
                selected_mode = {
                    "/set-operator-mode-simple": "SIMPLE",
                    "/set-operator-mode-normal": "NORMAL",
                    "/set-operator-mode-verbose": "VERBOSE",
                }[canonical_text]
                confirmation = self._set_operator_message_mode(chat_id, selected_mode)
                self._send_with_menu(
                    chat_id,
                    confirmation,
                    active_menu="codex_system",
                    menu_stack=self._stack_for_opening_menu(state, "codex_system"),
                )
                return
            self._clear_pending_inputs(chat_id)
            response = self._execute_command(chat_id=chat_id, command_text=canonical_text)
            owner_menu = self._menu_owner_for_command(canonical_text)
            self._send_with_menu(
                chat_id,
                self._render_response_for_chat(chat_id=chat_id, response=response),
                active_menu=owner_menu,
                menu_stack=self._stack_for_opening_menu(state, owner_menu),
            )
            return
        for action_key, command_text in self.AMOUNT_COMMANDS.items():
            if text.startswith(f"{command_text} "):
                self._clear_pending_inputs(chat_id)
                amount = self._parse_usd_amount(text[len(command_text) :].strip())
                if amount is None:
                    self._send_with_menu(
                        chat_id,
                        "Monto invalido. Usa un valor en USD, por ejemplo: /set-daily-target 25",
                        active_menu=self.PROMPT_MENU_OWNERS.get(action_key, "main"),
                        menu_stack=self._stack_for_opening_menu(state, self.PROMPT_MENU_OWNERS.get(action_key, "main")),
                    )
                    return
                label = "meta diaria" if action_key == "daily_target" else "limite diario de perdida"
                self._send_message(
                    chat_id,
                    f"Confirmar {label}: ${amount:.2f}",
                    reply_markup=self._amount_confirm_markup(action_key, amount),
                )
                return
            if text == command_text:
                self._clear_pending_inputs(chat_id)
                self._pending_amount_requests[chat_id] = {"action_key": action_key, "requested_at": utc_now().isoformat()}
                prompt = (
                    "Envia la meta diaria en USD, por ejemplo: 25 o 25.50"
                    if action_key == "daily_target"
                    else "Envia el limite diario de perdida en USD, por ejemplo: 20 o 20.50"
                )
                owner_menu = self.PROMPT_MENU_OWNERS.get(action_key, "main")
                self._send_with_menu(
                    chat_id,
                    prompt,
                    active_menu=f"prompt:{action_key}",
                    menu_stack=self._stack_for_opening_menu(state, owner_menu),
                )
                return
        for action_key, command_text in self.SYMBOL_LIST_COMMANDS.items():
            if text.startswith(f"{command_text} "):
                self._clear_pending_inputs(chat_id)
                symbols = self._parse_symbol_list(text[len(command_text) :].strip())
                if not symbols:
                    self._send_with_menu(
                        chat_id,
                        "Lista invalida. Usa simbolos separados por coma o espacio, por ejemplo: /set-allowed-symbols-today BTCUSD",
                        active_menu=self.PROMPT_MENU_OWNERS.get(action_key, "main"),
                        menu_stack=self._stack_for_opening_menu(state, self.PROMPT_MENU_OWNERS.get(action_key, "main")),
                    )
                    return
                self._send_message(
                    chat_id,
                    f"Confirmar simbolos permitidos hoy: {', '.join(symbols)}",
                    reply_markup=self._symbols_confirm_markup(action_key, symbols),
                )
                return
            if text == command_text:
                self._clear_pending_inputs(chat_id)
                self._pending_symbol_requests[chat_id] = {
                    "action_key": action_key,
                    "requested_at": utc_now().isoformat(),
                }
                self._send_with_menu(
                    chat_id,
                    "Envia los simbolos permitidos hoy separados por coma o espacio, por ejemplo: BTCUSD o EURUSD,XAUUSD",
                    active_menu=f"prompt:{action_key}",
                    menu_stack=self._stack_for_opening_menu(state, self.PROMPT_MENU_OWNERS.get(action_key, "main")),
                )
                return
        # /codex-set-slot-key <function> <slot_n> <ENV_VAR>  — inline arg command
        if text.startswith("/codex-set-slot-key ") or text.startswith("/codex_set_slot_key "):
            raw_args = text.split(None, 1)[1].strip() if " " in text else ""
            self._clear_pending_inputs(chat_id)
            full_command = f"/codex-set-slot-key {raw_args}"
            response = self._execute_command(chat_id=chat_id, command_text=full_command)
            self._send_with_menu(
                chat_id,
                self._render_response_for_chat(chat_id=chat_id, response=response),
                active_menu="codex_system",
                menu_stack=self._stack_for_opening_menu(state, "codex_system"),
            )
            return
        if text in {"/codex-set-slot-key", "/codex_set_slot_key"}:
            self._clear_pending_inputs(chat_id)
            self._send_with_menu(
                chat_id,
                "Uso: /codex-set-slot-key <funcion> <slot_n> <ENV_VAR>\n"
                "Funciones: news, live_analysis, market_decision\n"
                "Ejemplo: /codex-set-slot-key news 1 CODEX_NEWS_KEY_1",
                active_menu="codex_system",
                menu_stack=self._stack_for_opening_menu(state, "codex_system"),
            )
            return
        pending_amount = self._pending_amount_requests.get(chat_id)
        pending_symbols = self._pending_symbol_requests.get(chat_id)
        if pending_amount is not None:
            amount = self._parse_usd_amount(text)
            if amount is None:
                self._send_with_menu(
                    chat_id,
                    "Monto invalido. Envia un valor en USD o usa Back / Menu principal para cancelar.",
                    active_menu=str(self._panel_state.get(chat_id, {}).get("active_menu") or "main"),
                    menu_stack=self._menu_stack_for_safe_menu(self._panel_state_for_chat(chat_id)),
                )
                return
            action_key = str(pending_amount["action_key"])
            label = "meta diaria" if action_key == "daily_target" else "limite diario de perdida"
            self._pending_amount_requests.pop(chat_id, None)
            self._send_message(
                chat_id,
                f"Confirmar {label}: ${amount:.2f}",
                reply_markup=self._amount_confirm_markup(action_key, amount),
            )
            return
        if pending_symbols is not None:
            symbols = self._parse_symbol_list(text)
            if not symbols:
                self._send_with_menu(
                    chat_id,
                    "Lista invalida. Envia simbolos separados por coma o espacio, o usa Back / Menu principal para cancelar.",
                    active_menu=str(self._panel_state.get(chat_id, {}).get("active_menu") or "main"),
                    menu_stack=self._menu_stack_for_safe_menu(self._panel_state_for_chat(chat_id)),
                )
                return
            action_key = str(pending_symbols["action_key"])
            self._pending_symbol_requests.pop(chat_id, None)
            self._send_message(
                chat_id,
                f"Confirmar simbolos permitidos hoy: {', '.join(symbols)}",
                reply_markup=self._symbols_confirm_markup(action_key, symbols),
            )
            return
        self.logger.info("telegram unknown text chat_id=%s text=%r restoring main menu", chat_id, text_preview)
        self._restore_main_menu(
            chat_id,
            "No entendi ese texto. Usa el menu inferior o escribe /help para ver los comandos utiles.",
            preserve_context=False,
        )

    def _handle_callback_query(self, query: dict[str, Any]) -> None:
        callback_id = str(query.get("id", ""))
        chat = dict(query.get("message", {})).get("chat", {})
        chat_id = str(chat.get("id", ""))
        if not self._is_authorized_chat(chat_id):
            self._answer_callback(callback_id, "No autorizado.")
            self._audit_event("telegram_control_rejected", chat_id, {"reason": "CHAT_NOT_ALLOWED", "callback": query})
            return

        data = str(query.get("data", "") or "")
        state = self._panel_state_for_chat(chat_id)
        if data == "panel:refresh":
            result = self.send_panel(chat_id, text="Menu principal restaurado.", force=False)
            if result == "suppressed":
                self._answer_callback(callback_id, "Menu vigente")
            else:
                self._answer_callback(callback_id, "Menu restaurado")
            return
        if data.startswith("show:"):
            key = data.split(":", 1)[1]
            command_text = self.READ_ONLY_CALLBACKS.get(key)
            if command_text is None:
                self._answer_callback(callback_id, "Accion invalida")
                return
            response = self._execute_command(chat_id=chat_id, command_text=command_text)
            self._answer_callback(callback_id, "Consulta completada")
            owner_menu = self._menu_owner_for_command(command_text)
            self._send_with_menu(
                chat_id,
                self._render_response_for_chat(chat_id=chat_id, response=response),
                active_menu=owner_menu,
                menu_stack=self._stack_for_opening_menu(state, owner_menu),
            )
            return
        if data.startswith("confirm:"):
            key = data.split(":", 1)[1]
            command_text = self.SENSITIVE_CALLBACKS.get(key)
            if command_text is None:
                self._answer_callback(callback_id, "Accion invalida")
                return
            self._answer_callback(callback_id, "Confirma la accion")
            self._send_message(
                chat_id,
                f"Confirmar accion sensible: {command_text}",
                reply_markup=self._confirm_markup(key),
            )
            return
        if data.startswith("prompt_amount:"):
            action_key = data.split(":", 1)[1]
            if action_key not in self.AMOUNT_COMMANDS:
                self._answer_callback(callback_id, "Accion invalida")
                return
            self._pending_amount_requests[chat_id] = {"action_key": action_key, "requested_at": utc_now().isoformat()}
            self._answer_callback(callback_id, "Envia el monto en USD")
            prompt = (
                "Envia la meta diaria en USD, por ejemplo: 25 o 25.50"
                if action_key == "daily_target"
                else "Envia el limite diario de perdida en USD, por ejemplo: 20 o 20.50"
            )
            owner_menu = self.PROMPT_MENU_OWNERS.get(action_key, "main")
            self._send_with_menu(
                chat_id,
                prompt,
                active_menu=f"prompt:{action_key}",
                menu_stack=self._stack_for_opening_menu(state, owner_menu),
            )
            return
        if data.startswith("prompt_symbols:"):
            action_key = data.split(":", 1)[1]
            if action_key not in self.SYMBOL_LIST_COMMANDS:
                self._answer_callback(callback_id, "Accion invalida")
                return
            self._pending_symbol_requests[chat_id] = {
                "action_key": action_key,
                "requested_at": utc_now().isoformat(),
            }
            self._answer_callback(callback_id, "Envia simbolos")
            owner_menu = self.PROMPT_MENU_OWNERS.get(action_key, "main")
            self._send_with_menu(
                chat_id,
                "Envia los simbolos permitidos hoy separados por coma o espacio, por ejemplo: BTCUSD o EURUSD,XAUUSD",
                active_menu=f"prompt:{action_key}",
                menu_stack=self._stack_for_opening_menu(state, owner_menu),
            )
            return
        if data.startswith("run:"):
            key = data.split(":", 1)[1]
            command_text = self.SENSITIVE_CALLBACKS.get(key)
            if command_text is None:
                self._answer_callback(callback_id, "Accion invalida")
                return
            response = self._execute_command(chat_id=chat_id, command_text=command_text, approved=True)
            self._answer_callback(callback_id, "Accion enviada")
            owner_menu = self.SENSITIVE_MENU_OWNERS.get(key, "main")
            self._send_with_menu(
                chat_id,
                self._render_response_for_chat(chat_id=chat_id, response=response),
                active_menu=owner_menu,
                menu_stack=self._stack_for_opening_menu(state, owner_menu),
            )
            return
        if data.startswith("run_amount:"):
            _, action_key, amount_raw = data.split(":", 2)
            command_text = self.AMOUNT_COMMANDS.get(action_key)
            amount = self._parse_usd_amount(amount_raw)
            if command_text is None or amount is None:
                self._answer_callback(callback_id, "Monto invalido")
                return
            response = self._execute_command(
                chat_id=chat_id,
                command_text=f"{command_text} {amount:.2f}",
                approved=True,
            )
            self._answer_callback(callback_id, "Limite actualizado")
            owner_menu = self.PROMPT_MENU_OWNERS.get(action_key, "main")
            self._send_with_menu(
                chat_id,
                self._render_response_for_chat(chat_id=chat_id, response=response),
                active_menu=owner_menu,
                menu_stack=self._stack_for_opening_menu(state, owner_menu),
            )
            return
        if data.startswith("run_symbols:"):
            _, action_key, symbols_raw = data.split(":", 2)
            command_text = self.SYMBOL_LIST_COMMANDS.get(action_key)
            symbols = self._parse_symbol_list(symbols_raw)
            if command_text is None or not symbols:
                self._answer_callback(callback_id, "Lista invalida")
                return
            response = self._execute_command(
                chat_id=chat_id,
                command_text=f"{command_text} {', '.join(symbols)}",
                approved=True,
            )
            self._answer_callback(callback_id, "Simbolos actualizados")
            owner_menu = self.PROMPT_MENU_OWNERS.get(action_key, "main")
            self._send_with_menu(
                chat_id,
                self._render_response_for_chat(chat_id=chat_id, response=response),
                active_menu=owner_menu,
                menu_stack=self._stack_for_opening_menu(state, owner_menu),
            )
            return
        if data == "cancel":
            self._answer_callback(callback_id, "Cancelado")
            self._clear_pending_inputs(chat_id)
            safe_menu = self._safe_menu_from_state(state)
            self._send_with_menu(
                chat_id,
                "Accion cancelada.",
                active_menu=safe_menu,
                menu_stack=self._menu_stack_for_safe_menu(state, safe_menu),
            )
            return
        self._answer_callback(callback_id, "Accion desconocida")

    def _execute_command(
        self,
        *,
        chat_id: str,
        command_text: str,
        approved: bool = False,
    ) -> dict[str, Any]:
        correlation_id = f"tg-{utc_now().strftime('%Y%m%dT%H%M%S%fZ')}-{command_text.strip('/').replace('-', '_')}"
        approval = None
        if approved:
            approval = LocalCommandApproval.approved_now(
                approved_by=self.config.requested_by,
                approval_reason=f"telegram_button_confirmed:{command_text}",
                ttl_minutes=self.command_center.config.approval_ttl_minutes,
            )
        request_model = LocalCommandRequest(
            command_text=command_text,
            requested_by=self.config.requested_by,
            source_channel=self.config.source_channel,
            correlation_id=correlation_id,
            requested_at=utc_now(),
            auth_token=self.config.control_auth_token,
            approval=approval,
            metadata={"telegram_chat_id": chat_id},
        )
        response = self.command_center.handle_request(request_model)
        payload = response.to_dict()
        self._audit_event(
            "telegram_control_command",
            chat_id,
            {"command_text": command_text, "response": payload, "approved": approved},
        )
        return payload

    def _call_api(
        self,
        method: str,
        payload: dict[str, Any],
        *,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        url = f"https://api.telegram.org/bot{self.config.bot_token}/{method}"
        status_code, response_payload = self.transport(
            url,
            payload,
            float(timeout_seconds if timeout_seconds is not None else self.config.api_timeout_seconds),
        )
        if not (200 <= status_code < 300) or not bool(response_payload.get("ok", False)):
            raise RuntimeError(f"Telegram API {method} failed: status={status_code} payload={response_payload}")
        return response_payload

    def _send_message(
        self,
        chat_id: str,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"chat_id": chat_id, "text": text[:3500], "disable_web_page_preview": True}
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        try:
            response = self._call_api("sendMessage", payload)
        except Exception as exc:
            self.logger.warning(
                "telegram sendMessage failed chat_id=%s has_reply_keyboard=%s has_inline_keyboard=%s error=%s",
                chat_id,
                bool(isinstance(reply_markup, dict) and "keyboard" in reply_markup),
                bool(isinstance(reply_markup, dict) and "inline_keyboard" in reply_markup),
                exc,
            )
            raise
        message = dict(response.get("result", {}))
        self.logger.info(
            "telegram sendMessage success chat_id=%s message_id=%s has_reply_keyboard=%s has_inline_keyboard=%s",
            chat_id,
            message.get("message_id"),
            bool(isinstance(reply_markup, dict) and "keyboard" in reply_markup),
            bool(isinstance(reply_markup, dict) and "inline_keyboard" in reply_markup),
        )
        return response

    def _send_with_menu(
        self,
        chat_id: str,
        text: str,
        *,
        active_menu: str = "main",
        menu_stack: list[str] | None = None,
    ) -> dict[str, Any]:
        effective_stack = self._normalize_menu_stack(menu_stack)
        render_menu = self._render_menu_for_active(active_menu, effective_stack)
        self.logger.info(
            "telegram rendering menu chat_id=%s active_menu=%s render_menu=%s menu_stack=%s",
            chat_id,
            active_menu,
            render_menu,
            effective_stack,
        )
        response = self._send_message(chat_id, text, reply_markup=self._menu_markup(render_menu))
        message = dict(response.get("result", {}))
        message_id_raw = message.get("message_id")
        message_id = int(message_id_raw) if isinstance(message_id_raw, int) else None
        self._remember_panel(
            chat_id=chat_id,
            message_id=message_id,
            text=text,
            active_menu=active_menu,
            menu_stack=effective_stack,
        )
        return response

    def _restore_main_menu(
        self,
        chat_id: str,
        text: str,
        *,
        preserve_context: bool,
        force: bool = False,
    ) -> dict[str, Any]:
        state = self._panel_state_for_chat(chat_id)
        menu_stack = self._stack_for_main_restore(state, preserve_context=preserve_context)
        if not force:
            current_signature = self._keyboard_signature_for_active("main", menu_stack)
            last_sent_at = state.get("sent_at")
            cooldown_active = False
            if isinstance(last_sent_at, datetime):
                cooldown_active = (
                    utc_now() - last_sent_at
                ).total_seconds() < max(self.MENU_RESTORE_DEDUPE_SECONDS, 1)
            if (
                cooldown_active
                and str(state.get("active_menu") or "main") == "main"
                and state.get("keyboard_signature") == current_signature
            ):
                self._audit_event(
                    "telegram_panel_suppressed",
                    chat_id,
                    {"reason": "MAIN_MENU_ALREADY_ACTIVE", "message_id": state.get("message_id")},
                )
                return {"ok": True, "result": {"suppressed": True}}
        return self._send_with_menu(chat_id, text, active_menu="main", menu_stack=menu_stack)

    def _answer_callback(self, callback_query_id: str, text: str) -> None:
        if not callback_query_id:
            return
        self._call_api(
            "answerCallbackQuery",
            {"callback_query_id": callback_query_id, "text": text[:180], "show_alert": False},
        )

    @staticmethod
    def _normalize_menu_stack(menu_stack: list[str] | None) -> list[str]:
        if not menu_stack:
            return ["main"]
        normalized = [str(item) for item in menu_stack if str(item).strip()]
        return normalized or ["main"]

    def _panel_state_for_chat(self, chat_id: str) -> dict[str, Any]:
        state = dict(self._panel_state.get(chat_id, {}))
        state["active_menu"] = str(state.get("active_menu") or "main")
        state["menu_stack"] = self._normalize_menu_stack(state.get("menu_stack"))
        state["message_mode"] = normalize_operator_message_mode(state.get("message_mode"))
        return state

    def _render_menu_for_active(self, active_menu: str, menu_stack: list[str]) -> str:
        if active_menu.startswith("prompt:"):
            return self._normalize_menu_stack(menu_stack)[-1]
        return active_menu if active_menu in self.MENU_LAYOUTS else "main"

    def _keyboard_signature_for_active(self, active_menu: str, menu_stack: list[str]) -> str:
        return self._menu_signature(self._render_menu_for_active(active_menu, menu_stack))

    def _safe_menu_from_state(self, state: dict[str, Any]) -> str:
        stack = self._normalize_menu_stack(state.get("menu_stack"))
        active_menu = str(state.get("active_menu") or "main")
        if active_menu.startswith("prompt:"):
            return stack[-1]
        if active_menu in self.MENU_LAYOUTS:
            return active_menu
        return stack[-1]

    def _menu_stack_for_safe_menu(self, state: dict[str, Any], safe_menu: str | None = None) -> list[str]:
        target_menu = safe_menu or self._safe_menu_from_state(state)
        stack = self._normalize_menu_stack(state.get("menu_stack"))
        if target_menu in stack:
            last_index = len(stack) - 1 - stack[::-1].index(target_menu)
            return stack[: last_index + 1]
        return stack + [target_menu]

    def _stack_for_main_restore(self, state: dict[str, Any], *, preserve_context: bool) -> list[str]:
        if not preserve_context:
            return ["main"]
        stack = self._normalize_menu_stack(state.get("menu_stack"))
        safe_menu = self._safe_menu_from_state(state)
        if safe_menu == "main":
            return stack
        return stack + ["main"]

    def _stack_for_opening_menu(self, state: dict[str, Any], target_menu: str) -> list[str]:
        stack = self._normalize_menu_stack(state.get("menu_stack"))
        safe_menu = self._safe_menu_from_state(state)
        if safe_menu not in stack:
            stack = stack + [safe_menu]
        if target_menu == safe_menu:
            return stack
        if target_menu in stack:
            last_index = len(stack) - 1 - stack[::-1].index(target_menu)
            return stack[: last_index + 1]
        return stack + [target_menu]

    def _back_navigation(self, state: dict[str, Any]) -> tuple[str, list[str]]:
        stack = self._normalize_menu_stack(state.get("menu_stack"))
        active_menu = str(state.get("active_menu") or "main")
        if active_menu.startswith("prompt:"):
            return stack[-1], stack
        if len(stack) > 1:
            new_stack = stack[:-1]
            return new_stack[-1], new_stack
        return "main", ["main"]

    def _menu_owner_for_command(self, command_text: str) -> str:
        return self.READ_ONLY_MENU_OWNERS.get(command_text, "main")

    def _operator_state_dir(self) -> Path:
        root_path = getattr(getattr(self.command_center, "settings", object()), "root_path", None)
        if isinstance(root_path, Path):
            return root_path / "data" / "control_center"
        logs_dir = getattr(getattr(self.command_center.settings, "monitoring", object()), "logs_dir", None)
        if isinstance(logs_dir, Path):
            if logs_dir.name.lower() == "logs":
                return logs_dir.parent / "data" / "control_center"
            if logs_dir.parent.name.lower() == "logs":
                return logs_dir.parent.parent / "data" / "control_center"
            return logs_dir.parent / "data" / "control_center"
        return Path.cwd() / "data" / "control_center"

    def _operator_message_mode_for_chat(self, chat_id: str) -> str:
        return self._operator_state_store.read_mode(chat_id)

    def _set_operator_message_mode(self, chat_id: str, mode: str) -> str:
        normalized_mode = self._operator_state_store.set_mode(chat_id, mode)
        description = {
            "SIMPLE": "mensajes cortos y faciles de leer",
            "NORMAL": "mensajes breves con un poco mas de contexto",
            "VERBOSE": "mensajes tecnicos completos",
        }[normalized_mode]
        return (
            f"✅ Modo {normalized_mode.lower()} activado.\n"
            f"Ahora veras {description}.\n"
            "Si quieres profundizar, usa Ver detalle tecnico o /debug."
        )

    def _technical_detail_text_for_chat(self, chat_id: str) -> str:
        detail = self._operator_state_store.read_last_detail(chat_id)
        if not isinstance(detail, dict):
            return "🔎 Detalle tecnico\nTodavia no hay un detalle reciente para mostrar."
        title = str(detail.get("title") or "Detalle tecnico").strip()
        source = str(detail.get("source") or "telegram").strip()
        updated_at = self._format_short_timestamp(detail.get("updated_at"))
        technical_text = str(detail.get("technical_text") or "").strip()
        if not technical_text:
            return "🔎 Detalle tecnico\nTodavia no hay un detalle reciente para mostrar."
        header = [f"🔎 {title}", f"Fuente: {source}"]
        if updated_at != "UNAVAILABLE":
            header.append(f"Actualizado: {updated_at}")
        return "\n".join([*header, "", technical_text])

    def _render_response_for_chat(self, *, chat_id: str, response: dict[str, Any]) -> str:
        command = str(response.get("command", "") or "")
        simple_text = self._format_simple_response(response)
        normal_text = self._format_normal_response(response)
        technical_text = self._format_response(response)
        self._operator_state_store.write_last_detail(
            chat_id,
            simple_text=simple_text,
            normal_text=normal_text,
            technical_text=technical_text,
            title=self._response_title(response),
            source="command_center",
            command=command,
            correlation_id=str(response.get("correlation_id") or ""),
        )
        return select_operator_message_text(
            mode=self._operator_message_mode_for_chat(chat_id),
            simple_text=simple_text,
            normal_text=normal_text,
            technical_text=technical_text,
        )

    @staticmethod
    def _menu_open_text(menu_key: str) -> str:
        texts = {
            "operation": "Operacion XM MT5: elige una accion operativa segura.",
            "status_account": "Estado y cuenta XM MT5: elige la vista que quieres revisar.",
            "risk_goals": "Riesgo y objetivos XM MT5: revisa o ajusta limites del dia.",
            "markets_assets": "Mercado y activos XM MT5: revisa simbolos y contexto operativo.",
            "codex_system": "Codex y sistema XM MT5: revisa integraciones y servicios del puesto.",
        }
        return texts.get(menu_key, "Menu XM MT5 listo.")

    def _format_local_read_only_action(self, *, chat_id: str, action_key: str) -> str:
        if action_key == "recommended_window":
            response = self._execute_command(chat_id=chat_id, command_text="/status")
            payload = dict(response.get("payload", {}))
            simple_text = self._format_time_window_simple_card(payload)
            normal_text = simple_text
            technical_text = self._format_time_window_card(payload)
            self._operator_state_store.write_last_detail(
                chat_id,
                simple_text=simple_text,
                normal_text=normal_text,
                technical_text=technical_text,
                title="Ventana recomendada",
                source="command_center",
                command="local:recommended_window",
                correlation_id=str(response.get("correlation_id") or ""),
            )
            return select_operator_message_text(
                mode=self._operator_message_mode_for_chat(chat_id),
                simple_text=simple_text,
                normal_text=normal_text,
                technical_text=technical_text,
            )
        if action_key == "autostart_status":
            payload = self._read_autostart_status()
            simple_text = self._format_autostart_status_simple_card(payload)
            technical_text = self._format_autostart_status_card(payload)
            self._operator_state_store.write_last_detail(
                chat_id,
                simple_text=simple_text,
                normal_text=simple_text,
                technical_text=technical_text,
                title="Estado autostart",
                source="command_center",
                command="local:autostart_status",
            )
            return select_operator_message_text(
                mode=self._operator_message_mode_for_chat(chat_id),
                simple_text=simple_text,
                normal_text=simple_text,
                technical_text=technical_text,
            )
        if action_key == "task_status":
            payload = self._read_autostart_task_status()
            simple_text = self._format_task_status_simple_card(payload)
            technical_text = self._format_task_status_card(payload)
            self._operator_state_store.write_last_detail(
                chat_id,
                simple_text=simple_text,
                normal_text=simple_text,
                technical_text=technical_text,
                title="Estado tareas",
                source="command_center",
                command="local:task_status",
            )
            return select_operator_message_text(
                mode=self._operator_message_mode_for_chat(chat_id),
                simple_text=simple_text,
                normal_text=simple_text,
                technical_text=technical_text,
            )
        if action_key == "technical_detail":
            return self._technical_detail_text_for_chat(chat_id)
        if action_key == "set_simple_mode":
            return self._set_operator_message_mode(chat_id, "SIMPLE")
        if action_key == "set_normal_mode":
            return self._set_operator_message_mode(chat_id, "NORMAL")
        if action_key == "set_verbose_mode":
            return self._set_operator_message_mode(chat_id, "VERBOSE")
        return "XM BOT | SISTEMA\nUNAVAILABLE"

    def _read_autostart_status(self) -> dict[str, Any]:
        path = getattr(self.command_center.config, "autostart_state_file", None)
        if not isinstance(path, Path) or not path.exists():
            return {}
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def _read_autostart_task_status(self) -> list[dict[str, Any]]:
        task_names_literal = ",".join(f"'{name}'" for name in self.AUTOSTART_TASK_NAMES)
        script = (
            "$names=@("
            + task_names_literal
            + "); $tasks=@(); foreach($name in $names){ "
            + "$task=Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue; "
            + "$info=Get-ScheduledTaskInfo -TaskName $name -ErrorAction SilentlyContinue; "
            + "$tasks += [pscustomobject]@{task_name=$name; exists=($null -ne $task); "
            + "state=(if($null -ne $task){$task.State}else{'MISSING'}); "
            + "last_run_time=(if($null -ne $info){$info.LastRunTime}else{$null}); "
            + "last_task_result=(if($null -ne $info){$info.LastTaskResult}else{$null})}; }; "
            + "$tasks | ConvertTo-Json -Depth 5 -Compress"
        )
        try:
            completed = subprocess.run(
                ["powershell", "-NoProfile", "-Command", script],
                capture_output=True,
                text=True,
                check=False,
                timeout=15,
            )
        except (OSError, subprocess.TimeoutExpired):
            return []
        if completed.returncode != 0 or not completed.stdout.strip():
            return []
        try:
            parsed = json.loads(completed.stdout)
        except json.JSONDecodeError:
            return []
        if isinstance(parsed, dict):
            return [parsed]
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]
        return []

    @classmethod
    def _format_autostart_status_card(cls, payload: dict[str, Any]) -> str:
        if not isinstance(payload, dict) or not payload:
            return "XM BOT | AUTOSTART\nUNAVAILABLE"
        telegram = payload.get("telegram") if isinstance(payload.get("telegram"), dict) else {}
        runtime = payload.get("runtime") if isinstance(payload.get("runtime"), dict) else {}
        boot = payload.get("boot") if isinstance(payload.get("boot"), dict) else {}
        lines = [
            "XM BOT | AUTOSTART",
            "Telegram: " + cls._display_text(telegram.get("status")),
            "Runtime: " + cls._display_text(runtime.get("status")),
            "Boot: " + cls._display_text(boot.get("status")),
        ]
        if runtime.get("selected_mode"):
            lines.append("Modo guardado: " + cls._display_text(runtime.get("selected_mode")))
        if runtime.get("message"):
            lines.append("Detalle runtime: " + cls._display_text(runtime.get("message")))
        if telegram.get("message"):
            lines.append("Detalle Telegram: " + cls._display_text(telegram.get("message")))
        return "\n".join(lines)

    @classmethod
    def _format_task_status_card(cls, payload: list[dict[str, Any]]) -> str:
        if not payload:
            return "XM BOT | TAREAS\nUNAVAILABLE"
        lines = ["XM BOT | TAREAS"]
        for item in payload[:2]:
            lines.append(
                f"{cls._display_text(item.get('task_name'))}: "
                f"{cls._display_text(item.get('state'))} | Existe: {cls._format_bool(item.get('exists'))}"
            )
        return "\n".join(lines)

    @classmethod
    def _format_time_window_card(cls, payload: dict[str, Any]) -> str:
        blocking_summary = payload.get("blocking_summary")
        if not isinstance(blocking_summary, dict):
            return "XM BOT | VENTANA RECOMENDADA\nUNAVAILABLE"
        recommendation = blocking_summary.get("time_window_recommendation")
        if not isinstance(recommendation, dict) or not recommendation:
            return "XM BOT | VENTANA RECOMENDADA\nUNAVAILABLE"
        return "\n".join(
            [
                "XM BOT | VENTANA RECOMENDADA",
                f"Min holding: {cls._display_text(recommendation.get('min_holding_minutes'))} min",
                f"Max holding: {cls._display_text(recommendation.get('max_holding_minutes'))} min",
                f"Preferida: {cls._display_text(recommendation.get('preferred_holding_window_minutes'))} min",
                f"Salida por tiempo: {cls._format_bool(recommendation.get('time_based_exit_enabled'))}",
                f"Salida fin de sesion: {cls._format_bool(recommendation.get('session_end_exit_enabled'))}",
                f"Salida por volatilidad: {cls._format_bool(recommendation.get('volatility_exit_enabled'))}",
            ]
        )

    def _is_authorized_chat(self, chat_id: str) -> bool:
        return bool(chat_id) and chat_id in set(self.config.operator_chat_ids)

    def _remember_panel(
        self,
        *,
        chat_id: str,
        message_id: int | None,
        text: str,
        active_menu: str = "main",
        menu_stack: list[str] | None = None,
    ) -> None:
        effective_stack = self._normalize_menu_stack(menu_stack)
        render_menu = self._render_menu_for_active(active_menu, effective_stack)
        last_safe_menu = effective_stack[-2] if len(effective_stack) > 1 else "main"
        self._panel_state[chat_id] = {
            "message_id": message_id,
            "text": text,
            "sent_at": utc_now(),
            "active_menu": active_menu,
            "last_safe_menu": last_safe_menu,
            "menu_stack": effective_stack,
            "message_mode": self._operator_message_mode_for_chat(chat_id),
            "keyboard_signature": self._menu_signature(render_menu),
        }

    @classmethod
    def _menu_markup(cls, menu_key: str) -> dict[str, Any]:
        layout = cls.MENU_LAYOUTS.get(menu_key, cls.MENU_LAYOUTS["main"])
        return {
            "keyboard": [
                [{"text": button_text} for button_text in row]
                for row in layout
            ],
            "resize_keyboard": True,
            "one_time_keyboard": False,
            "is_persistent": True,
            "selective": False,
            "input_field_placeholder": cls.MENU_INPUT_PLACEHOLDERS.get(menu_key, "Usa el menu XM MT5"),
        }

    @staticmethod
    def _confirm_markup(action_key: str) -> dict[str, Any]:
        return {
            "inline_keyboard": [
                [
                    {"text": "Confirmar", "callback_data": f"run:{action_key}"},
                    {"text": "Cancelar", "callback_data": "cancel"},
                ]
            ]
        }

    @staticmethod
    def _amount_confirm_markup(action_key: str, amount_usd: float) -> dict[str, Any]:
        return {
            "inline_keyboard": [
                [
                    {"text": "Confirmar", "callback_data": f"run_amount:{action_key}:{amount_usd:.2f}"},
                    {"text": "Cancelar", "callback_data": "cancel"},
                ]
            ]
        }

    @staticmethod
    def _symbols_confirm_markup(action_key: str, symbols: list[str]) -> dict[str, Any]:
        joined = ",".join(symbols)
        return {
            "inline_keyboard": [
                [
                    {"text": "Confirmar", "callback_data": f"run_symbols:{action_key}:{joined}"},
                    {"text": "Cancelar", "callback_data": "cancel"},
                ]
            ]
        }

    @staticmethod
    def _parse_usd_amount(value: str) -> float | None:
        candidate = value.strip().replace("$", "").replace(",", "")
        try:
            amount = float(candidate)
        except ValueError:
            return None
        if amount <= 0.0:
            return None
        return round(amount, 2)

    @staticmethod
    def _parse_symbol_list(value: str) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()
        for item in value.replace(",", " ").split():
            symbol = item.strip().upper()
            if not symbol or symbol in seen:
                continue
            seen.add(symbol)
            normalized.append(symbol)
        return normalized

    @classmethod
    def _menu_signature(cls, menu_key: str) -> str:
        return "|".join(
            button["text"]
            for row in cls._menu_markup(menu_key)["keyboard"]
            for button in row
            if isinstance(button, dict)
        )

    @staticmethod
    def _help_message() -> str:
        return (
            "Menu XM MT5 activo por secciones.\n"
            "Usa Operacion, Estado y cuenta, Riesgo y objetivos, Mercado y activos, o Codex y sistema.\n"
            "Comandos utiles: /start, /menu, /estado, /cuenta, /riesgo, /activos, /mercado, /ranking, /contexto, /ultimas_operaciones, /codex, /detalle, /debug"
        )

    def _menu_restore_text(self, normalized: str) -> str:
        if normalized in {"/help", "help"}:
            return self._help_message()
        if normalized in {"back", "/back", "atras", "atrás"}:
            return "Volviste al menu anterior seguro."
        if normalized in {"menu principal", "/menu", "menu", "/panel", "panel"}:
            return "Menu principal XM MT5 listo. Usa el teclado inferior."
        if normalized in {"hola", "hello", "hi"}:
            return "Menu principal XM MT5 listo. Usa el teclado inferior."
        return "Menu principal XM MT5 activado. Usa el teclado inferior."

    def _clear_pending_inputs(self, chat_id: str) -> None:
        self._pending_amount_requests.pop(chat_id, None)
        self._pending_symbol_requests.pop(chat_id, None)

    def _telegram_commands(self) -> list[dict[str, str]]:
        return [
            {"command": "start", "description": "Abrir menu principal"},
            {"command": "menu", "description": "Restaurar menu principal"},
            {"command": "help", "description": "Ayuda del panel"},
            {"command": "status", "description": "Estado operativo"},
            {"command": "estado", "description": "Mostrar estado compacto"},
            {"command": "cuenta", "description": "Mostrar cuenta activa"},
            {"command": "riesgo", "description": "Mostrar riesgo diario"},
            {"command": "activos", "description": "Mostrar activos y simbolos"},
            {"command": "mercado", "description": "Mostrar mercado elegido"},
            {"command": "ranking", "description": "Mostrar ranking actual"},
            {"command": "contexto", "description": "Mostrar estado del contexto"},
            {"command": "ultimas_operaciones", "description": "Mostrar ultimos cierres"},
            {"command": "codex", "description": "Mostrar estado Codex"},
            {"command": "detalle", "description": "Ver ultimo detalle tecnico"},
            {"command": "debug", "description": "Ver ultimo detalle tecnico"},
            {"command": "show_market_universe", "description": "Mostrar universo activo"},
            {"command": "show_market_focus", "description": "Mostrar foco del mercado"},
            {"command": "show_opportunity_ranking", "description": "Mostrar ranking de mercados"},
            {"command": "show_market_rotation", "description": "Mostrar cambio de mercado"},
            {"command": "show_context_state", "description": "Mostrar estado del contexto"},
            {"command": "show_current_mode", "description": "Mostrar modo runtime"},
            {"command": "show_codex_status", "description": "Mostrar estado Codex"},
            {"command": "show_codex_budget", "description": "Mostrar presupuesto Codex"},
            {"command": "show_codex_login_help", "description": "Mostrar ayuda de login Codex"},
            {"command": "show_codex_slots", "description": "Ver slots de credenciales Codex por funcion"},
            {"command": "codex_set_slot_key", "description": "Configurar env var de un slot Codex: /codex_set_slot_key news 0 CODEX_NEWS_KEY_0"},
            {"command": "modo_simple", "description": "Usar mensajes simples"},
            {"command": "modo_normal", "description": "Usar mensajes normales"},
            {"command": "modo_verbose", "description": "Usar mensajes tecnicos"},
        ]

    def _refresh_bot_commands(self) -> None:
        try:
            self._call_api("setMyCommands", {"commands": self._telegram_commands()})
        except Exception as exc:
            self.logger.warning("telegram setMyCommands failed: %s", exc)

    @classmethod
    def _format_response(cls, response: dict[str, Any]) -> str:
        payload = dict(response.get("payload", {}))
        command = str(response.get("command", "") or "")
        looks_like_status_payload = (
            isinstance(payload.get("runtime_mode_control"), dict)
            and isinstance(payload.get("blocking_summary"), dict)
            and isinstance(payload.get("operator_policy_state"), dict)
        )
        if command == "/show-account" and isinstance(payload.get("account_summary"), dict):
            return cls._format_account_summary_card(payload)
        if command == "/show-performance" and isinstance(payload.get("performance_summary"), dict):
            return cls._format_performance_summary_card(payload)
        if command == "/show-risk" and isinstance(payload.get("daily_risk_summary"), dict):
            return cls._format_daily_risk_summary_card(payload)
        if command == "/show-daily-stop-state" and isinstance(payload.get("daily_risk_summary"), dict):
            return cls._format_daily_stop_card(payload)
        if command == "/show-market-universe" and isinstance(payload.get("market_universe"), dict):
            return cls._format_market_universe_card(payload)
        if command == "/show-market-focus" and isinstance(payload.get("market_focus"), dict):
            return cls._format_market_focus_card(payload)
        if command == "/show-opportunity-ranking" and isinstance(payload.get("opportunity_ranking"), dict):
            return cls._format_opportunity_ranking_card(payload)
        if command == "/show-market-rotation" and isinstance(payload.get("market_rotation"), dict):
            return cls._format_market_rotation_card(payload)
        if command == "/show-context-state" and isinstance(payload.get("context_state"), dict):
            return cls._format_context_state_card(payload)
        if command == "/show-symbols" and isinstance(payload.get("symbols_summary"), dict):
            return cls._format_symbols_summary_card(payload)
        if command == "/show-recent-trades" and isinstance(payload.get("recent_trades"), dict):
            return cls._format_recent_trades_card(payload)
        if command == "/show-current-mode" and isinstance(payload.get("runtime_mode_control"), dict):
            return cls._format_current_mode_card(payload)
        if command in {"/show-codex-status", "/show-codex-budget"} and (
            isinstance(payload.get("codex_budget"), dict) or payload.get("codex_auth_status")
        ):
            return cls._format_codex_budget_card(payload)
        if command == "/show-codex-slots":
            return cls._format_codex_slots_simple_card(payload)
        if command == "/codex-set-slot-key":
            return cls._format_codex_set_slot_key_card(payload)
        if command == "/status" or looks_like_status_payload:
            return cls._format_status_card(payload)
        reason_codes = ", ".join(str(item) for item in response.get("reason_codes", [])) or "N/A"
        lines = [
            f"Comando: {command}",
            f"Estado: {response.get('status', '')}",
            f"Accion: {response.get('action_taken', '')}",
            f"Mensaje: {response.get('message', '')}",
            f"Motivos: {reason_codes}",
        ]
        if isinstance(payload.get("process_state"), dict):
            process_state = dict(payload["process_state"])
            lines.append(f"Proceso: {process_state.get('status', 'UNKNOWN')} pid={process_state.get('pid')}")
        if "pid" in payload:
            lines.append(f"PID: {payload.get('pid')}")
        if "export_path" in payload:
            lines.append(f"Export: {payload.get('export_path')}")
        if "health" in payload:
            health = dict(payload["health"])
            lines.append(f"Health: {health.get('overall_status', 'UNKNOWN')}")
        if "command_center" in payload:
            command_center = dict(payload["command_center"])
            lines.append(f"Modo control: {command_center.get('mode', 'unknown')}")
        if "runtime_mode_control" in payload and isinstance(payload["runtime_mode_control"], dict):
            runtime_mode = dict(payload["runtime_mode_control"])
            lines.append(
                "Modo runtime: "
                f"actual={runtime_mode.get('current_mode', 'UNKNOWN')} | "
                f"solicitado={runtime_mode.get('requested_mode', 'UNKNOWN')}"
            )
            lines.append(f"Modo activo: {runtime_mode.get('active_mode', 'UNKNOWN')}")
            lines.append(
                f"REAL locked: {'SI' if bool(runtime_mode.get('real_mode_locked')) else 'NO'}"
            )
            unlock_reason = runtime_mode.get("real_mode_unlock_reason")
            if unlock_reason:
                lines.append(f"Unlock REAL: {unlock_reason}")
            if runtime_mode.get("last_reason_code"):
                lines.append(f"Ultimo motivo modo: {runtime_mode.get('last_reason_code')}")
        if "telegram_delivery_scope" in payload and isinstance(payload["telegram_delivery_scope"], dict):
            scope = dict(payload["telegram_delivery_scope"])
            lines.append(
                "Scope Telegram: "
                f"coordinator_only={'SI' if bool(scope.get('coordinator_only')) else 'NO'}"
            )
        if "telegram_notifications" in payload and isinstance(payload["telegram_notifications"], dict):
            telegram_notifications = dict(payload["telegram_notifications"])
            lines.append(
                "Telegram notif: "
                f"{telegram_notifications.get('notification_mode', 'NORMAL')} | "
                f"suprimidas={telegram_notifications.get('suppressed_notifications_count', 0)}"
            )
            lines.append(
                "Motivo Telegram: "
                f"{telegram_notifications.get('last_notification_reason', 'N/A')}"
            )
            lines.append(
                "Presupuesto Telegram: "
                f"{telegram_notifications.get('messages_last_hour', 0)}/"
                f"{telegram_notifications.get('max_messages_per_hour_per_chat', 0)} por hora"
            )
            publisher = telegram_notifications.get("publisher")
            if isinstance(publisher, dict) and publisher.get("runtime_mode"):
                lines.append(
                    "Publicador Telegram: "
                    f"{publisher.get('runtime_mode')} pid={publisher.get('pid')}"
                )
        if "current_failover_mode" in payload and payload.get("current_failover_mode"):
            lines.append(f"Failover actual: {payload.get('current_failover_mode')}")
        if payload.get("codex_auth_status"):
            lines.append(
                "Codex auth: "
                f"{payload.get('codex_auth_status')} | "
                f"modo={payload.get('codex_auth_mode', 'UNKNOWN')}"
            )
        if payload.get("codex_limit_status"):
            lines.append(f"Codex limite: {payload.get('codex_limit_status')}")
        if payload.get("codex_last_error"):
            lines.append(f"Codex error: {payload.get('codex_last_error')}")
        codex_help = payload.get("codex_operator_help")
        codex_issue_active = (
            str(payload.get("codex_auth_status", "UNKNOWN")).upper() in {"LOGGED_OUT", "AUTH_INVALID"}
            or str(payload.get("codex_limit_status", "UNKNOWN")).upper() in {"RATE_LIMITED", "USAGE_EXHAUSTED"}
        )
        show_detailed_codex_help = response.get("command") in {
            "/show-codex-status",
            "/show-codex-login-help",
        } or codex_issue_active
        if isinstance(codex_help, dict) and codex_help.get("recommended_action") and show_detailed_codex_help:
            lines.append(f"Codex ayuda: {codex_help.get('recommended_action')}")
            if codex_help.get("recovery_summary"):
                lines.append(f"Codex recovery: {codex_help.get('recovery_summary')}")
            launchers = codex_help.get("launchers")
            if isinstance(launchers, dict):
                manual = launchers.get("manual_login")
                if isinstance(manual, dict):
                    lines.append(f"Launcher login: {manual.get('name')}")
                    lines.append(f"Ruta login: {manual.get('path')}")
                switch = launchers.get("switch_account")
                if isinstance(switch, dict):
                    lines.append(f"Launcher switch: {switch.get('name')}")
                    lines.append(f"Ruta switch: {switch.get('path')}")
                status = launchers.get("login_status")
                if isinstance(status, dict):
                    lines.append(f"Launcher status: {status.get('name')}")
                    lines.append(f"Ruta status: {status.get('path')}")
        if "blocking_summary" in payload and isinstance(payload["blocking_summary"], dict):
            blocking = dict(payload["blocking_summary"])
            if blocking.get("headline"):
                lines.append(f"Estado runtime: {blocking.get('headline')}")
            operational = blocking.get("operational_blocker")
            if isinstance(operational, dict) and operational.get("mode"):
                reason_text = ", ".join(str(item) for item in operational.get("reason_codes", [])[:3]) or "N/A"
                lines.append(f"Bloqueo operativo: {operational.get('mode')} ({reason_text})")
            contextual = blocking.get("contextual_blocker")
            if isinstance(contextual, dict) and contextual.get("decision_gate"):
                reason_text = ", ".join(str(item) for item in contextual.get("reason_codes", [])[:3]) or "N/A"
                lines.append(f"Bloqueo contextual: {contextual.get('decision_gate')} ({reason_text})")
            if "monitoring_only" in blocking:
                lines.append(
                    f"Monitoreo seguro: {'SI' if bool(blocking.get('monitoring_only')) else 'NO'}"
                )
            if "context_incomplete_detected" in blocking:
                lines.append(
                    f"Contexto incompleto: {'SI' if bool(blocking.get('context_incomplete_detected')) else 'NO'}"
                )
            if "stale_bridge_detected" in blocking:
                lines.append(
                    f"Bridge stale: {'SI' if bool(blocking.get('stale_bridge_detected')) else 'NO'}"
                )
            if "mt5_disconnected_detected" in blocking:
                lines.append(
                    "MT5 desconectado: "
                    f"{'SI' if bool(blocking.get('mt5_disconnected_detected')) else 'NO'}"
                )
            if "duplicate_runtime_processes_detected" in blocking:
                lines.append(
                    "Runtimes duplicados: "
                    f"{'SI' if bool(blocking.get('duplicate_runtime_processes_detected')) else 'NO'}"
                )
            if "daily_stop_active" in blocking:
                reason = blocking.get("daily_stop_reason_code")
                suffix = f" ({reason})" if reason else ""
                lines.append(
                    f"Stop diario activo: {'SI' if bool(blocking.get('daily_stop_active')) else 'NO'}{suffix}"
                )
            if "daily_trading_enabled" in blocking:
                lines.append(
                    "Trading habilitado hoy: "
                    f"{'SI' if bool(blocking.get('daily_trading_enabled')) else 'NO'}"
                )
            if "symbol_allowed_today" in blocking:
                lines.append(
                    "Simbolo permitido hoy: "
                    f"{'SI' if bool(blocking.get('symbol_allowed_today')) else 'NO'}"
                )
            timing_window = blocking.get("time_window_recommendation")
            if isinstance(timing_window, dict):
                lines.append(
                    "Ventana recomendada: "
                    f"{timing_window.get('min_holding_minutes')}m-"
                    f"{timing_window.get('max_holding_minutes')}m "
                    f"pref={timing_window.get('preferred_holding_window_minutes')}m"
                )
        if "latest_news_gate_decision" in payload and isinstance(payload["latest_news_gate_decision"], dict):
            decision = dict(payload["latest_news_gate_decision"])
            if decision:
                reasons = decision.get("reasons", [])
                reason_text = ", ".join(str(item) for item in reasons[:3]) if isinstance(reasons, list) else "N/A"
                lines.append(
                    f"News gate: {decision.get('decision_gate', 'UNKNOWN')} | Impacto: {decision.get('impact_level', 'UNKNOWN')}"
                )
                lines.append(f"Motivos news: {reason_text or 'N/A'}")
        if "latest_analysis_chain" in payload and isinstance(payload["latest_analysis_chain"], dict):
            analysis = dict(payload["latest_analysis_chain"])
            if analysis:
                lines.append(
                    f"Analisis: {analysis.get('decision_gate', 'UNKNOWN')} | Profiles: {analysis.get('completed_profiles', 0)}/{analysis.get('executed_profiles', 0)}"
                )
                if analysis.get("summary"):
                    lines.append(f"Resumen analisis: {analysis.get('summary')}")
                timing_window = analysis.get("timing_window")
                if isinstance(timing_window, dict):
                    lines.append(
                        "Holding: "
                        f"{timing_window.get('min_holding_minutes')}m-"
                        f"{timing_window.get('max_holding_minutes')}m "
                        f"pref={timing_window.get('preferred_holding_window_minutes')}m"
                    )
        if "local_analysis_agents" in payload and isinstance(payload["local_analysis_agents"], dict):
            agents = dict(payload["local_analysis_agents"])
            lines.append(
                "Agentes locales: "
                f"{agents.get('active_count', 0)}/{agents.get('total_agents', 0)} activos"
            )
            active_agents = [
                item
                for item in agents.get("agents", [])
                if isinstance(item, dict) and bool(item.get("active"))
            ]
            if active_agents:
                preview = ", ".join(
                    f"{item.get('agent_name')}={item.get('last_decision_gate') or 'N/A'}"
                    for item in active_agents[:3]
                )
                lines.append(f"Activos: {preview}")
        if "daily_pnl_management" in payload and isinstance(payload["daily_pnl_management"], dict):
            daily = dict(payload["daily_pnl_management"])
            policy_state = cls._policy_state(payload)
            lines.append(
                "PnL hoy: "
                f"{daily.get('today_pnl_realized_usd', 0.0):.2f} USD"
            )
            lines.append(
                "Meta / loss: "
                f"{daily.get('daily_profit_target_usd', 0.0):.2f} / "
                f"{daily.get('daily_loss_limit_usd', 0.0):.2f} USD"
            )
            lines.append(
                "Fuentes limites: "
                f"{daily.get('profit_target_source', 'default')} / "
                f"{daily.get('loss_limit_source', 'default')}"
            )
            if daily.get("trading_day"):
                lines.append(f"Dia trading: {daily.get('trading_day')}")
            stop_reason = daily.get("stop_reason_code")
            lines.append(
                f"Politica stop diaria: {'SI' if bool(policy_state.get('daily_stop_policy_enabled')) else 'NO'}"
            )
            lines.append(
                f"Estado stop diario: {cls._display_text(policy_state.get('daily_stop_state'))}"
            )
            lines.append(
                "Stop diario disparado: "
                f"{'SI' if bool(policy_state.get('daily_stop_triggered')) else 'NO'}"
                + (f" ({stop_reason})" if stop_reason else "")
            )
            lines.append(
                f"Trading habilitado hoy: {'SI' if bool(policy_state.get('trading_enabled_today')) else 'NO'}"
            )
            lines.append(
                f"Nuevas entradas: {'SI' if bool(policy_state.get('new_entries_allowed')) else 'NO'}"
            )
            lines.append(
                "Symbols hoy: "
                + (
                    ", ".join(str(item) for item in daily.get("allowed_symbols_today", []))
                    if daily.get("allowed_symbols_today")
                    else "configurados"
                )
            )
            if daily.get("configured_symbols"):
                lines.append(
                    "Symbols configurados: "
                    + ", ".join(str(item) for item in daily.get("configured_symbols", []))
                )
            lines.append(
                f"Close-only tras stop: {'SI' if bool(daily.get('close_only_mode')) else 'NO'}"
            )
            lines.append(
                f"Close-only activo: {'SI' if bool(policy_state.get('close_only_active')) else 'NO'}"
            )
            lines.append(
                f"Monitoreo seguro: {'SI' if bool(policy_state.get('monitoring_only')) else 'NO'}"
            )
            lines.append(
                f"Reanuda proximo dia: {'SI' if bool(daily.get('resume_on_next_day')) else 'NO'}"
            )
        if "watermarks" in payload:
            lines.append(f"Watermarks: {len(payload.get('watermarks', []))}")
        if "recent_decisions" in payload:
            lines.append(f"Decisiones: {len(payload.get('recent_decisions', []))}")
        if "recent_records" in payload:
            lines.append(f"News gate records: {len(payload.get('recent_records', []))}")
        if "reconciliation" in payload:
            reconciliation = dict(payload["reconciliation"])
            lines.append(f"Pendientes reconcile: {len(reconciliation.get('unreconciled', []))}")
        if "items" in payload and isinstance(payload["items"], list):
            items = [item for item in payload["items"] if isinstance(item, dict)]
            lines.append(
                "Checks: "
                f"{sum(1 for item in items if item.get('ok'))} ok / "
                f"{sum(1 for item in items if not item.get('ok') and item.get('severity') == 'WARNING')} warn / "
                f"{sum(1 for item in items if not item.get('ok') and item.get('severity') == 'ERROR')} err"
            )
            interesting = {}
            for item in items:
                name = str(item.get("name", ""))
                if name in {
                    "mt5_connectivity",
                    "bridge_outbound_state",
                    "runtime_watermark",
                    "restart_dedupe_check",
                    "reconciliation_health",
                    "telegram_control",
                    "failover_mode",
                    "latest_analysis_chain",
                }:
                    interesting[name] = "OK" if item.get("ok") else item.get("severity", "WARN")
            if interesting:
                lines.append(
                    "Checks clave: "
                    + ", ".join(f"{key}={value}" for key, value in interesting.items())
                )
        return "\n".join(lines)

    @classmethod
    def _policy_state(cls, payload: dict[str, Any]) -> dict[str, Any]:
        operator = (
            dict(payload.get("operator_policy_state", {}))
            if isinstance(payload.get("operator_policy_state"), dict)
            else {}
        )
        blocking = dict(payload.get("blocking_summary", {})) if isinstance(payload.get("blocking_summary"), dict) else {}
        risk = dict(payload.get("daily_risk_summary", {})) if isinstance(payload.get("daily_risk_summary"), dict) else {}
        account = dict(payload.get("account_summary", {})) if isinstance(payload.get("account_summary"), dict) else {}
        daily = (
            dict(payload.get("daily_pnl_management", {}))
            if isinstance(payload.get("daily_pnl_management"), dict)
            else {}
        )
        inferred_daily_policy_enabled = any(
            daily.get(key) not in {None, ""}
            for key in ("daily_profit_target_usd", "daily_loss_limit_usd")
        )
        daily_stop_policy_enabled = bool(
            operator.get(
                "daily_stop_policy_enabled",
                risk.get(
                    "daily_stop_policy_enabled",
                    account.get(
                        "daily_stop_policy_enabled",
                        blocking.get("daily_stop_policy_enabled", inferred_daily_policy_enabled),
                    ),
                ),
            )
        )
        daily_stop_triggered = bool(
            operator.get(
                "daily_stop_triggered",
                risk.get(
                    "daily_stop_triggered",
                    account.get(
                        "daily_stop_triggered",
                        blocking.get("daily_stop_active", daily.get("trading_stopped_for_day", False)),
                    ),
                ),
            )
        )
        daily_stop_state = operator.get("daily_stop_state") or risk.get("daily_stop_state")
        if daily_stop_state in {None, ""}:
            daily_stop_state = account.get("daily_stop_state")
        if daily_stop_state in {None, ""}:
            daily_stop_state = daily.get("daily_stop_state")
        if daily_stop_state in {None, ""}:
            daily_stop_state = "TRIGGERED" if daily_stop_triggered else ("ARMED" if daily_stop_policy_enabled else "DISABLED")
        close_only_after_stop = bool(
            operator.get(
                "close_only_after_stop",
                risk.get(
                    "close_only_after_stop",
                    account.get(
                        "close_only_after_stop",
                        blocking.get("close_only_after_stop", daily.get("close_only_mode", False)),
                    ),
                ),
            )
        )
        close_only_active = bool(
            operator.get(
                "close_only_active",
                risk.get(
                    "close_only_active",
                    account.get("close_only_active", daily_stop_triggered and close_only_after_stop),
                ),
            )
        )
        monitoring_only = bool(
            operator.get(
                "monitoring_only",
                risk.get("monitoring_only", account.get("monitoring_only", blocking.get("monitoring_only", False))),
            )
        )
        new_entries_allowed = bool(
            operator.get(
                "new_entries_allowed",
                risk.get(
                    "new_entries_allowed",
                    account.get("new_entries_allowed", blocking.get("new_entries_allowed", not monitoring_only)),
                ),
            )
        )
        trading_enabled_today = bool(
            operator.get(
                "trading_enabled_today",
                risk.get(
                    "trading_enabled_today",
                    account.get(
                        "trading_enabled_today",
                        blocking.get("daily_trading_enabled", daily.get("daily_trading_enabled", True)),
                    ),
                ),
            )
        )
        stop_reason_code = (
            operator.get("stop_reason_code")
            or risk.get("stop_reason_code")
            or account.get("stop_reason_code")
            or blocking.get("daily_stop_reason_code")
            or daily.get("stop_reason_code")
        )
        current_blocker_summary = (
            operator.get("current_blocker_summary")
            or risk.get("current_blocker_summary")
            or account.get("current_blocker_summary")
        )
        if not current_blocker_summary:
            if daily_stop_triggered:
                if stop_reason_code:
                    current_blocker_summary = (
                        "Daily stop triggered for the current trading day "
                        f"({stop_reason_code})."
                    )
                else:
                    current_blocker_summary = "Daily stop triggered for the current trading day."
            elif not trading_enabled_today:
                current_blocker_summary = "Trading is disabled by operator for the current trading day."
            else:
                current_blocker_summary = blocking.get("headline") or "Runtime status not available."
        hard_block_active = bool(
            operator.get(
                "hard_block_active",
                blocking.get("hard_block_active", monitoring_only and not new_entries_allowed),
            )
        )
        hard_block_source = (
            operator.get("hard_block_source")
            or risk.get("hard_block_source")
            or account.get("hard_block_source")
            or blocking.get("hard_block_source")
        )
        contextual_blocker = (
            risk.get("contextual_blocker")
            or account.get("contextual_blocker")
            or blocking.get("contextual_blocker")
        )
        if hard_block_source in {None, ""}:
            if not hard_block_active:
                hard_block_source = "NONE"
            elif daily_stop_triggered or not trading_enabled_today:
                hard_block_source = "POLICY"
            elif isinstance(blocking.get("operational_blocker"), dict) or isinstance(account.get("operational_blocker"), dict):
                hard_block_source = "OPERATIONAL"
            elif isinstance(contextual_blocker, dict):
                hard_block_source = "CONTEXTUAL"
            else:
                hard_block_source = "UNAVAILABLE"
        soft_context_summary = (
            operator.get("soft_context_summary")
            or risk.get("soft_context_summary")
            or account.get("soft_context_summary")
            or blocking.get("soft_context_summary")
        )
        soft_context_active = bool(
            operator.get(
                "soft_context_active",
                risk.get("soft_context_active", account.get("soft_context_active", blocking.get("soft_context_active", False))),
            )
        )
        if not soft_context_summary and isinstance(contextual_blocker, dict):
            contextual_gate = contextual_blocker.get("decision_gate")
            if contextual_gate == "REDUCE_RISK":
                soft_context_active = True
                soft_context_summary = cls._format_blocker(contextual_blocker, mode_key="decision_gate")
        informational_warning_codes = operator.get("informational_warning_codes")
        if informational_warning_codes is None:
            informational_warning_codes = (
                risk.get("informational_warning_codes")
                or account.get("informational_warning_codes")
                or blocking.get("informational_warning_codes", [])
            )
        operator_action = (
            operator.get("operator_action")
            or risk.get("operator_action")
            or account.get("operator_action")
            or blocking.get("operator_action")
        )
        if operator_action in {None, ""}:
            if daily_stop_triggered or stop_reason_code in {"DAILY_PROFIT_TARGET_REACHED", "DAILY_LOSS_LIMIT_REACHED"}:
                operator_action = "Espera al proximo trading day o ajusta los limites diarios con cuidado."
            elif not trading_enabled_today:
                operator_action = "Habilita 'trading hoy' desde Telegram o control local."
        return {
            "daily_stop_policy_enabled": daily_stop_policy_enabled,
            "daily_stop_triggered": daily_stop_triggered,
            "daily_stop_state": daily_stop_state,
            "close_only_after_stop": close_only_after_stop,
            "close_only_active": close_only_active,
            "monitoring_only": monitoring_only,
            "new_entries_allowed": new_entries_allowed,
            "trading_enabled_today": trading_enabled_today,
            "current_blocker_summary": current_blocker_summary,
            "hard_block_active": hard_block_active,
            "hard_block_source": hard_block_source,
            "hard_block_summary": operator.get("hard_block_summary") or blocking.get("hard_block_summary") or current_blocker_summary,
            "soft_context_active": soft_context_active,
            "soft_context_summary": soft_context_summary,
            "informational_warning_codes": list(informational_warning_codes or []),
            "operator_action": operator_action,
        }

    @classmethod
    def _autostart_state(cls, payload: dict[str, Any]) -> dict[str, Any]:
        autostart = (
            dict(payload.get("autostart_status", {}))
            if isinstance(payload.get("autostart_status"), dict)
            else {}
        )
        runtime = dict(autostart.get("runtime", {})) if isinstance(autostart.get("runtime"), dict) else {}
        telegram = dict(autostart.get("telegram", {})) if isinstance(autostart.get("telegram"), dict) else {}
        boot = dict(autostart.get("boot", {})) if isinstance(autostart.get("boot"), dict) else {}
        return {
            "runtime_status": runtime.get("status"),
            "runtime_message": runtime.get("message"),
            "runtime_selected_mode": runtime.get("selected_mode"),
            "runtime_updated_at": runtime.get("updated_at"),
            "telegram_status": telegram.get("status"),
            "telegram_message": telegram.get("message"),
            "telegram_updated_at": telegram.get("updated_at"),
            "boot_status": boot.get("status"),
            "boot_updated_at": boot.get("updated_at"),
        }

    @classmethod
    def _response_title(cls, response: dict[str, Any]) -> str:
        command = str(response.get("command", "") or "")
        titles = {
            "/status": "Estado",
            "/show-account": "Cuenta",
            "/show-performance": "Rendimiento",
            "/show-risk": "Riesgo hoy",
            "/show-daily-stop-state": "Stop diario",
            "/show-symbols": "Activos",
            "/show-market-universe": "Universo de mercados",
            "/show-market-focus": "Mercado elegido ahora",
            "/show-opportunity-ranking": "Ranking actual",
            "/show-market-rotation": "Por que cambio",
            "/show-context-state": "Estado contexto",
            "/show-recent-trades": "Ultimas operaciones",
            "/show-current-mode": "Modo actual",
            "/show-codex-status": "Codex",
            "/show-codex-budget": "Tokens Codex",
            "/show-codex-login-help": "Ayuda Codex",
            "/show-codex-slots": "Codex Slots",
            "/codex-set-slot-key": "Codex Slot Config",
        }
        return titles.get(command, "Detalle tecnico")

    @classmethod
    def _format_simple_response(cls, response: dict[str, Any]) -> str:
        payload = dict(response.get("payload", {}))
        command = str(response.get("command", "") or "")
        looks_like_status_payload = (
            isinstance(payload.get("runtime_mode_control"), dict)
            and isinstance(payload.get("blocking_summary"), dict)
            and isinstance(payload.get("operator_policy_state"), dict)
        )
        if command == "/show-account" and isinstance(payload.get("account_summary"), dict):
            return cls._format_account_summary_simple_card(payload)
        if command == "/show-performance" and isinstance(payload.get("performance_summary"), dict):
            return cls._format_performance_summary_simple_card(payload)
        if command == "/show-risk" and isinstance(payload.get("daily_risk_summary"), dict):
            return cls._format_daily_risk_summary_simple_card(payload)
        if command == "/show-daily-stop-state" and isinstance(payload.get("daily_risk_summary"), dict):
            return cls._format_daily_stop_simple_card(payload)
        if command == "/show-market-universe" and isinstance(payload.get("market_universe"), dict):
            return cls._format_market_universe_simple_card(payload)
        if command == "/show-market-focus" and isinstance(payload.get("market_focus"), dict):
            return cls._format_market_focus_simple_card(payload)
        if command == "/show-opportunity-ranking" and isinstance(payload.get("opportunity_ranking"), dict):
            return cls._format_opportunity_ranking_simple_card(payload)
        if command == "/show-market-rotation" and isinstance(payload.get("market_rotation"), dict):
            return cls._format_market_rotation_simple_card(payload)
        if command == "/show-context-state" and isinstance(payload.get("context_state"), dict):
            return cls._format_context_state_simple_card(payload)
        if command == "/show-symbols" and isinstance(payload.get("symbols_summary"), dict):
            return cls._format_symbols_summary_simple_card(payload)
        if command == "/show-recent-trades" and isinstance(payload.get("recent_trades"), dict):
            return cls._format_recent_trades_simple_card(payload)
        if command == "/show-current-mode" and isinstance(payload.get("runtime_mode_control"), dict):
            return cls._format_current_mode_simple_card(payload)
        if command in {"/show-codex-status", "/show-codex-budget"} and (
            isinstance(payload.get("codex_budget"), dict) or payload.get("codex_auth_status")
        ):
            return cls._format_codex_budget_simple_card(payload)
        if command == "/show-codex-login-help":
            return cls._format_codex_help_simple_card(payload)
        if command == "/show-codex-slots":
            return cls._format_codex_slots_simple_card(payload)
        if command == "/codex-set-slot-key":
            return cls._format_codex_set_slot_key_card(payload)
        if command == "/show-real-mode":
            return cls._format_real_preflight_card(payload)
        if command == "/status" or looks_like_status_payload:
            return cls._format_status_simple_card(payload)
        return cls._format_generic_simple_response(response)

    @classmethod
    def _format_normal_response(cls, response: dict[str, Any]) -> str:
        simple_text = cls._format_simple_response(response)
        payload = dict(response.get("payload", {}))
        policy_state = cls._policy_state(payload)
        command = str(response.get("command", "") or "")
        extra_lines: list[str] = []
        if command in {
            "/status",
            "/show-account",
            "/show-risk",
            "/show-current-mode",
            "/show-daily-stop-state",
        }:
            extra_lines.append("⚠️ Limite actual: " + cls._simple_limiting_text(payload))
            if policy_state.get("informational_warning_codes"):
                extra_lines.append(
                    "ℹ️ Avisos: " + cls._format_warning_codes(policy_state.get("informational_warning_codes"))
                )
        if command in {"/show-codex-status", "/show-codex-budget", "/show-codex-login-help", "/show-codex-slots"}:
            codex_action = cls._simple_codex_action(payload)
            if codex_action:
                extra_lines.append("👉 " + codex_action)
        if not extra_lines:
            extra_lines.append("🔎 Detalle tecnico: usa Ver detalle tecnico o /debug.")
        return "\n".join([simple_text, *extra_lines])

    @classmethod
    def _main_symbol(cls, payload: dict[str, Any]) -> str:
        account = dict(payload.get("account_summary", {})) if isinstance(payload.get("account_summary"), dict) else {}
        latest_state = dict(payload.get("latest_state", {})) if isinstance(payload.get("latest_state"), dict) else {}
        symbols = dict(payload.get("symbols_summary", {})) if isinstance(payload.get("symbols_summary"), dict) else {}
        market_focus = dict(payload.get("market_focus", {})) if isinstance(payload.get("market_focus"), dict) else {}
        if market_focus.get("primary_focus_symbol"):
            return str(market_focus.get("primary_focus_symbol"))
        if symbols.get("primary_focus_symbol"):
            return str(symbols.get("primary_focus_symbol"))
        active_symbols = account.get("active_symbols")
        if isinstance(active_symbols, list) and active_symbols:
            return str(active_symbols[0])
        if latest_state.get("symbol"):
            return str(latest_state.get("symbol"))
        if symbols.get("current_chart_symbol"):
            return str(symbols.get("current_chart_symbol"))
        return "UNAVAILABLE"

    @classmethod
    def _simple_limiting_text(cls, payload: dict[str, Any]) -> str:
        policy_state = cls._policy_state(payload)
        blocking = dict(payload.get("blocking_summary", {})) if isinstance(payload.get("blocking_summary"), dict) else {}
        if bool(policy_state.get("hard_block_active")):
            operational = blocking.get("operational_blocker")
            if isinstance(operational, dict):
                reasons = operational.get("reason_codes") or operational.get("reasons") or operational.get("mode")
                return summarize_reason_codes(reasons, fallback="la operacion sigue en revision")
            return simplify_reason_text(policy_state.get("current_blocker_summary"))
        if bool(policy_state.get("soft_context_active")):
            contextual = blocking.get("contextual_blocker")
            if isinstance(contextual, dict):
                return summarize_reason_codes(
                    contextual.get("reason_codes") or contextual.get("reasons"),
                    fallback="el bot esta en modo conservador",
                )
            return summarize_reason_codes(policy_state.get("soft_context_summary"), fallback="el bot esta en modo conservador")
        if bool(policy_state.get("daily_stop_triggered")):
            return "objetivo o limite diario alcanzado"
        if not bool(policy_state.get("trading_enabled_today")):
            return "trading deshabilitado hoy"
        return "sin limitaciones importantes"

    @classmethod
    def _simple_operator_action_text(cls, payload: dict[str, Any]) -> str:
        policy_state = cls._policy_state(payload)
        action = str(policy_state.get("operator_action") or "").strip()
        if action:
            return action
        if bool(policy_state.get("hard_block_active")):
            return "Revisa el panel tecnico antes de volver a operar."
        if bool(policy_state.get("soft_context_active")):
            return "Espera a que el contexto mejore antes de insistir."
        if not bool(policy_state.get("trading_enabled_today")):
            return "Habilita trading hoy cuando quieras volver a probar."
        return "Solo vigila el contexto y deja trabajar al bot."

    @classmethod
    def _simple_stop_state_text(cls, payload: dict[str, Any]) -> str:
        policy_state = cls._policy_state(payload)
        return "SI" if bool(policy_state.get("daily_stop_triggered")) else "NO"

    @classmethod
    def _format_status_simple_card(cls, payload: dict[str, Any]) -> str:
        policy_state = cls._policy_state(payload)
        runtime_mode = dict(payload.get("runtime_mode_control", {})) if isinstance(payload.get("runtime_mode_control"), dict) else {}
        process_state = dict(payload.get("process_state", {})) if isinstance(payload.get("process_state"), dict) else {}

        emoji = operator_status_emoji(
            hard_block_active=bool(policy_state.get("hard_block_active")),
            new_entries_allowed=bool(policy_state.get("new_entries_allowed")),
            monitoring_only=bool(policy_state.get("monitoring_only")),
            soft_context_active=bool(policy_state.get("soft_context_active")),
        )

        # Process running status
        proc_status = str(process_state.get("status", "")).upper()
        proc_pid = process_state.get("pid")
        if proc_status == "RUNNING":
            bot_line = f"🤖 Bot: Corriendo (PID {proc_pid})" if proc_pid else "🤖 Bot: Corriendo"
        elif proc_status == "STOPPED":
            bot_line = "🤖 Bot: Detenido — presiona Iniciar bot"
        elif proc_status == "PAUSED":
            bot_line = "🤖 Bot: Pausado — presiona Reanudar"
        else:
            bot_line = "🤖 Bot: Estado desconocido"

        # Trading status
        entries_ok = bool(policy_state.get("new_entries_allowed"))
        close_only = bool(policy_state.get("close_only_active"))
        monitoring = bool(policy_state.get("monitoring_only"))
        daily_stop = bool(policy_state.get("daily_stop_triggered"))

        if emoji == "🟢":
            trading_line = "📈 Trading: Abriendo posiciones"
        elif emoji == "🟡":
            if close_only:
                trading_line = "📉 Trading: Solo cierre de posiciones"
            elif daily_stop:
                trading_line = "🏁 Trading: Stop diario alcanzado"
            else:
                trading_line = "⚡ Trading: Modo conservador"
        else:
            trading_line = "🚫 Trading: Bloqueado"

        mode = cls._display_text(runtime_mode.get("active_mode") or runtime_mode.get("current_mode"))
        symbol = cls._main_symbol(payload)
        limiting = cls._simple_limiting_text(payload)
        action = cls._simple_operator_action_text(payload)

        lines = [
            f"{emoji} Estado XM Bot",
            "─────────────────────",
            bot_line,
            trading_line,
            f"🎯 Símbolo: {symbol}",
            f"⚙️  Modo: {mode}",
        ]
        if limiting and limiting != "sin limitaciones importantes":
            lines.append(f"⚠️  Límite: {limiting}")
        lines += [
            "─────────────────────",
            f"💡 {action}",
        ]
        return "\n".join(lines)

    @classmethod
    def _format_current_mode_simple_card(cls, payload: dict[str, Any]) -> str:
        runtime_mode = dict(payload.get("runtime_mode_control", {})) if isinstance(payload.get("runtime_mode_control"), dict) else {}
        policy_state = cls._policy_state(payload)
        real_locked = bool(runtime_mode.get("real_mode_locked"))
        current = cls._display_text(runtime_mode.get("current_mode"))
        active = cls._display_text(runtime_mode.get("active_mode"))
        entries_ok = bool(policy_state.get("new_entries_allowed"))
        monitoring = bool(policy_state.get("monitoring_only"))
        lines = [
            "🧭 Modo de operación",
            "─────────────────────",
            f"Modo seleccionado:  {current}",
            f"Modo activo:        {active}",
            f"Nuevas entradas:    {'✅ Sí' if entries_ok else '🚫 No'}",
            f"Solo monitoreo:     {'✅ Sí' if monitoring else 'No'}",
            "─────────────────────",
            ("🔒 REAL está bloqueado — desbloquea desde la PC" if real_locked
             else "⚠️  REAL solo se activa con desbloqueo local en la PC"),
            "💡 " + cls._simple_operator_action_text(payload),
        ]
        return "\n".join(lines)

    @classmethod
    def _format_real_preflight_card(cls, payload: dict[str, Any]) -> str:
        """Renders the REAL mode preflight status card."""
        runtime_mode = dict(payload.get("runtime_mode_control", {})) if isinstance(payload.get("runtime_mode_control"), dict) else {}
        preflight = dict(payload.get("preflight", {})) if isinstance(payload.get("preflight"), dict) else {}
        checks = list(preflight.get("checks", []))
        all_clear = bool(preflight.get("all_clear", False))
        blocking = list(preflight.get("blocking", []))
        real_locked = bool(runtime_mode.get("real_mode_locked"))
        unlock_file = str(runtime_mode.get("real_mode_unlock_file") or "data/control_center/real_mode.unlock")
        current = cls._display_text(runtime_mode.get("current_mode"))
        active = cls._display_text(runtime_mode.get("active_mode"))

        _CHECK_LABELS: dict[str, str] = {
            "REAL_UNLOCK_FILE": "Archivo desbloqueo",
            "KILL_SWITCH_CLEAR": "Kill switch libre",
            "DAILY_LIMIT_OK": "Límite diario OK",
            "BRIDGE_DATA_PRESENT": "Datos MT5 presentes",
            "PROCESS_RUNNING": "Proceso activo",
        }

        lines = [
            "🔐 Estado modo REAL",
            "─────────────────────",
            f"Modo actual:    {current}",
            f"Modo activo:    {active}",
            "─────────────────────",
        ]
        if checks:
            for chk in checks:
                name = str(chk.get("name", ""))
                ok = bool(chk.get("ok", False))
                is_blocking = bool(chk.get("blocking", False))
                label = _CHECK_LABELS.get(name, name)
                icon = "✅" if ok else ("🚫" if is_blocking else "⚠️")
                lines.append(f"{icon} {label}")
        else:
            lines.append("⚠️ Sin datos de preflight")

        lines.append("─────────────────────")
        if all_clear:
            lines.append("✅ Listo para activar REAL")
            lines.append("Pulsa Activar real para confirmar.")
        else:
            lines.append("🚫 REAL no puede activarse ahora")
            for b in blocking:
                if b == "REAL_UNLOCK_FILE":
                    lines.append(f"↳ Crea: {unlock_file}")
                elif b == "KILL_SWITCH_CLEAR":
                    lines.append("↳ Desactiva el kill switch primero")
                elif b == "DAILY_LIMIT_OK":
                    lines.append("↳ Límite diario excedido o trading deshabilitado")
                else:
                    lines.append(f"↳ {b}")
        return "\n".join(lines)

    @classmethod
    def _format_account_summary_simple_card(cls, payload: dict[str, Any]) -> str:
        summary = payload.get("account_summary")
        if not isinstance(summary, dict):
            return "💼 Mi Cuenta\n─────────────────────\nSin datos de cuenta ahora mismo."
        policy_state = cls._policy_state(payload)
        balance = cls._format_usd(summary.get("balance"))
        equity = cls._format_usd(summary.get("equity"))
        free_margin = cls._format_usd(summary.get("free_margin"))
        floating = cls._format_usd(summary.get("floating_pnl"))
        open_pos = int(summary.get("open_positions_count", 0) or 0)
        entries_ok = bool(policy_state.get("new_entries_allowed"))
        symbol = cls._main_symbol(payload)
        limiting = cls._simple_limiting_text(payload)
        action = cls._simple_operator_action_text(payload)
        lines = [
            "💼 Mi Cuenta",
            "─────────────────────",
            f"💰 Balance:         {balance}",
            f"📊 Equity:          {equity}",
            f"🆓 Margen libre:    {free_margin}",
            f"📈 PnL flotante:    {floating}",
            f"🔓 Posiciones:      {open_pos} abiertas",
            f"🎯 Activo principal: {symbol}",
            f"🚦 Nuevas entradas: {'✅ Sí' if entries_ok else '🚫 No'}",
        ]
        if limiting and limiting != "sin limitaciones importantes":
            lines.append(f"⚠️  Límite:          {limiting}")
        lines += [
            "─────────────────────",
            f"💡 {action}",
        ]
        return "\n".join(lines)

    @classmethod
    def _format_performance_summary_simple_card(cls, payload: dict[str, Any]) -> str:
        summary = payload.get("performance_summary")
        if not isinstance(summary, dict):
            return "📈 Resultados de hoy\n─────────────────────\nTodavía no hay operaciones cerradas hoy."
        closed = int(summary.get("trades_closed_today", 0) or 0)
        wins = int(summary.get("wins", 0) or 0)
        losses = int(summary.get("losses", 0) or 0)
        win_rate = cls._format_percentage(summary.get("win_rate"))
        pnl = cls._format_usd(summary.get("realized_pnl_today"))
        best = cls._format_trade_brief_simple(summary.get("best_trade_today"))
        last = cls._format_trade_brief_simple(summary.get("last_closed_trade"))
        pnl_emoji = "🟢" if (summary.get("realized_pnl_today") or 0) >= 0 else "🔴"
        lines = [
            "📈 Resultados de hoy",
            "─────────────────────",
            f"🔢 Operaciones cerradas: {closed}",
            f"✅ Ganadas:  {wins}    ❌ Perdidas: {losses}",
            f"🎯 Aciertos: {win_rate}",
            f"{pnl_emoji} Ganancia/Pérdida: {pnl}",
            f"🏆 Mejor op.:  {best}",
            f"🕐 Última op.: {last}",
            "─────────────────────",
            "💡 El bot sigue buscando oportunidades automáticamente.",
        ]
        return "\n".join(lines)

    @classmethod
    def _format_daily_risk_summary_simple_card(cls, payload: dict[str, Any]) -> str:
        summary = payload.get("daily_risk_summary")
        if not isinstance(summary, dict) or not summary.get("available", True):
            return "🛡️ Riesgo de hoy\n─────────────────────\nSin datos de riesgo por ahora."
        policy_state = cls._policy_state(payload)
        pnl = cls._format_usd(summary.get("today_pnl_realized_usd"))
        target = cls._format_usd(summary.get("daily_profit_target_usd"))
        loss_limit = cls._format_usd(summary.get("daily_loss_limit_usd"))
        remaining_profit = cls._format_usd(summary.get("remaining_profit_to_target_usd"))
        remaining_loss = cls._format_usd(summary.get("remaining_loss_capacity_usd"))
        stop_text = cls._simple_stop_state_text(payload)
        entries_ok = bool(policy_state.get("new_entries_allowed"))
        limiting = cls._simple_limiting_text(payload)
        action = cls._simple_operator_action_text(payload)
        pnl_val = summary.get("today_pnl_realized_usd") or 0
        pnl_emoji = "🟢" if pnl_val >= 0 else "🔴"
        lines = [
            "🛡️ Riesgo de hoy",
            "─────────────────────",
            f"{pnl_emoji} Ganancia/Pérdida hoy: {pnl}",
            f"🎯 Meta:           +{target}",
            f"🔻 Límite pérdida: -{loss_limit}",
            f"📏 Margen hasta meta:   {remaining_profit}",
            f"🆘 Margen hasta stop:   {remaining_loss}",
            f"🛑 Stop diario activo: {stop_text}",
            f"🚦 Nuevas entradas:    {'✅ Sí' if entries_ok else '🚫 No'}",
        ]
        if limiting and limiting != "sin limitaciones importantes":
            lines.append(f"⚠️  Límite: {limiting}")
        lines += [
            "─────────────────────",
            f"💡 {action}",
        ]
        return "\n".join(lines)

    @classmethod
    def _format_daily_stop_simple_card(cls, payload: dict[str, Any]) -> str:
        summary = payload.get("daily_risk_summary")
        if not isinstance(summary, dict) or not summary.get("available", True):
            return "🛑 Stop diario\n─────────────────────\nSin datos del stop diario por ahora."
        policy_state = cls._policy_state(payload)
        stop_on = bool(policy_state.get("daily_stop_triggered"))
        target_hit = bool(summary.get("target_reached"))
        loss_hit = bool(summary.get("loss_limit_reached"))
        close_only = bool(policy_state.get("close_only_after_stop"))
        resume_next = bool(summary.get("resume_on_next_day"))
        if target_hit:
            situation = "✅ Meta diaria alcanzada — ¡buen día!"
        elif loss_hit:
            situation = "🔴 Límite de pérdida alcanzado — descansamos hoy"
        else:
            situation = "🟢 Sin activar — el bot sigue operando"
        lines = [
            "🛑 Stop diario",
            "─────────────────────",
            f"Estado:           {'🛑 Activo' if stop_on else '🟢 Sin activar'}",
            f"Meta alcanzada:   {'✅ Sí' if target_hit else 'No'}",
            f"Pérdida límite:   {'🔴 Sí' if loss_hit else 'No'}",
            f"Solo cierre:      {'Sí' if close_only else 'No'}",
            f"Reinicia mañana:  {'✅ Sí' if resume_next else 'No'}",
            "─────────────────────",
            f"💡 {situation}",
        ]
        return "\n".join(lines)

    @classmethod
    def _format_symbols_summary_simple_card(cls, payload: dict[str, Any]) -> str:
        summary = payload.get("symbols_summary")
        if not isinstance(summary, dict):
            return "🪙 Activos\n─────────────────────\nSin datos de mercado por ahora."
        allowed = cls._format_list(summary.get("allowed_symbols_today"))
        watching = cls._format_list(summary.get("currently_monitored_symbols"))
        chart = (
            f"{cls._display_text(summary.get('current_chart_symbol'))} "
            f"{cls._display_text(summary.get('current_chart_timeframe'))}"
        ).strip()
        with_pos = cls._format_list(summary.get("open_position_symbols"))
        eligible = bool(summary.get("current_symbol_eligible_today"))
        lines = [
            "🪙 Activos",
            "─────────────────────",
            f"✅ Permitidos hoy:   {allowed}",
            f"👀 Monitoreando:     {watching}",
            f"📊 Vela activa:      {chart or 'ninguno'}",
            f"📌 Con posición:     {with_pos or 'ninguno'}",
            f"🎯 Activo elegible:  {'✅ Sí' if eligible else '🚫 No'}",
            "─────────────────────",
            "💡 El bot rota automáticamente al mejor activo disponible.",
        ]
        return "\n".join(lines)

    @classmethod
    def _format_market_universe_simple_card(cls, payload: dict[str, Any]) -> str:
        summary = payload.get("market_universe")
        if not isinstance(summary, dict):
            return "🌐 Mercados\n─────────────────────\nSin datos del universo activo."
        configured = cls._format_list(summary.get("configured_universe"))
        watchlist = cls._format_list(summary.get("active_watchlist"))
        primary = cls._display_text(summary.get("primary_focus_symbol"))
        disabled = cls._format_list(summary.get("disabled_symbols_today"))
        lines = [
            "🌐 Mercados",
            "─────────────────────",
            f"⚙️  Configurados:  {configured}",
            f"👀 En vigilancia: {watchlist}",
            f"🎯 Foco actual:   {primary or 'ninguno'}",
            f"🚫 Desactivados:  {disabled or 'ninguno'}",
            "─────────────────────",
            "💡 El bot elige automáticamente el mercado con mejor oportunidad.",
        ]
        return "\n".join(lines)

    @classmethod
    def _format_market_focus_simple_card(cls, payload: dict[str, Any]) -> str:
        summary = payload.get("market_focus")
        if not isinstance(summary, dict):
            return "🎯 Mercado en foco\n─────────────────────\nSin foco activo por ahora."
        action = str(summary.get("selection_action") or "").upper()
        primary = cls._display_text(summary.get("primary_focus_symbol"))
        alternates = cls._format_list(summary.get("secondary_watch_symbols"))
        reason = simplify_reason_text(summary.get("reason"))
        limiting = simplify_reason_text(summary.get("limiting_summary"))
        header_emoji = "🔄" if action == "ROTATE_SYMBOL" else ("⏸️" if not primary or primary == "—" else "🎯")
        lines = [
            f"{header_emoji} Mercado en foco",
            "─────────────────────",
            f"🎯 Mercado elegido:   {primary or 'ninguno'}",
            f"👀 Alternativas:      {alternates or 'ninguno'}",
            f"❓ Por qué:           {reason}",
        ]
        if limiting and limiting not in {"—", "sin datos", ""}:
            lines.append(f"⚠️  Qué lo limita:    {limiting}")
        lines += [
            "─────────────────────",
            "💡 El bot busca la mejor entrada en este activo automáticamente.",
        ]
        return "\n".join(lines)

    @classmethod
    def _format_opportunity_ranking_simple_card(cls, payload: dict[str, Any]) -> str:
        summary = payload.get("opportunity_ranking")
        if not isinstance(summary, dict):
            return "📊 Oportunidades\n─────────────────────\nSin datos de ranking ahora."
        rankings = summary.get("rankings")
        if not isinstance(rankings, list) or not rankings:
            return "📊 Oportunidades\n─────────────────────\nNingún mercado supera el filtro ahora.\n─────────────────────\n💡 El bot espera la próxima señal."
        lines = [
            "📊 Oportunidades",
            "─────────────────────",
        ]
        medals = ["🥇", "🥈", "🥉"]
        for i, item in enumerate(rankings[:3]):
            if not isinstance(item, dict):
                continue
            medal = medals[i] if i < len(medals) else "•"
            score = cls._format_score(item.get("opportunity_score"))
            directive = cls._display_text(item.get("directive"))
            symbol = cls._display_text(item.get("symbol"))
            lines.append(f"{medal} {symbol}: puntuación {score} — {directive}")
        top = rankings[0] if isinstance(rankings[0], dict) else {}
        top_summary = simplify_reason_text(top.get("operator_summary"))
        lines += [
            "─────────────────────",
            f"💡 {top_summary}" if top_summary else "💡 El bot evalúa cada ciclo para encontrar la mejor entrada.",
        ]
        return "\n".join(lines[:8])

    @classmethod
    def _format_market_rotation_simple_card(cls, payload: dict[str, Any]) -> str:
        summary = payload.get("market_rotation")
        if not isinstance(summary, dict):
            return "🔄 Cambio de mercado\n─────────────────────\nSin cambios recientes."
        changed = bool(summary.get("changed"))
        current = cls._display_text(summary.get("current_focus_symbol"))
        previous = cls._display_text(summary.get("changed_from_symbol"))
        reason = simplify_reason_text(summary.get("reason") or summary.get("last_rotation_reason"))
        last_time = cls._format_short_timestamp(summary.get("last_rotation_at"))
        lines = [
            "🔄 Cambio de mercado",
            "─────────────────────",
        ]
        if changed:
            lines.append(f"⬅️  Antes:   {previous}")
            lines.append(f"➡️  Ahora:   {current}")
        else:
            lines.append(f"🎯 Activo actual: {current}")
            lines.append("↔️  Sin cambios recientes")
        lines += [
            f"❓ Motivo:  {reason}",
            f"🕐 Hora:    {last_time}",
            "─────────────────────",
            "💡 El bot rota al mercado con mayor puntaje de oportunidad.",
        ]
        return "\n".join(lines)

    @classmethod
    def _format_context_state_simple_card(cls, payload: dict[str, Any]) -> str:
        summary = payload.get("context_state")
        if not isinstance(summary, dict):
            return "🧠 Contexto\n─────────────────────\nSin datos de contexto ahora."
        context_text = simplify_reason_text(summary.get("current_context_summary"))
        exec_text = simplify_reason_text(summary.get("current_execution_summary"))
        news_quality = cls._format_score(summary.get("news_context_quality"))
        exec_health = cls._format_score(summary.get("execution_feasibility"))
        lines = [
            "🧠 Contexto",
            "─────────────────────",
            f"🌍 Situación:       {context_text}",
            f"⚡ Ejecución:       {exec_text}",
            f"📰 Noticias:        {news_quality}",
            f"🔧 Salud técnica:   {exec_health}",
            "─────────────────────",
            "💡 Cuanto mejor sea el contexto, más agresivo entra el bot.",
        ]
        return "\n".join(lines)

    @classmethod
    def _format_recent_trades_simple_card(cls, payload: dict[str, Any]) -> str:
        recent = payload.get("recent_trades")
        if not isinstance(recent, dict):
            return "🧾 Últimas operaciones\n─────────────────────\nSin cierres recientes."
        trades = recent.get("trades")
        if not isinstance(trades, list) or not trades:
            return "🧾 Últimas operaciones\n─────────────────────\nNinguna operación cerrada todavía.\n─────────────────────\n💡 Cuando el bot cierre una operación aparecerá aquí."
        lines = [
            "🧾 Últimas operaciones",
            "─────────────────────",
        ]
        for trade in trades[:5]:
            if not isinstance(trade, dict):
                continue
            pnl_val = trade.get("pnl") or 0
            result_emoji = "✅" if pnl_val >= 0 else "❌"
            lines.append(f"{result_emoji} " + cls._format_recent_trade_line_simple(trade))
        lines += [
            "─────────────────────",
            "💡 Historial completo disponible en la cuenta MT5.",
        ]
        return "\n".join(lines[:9])

    @classmethod
    def _format_codex_budget_simple_card(cls, payload: dict[str, Any]) -> str:
        summary = payload.get("codex_budget")
        codex_payload = dict(summary) if isinstance(summary, dict) else dict(payload)
        auth_status = cls._display_text(codex_payload.get("codex_auth_status"))
        limit_status = cls._display_text(codex_payload.get("codex_limit_status"))
        logged_in = auth_status == "LOGGED_IN"
        limit_ok = limit_status in {"OK", "UNKNOWN", "UNAVAILABLE"}
        needs_action = not logged_in or not limit_ok
        action = cls._simple_codex_action(payload)
        lines = [
            "🤖 Asistente IA (Codex)",
            "─────────────────────",
            f"🔗 Conectado:     {'✅ Sí' if logged_in else '❌ No — necesita login'}",
            f"📊 Límite de uso: {'✅ OK' if limit_ok else '⚠️ Revisar'}",
        ]
        launcher_paths = codex_payload.get("launcher_paths")
        if needs_action and isinstance(launcher_paths, dict):
            manual = launcher_paths.get("manual_login")
            if isinstance(manual, dict) and manual.get("path"):
                lines.append(f"📁 Login manual: {cls._display_text(manual.get('path'))}")
        lines += [
            "─────────────────────",
            f"💡 {action}" if action else "💡 Inicia sesión en los slots de Codex para mejorar las decisiones.",
        ]
        return "\n".join(lines)

    @classmethod
    def _format_codex_help_simple_card(cls, payload: dict[str, Any]) -> str:
        codex_help = payload.get("codex_operator_help")
        if not isinstance(codex_help, dict):
            return "🤖 Asistente IA\n─────────────────────\nSin ayuda adicional disponible ahora."
        auth_status = cls._display_text(payload.get("codex_auth_status"))
        limit_status = cls._display_text(payload.get("codex_limit_status"))
        recommended = cls._display_text(codex_help.get("recommended_action"))
        lines = [
            "🤖 Asistente IA (Codex)",
            "─────────────────────",
            f"🔗 Estado:       {auth_status}",
            f"📊 Límite:       {limit_status}",
            f"📋 Qué hacer:    {recommended}",
            "─────────────────────",
            "💡 Usa /show-codex-slots para ver el estado de cada slot.",
        ]
        return "\n".join(lines)

    @classmethod
    def _format_codex_slots_simple_card(cls, payload: dict[str, Any]) -> str:
        from integrations.codex_function_slots import (
            format_function_slot_status_text,
            CODEX_FUNCTION_LABELS,
        )
        slots_data = payload.get("codex_function_slots")
        if not isinstance(slots_data, dict):
            return "🤖 Codex Slots\nSin datos de slots por ahora."
        status = {
            "generated_at": payload.get("generated_at", ""),
            "functions": slots_data,
        }
        return format_function_slot_status_text(status, mode="SIMPLE")

    @classmethod
    def _format_codex_set_slot_key_card(cls, payload: dict[str, Any]) -> str:
        if not isinstance(payload, dict):
            return "⚙️ Codex Slot Config\nSin resultado disponible."
        function = payload.get("function", "?")
        slot_index = payload.get("slot_index", "?")
        env_var = payload.get("api_key_env", "?")
        configured = payload.get("api_key_configured", False)
        icon = "✅" if configured else "⚠️"
        lines = [
            f"⚙️ Codex Slot Config",
            f"Funcion: {function}",
            f"Slot: {slot_index}",
            f"Env var: {env_var}",
            f"{icon} Clave {'configurada' if configured else 'NO configurada (env var vacia)'}",
        ]
        return "\n".join(lines)

    @classmethod
    def _format_autostart_status_simple_card(cls, payload: dict[str, Any]) -> str:
        if not isinstance(payload, dict) or not payload:
            return "🔁 Inicio automático\n─────────────────────\nSin datos de autostart."
        telegram = payload.get("telegram") if isinstance(payload.get("telegram"), dict) else {}
        runtime = payload.get("runtime") if isinstance(payload.get("runtime"), dict) else {}
        tg_status = cls._display_text(telegram.get("status"))
        rt_status = cls._display_text(runtime.get("status"))
        saved_mode = cls._display_text(runtime.get("selected_mode"))
        detail = cls._display_text(runtime.get("message") or telegram.get("message"))
        lines = [
            "🔁 Inicio automático",
            "─────────────────────",
            f"📱 Telegram:      {tg_status}",
            f"⚙️  Sistema:       {rt_status}",
            f"💾 Modo guardado: {saved_mode}",
            f"ℹ️  Detalle:       {detail}",
            "─────────────────────",
            "💡 El bot se inicia solo al arrancar si el autostart está activo.",
        ]
        return "\n".join(lines)

    @classmethod
    def _format_task_status_simple_card(cls, payload: list[dict[str, Any]]) -> str:
        if not payload:
            return "🗂️ Tareas del sistema\n─────────────────────\nSin datos de tareas programadas."
        lines = [
            "🗂️ Tareas del sistema",
            "─────────────────────",
        ]
        for item in payload[:3]:
            state = cls._display_text(item.get("state"))
            name = cls._display_text(item.get("task_name"))
            state_emoji = "✅" if "running" in state.lower() or "ready" in state.lower() else "⚠️"
            lines.append(f"{state_emoji} {name}: {state}")
        lines += [
            "─────────────────────",
            "💡 Las tareas del sistema se gestionan desde Windows Task Scheduler.",
        ]
        return "\n".join(lines)

    @classmethod
    def _format_time_window_simple_card(cls, payload: dict[str, Any]) -> str:
        blocking_summary = payload.get("blocking_summary")
        if not isinstance(blocking_summary, dict):
            return "⏱️ Tiempo recomendado\n─────────────────────\nSin recomendación por ahora."
        recommendation = blocking_summary.get("time_window_recommendation")
        if not isinstance(recommendation, dict) or not recommendation:
            return "⏱️ Tiempo recomendado\n─────────────────────\nSin recomendación por ahora."
        min_hold = cls._display_text(recommendation.get("min_holding_minutes"))
        max_hold = cls._display_text(recommendation.get("max_holding_minutes"))
        preferred = cls._display_text(recommendation.get("preferred_holding_window_minutes"))
        lines = [
            "⏱️ Tiempo recomendado",
            "─────────────────────",
            f"📏 Rango:      {min_hold} – {max_hold} min",
            f"⭐ Preferido:  {preferred} min",
            "─────────────────────",
            "💡 El bot gestiona los tiempos automáticamente según el mercado.",
        ]
        return "\n".join(lines)

    @classmethod
    def _format_generic_simple_response(cls, response: dict[str, Any]) -> str:
        status = str(response.get("status", "") or "").upper()
        action = str(response.get("action_taken", "") or "").upper()
        allowed = bool(response.get("allowed", False))
        message = str(response.get("message", "") or "Sin mensaje.").strip()
        command = str(response.get("command", "") or "").strip()
        payload = dict(response.get("payload", {}))

        # --- Control commands: start / stop / pause / resume ---
        if command in {"/start-demo", "/start-live"}:
            if status == "STARTED":
                pid = payload.get("pid")
                pid_text = f" (PID {pid})" if pid else ""
                return "\n".join([
                    f"✅ Bot iniciado{pid_text}",
                    "El bot está operando. Vigila el estado con /estado.",
                    "Para detenerlo usa el botón Detener.",
                ])
            if status == "NOOP" and "ALREADY_RUNNING" in action:
                ps = dict(payload.get("process_state", {})) if isinstance(payload.get("process_state"), dict) else {}
                pid = ps.get("pid") or payload.get("pid")
                pid_text = f" — PID {pid}" if pid else ""
                return "\n".join([
                    f"✅ Bot ya está corriendo{pid_text}",
                    "No hace falta volver a iniciarlo.",
                    "Revisa /estado para ver si está operando normalmente.",
                ])
            if status == "REJECTED":
                reason_codes = list(response.get("reason_codes", []))
                if "STARTUP_SELF_CHECK_FAILED" in reason_codes:
                    return "\n".join([
                        "⛔ No se pudo iniciar el bot",
                        "El chequeo de arranque encontró errores.",
                        "Usa Ver detalle técnico para ver qué falló.",
                    ])
                if "REAL_LOCKED" in reason_codes:
                    return "\n".join([
                        "🔒 Modo REAL bloqueado",
                        "El modo REAL requiere desbloqueo local antes de iniciar.",
                        "Usa /show-current-mode para más información.",
                    ])
                return "\n".join([
                    "⛔ No se pudo iniciar",
                    f"Motivo: {message}",
                ])

        if command in {"/set-mode-real", "/set-mode-demo", "/set-mode-paper"}:
            reason_codes = list(response.get("reason_codes", []))
            if status == "REJECTED" and "REAL_LOCKED" in reason_codes:
                payload_rmc = dict(payload.get("runtime_mode_control", {})) if isinstance(payload.get("runtime_mode_control"), dict) else {}
                unlock_file = str(payload_rmc.get("real_mode_unlock_file") or "data/control_center/real_mode.unlock")
                return "\n".join([
                    "🔒 Modo REAL bloqueado",
                    "Para activar REAL, crea el archivo de desbloqueo:",
                    f"`{unlock_file}`",
                    "Luego pulsa Activar real de nuevo.",
                ])
            if status == "REJECTED" and any(
                c in reason_codes for c in ("KILL_SWITCH_CLEAR", "DAILY_LIMIT_OK", "SET_MODE_REAL_PREFLIGHT_FAILED")
            ) or (status == "REJECTED" and action == "SET_MODE_REAL_PREFLIGHT_FAILED"):
                preflight = dict(payload.get("preflight", {})) if isinstance(payload.get("preflight"), dict) else {}
                blocking = list(preflight.get("blocking", reason_codes))
                lines = ["🚫 Preflight REAL fallido"]
                for b in blocking:
                    if b == "KILL_SWITCH_CLEAR":
                        lines.append("↳ Kill switch activo — desactívalo primero")
                    elif b == "DAILY_LIMIT_OK":
                        lines.append("↳ Stop diario activo o trading deshabilitado")
                    else:
                        lines.append(f"↳ {b}")
                lines.append("Usa Ver modo REAL para detalle completo.")
                return "\n".join(lines)
            if status in {"COMPLETED", "ACCEPTED"}:
                mode_map = {"/set-mode-real": "REAL", "/set-mode-demo": "DEMO", "/set-mode-paper": "PAPER"}
                mode = mode_map.get(command, command)
                return f"✅ Modo {mode} activado.\nEl cambio se aplicará en el próximo ciclo."
            return "\n".join(["⚠️ Cambio de modo", message])

        if command == "/stop":
            if status in {"COMPLETED", "STOPPED", "ACCEPTED"}:
                return "\n".join([
                    "🛑 Bot detenido",
                    "Se enviaron las señales de cierre. Las posiciones abiertas siguen hasta cerrarse.",
                    "Usa Iniciar bot para retomar.",
                ])
            return "\n".join([
                "⚠️ Detener bot",
                f"Resultado: {message}",
            ])

        if command == "/pause":
            if status in {"COMPLETED", "PAUSED", "ACCEPTED"}:
                return "\n".join([
                    "⏸ Bot pausado",
                    "No se abrirán nuevas entradas hasta que lo reanudes.",
                    "Usa Reanudar para continuar.",
                ])

        if command == "/resume":
            if status in {"COMPLETED", "RESUMED", "ACCEPTED"}:
                return "\n".join([
                    "▶️ Bot reanudado",
                    "El bot vuelve a evaluar entradas normalmente.",
                ])

        # --- Generic fallback ---
        if status in {"STARTED", "COMPLETED", "ACCEPTED"}:
            headline = "✅ Listo"
        elif status == "NOOP":
            headline = "ℹ️ Sin cambios"
        elif status in {"REJECTED", "BLOCKED"}:
            headline = "⛔ Acción no permitida"
        else:
            headline = "⚠️ Resultado"

        lines = [headline]
        if message and message != "Sin mensaje.":
            lines.append(message)
        if command:
            lines.append(f"Comando: {command}")
        return "\n".join(lines)

    @classmethod
    def _format_trade_brief_simple(cls, trade: Any) -> str:
        if not isinstance(trade, dict):
            return "sin dato reciente"
        return (
            f"{cls._display_text(trade.get('symbol'))} "
            f"{cls._format_signed_usd(trade.get('pnl'))} "
            f"{simplify_reason_text(trade.get('close_reason'))}"
        )

    @classmethod
    def _format_recent_trade_line_simple(cls, trade: dict[str, Any]) -> str:
        return (
            f"{cls._format_short_timestamp(trade.get('timestamp'))} | "
            f"{cls._display_text(trade.get('symbol'))} {cls._display_text(trade.get('side'))} | "
            f"{cls._format_signed_usd(trade.get('pnl'))} | "
            f"{simplify_reason_text(trade.get('close_reason'))}"
        )

    @classmethod
    def _simple_codex_action(cls, payload: dict[str, Any]) -> str:
        summary = payload.get("codex_budget")
        codex_payload = dict(summary) if isinstance(summary, dict) else dict(payload)
        operator_help = codex_payload.get("operator_help") or payload.get("codex_operator_help")
        if isinstance(operator_help, dict) and operator_help.get("recommended_action"):
            return cls._display_text(operator_help.get("recommended_action"))
        auth_status = str(codex_payload.get("codex_auth_status", "") or "").upper()
        limit_status = str(codex_payload.get("codex_limit_status", "") or "").upper()
        if auth_status == "LOGGED_IN" and limit_status in {"OK", "UNKNOWN", ""}:
            return "ninguna por ahora"
        return "revisa el login o el limite de Codex"

    @classmethod
    def _format_status_card(cls, payload: dict[str, Any]) -> str:
        runtime_mode = dict(payload.get("runtime_mode_control", {})) if isinstance(payload.get("runtime_mode_control"), dict) else {}
        policy_state = cls._policy_state(payload)
        autostart_state = cls._autostart_state(payload)
        lines = [
            "XM BOT | ESTADO",
            "Modo: "
            + cls._display_text(runtime_mode.get("active_mode") or runtime_mode.get("current_mode")),
            f"Nuevas entradas: {cls._format_bool(policy_state.get('new_entries_allowed'))}",
            f"Close-only activo: {cls._format_bool(policy_state.get('close_only_active'))}",
            f"Monitoreo seguro: {cls._format_bool(policy_state.get('monitoring_only'))}",
            f"Politica stop diaria: {cls._format_bool(policy_state.get('daily_stop_policy_enabled'))}",
            f"Stop diario disparado: {cls._format_bool(policy_state.get('daily_stop_triggered'))}",
            f"Trading habilitado hoy: {cls._format_bool(policy_state.get('trading_enabled_today'))}",
            "Estado stop diario: " + cls._display_text(policy_state.get("daily_stop_state")),
            "Bloqueo actual: " + cls._display_text(policy_state.get("current_blocker_summary")),
            f"Bloqueo duro: {cls._format_bool(policy_state.get('hard_block_active'))}",
            "Fuente bloqueo duro: " + cls._display_text(policy_state.get("hard_block_source")),
            "Postura contextual: " + cls._format_context_posture(policy_state),
        ]
        if autostart_state.get("telegram_status"):
            lines.append("Autostart Telegram: " + cls._display_text(autostart_state.get("telegram_status")))
        if autostart_state.get("runtime_status"):
            lines.append("Autostart runtime: " + cls._display_text(autostart_state.get("runtime_status")))
        if autostart_state.get("runtime_message") and autostart_state.get("runtime_status") not in {
            "STARTED",
            "SKIPPED_ALREADY_RUNNING",
            "NOOP",
        }:
            lines.append("Autostart detalle: " + cls._display_text(autostart_state.get("runtime_message")))
        blocking = dict(payload.get("blocking_summary", {})) if isinstance(payload.get("blocking_summary"), dict) else {}
        lines.append(
            "Bloqueo operativo: " + cls._format_blocker(blocking.get("operational_blocker"), mode_key="mode")
        )
        lines.append(
            "Bloqueo contextual: "
            + cls._format_blocker(blocking.get("contextual_blocker"), mode_key="decision_gate")
        )
        lines.append(f"Bridge stale: {cls._format_bool(blocking.get('stale_bridge_detected'))}")
        lines.append(f"MT5 desconectado: {cls._format_bool(blocking.get('mt5_disconnected_detected'))}")
        lines.append(
            f"Runtimes duplicados: {cls._format_bool(blocking.get('duplicate_runtime_processes_detected'))}"
        )
        lines.append("Warnings info: " + cls._format_warning_codes(policy_state.get("informational_warning_codes")))
        lines.append("Accion operador: " + cls._display_text(policy_state.get("operator_action")))
        timing_window = blocking.get("time_window_recommendation")
        if isinstance(timing_window, dict):
            lines.append(
                "Ventana recomendada: "
                f"{timing_window.get('min_holding_minutes')}m-"
                f"{timing_window.get('max_holding_minutes')}m "
                f"pref={timing_window.get('preferred_holding_window_minutes')}m"
            )
        return "\n".join(lines)

    @classmethod
    def _format_current_mode_card(cls, payload: dict[str, Any]) -> str:
        runtime_mode = dict(payload.get("runtime_mode_control", {})) if isinstance(payload.get("runtime_mode_control"), dict) else {}
        policy_state = cls._policy_state(payload)
        autostart_state = cls._autostart_state(payload)
        lines = [
            "XM BOT | MODO ACTUAL",
            f"Modo actual: {cls._display_text(runtime_mode.get('current_mode'))}",
            f"Modo solicitado: {cls._display_text(runtime_mode.get('requested_mode'))}",
            f"Modo activo: {cls._display_text(runtime_mode.get('active_mode'))}",
            f"REAL locked: {cls._format_bool(runtime_mode.get('real_mode_locked'))}",
            f"Nuevas entradas: {cls._format_bool(policy_state.get('new_entries_allowed'))}",
            f"Close-only activo: {cls._format_bool(policy_state.get('close_only_active'))}",
            f"Monitoreo seguro: {cls._format_bool(policy_state.get('monitoring_only'))}",
            "Estado stop diario: " + cls._display_text(policy_state.get("daily_stop_state")),
            "Bloqueo actual: " + cls._display_text(policy_state.get("current_blocker_summary")),
            f"Bloqueo duro: {cls._format_bool(policy_state.get('hard_block_active'))}",
            "Fuente bloqueo duro: " + cls._display_text(policy_state.get("hard_block_source")),
            "Postura contextual: " + cls._format_context_posture(policy_state),
        ]
        if autostart_state.get("telegram_status"):
            lines.append("Autostart Telegram: " + cls._display_text(autostart_state.get("telegram_status")))
        if autostart_state.get("runtime_status"):
            lines.append("Autostart runtime: " + cls._display_text(autostart_state.get("runtime_status")))
        if autostart_state.get("runtime_message"):
            lines.append("Autostart detalle: " + cls._display_text(autostart_state.get("runtime_message")))
        unlock_reason = runtime_mode.get("real_mode_unlock_reason")
        if unlock_reason:
            lines.append(f"Unlock REAL: {unlock_reason}")
        lines.append("Warnings info: " + cls._format_warning_codes(policy_state.get("informational_warning_codes")))
        lines.append("Accion operador: " + cls._display_text(policy_state.get("operator_action")))
        return "\n".join(lines)

    @classmethod
    def _format_daily_stop_card(cls, payload: dict[str, Any]) -> str:
        summary = payload.get("daily_risk_summary")
        if not isinstance(summary, dict) or not summary.get("available", True):
            return "XM BOT | STOP DIARIO\nUNAVAILABLE"
        policy_state = cls._policy_state(payload)
        lines = [
            "XM BOT | STOP DIARIO",
            f"Politica stop diaria: {cls._format_bool(policy_state.get('daily_stop_policy_enabled'))}",
            "Estado stop diario: " + cls._display_text(policy_state.get("daily_stop_state")),
            f"Stop diario disparado: {cls._format_bool(policy_state.get('daily_stop_triggered'))}",
            f"Meta alcanzada: {cls._format_bool(summary.get('target_reached'))}",
            f"Loss alcanzado: {cls._format_bool(summary.get('loss_limit_reached'))}",
            f"Close-only tras stop: {cls._format_bool(policy_state.get('close_only_after_stop'))}",
            f"Close-only activo: {cls._format_bool(policy_state.get('close_only_active'))}",
            f"Monitoreo seguro: {cls._format_bool(policy_state.get('monitoring_only'))}",
            f"Trading habilitado hoy: {cls._format_bool(policy_state.get('trading_enabled_today'))}",
            f"Nuevas entradas: {cls._format_bool(policy_state.get('new_entries_allowed'))}",
            "Bloqueo actual: " + cls._display_text(policy_state.get("current_blocker_summary")),
            f"Bloqueo duro: {cls._format_bool(policy_state.get('hard_block_active'))}",
            "Fuente bloqueo duro: " + cls._display_text(policy_state.get("hard_block_source")),
            "Postura contextual: " + cls._format_context_posture(policy_state),
        ]
        stop_reason = summary.get("stop_reason_code")
        if stop_reason:
            lines.append(f"Motivo stop: {stop_reason}")
        lines.append("Warnings info: " + cls._format_warning_codes(policy_state.get("informational_warning_codes")))
        lines.append("Accion operador: " + cls._display_text(policy_state.get("operator_action")))
        return "\n".join(lines)

    @classmethod
    def _format_account_summary_card(cls, payload: dict[str, Any]) -> str:
        summary = payload.get("account_summary")
        if not isinstance(summary, dict):
            return "XM BOT | CUENTA\nUNAVAILABLE"
        policy_state = cls._policy_state(payload)
        lines = [
            "XM BOT | CUENTA",
            f"Balance broker: {cls._format_usd(summary.get('balance'))}",
            f"Equity broker: {cls._format_usd(summary.get('equity'))}",
            f"Free margin broker: {cls._format_usd(summary.get('free_margin'))}",
            f"Modo: {cls._display_text(summary.get('current_mode'))}",
            "Activos: " + cls._format_list(summary.get("active_symbols")),
            f"Posiciones abiertas: {int(summary.get('open_positions_count', 0) or 0)}",
            f"Trading habilitado hoy: {cls._format_bool(policy_state.get('trading_enabled_today'))}",
            f"Politica stop diaria: {cls._format_bool(policy_state.get('daily_stop_policy_enabled'))}",
            f"Stop diario disparado: {cls._format_bool(policy_state.get('daily_stop_triggered'))}",
            f"Nuevas entradas: {cls._format_bool(policy_state.get('new_entries_allowed'))}",
            f"Close-only activo: {cls._format_bool(policy_state.get('close_only_active'))}",
            f"Monitoreo seguro: {cls._format_bool(policy_state.get('monitoring_only'))}",
            f"PnL flotante: {cls._format_usd(summary.get('floating_pnl'))}",
            "Bloqueo actual: " + cls._display_text(summary.get("current_blocker_summary")),
            f"Bloqueo duro: {cls._format_bool(policy_state.get('hard_block_active'))}",
            "Fuente bloqueo duro: " + cls._display_text(policy_state.get("hard_block_source")),
            "Postura contextual: " + cls._format_context_posture(policy_state),
        ]
        if summary.get("strategy_capital_usd") not in {None, ""}:
            lines.insert(4, f"Capital estrategia: {cls._format_usd(summary.get('strategy_capital_usd'))}")
        chart_symbol = cls._display_text(summary.get("current_chart_symbol"))
        chart_timeframe = cls._display_text(summary.get("current_chart_timeframe"))
        if chart_symbol != "UNAVAILABLE" or chart_timeframe != "UNAVAILABLE":
            lines.append(f"Chart: {chart_symbol} {chart_timeframe}".strip())
        lines.append(
            "Bloqueo operativo: " + cls._format_blocker(summary.get("operational_blocker"), mode_key="mode")
        )
        lines.append(
            "Bloqueo contextual: "
            + cls._format_blocker(summary.get("contextual_blocker"), mode_key="decision_gate")
        )
        lines.append("Warnings info: " + cls._format_warning_codes(policy_state.get("informational_warning_codes")))
        lines.append("Accion operador: " + cls._display_text(policy_state.get("operator_action")))
        return "\n".join(lines)

    @classmethod
    def _format_performance_summary_card(cls, payload: dict[str, Any]) -> str:
        summary = payload.get("performance_summary")
        if not isinstance(summary, dict):
            return "XM BOT | RENDIMIENTO\nUNAVAILABLE"
        lines = [
            "XM BOT | RENDIMIENTO",
            f"Cerradas hoy: {int(summary.get('trades_closed_today', 0) or 0)}",
            f"Wins / losses: {int(summary.get('wins', 0) or 0)} / {int(summary.get('losses', 0) or 0)}",
            f"Win rate: {cls._format_percentage(summary.get('win_rate'))}",
            f"PnL realizado hoy: {cls._format_usd(summary.get('realized_pnl_today'))}",
            f"PnL flotante: {cls._format_usd(summary.get('floating_pnl'))}",
            "Mejor trade: " + cls._format_trade_brief(summary.get("best_trade_today")),
            "Peor trade: " + cls._format_trade_brief(summary.get("worst_trade_today")),
            "Ultimo cierre: " + cls._format_trade_brief(summary.get("last_closed_trade")),
        ]
        return "\n".join(lines)

    @classmethod
    def _format_daily_risk_summary_card(cls, payload: dict[str, Any]) -> str:
        summary = payload.get("daily_risk_summary")
        if not isinstance(summary, dict) or not summary.get("available", True):
            return "XM BOT | RIESGO HOY\nUNAVAILABLE"
        policy_state = cls._policy_state(payload)
        lines = [
            "XM BOT | RIESGO HOY",
            f"Meta diaria: {cls._format_usd(summary.get('daily_profit_target_usd'))}",
            f"Loss diario: {cls._format_usd(summary.get('daily_loss_limit_usd'))}",
            f"PnL realizado: {cls._format_usd(summary.get('today_pnl_realized_usd'))}",
            f"Politica stop diaria: {cls._format_bool(policy_state.get('daily_stop_policy_enabled'))}",
            f"Estado stop diario: {cls._display_text(policy_state.get('daily_stop_state'))}",
            f"Stop diario disparado: {cls._format_bool(policy_state.get('daily_stop_triggered'))}",
            f"Meta alcanzada: {cls._format_bool(summary.get('target_reached'))}",
            f"Loss alcanzado: {cls._format_bool(summary.get('loss_limit_reached'))}",
            f"Falta a meta: {cls._format_usd(summary.get('remaining_distance_to_target_usd'))}",
            f"Colchon loss: {cls._format_usd(summary.get('remaining_distance_to_loss_limit_usd'))}",
            f"Trading habilitado hoy: {cls._format_bool(policy_state.get('trading_enabled_today'))}",
            f"Nuevas entradas: {cls._format_bool(policy_state.get('new_entries_allowed'))}",
            f"Close-only activo: {cls._format_bool(policy_state.get('close_only_active'))}",
            f"Monitoreo seguro: {cls._format_bool(policy_state.get('monitoring_only'))}",
            "Bloqueo actual: " + cls._display_text(policy_state.get("current_blocker_summary")),
            f"Bloqueo duro: {cls._format_bool(policy_state.get('hard_block_active'))}",
            "Fuente bloqueo duro: " + cls._display_text(policy_state.get("hard_block_source")),
            "Postura contextual: " + cls._format_context_posture(policy_state),
        ]
        stop_reason = summary.get("stop_reason_code")
        if stop_reason:
            lines.append(f"Motivo stop: {stop_reason}")
        lines.append(f"Close-only tras stop: {cls._format_bool(policy_state.get('close_only_after_stop'))}")
        lines.append(f"Reanuda proximo dia: {cls._format_bool(summary.get('resume_on_next_day'))}")
        lines.append("Warnings info: " + cls._format_warning_codes(policy_state.get("informational_warning_codes")))
        lines.append("Accion operador: " + cls._display_text(policy_state.get("operator_action")))
        return "\n".join(lines)

    @classmethod
    def _format_symbols_summary_card(cls, payload: dict[str, Any]) -> str:
        summary = payload.get("symbols_summary")
        if not isinstance(summary, dict):
            return "XM BOT | ACTIVOS\nUNAVAILABLE"
        lines = [
            "XM BOT | ACTIVOS",
            "Permitidos hoy: " + cls._format_list(summary.get("allowed_symbols_today")),
            "Monitoreados: " + cls._format_list(summary.get("currently_monitored_symbols")),
            "Chart actual: "
            + (
                f"{cls._display_text(summary.get('current_chart_symbol'))} "
                f"{cls._display_text(summary.get('current_chart_timeframe'))}"
            ).strip(),
            "Con posicion: " + cls._format_list(summary.get("open_position_symbols")),
            f"Elegible hoy: {cls._format_bool(summary.get('current_symbol_eligible_today'))}",
            f"Modo datos: {cls._display_text(summary.get('data_source_mode'))}",
        ]
        return "\n".join(lines)

    @classmethod
    def _format_market_universe_card(cls, payload: dict[str, Any]) -> str:
        summary = payload.get("market_universe")
        if not isinstance(summary, dict):
            return "XM BOT | UNIVERSO DE MERCADOS\nUNAVAILABLE"
        return "\n".join(
            [
                "XM BOT | UNIVERSO DE MERCADOS",
                "Universo configurado: " + cls._format_list(summary.get("configured_universe")),
                "Watchlist activa: " + cls._format_list(summary.get("active_watchlist")),
                "Deshabilitados hoy: " + cls._format_list(summary.get("disabled_symbols_today")),
                "Foco primario: " + cls._display_text(summary.get("primary_focus_symbol")),
                "Watch secundaria: " + cls._format_list(summary.get("secondary_watch_symbols")),
                "Modo datos: " + cls._display_text(summary.get("data_source_mode")),
            ]
        )

    @classmethod
    def _format_market_focus_card(cls, payload: dict[str, Any]) -> str:
        summary = payload.get("market_focus")
        if not isinstance(summary, dict):
            return "XM BOT | MERCADO ELEGIDO AHORA\nUNAVAILABLE"
        return "\n".join(
            [
                "XM BOT | MERCADO ELEGIDO AHORA",
                "Foco primario: " + cls._display_text(summary.get("primary_focus_symbol")),
                "Watch secundaria: " + cls._format_list(summary.get("secondary_watch_symbols")),
                "Accion: " + cls._display_text(summary.get("selection_action")),
                "Cambio aplicado: " + cls._format_bool(summary.get("changed")),
                "Cambio desde: " + cls._display_text(summary.get("changed_from_symbol")),
                "Score elegido: " + cls._format_score(summary.get("selected_score")),
                "Por que: " + cls._display_text(summary.get("reason")),
                "Que limita la entrada: " + cls._display_text(summary.get("limiting_summary")),
                "Modo datos: " + cls._display_text(summary.get("data_source_mode")),
            ]
        )

    @classmethod
    def _format_opportunity_ranking_card(cls, payload: dict[str, Any]) -> str:
        summary = payload.get("opportunity_ranking")
        if not isinstance(summary, dict):
            return "XM BOT | RANKING ACTUAL\nUNAVAILABLE"
        rankings = summary.get("rankings")
        if not isinstance(rankings, list) or not rankings:
            return "XM BOT | RANKING ACTUAL\nSin mercados rankeados ahora."
        lines = [
            "XM BOT | RANKING ACTUAL",
            f"Total rankeados: {int(summary.get('count', len(rankings)) or 0)}",
            "Modo datos: " + cls._display_text(summary.get("data_source_mode")),
        ]
        for index, item in enumerate(rankings[:5], start=1):
            if not isinstance(item, dict):
                continue
            lines.extend(
                [
                    f"{index}. {cls._display_text(item.get('symbol'))}",
                    f"   Score: {cls._format_score(item.get('opportunity_score'))} | Confianza: {cls._display_text(item.get('confidence_band'))}",
                    f"   Directiva: {cls._display_text(item.get('directive'))} | Entrada: {cls._format_bool(item.get('entry_candidate'))}",
                    f"   Spread penalty: {cls._format_score(item.get('spread_penalty'))} | Ejecucion: {cls._format_score(item.get('execution_feasibility'))}",
                    "   Resumen: " + cls._display_text(item.get("operator_summary")),
                ]
            )
        return "\n".join(lines)

    @classmethod
    def _format_market_rotation_card(cls, payload: dict[str, Any]) -> str:
        summary = payload.get("market_rotation")
        if not isinstance(summary, dict):
            return "XM BOT | POR QUE CAMBIO\nUNAVAILABLE"
        return "\n".join(
            [
                "XM BOT | POR QUE CAMBIO",
                "Accion seleccion: " + cls._display_text(summary.get("selection_action")),
                "Cambio aplicado: " + cls._format_bool(summary.get("changed")),
                "Mercado actual: " + cls._display_text(summary.get("current_focus_symbol")),
                "Mercado anterior: " + cls._display_text(summary.get("changed_from_symbol")),
                "Ultimo motivo: " + cls._display_text(summary.get("last_rotation_reason") or summary.get("reason")),
                "Ultimo cambio: " + cls._format_short_timestamp(summary.get("last_rotation_at")),
                "Modo datos: " + cls._display_text(summary.get("data_source_mode")),
            ]
        )

    @classmethod
    def _format_context_state_card(cls, payload: dict[str, Any]) -> str:
        summary = payload.get("context_state")
        if not isinstance(summary, dict):
            return "XM BOT | ESTADO CONTEXTO\nUNAVAILABLE"
        return "\n".join(
            [
                "XM BOT | ESTADO CONTEXTO",
                "Resumen contexto: " + cls._display_text(summary.get("current_context_summary")),
                "Resumen ejecucion: " + cls._display_text(summary.get("current_execution_summary")),
                "News quality: " + cls._format_score(summary.get("news_context_quality")),
                "Risk quality: " + cls._format_score(summary.get("risk_context_quality")),
                "Execution feasibility: " + cls._format_score(summary.get("execution_feasibility")),
                "Spread penalty: " + cls._format_score(summary.get("spread_penalty")),
                "Modo datos: " + cls._display_text(summary.get("data_source_mode")),
            ]
        )

    @classmethod
    def _format_recent_trades_card(cls, payload: dict[str, Any]) -> str:
        recent = payload.get("recent_trades")
        if not isinstance(recent, dict):
            return "XM BOT | ULTIMAS OPERACIONES\nUNAVAILABLE"
        trades = recent.get("trades")
        if not isinstance(trades, list) or not trades:
            return "XM BOT | ULTIMAS OPERACIONES\nSin cierres recientes."
        lines = [
            "XM BOT | ULTIMAS OPERACIONES",
            f"Modo datos: {cls._display_text(recent.get('data_source_mode'))}",
        ]
        for index, trade in enumerate(trades[:5], start=1):
            if not isinstance(trade, dict):
                continue
            lines.append(f"{index}. {cls._format_recent_trade_line(trade)}")
        return "\n".join(lines)

    @classmethod
    def _format_codex_budget_card(cls, payload: dict[str, Any]) -> str:
        summary = payload.get("codex_budget")
        if isinstance(summary, dict):
            codex_payload = dict(summary)
        else:
            codex_payload = {
                "codex_auth_status": payload.get("codex_auth_status"),
                "codex_auth_mode": payload.get("codex_auth_mode"),
                "codex_limit_status": payload.get("codex_limit_status"),
                "codex_last_error": payload.get("codex_last_error"),
                "codex_operator_help": payload.get("codex_operator_help"),
            }
        operator_help = codex_payload.get("operator_help") or payload.get("codex_operator_help")
        launcher_paths = codex_payload.get("launcher_paths")
        lines = [
            "XM BOT | CODEX",
            f"Auth: {cls._display_text(codex_payload.get('codex_auth_status'))}",
            f"Modo auth: {cls._display_text(codex_payload.get('codex_auth_mode'))}",
            f"Limite: {cls._display_text(codex_payload.get('codex_limit_status'))}",
            f"Modelo: {cls._display_text(codex_payload.get('codex_model'))}",
            "Tokens Codex: " + cls._format_codex_budget_value(codex_payload),
            "Detalle budget: " + cls._display_text(codex_payload.get("codex_budget_summary")),
            f"Ultimo error: {cls._display_text(codex_payload.get('codex_last_error'))}",
            "Ultima transicion: "
            + cls._format_transition(
                codex_payload.get("last_transition_state"),
                codex_payload.get("last_transition_at"),
            ),
        ]
        if isinstance(operator_help, dict) and operator_help.get("recommended_action"):
            lines.append("Recuperacion: " + cls._display_text(operator_help.get("recommended_action")))
        if isinstance(launcher_paths, dict):
            manual = launcher_paths.get("manual_login")
            switch = launcher_paths.get("switch_account")
            status = launcher_paths.get("login_status")
            if isinstance(manual, dict):
                lines.append(f"Login: {cls._display_text(manual.get('name'))}")
                lines.append(f"Ruta login: {cls._display_text(manual.get('path'))}")
            if isinstance(switch, dict):
                lines.append(f"Switch: {cls._display_text(switch.get('name'))}")
                lines.append(f"Ruta switch: {cls._display_text(switch.get('path'))}")
            if isinstance(status, dict):
                lines.append(f"Status: {cls._display_text(status.get('name'))}")
                lines.append(f"Ruta status: {cls._display_text(status.get('path'))}")
        return "\n".join(lines)

    @staticmethod
    def _display_text(value: Any) -> str:
        if value in {None, ""}:
            return "UNAVAILABLE"
        return str(value)

    @classmethod
    def _format_usd(cls, value: Any) -> str:
        if value in {None, ""}:
            return "UNAVAILABLE"
        try:
            return f"{float(value):.2f} USD"
        except (TypeError, ValueError):
            return cls._display_text(value)

    @classmethod
    def _format_signed_usd(cls, value: Any) -> str:
        if value in {None, ""}:
            return "UNAVAILABLE"
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            return cls._display_text(value)
        prefix = "+" if numeric > 0 else ""
        return f"{prefix}{numeric:.2f} USD"

    @staticmethod
    def _format_bool(value: Any) -> str:
        return "SI" if bool(value) else "NO"

    @classmethod
    def _format_list(cls, values: Any) -> str:
        if isinstance(values, (list, tuple)):
            normalized = [str(item) for item in values if str(item).strip()]
            if normalized:
                return ", ".join(normalized)
        return "UNAVAILABLE"

    @classmethod
    def _format_percentage(cls, value: Any) -> str:
        if value in {None, ""}:
            return "UNAVAILABLE"
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            return cls._display_text(value)
        if numeric <= 1.0:
            numeric *= 100.0
        return f"{numeric:.2f}%"

    @classmethod
    def _format_score(cls, value: Any) -> str:
        if value in {None, ""}:
            return "UNAVAILABLE"
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            return cls._display_text(value)
        return f"{numeric:.2f}"

    @classmethod
    def _format_blocker(cls, blocker: Any, *, mode_key: str) -> str:
        if not isinstance(blocker, dict):
            return "N/A"
        mode_value = blocker.get(mode_key) or blocker.get("mode") or blocker.get("decision_gate")
        reasons = blocker.get("reason_codes") or blocker.get("reasons") or []
        if isinstance(reasons, (list, tuple)):
            reason_text = ", ".join(str(item) for item in reasons[:3]) or "N/A"
        else:
            reason_text = cls._display_text(reasons)
        if mode_value in {None, ""}:
            return reason_text
        return f"{mode_value} ({reason_text})"

    @classmethod
    def _format_context_posture(cls, policy_state: dict[str, Any]) -> str:
        if bool(policy_state.get("soft_context_active")):
            return cls._display_text(policy_state.get("soft_context_summary"))
        return "NORMAL"

    @classmethod
    def _format_warning_codes(cls, values: Any) -> str:
        if isinstance(values, (list, tuple)):
            normalized = [str(item) for item in values if str(item).strip()]
            if normalized:
                return ", ".join(normalized[:4])
        return "N/A"

    @classmethod
    def _format_trade_brief(cls, trade: Any) -> str:
        if not isinstance(trade, dict):
            return "UNAVAILABLE"
        symbol = cls._display_text(trade.get("symbol"))
        side = cls._display_text(trade.get("side"))
        pnl = cls._format_usd(trade.get("pnl"))
        reason = cls._display_text(trade.get("close_reason"))
        timestamp = cls._format_short_timestamp(trade.get("timestamp"))
        mode = cls._display_text(trade.get("execution_mode"))
        return f"{timestamp} | {symbol} {side} | {pnl} | {reason} | {mode}"

    @classmethod
    def _format_recent_trade_line(cls, trade: dict[str, Any]) -> str:
        timestamp = cls._format_short_timestamp(trade.get("timestamp"))
        symbol = cls._display_text(trade.get("symbol"))
        side = cls._display_text(trade.get("side"))
        entry_price = cls._format_price(trade.get("entry_price"))
        exit_price = cls._format_price(trade.get("exit_price"))
        pnl = cls._format_usd(trade.get("pnl"))
        close_reason = cls._display_text(trade.get("close_reason"))
        execution_mode = cls._display_text(trade.get("execution_mode"))
        return (
            f"{timestamp} | {symbol} {side} | in {entry_price} | out {exit_price} | "
            f"{pnl} | {close_reason} | {execution_mode}"
        )

    @classmethod
    def _format_price(cls, value: Any) -> str:
        if value in {None, ""}:
            return "UNAVAILABLE"
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            return cls._display_text(value)
        return f"{numeric:.5f}" if abs(numeric) < 10000 else f"{numeric:.2f}"

    @classmethod
    def _format_codex_budget_value(cls, payload: dict[str, Any]) -> str:
        state = str(payload.get("codex_budget_state", "UNKNOWN") or "UNKNOWN").upper()
        tokens_remaining = payload.get("codex_tokens_remaining")
        if state == "EXACT" and tokens_remaining not in {None, ""}:
            return f"{int(tokens_remaining)} (EXACT)"
        if state == "ESTIMATED" and tokens_remaining not in {None, ""}:
            return f"~{int(tokens_remaining)} (ESTIMATED)"
        detail = payload.get("codex_budget_summary")
        if detail:
            return f"UNKNOWN ({detail})"
        return "UNKNOWN"

    @classmethod
    def _format_transition(cls, state: Any, timestamp: Any) -> str:
        state_text = cls._display_text(state)
        timestamp_text = cls._format_short_timestamp(timestamp)
        if timestamp_text == "UNAVAILABLE":
            return state_text
        return f"{state_text} @ {timestamp_text}"

    @staticmethod
    def _format_short_timestamp(value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            return "UNAVAILABLE"
        normalized = value.strip().replace("Z", "+00:00")
        try:
            return datetime.fromisoformat(normalized).strftime("%Y-%m-%d %H:%M")
        except ValueError:
            return value.strip()

    def _audit_event(self, event_type: str, chat_id: str, payload: dict[str, Any]) -> None:
        self.audit_logger.record(
            event_type=event_type,
            trace_id=f"telegram:{chat_id or 'unknown'}",
            correlation_id=f"telegram:{chat_id or 'unknown'}",
            severity=AuditSeverity.INFO,
            payload=payload,
            summary=f"Telegram control event: {event_type}",
        )


__all__ = ["TelegramCommandCenterBot", "TelegramControlConfig"]
