from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from control.local_command_models import (
    LocalCommandResponse,
    LocalCommandStatus,
)
from integrations.telegram_command_center import TelegramCommandCenterBot, TelegramControlConfig


class _FakeCommandCenter:
    def __init__(self, tmp_path: Path) -> None:
        self.settings = SimpleNamespace(root_path=tmp_path, monitoring=SimpleNamespace(logs_dir=tmp_path / "logs"))
        self.config = SimpleNamespace(approval_ttl_minutes=15)
        self.requests = []

    def handle_request(self, request):
        self.requests.append(request)
        payload = {"command_center": {"mode": "live"}}
        if request.command_text in {"/status", "/show-current-mode"}:
            payload.update(_normalized_policy_payload())
            payload["account_summary"] = {
                "balance": 1025.5,
                "equity": 1031.75,
                "free_margin": 980.0,
                "strategy_capital_usd": 500.0,
                "current_mode": "DEMO",
                "active_symbols": ["BTCUSD"],
                "open_positions_count": 1,
                "trading_enabled_today": True,
                "daily_stop_policy_enabled": True,
                "daily_stop_triggered": False,
                "daily_stop_state": "ARMED",
                "close_only_after_stop": True,
                "close_only_active": False,
                "monitoring_only": False,
                "new_entries_allowed": True,
                "current_blocker_summary": (
                    "Reduced-risk context active: REDUCE_RISK "
                    "(EMPTY_NEWS_FALLBACK, MARKET_SPREAD_ELEVATED)."
                ),
                "floating_pnl": 6.25,
                "current_chart_symbol": "BTCUSD",
                "current_chart_timeframe": "M5",
                "operational_blocker": None,
                "contextual_blocker": {
                    "decision_gate": "REDUCE_RISK",
                    "reason_codes": ["EMPTY_NEWS_FALLBACK", "MARKET_SPREAD_ELEVATED"],
                },
            }
        elif request.command_text == "/show-account":
            payload.update(_normalized_policy_payload())
            payload["account_summary"] = {
                "balance": 1025.5,
                "equity": 1031.75,
                "free_margin": 980.0,
                "strategy_capital_usd": 500.0,
                "current_mode": "DEMO",
                "active_symbols": ["BTCUSD"],
                "open_positions_count": 1,
                "trading_enabled_today": True,
                "daily_stop_policy_enabled": True,
                "daily_stop_triggered": False,
                "daily_stop_state": "ARMED",
                "close_only_after_stop": True,
                "close_only_active": False,
                "monitoring_only": False,
                "new_entries_allowed": True,
                "current_blocker_summary": (
                    "Reduced-risk context active: REDUCE_RISK "
                    "(EMPTY_NEWS_FALLBACK, MARKET_SPREAD_ELEVATED)."
                ),
                "floating_pnl": 6.25,
                "current_chart_symbol": "BTCUSD",
                "current_chart_timeframe": "M5",
                "operational_blocker": None,
                "contextual_blocker": {
                    "decision_gate": "REDUCE_RISK",
                    "reason_codes": ["EMPTY_NEWS_FALLBACK", "MARKET_SPREAD_ELEVATED"],
                },
            }
        elif request.command_text == "/show-performance":
            payload["performance_summary"] = {
                "trades_closed_today": 3,
                "wins": 2,
                "losses": 1,
                "win_rate": 2 / 3,
                "realized_pnl_today": 14.5,
                "floating_pnl": 2.25,
                "best_trade_today": {
                    "timestamp": "2026-04-05T12:00:00+00:00",
                    "symbol": "BTCUSD",
                    "side": "BUY",
                    "pnl": 12.0,
                    "close_reason": "TAKE_PROFIT",
                    "execution_mode": "DEMO",
                },
                "worst_trade_today": {
                    "timestamp": "2026-04-05T10:30:00+00:00",
                    "symbol": "BTCUSD",
                    "side": "SELL",
                    "pnl": -3.5,
                    "close_reason": "STOP_LOSS",
                    "execution_mode": "DEMO",
                },
                "last_closed_trade": {
                    "timestamp": "2026-04-05T12:00:00+00:00",
                    "symbol": "BTCUSD",
                    "side": "BUY",
                    "pnl": 12.0,
                    "close_reason": "TAKE_PROFIT",
                    "execution_mode": "DEMO",
                },
            }
        elif request.command_text in {"/show-risk", "/show-daily-stop-state"}:
            payload.update(_normalized_policy_payload())
            payload["daily_risk_summary"] = {
                "available": True,
                "daily_profit_target_usd": 25.0,
                "daily_loss_limit_usd": 20.0,
                "today_pnl_realized_usd": 14.5,
                "daily_stop_policy_enabled": True,
                "daily_stop_triggered": False,
                "daily_stop_state": "ARMED",
                "target_reached": False,
                "loss_limit_reached": False,
                "remaining_distance_to_target_usd": 10.5,
                "remaining_distance_to_loss_limit_usd": 20.0,
                "trading_enabled_today": True,
                "monitoring_only": False,
                "new_entries_allowed": True,
                "close_only_after_stop": True,
                "close_only_active": False,
                "current_blocker_summary": (
                    "Reduced-risk context active: REDUCE_RISK "
                    "(EMPTY_NEWS_FALLBACK, MARKET_SPREAD_ELEVATED)."
                ),
                "hard_block_active": False,
                "hard_block_source": "NONE",
                "soft_context_active": True,
                "soft_context_summary": "REDUCE_RISK (EMPTY_NEWS_FALLBACK, MARKET_SPREAD_ELEVATED)",
                "informational_warning_codes": ["PUBLICATION_HYGIENE"],
                "operator_action": "Espera a que el spread de BTCUSD baje por debajo de 4800 pts.",
                "close_only_mode": True,
                "resume_on_next_day": True,
            }
        elif request.command_text == "/show-symbols":
            payload["symbols_summary"] = {
                "allowed_symbols_today": ["BTCUSD", "XAUUSD", "EURUSD"],
                "currently_monitored_symbols": ["BTCUSD", "XAUUSD", "EURUSD"],
                "configured_market_universe": ["BTCUSD", "XAUUSD", "EURUSD"],
                "active_watchlist": ["BTCUSD", "XAUUSD", "EURUSD"],
                "primary_focus_symbol": "XAUUSD",
                "secondary_watch_symbols": ["BTCUSD", "EURUSD"],
                "selection_action": "ROTATE_SYMBOL",
                "selection_reason": "XAUUSD tiene mejor equilibrio entre spread, contexto y ejecucion.",
                "selection_limitation": "EURUSD sigue en observacion; BTCUSD mantiene spread alto.",
                "current_chart_symbol": "BTCUSD",
                "current_chart_timeframe": "M5",
                "open_position_symbols": ["BTCUSD"],
                "current_symbol_eligible_today": True,
                "top_ranked_symbols": [
                    {"symbol": "XAUUSD", "opportunity_score": 0.81, "directive": "ALLOW"},
                    {"symbol": "BTCUSD", "opportunity_score": 0.72, "directive": "REDUCE_RISK"},
                    {"symbol": "EURUSD", "opportunity_score": 0.61, "directive": "HOLD_OFF"},
                ],
                "current_context_summary": "XAUUSD muestra mejor contexto de entrada que BTCUSD.",
                "current_execution_summary": "BTCUSD sigue penalizado por spread; XAUUSD esta mas limpio.",
                "data_source_mode": "LIVE",
            }
        elif request.command_text == "/show-market-universe":
            payload["market_universe"] = {
                "configured_universe": ["BTCUSD", "XAUUSD", "EURUSD"],
                "active_watchlist": ["BTCUSD", "XAUUSD", "EURUSD"],
                "disabled_symbols_today": [],
                "primary_focus_symbol": "XAUUSD",
                "secondary_watch_symbols": ["BTCUSD", "EURUSD"],
                "data_source_mode": "LIVE",
            }
        elif request.command_text == "/show-market-focus":
            payload["market_focus"] = {
                "primary_focus_symbol": "XAUUSD",
                "secondary_watch_symbols": ["BTCUSD", "EURUSD"],
                "selection_action": "ROTATE_SYMBOL",
                "reason": "XAUUSD tiene mejor equilibrio entre spread, contexto y ejecucion.",
                "limiting_summary": "BTCUSD sigue caro y EURUSD aun no mejora suficiente.",
                "changed": True,
                "changed_from_symbol": "BTCUSD",
                "selected_score": 0.81,
                "data_source_mode": "LIVE",
            }
        elif request.command_text == "/show-opportunity-ranking":
            payload["opportunity_ranking"] = {
                "count": 3,
                "data_source_mode": "LIVE",
                "rankings": [
                    {
                        "symbol": "XAUUSD",
                        "opportunity_score": 0.81,
                        "confidence_band": "HIGH",
                        "directive": "ALLOW",
                        "entry_candidate": True,
                        "spread_penalty": 0.18,
                        "execution_feasibility": 0.9,
                        "operator_summary": "XAUUSD tiene el mejor contexto ahora.",
                    },
                    {
                        "symbol": "BTCUSD",
                        "opportunity_score": 0.72,
                        "confidence_band": "MEDIUM",
                        "directive": "REDUCE_RISK",
                        "entry_candidate": True,
                        "spread_penalty": 0.46,
                        "execution_feasibility": 0.84,
                        "operator_summary": "BTCUSD sigue util, pero el spread aun pesa.",
                    },
                    {
                        "symbol": "EURUSD",
                        "opportunity_score": 0.61,
                        "confidence_band": "MEDIUM",
                        "directive": "HOLD_OFF",
                        "entry_candidate": False,
                        "spread_penalty": 0.12,
                        "execution_feasibility": 0.8,
                        "operator_summary": "EURUSD aun no supera el umbral minimo.",
                    },
                ],
            }
        elif request.command_text == "/show-market-rotation":
            payload["market_rotation"] = {
                "last_rotation_reason": "XAUUSD subio con mejor calidad relativa.",
                "last_rotation_at": "2026-04-05T12:07:00+00:00",
                "selection_action": "ROTATE_SYMBOL",
                "changed": True,
                "changed_from_symbol": "BTCUSD",
                "current_focus_symbol": "XAUUSD",
                "reason": "XAUUSD ahora lidera el ranking con ventaja suficiente.",
                "data_source_mode": "LIVE",
            }
        elif request.command_text == "/show-context-state":
            payload["context_state"] = {
                "current_context_summary": "Contexto fresco en XAUUSD; BTCUSD sigue en modo conservador.",
                "current_execution_summary": "Ejecucion sana; BTCUSD penalizado por spread.",
                "news_context_quality": 0.74,
                "execution_feasibility": 0.9,
                "risk_context_quality": 0.78,
                "spread_penalty": 0.18,
                "data_source_mode": "LIVE",
            }
        elif request.command_text == "/show-recent-trades":
            payload["recent_trades"] = {
                "count": 1,
                "data_source_mode": "DEMO",
                "trades": [
                    {
                        "timestamp": "2026-04-05T12:00:00+00:00",
                        "symbol": "BTCUSD",
                        "side": "BUY",
                        "entry_price": None,
                        "exit_price": 68250.0,
                        "pnl": 12.0,
                        "close_reason": "TAKE_PROFIT",
                        "execution_mode": "DEMO",
                    }
                ],
            }
        elif request.command_text in {"/show-codex-budget", "/show-codex-status", "/show-codex-login-help"}:
            payload["codex_budget"] = {
                "codex_auth_status": "LOGGED_IN",
                "codex_auth_mode": "CHATGPT",
                "codex_limit_status": "OK",
                "codex_last_error": None,
                "codex_model": "gpt-5.4",
                "codex_budget_state": "UNKNOWN",
                "codex_tokens_remaining": None,
                "codex_budget_source": "status_output_unavailable",
                "codex_budget_summary": "UNKNOWN: the current Codex status output does not expose remaining tokens.",
                "last_transition_state": "RECOVERED",
                "last_transition_at": "2026-04-05T12:01:00+00:00",
                "launcher_paths": {
                    "manual_login": {
                        "name": "Codex Manual Login.cmd",
                        "path": r"C:\Users\<your-username>\bugbounty\Codex Manual Login.cmd",
                    },
                    "switch_account": {
                        "name": "Codex Switch Account.cmd",
                        "path": r"C:\Users\<your-username>\bugbounty\Codex Switch Account.cmd",
                    },
                    "login_status": {
                        "name": "Codex Login Status.cmd",
                        "path": r"C:\Users\<your-username>\bugbounty\Codex Login Status.cmd",
                    },
                },
            }
            payload["codex_operator_help"] = {
                "recommended_action": "ninguna por ahora",
                "recovery_summary": "Codex operativo.",
                "launchers": payload["codex_budget"]["launcher_paths"],
            }
        return LocalCommandResponse(
            command=request.command_text,
            correlation_id=request.correlation_id,
            requested_by=request.requested_by,
            source_channel=request.source_channel,
            timestamp=datetime(2026, 4, 5, 6, 30, tzinfo=UTC),
            allowed=True,
            status=LocalCommandStatus.COMPLETED,
            action_taken="FAKE_EXECUTION",
            message="ok",
            reason_codes=("POLICY_ACCEPTED",),
            payload=payload,
        )


def _normalized_policy_payload() -> dict[str, object]:
    return {
        "runtime_mode_control": {
            "current_mode": "DEMO",
            "requested_mode": "DEMO",
            "active_mode": "DEMO",
            "real_mode_locked": True,
            "real_mode_unlock_reason": "unlock file missing",
        },
        "blocking_summary": {
            "headline": (
                "Reduced-risk context active: REDUCE_RISK "
                "(EMPTY_NEWS_FALLBACK, MARKET_SPREAD_ELEVATED)."
            ),
            "monitoring_only": False,
            "new_entries_allowed": True,
            "hard_block_active": False,
            "hard_block_source": "NONE",
            "hard_block_summary": None,
            "soft_context_active": True,
            "soft_context_summary": "REDUCE_RISK (EMPTY_NEWS_FALLBACK, MARKET_SPREAD_ELEVATED)",
            "informational_warning_codes": ["PUBLICATION_HYGIENE"],
            "operator_action": "Espera a que el spread de BTCUSD baje por debajo de 4800 pts.",
            "contextual_blocker": {
                "decision_gate": "REDUCE_RISK",
                "reason_codes": ["EMPTY_NEWS_FALLBACK", "MARKET_SPREAD_ELEVATED"],
            },
            "operational_blocker": None,
            "daily_trading_enabled": True,
            "daily_stop_policy_enabled": True,
            "daily_stop_active": False,
            "close_only_after_stop": True,
        },
        "operator_policy_state": {
            "daily_stop_policy_enabled": True,
            "daily_stop_triggered": False,
            "daily_stop_state": "ARMED",
            "close_only_after_stop": True,
            "close_only_active": False,
            "trading_enabled_today": True,
            "monitoring_only": False,
            "new_entries_allowed": True,
            "current_blocker_summary": (
                "Reduced-risk context active: REDUCE_RISK "
                "(EMPTY_NEWS_FALLBACK, MARKET_SPREAD_ELEVATED)."
            ),
            "hard_block_active": False,
            "hard_block_source": "NONE",
            "hard_block_summary": None,
            "soft_context_active": True,
            "soft_context_summary": "REDUCE_RISK (EMPTY_NEWS_FALLBACK, MARKET_SPREAD_ELEVATED)",
            "informational_warning_codes": ["PUBLICATION_HYGIENE"],
            "operator_action": "Espera a que el spread de BTCUSD baje por debajo de 4800 pts.",
        },
        "daily_pnl_management": {
            "daily_profit_target_usd": 25.0,
            "daily_loss_limit_usd": 20.0,
            "daily_trading_enabled": True,
            "close_only_mode": True,
            "trading_stopped_for_day": False,
        },
    }


def _build_bot(tmp_path: Path):
    calls: list[tuple[str, dict[str, object]]] = []
    message_id_counter = {"value": 100}

    def transport(url: str, payload: dict[str, object], timeout_seconds: float):
        del timeout_seconds
        calls.append((url, payload))
        if url.endswith("/getUpdates"):
            return 200, {"ok": True, "result": []}
        if url.endswith("/getWebhookInfo"):
            return 200, {"ok": True, "result": {"url": "", "pending_update_count": 0}}
        if url.endswith("/deleteWebhook"):
            return 200, {"ok": True, "result": True}
        if url.endswith("/setMyCommands"):
            return 200, {"ok": True, "result": True}
        if url.endswith("/sendMessage"):
            message_id_counter["value"] += 1
            return 200, {"ok": True, "result": {"message_id": message_id_counter["value"]}}
        if url.endswith("/editMessageText"):
            return 200, {"ok": True, "result": {"message_id": payload.get("message_id", 0)}}
        return 200, {"ok": True, "result": {}}

    center = _FakeCommandCenter(tmp_path)
    bot = TelegramCommandCenterBot(
        TelegramControlConfig(
            enabled=True,
            bot_token="telegram-token",
            control_auth_token="local-control-raw-token",
            operator_chat_ids=("999001",),
        ),
        center,
        transport=transport,
    )
    return bot, center, calls


def _reply_keyboard_texts(payload: dict[str, object]) -> list[str]:
    keyboard = payload["reply_markup"]
    assert isinstance(keyboard, dict)
    return [button["text"] for row in keyboard["keyboard"] for button in row]


MAIN_MENU_BUTTONS = [
    "Operacion",
    "Estado y cuenta",
    "Riesgo y objetivos",
    "Mercado y activos",
    "Codex y sistema",
    "Menu principal",
    "Back",
]

OPERATION_MENU_BUTTONS = [
    "Iniciar bot",
    "Pausar",
    "Reanudar",
    "Detener",
    "Modo actual",
    "Modo PAPER",
    "Modo DEMO",
    "Ver modo REAL",
    "Activar real",
    "Habilitar hoy",
    "Deshabilitar hoy",
    "Back",
    "Menu principal",
]

STATUS_ACCOUNT_MENU_BUTTONS = [
    "Estado",
    "Cuenta",
    "Rendimiento",
    "Ultimas operaciones",
    "Back",
    "Menu principal",
]

RISK_GOALS_MENU_BUTTONS = [
    "Riesgo hoy",
    "PnL hoy",
    "Meta actual",
    "Loss actual",
    "Set meta USD",
    "Set loss USD",
    "Stop diario",
    "Back",
    "Menu principal",
]

MARKETS_ASSETS_MENU_BUTTONS = [
    "Activos",
    "Universo de mercados",
    "Mercado elegido ahora",
    "Ranking actual",
    "Por que cambio",
    "Estado contexto",
    "Symbols hoy",
    "Set symbols",
    "Ventana recomendada",
    "Ver detalle tecnico",
    "Back",
    "Menu principal",
]

CODEX_SYSTEM_MENU_BUTTONS = [
    "Codex status",
    "Tokens Codex",
    "Codex ayuda",
    "Codex slots",
    "Estado autostart",
    "Estado tareas",
    "Ver detalle tecnico",
    "Modo simple",
    "Modo normal",
    "Modo verbose",
    "Back",
    "Menu principal",
]


def test_start_restores_persistent_main_menu(tmp_path: Path) -> None:
    bot, _center, calls = _build_bot(tmp_path)

    bot.handle_update(
        {
            "update_id": 1,
            "message": {
                "message_id": 10,
                "chat": {"id": "999001"},
                "text": "/start",
            },
        }
    )

    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert len(send_calls) == 1
    assert _reply_keyboard_texts(send_calls[0]) == MAIN_MENU_BUTTONS


def test_menu_restores_persistent_main_menu(tmp_path: Path) -> None:
    bot, _center, calls = _build_bot(tmp_path)

    bot.handle_update(
        {
            "update_id": 1,
            "message": {
                "message_id": 10,
                "chat": {"id": "999001"},
                "text": "/menu",
            },
        }
    )

    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert len(send_calls) == 1
    assert send_calls[0]["text"] == "Menu principal XM MT5 listo. Usa el teclado inferior."
    assert _reply_keyboard_texts(send_calls[0]) == MAIN_MENU_BUTTONS


def test_help_restores_persistent_main_menu(tmp_path: Path) -> None:
    bot, _center, calls = _build_bot(tmp_path)

    bot.handle_update(
        {
            "update_id": 1,
            "message": {
                "message_id": 10,
                "chat": {"id": "999001"},
                "text": "/help",
            },
        }
    )

    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert len(send_calls) == 1
    assert "Comandos utiles:" in str(send_calls[0]["text"])
    assert "reply_markup" in send_calls[0]
    assert _reply_keyboard_texts(send_calls[0]) == MAIN_MENU_BUTTONS

def test_greeting_message_restores_persistent_main_menu(tmp_path: Path) -> None:
    bot, _center, calls = _build_bot(tmp_path)

    bot.handle_update(
        {
            "update_id": 1,
            "message": {
                "message_id": 10,
                "chat": {"id": "999001"},
                "text": "hola",
            },
        }
    )

    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert len(send_calls) == 1
    assert "Menu principal XM MT5 listo." in str(send_calls[0]["text"])
    assert _reply_keyboard_texts(send_calls[0]) == MAIN_MENU_BUTTONS


def test_polling_preflight_clears_webhook_when_present(tmp_path: Path) -> None:
    calls: list[tuple[str, dict[str, object]]] = []

    def transport(url: str, payload: dict[str, object], timeout_seconds: float):
        del timeout_seconds
        calls.append((url, payload))
        if url.endswith("/getWebhookInfo"):
            return 200, {"ok": True, "result": {"url": "https://example.com/webhook", "pending_update_count": 3}}
        if url.endswith("/deleteWebhook"):
            return 200, {"ok": True, "result": True}
        return 200, {"ok": True, "result": []}

    center = _FakeCommandCenter(tmp_path)
    bot = TelegramCommandCenterBot(
        TelegramControlConfig(
            enabled=True,
            bot_token="telegram-token",
            control_auth_token="local-control-raw-token",
            operator_chat_ids=("999001",),
        ),
        center,
        transport=transport,
    )

    webhook_info = bot.ensure_polling_ready()

    assert webhook_info["url"] == "https://example.com/webhook"
    methods = [url.rsplit("/", 1)[-1] for url, _payload in calls]
    assert methods == ["getWebhookInfo", "deleteWebhook"]
    assert calls[1][1]["drop_pending_updates"] is False


def test_force_main_menu_sends_persistent_reply_keyboard(tmp_path: Path) -> None:
    bot, _center, calls = _build_bot(tmp_path)

    response = bot.force_main_menu("999001", text="Recuperacion del menu principal.")

    assert response["ok"] is True
    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert len(send_calls) == 1
    assert send_calls[0]["text"] == "Recuperacion del menu principal."
    reply_markup = send_calls[0]["reply_markup"]
    assert isinstance(reply_markup, dict)
    assert reply_markup["is_persistent"] is True
    assert "Menu principal" in _reply_keyboard_texts(send_calls[0])


def test_unknown_text_restores_main_menu(tmp_path: Path) -> None:
    bot, _center, calls = _build_bot(tmp_path)

    bot.handle_update(
        {
            "update_id": 1,
            "message": {
                "message_id": 10,
                "chat": {"id": "999001"},
                "text": "texto desconocido",
            },
        }
    )

    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert len(send_calls) == 1
    assert "No entendi ese texto" in str(send_calls[0]["text"])
    assert "Menu principal" in _reply_keyboard_texts(send_calls[0])


def test_non_private_chat_returns_private_chat_guidance_with_menu(tmp_path: Path) -> None:
    bot, _center, calls = _build_bot(tmp_path)

    bot.handle_update(
        {
            "update_id": 1,
            "message": {
                "message_id": 10,
                "chat": {"id": "999001", "type": "group"},
                "text": "/start",
            },
        }
    )

    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert len(send_calls) == 1
    assert "chat privado" in str(send_calls[0]["text"]).lower()
    assert send_calls[0]["reply_markup"]["is_persistent"] is True


def test_menu_is_not_reposted_after_read_only_action(tmp_path: Path) -> None:
    bot, center, calls = _build_bot(tmp_path)

    bot.handle_update(
        {
            "update_id": 1,
            "message": {
                "message_id": 10,
                "chat": {"id": "999001"},
                "text": "Estado",
            },
        }
    )

    assert len(center.requests) == 1
    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert len(send_calls) == 1
    assert "Estado XM Bot" in str(send_calls[0]["text"])
    assert _reply_keyboard_texts(send_calls[0]) == STATUS_ACCOUNT_MENU_BUTTONS


def test_underscore_command_alias_routes_to_canonical_command(tmp_path: Path) -> None:
    bot, center, calls = _build_bot(tmp_path)

    bot.handle_update(
        {
            "update_id": 1,
            "message": {
                "message_id": 10,
                "chat": {"id": "999001", "type": "private"},
                "text": "/show_current_mode",
            },
        }
    )

    assert len(center.requests) == 1
    assert center.requests[0].command_text == "/show-current-mode"
    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert len(send_calls) == 1
    assert "Modo de operación" in str(send_calls[0]["text"]) or "Modo de operacion" in str(send_calls[0]["text"]) or "Modo seleccionado" in str(send_calls[0]["text"])


def test_account_button_routes_to_dashboard_view(tmp_path: Path) -> None:
    bot, center, calls = _build_bot(tmp_path)

    bot.handle_update(
        {
            "update_id": 1,
            "message": {
                "message_id": 10,
                "chat": {"id": "999001"},
                "text": "Cuenta",
            },
        }
    )

    assert len(center.requests) == 1
    assert center.requests[0].command_text == "/show-account"
    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert len(send_calls) == 1
    assert "Cuenta" in str(send_calls[0]["text"])
    assert "1025.50 USD" in str(send_calls[0]["text"])
    assert _reply_keyboard_texts(send_calls[0]) == STATUS_ACCOUNT_MENU_BUTTONS


@pytest.mark.parametrize(
    ("button_text", "expected_command", "expected_heading"),
    [
        ("Estado", "/status", "Estado XM Bot"),
        ("Cuenta", "/show-account", "Cuenta"),
        ("Rendimiento", "/show-performance", "Resultados de hoy"),
        ("Riesgo hoy", "/show-risk", "Riesgo de hoy"),
        ("Activos", "/show-symbols", "Activos"),
        ("Universo de mercados", "/show-market-universe", "Mercados"),
        ("Mercado elegido ahora", "/show-market-focus", "Mercado en foco"),
        ("Ranking actual", "/show-opportunity-ranking", "Oportunidades"),
        ("Por que cambio", "/show-market-rotation", "Cambio de mercado"),
        ("Estado contexto", "/show-context-state", "Contexto"),
        ("Ultimas operaciones", "/show-recent-trades", "ltimas operaciones"),
    ],
)
def test_read_only_dashboard_buttons_return_one_card_with_persistent_menu(
    tmp_path: Path,
    button_text: str,
    expected_command: str,
    expected_heading: str,
) -> None:
    bot, center, calls = _build_bot(tmp_path)

    bot.handle_update(
        {
            "update_id": 1,
            "message": {
                "message_id": 10,
                "chat": {"id": "999001"},
                "text": button_text,
            },
        }
    )

    assert len(center.requests) == 1
    assert center.requests[0].command_text == expected_command
    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert len(send_calls) == 1
    assert expected_heading in str(send_calls[0]["text"])
    assert "reply_markup" in send_calls[0]
    assert send_calls[0]["reply_markup"]["is_persistent"] is True
    expected_menu = {
        "Estado": STATUS_ACCOUNT_MENU_BUTTONS,
        "Cuenta": STATUS_ACCOUNT_MENU_BUTTONS,
        "Rendimiento": STATUS_ACCOUNT_MENU_BUTTONS,
        "Riesgo hoy": RISK_GOALS_MENU_BUTTONS,
        "Activos": MARKETS_ASSETS_MENU_BUTTONS,
        "Universo de mercados": MARKETS_ASSETS_MENU_BUTTONS,
        "Mercado elegido ahora": MARKETS_ASSETS_MENU_BUTTONS,
        "Ranking actual": MARKETS_ASSETS_MENU_BUTTONS,
        "Por que cambio": MARKETS_ASSETS_MENU_BUTTONS,
        "Estado contexto": MARKETS_ASSETS_MENU_BUTTONS,
        "Ultimas operaciones": STATUS_ACCOUNT_MENU_BUTTONS,
    }[button_text]
    assert _reply_keyboard_texts(send_calls[0]) == expected_menu


def test_codex_budget_button_routes_to_dashboard_view(tmp_path: Path) -> None:
    bot, center, calls = _build_bot(tmp_path)

    bot.handle_update(
        {
            "update_id": 1,
            "message": {
                "message_id": 10,
                "chat": {"id": "999001"},
                "text": "Tokens Codex",
            },
        }
    )

    assert len(center.requests) == 1
    assert center.requests[0].command_text == "/show-codex-budget"
    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert len(send_calls) == 1
    assert "Codex" in str(send_calls[0]["text"])
    assert "Conectado" in str(send_calls[0]["text"])
    assert _reply_keyboard_texts(send_calls[0]) == CODEX_SYSTEM_MENU_BUTTONS


def test_simple_mode_is_default_and_hides_technical_dump(tmp_path: Path) -> None:
    bot, _center, calls = _build_bot(tmp_path)

    bot.handle_update(
        {
            "update_id": 1,
            "message": {
                "message_id": 10,
                "chat": {"id": "999001"},
                "text": "Estado",
            },
        }
    )

    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert len(send_calls) == 1
    text = str(send_calls[0]["text"])
    assert "Estado XM Bot" in text
    assert "Bloqueo contextual:" not in text
    assert "Warnings info:" not in text


def test_debug_returns_last_technical_detail_after_simple_view(tmp_path: Path) -> None:
    bot, _center, calls = _build_bot(tmp_path)

    bot.handle_update(
        {
            "update_id": 1,
            "message": {
                "message_id": 10,
                "chat": {"id": "999001"},
                "text": "Cuenta",
            },
        }
    )
    bot.handle_update(
        {
            "update_id": 2,
            "message": {
                "message_id": 11,
                "chat": {"id": "999001"},
                "text": "/debug",
            },
        }
    )

    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert len(send_calls) == 2
    assert "Cuenta" in str(send_calls[0]["text"])
    assert "🔎 Cuenta" in str(send_calls[1]["text"])
    assert "XM BOT | CUENTA" in str(send_calls[1]["text"])
    assert "Balance broker: 1025.50 USD" in str(send_calls[1]["text"])


def test_operator_message_mode_persists_across_bot_restart(tmp_path: Path) -> None:
    bot, _center, calls = _build_bot(tmp_path)
    bot.handle_update(
        {
            "update_id": 1,
            "message": {
                "message_id": 10,
                "chat": {"id": "999001"},
                "text": "Modo verbose",
            },
        }
    )

    restarted_bot, _center_restarted, restarted_calls = _build_bot(tmp_path)
    restarted_bot.handle_update(
        {
            "update_id": 2,
            "message": {
                "message_id": 11,
                "chat": {"id": "999001"},
                "text": "Estado",
            },
        }
    )

    send_calls = [payload for url, payload in restarted_calls if url.endswith("/sendMessage")]
    assert len(send_calls) == 1
    assert "XM BOT | ESTADO" in str(send_calls[0]["text"])


def test_panel_refresh_callback_does_not_repost_when_menu_is_recent(tmp_path: Path) -> None:
    bot, _center, calls = _build_bot(tmp_path)
    bot.handle_update(
        {
            "update_id": 1,
            "message": {
                "message_id": 10,
                "chat": {"id": "999001"},
                "text": "/start",
            },
        }
    )

    bot.handle_update(
        {
            "update_id": 2,
            "callback_query": {
                "id": "cbq-panel-refresh",
                "data": "panel:refresh",
                "message": {"message_id": 101, "chat": {"id": "999001"}},
            },
        }
    )

    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert len(send_calls) == 1


@pytest.mark.parametrize(
    ("button_text", "expected_prompt", "expected_menu"),
    [
        ("Operacion", "Operacion XM MT5: elige una accion operativa segura.", OPERATION_MENU_BUTTONS),
        ("Estado y cuenta", "Estado y cuenta XM MT5: elige la vista que quieres revisar.", STATUS_ACCOUNT_MENU_BUTTONS),
        ("Riesgo y objetivos", "Riesgo y objetivos XM MT5: revisa o ajusta limites del dia.", RISK_GOALS_MENU_BUTTONS),
        ("Mercado y activos", "Mercado y activos XM MT5: revisa simbolos y contexto operativo.", MARKETS_ASSETS_MENU_BUTTONS),
        ("Codex y sistema", "Codex y sistema XM MT5: revisa integraciones y servicios del puesto.", CODEX_SYSTEM_MENU_BUTTONS),
    ],
)
def test_section_button_opens_expected_submenu(
    tmp_path: Path,
    button_text: str,
    expected_prompt: str,
    expected_menu: list[str],
) -> None:
    bot, center, calls = _build_bot(tmp_path)

    bot.handle_update(
        {
            "update_id": 1,
            "message": {
                "message_id": 10,
                "chat": {"id": "999001"},
                "text": button_text,
            },
        }
    )

    assert center.requests == []
    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert len(send_calls) == 1
    assert send_calls[0]["text"] == expected_prompt
    assert _reply_keyboard_texts(send_calls[0]) == expected_menu


def test_menu_principal_then_back_returns_to_previous_submenu(tmp_path: Path) -> None:
    bot, _center, calls = _build_bot(tmp_path)

    for update_id, text in enumerate(("Estado y cuenta", "Menu principal", "Back"), start=1):
        bot.handle_update(
            {
                "update_id": update_id,
                "message": {
                    "message_id": 10 + update_id,
                    "chat": {"id": "999001"},
                    "text": text,
                },
            }
        )

    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert len(send_calls) == 3
    assert _reply_keyboard_texts(send_calls[1]) == MAIN_MENU_BUTTONS
    assert "Volviste al menu anterior seguro." in str(send_calls[2]["text"])
    assert _reply_keyboard_texts(send_calls[2]) == STATUS_ACCOUNT_MENU_BUTTONS


def test_unauthorized_chat_is_rejected(tmp_path: Path) -> None:
    bot, center, calls = _build_bot(tmp_path)

    bot.handle_update(
        {
            "update_id": 2,
            "message": {
                "message_id": 11,
                "chat": {"id": "unauthorized"},
                "text": "/panel",
            },
        }
    )

    assert center.requests == []
    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert "No autorizado" in str(send_calls[0]["text"])


def test_read_only_callback_routes_through_command_center(tmp_path: Path) -> None:
    bot, center, calls = _build_bot(tmp_path)

    bot.handle_update(
        {
            "update_id": 3,
            "callback_query": {
                "id": "cbq-1",
                "data": "show:status",
                "message": {"chat": {"id": "999001"}},
            },
        }
    )

    assert len(center.requests) == 1
    request = center.requests[0]
    assert request.command_text == "/status"
    assert request.source_channel == "telegram-bot"
    assert request.requested_by == "telegram-operator"
    assert request.auth_token == "local-control-raw-token"
    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert any("Estado XM Bot" in str(payload["text"]) for payload in send_calls)
    assert _reply_keyboard_texts(send_calls[0]) == STATUS_ACCOUNT_MENU_BUTTONS


def test_codex_help_callback_routes_through_command_center(tmp_path: Path) -> None:
    bot, center, calls = _build_bot(tmp_path)

    bot.handle_update(
        {
            "update_id": 3,
            "callback_query": {
                "id": "cbq-codex-help",
                "data": "show:codex_help",
                "message": {"chat": {"id": "999001"}},
            },
        }
    )

    assert len(center.requests) == 1
    request = center.requests[0]
    assert request.command_text == "/show-codex-login-help"
    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert any("Codex" in str(payload["text"]) for payload in send_calls)


def test_sensitive_callback_requires_confirmation_step(tmp_path: Path) -> None:
    bot, center, calls = _build_bot(tmp_path)

    bot.handle_update(
        {
            "update_id": 4,
            "callback_query": {
                "id": "cbq-2",
                "data": "confirm:pause",
                "message": {"chat": {"id": "999001"}},
            },
        }
    )

    assert center.requests == []
    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert any("Confirmar accion sensible" in str(payload["text"]) for payload in send_calls)
    assert isinstance(send_calls[0]["reply_markup"], dict)
    assert "inline_keyboard" in send_calls[0]["reply_markup"]


def test_sensitive_execute_callback_creates_approved_request(tmp_path: Path) -> None:
    bot, center, calls = _build_bot(tmp_path)

    bot.handle_update(
        {
            "update_id": 5,
            "callback_query": {
                "id": "cbq-3",
                "data": "run:pause",
                "message": {"chat": {"id": "999001"}},
            },
        }
    )

    assert len(center.requests) == 1
    request = center.requests[0]
    assert request.command_text == "/pause"
    assert request.approval is not None
    assert request.approval.approved is True
    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert any("/pause" in str(payload["text"]) or "pausado" in str(payload["text"]).lower() or "Pausar" in str(payload["text"]) for payload in send_calls)


def test_set_mode_demo_callback_creates_approved_request(tmp_path: Path) -> None:
    bot, center, calls = _build_bot(tmp_path)

    bot.handle_update(
        {
            "update_id": 5,
            "callback_query": {
                "id": "cbq-mode-demo",
                "data": "run:set_mode_demo",
                "message": {"chat": {"id": "999001"}},
            },
        }
    )

    assert len(center.requests) == 1
    request = center.requests[0]
    assert request.command_text == "/set-mode-demo"
    assert request.approval is not None
    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert any("DEMO" in str(payload["text"]) for payload in send_calls)


def test_daily_target_prompt_confirm_and_execute_flow(tmp_path: Path) -> None:
    bot, center, calls = _build_bot(tmp_path)

    bot.handle_update(
        {
            "update_id": 6,
            "callback_query": {
                "id": "cbq-daily-target",
                "data": "prompt_amount:daily_target",
                "message": {"chat": {"id": "999001"}},
            },
        }
    )
    bot.handle_update(
        {
            "update_id": 7,
            "message": {
                "message_id": 12,
                "chat": {"id": "999001"},
                "text": "25.50",
            },
        }
    )
    bot.handle_update(
        {
            "update_id": 8,
            "callback_query": {
                "id": "cbq-run-daily-target",
                "data": "run_amount:daily_target:25.50",
                "message": {"chat": {"id": "999001"}},
            },
        }
    )

    assert len(center.requests) == 1
    request = center.requests[0]
    assert request.command_text == "/set-daily-target 25.50"
    assert request.approval is not None
    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert any("Confirmar meta diaria: $25.50" in str(payload["text"]) for payload in send_calls)
    assert any("Comando: /set-daily-target 25.50" in str(payload["text"]) for payload in send_calls)


def test_invalid_daily_amount_prompts_validation_message(tmp_path: Path) -> None:
    bot, center, calls = _build_bot(tmp_path)

    bot.handle_update(
        {
            "update_id": 9,
            "callback_query": {
                "id": "cbq-daily-loss",
                "data": "prompt_amount:daily_loss_limit",
                "message": {"chat": {"id": "999001"}},
            },
        }
    )
    bot.handle_update(
        {
            "update_id": 10,
            "message": {
                "message_id": 13,
                "chat": {"id": "999001"},
                "text": "-5",
            },
        }
    )

    assert center.requests == []
    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert any("Monto invalido" in str(payload["text"]) for payload in send_calls)
    assert _reply_keyboard_texts(send_calls[-1]) == RISK_GOALS_MENU_BUTTONS


def test_allowed_symbols_prompt_confirm_and_execute_flow(tmp_path: Path) -> None:
    bot, center, calls = _build_bot(tmp_path)

    bot.handle_update(
        {
            "update_id": 11,
            "callback_query": {
                "id": "cbq-symbols",
                "data": "prompt_symbols:allowed_symbols_today",
                "message": {"chat": {"id": "999001"}},
            },
        }
    )
    bot.handle_update(
        {
            "update_id": 12,
            "message": {
                "message_id": 14,
                "chat": {"id": "999001"},
                "text": "BTCUSD XAUUSD",
            },
        }
    )
    bot.handle_update(
        {
            "update_id": 13,
            "callback_query": {
                "id": "cbq-run-symbols",
                "data": "run_symbols:allowed_symbols_today:BTCUSD,XAUUSD",
                "message": {"chat": {"id": "999001"}},
            },
        }
    )

    assert len(center.requests) == 1
    request = center.requests[0]
    assert request.command_text == "/set-allowed-symbols-today BTCUSD, XAUUSD"
    assert request.approval is not None
    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert any("Confirmar simbolos permitidos hoy: BTCUSD, XAUUSD" in str(payload["text"]) for payload in send_calls)


def test_menu_button_takes_priority_over_pending_symbol_input(tmp_path: Path) -> None:
    bot, center, calls = _build_bot(tmp_path)

    bot.handle_update(
        {
            "update_id": 11,
            "message": {
                "message_id": 14,
                "chat": {"id": "999001"},
                "text": "Set symbols",
            },
        }
    )
    bot.handle_update(
        {
            "update_id": 12,
            "message": {
                "message_id": 15,
                "chat": {"id": "999001"},
                "text": "Symbols hoy",
            },
        }
    )

    assert len(center.requests) == 1
    assert center.requests[0].command_text == "/show-allowed-symbols-today"
    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert len(send_calls) == 2
    assert "Envia los simbolos permitidos hoy" in str(send_calls[0]["text"])
    assert "Comando: /show-allowed-symbols-today" in str(send_calls[1]["text"])
    assert _reply_keyboard_texts(send_calls[1]) == MARKETS_ASSETS_MENU_BUTTONS


def test_back_restores_main_menu_after_prompt(tmp_path: Path) -> None:
    bot, _center, calls = _build_bot(tmp_path)

    bot.handle_update(
        {
            "update_id": 1,
            "message": {
                "message_id": 10,
                "chat": {"id": "999001"},
                "text": "Set meta USD",
            },
        }
    )
    bot.handle_update(
        {
            "update_id": 2,
            "message": {
                "message_id": 11,
                "chat": {"id": "999001"},
                "text": "Back",
            },
        }
    )

    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert len(send_calls) == 2
    assert "Volviste al menu anterior seguro." in str(send_calls[-1]["text"])
    assert _reply_keyboard_texts(send_calls[-1]) == RISK_GOALS_MENU_BUTTONS


def test_menu_button_interrupts_pending_amount_input_with_submenu_priority(tmp_path: Path) -> None:
    bot, center, calls = _build_bot(tmp_path)

    bot.handle_update(
        {
            "update_id": 1,
            "message": {
                "message_id": 10,
                "chat": {"id": "999001"},
                "text": "Set meta USD",
            },
        }
    )
    bot.handle_update(
        {
            "update_id": 2,
            "message": {
                "message_id": 11,
                "chat": {"id": "999001"},
                "text": "Estado y cuenta",
            },
        }
    )

    assert center.requests == []
    send_calls = [payload for url, payload in calls if url.endswith("/sendMessage")]
    assert len(send_calls) == 2
    assert "Envia la meta diaria en USD" in str(send_calls[0]["text"])
    assert send_calls[1]["text"] == "Estado y cuenta XM MT5: elige la vista que quieres revisar."
    assert _reply_keyboard_texts(send_calls[1]) == STATUS_ACCOUNT_MENU_BUTTONS


def test_refresh_bot_commands_registers_useful_command_list(tmp_path: Path) -> None:
    bot, _center, calls = _build_bot(tmp_path)

    bot._refresh_bot_commands()

    command_calls = [payload for url, payload in calls if url.endswith("/setMyCommands")]
    assert len(command_calls) == 1
    commands = command_calls[0]["commands"]
    assert {"command": "start", "description": "Abrir menu principal"} in commands
    assert {"command": "menu", "description": "Restaurar menu principal"} in commands
    assert {"command": "help", "description": "Ayuda del panel"} in commands
    assert {"command": "estado", "description": "Mostrar estado compacto"} in commands
    assert {"command": "cuenta", "description": "Mostrar cuenta activa"} in commands
    assert {"command": "riesgo", "description": "Mostrar riesgo diario"} in commands
    assert {"command": "activos", "description": "Mostrar activos y simbolos"} in commands
    assert {"command": "ultimas_operaciones", "description": "Mostrar ultimos cierres"} in commands
    assert {"command": "codex", "description": "Mostrar estado Codex"} in commands
    assert {"command": "show_current_mode", "description": "Mostrar modo runtime"} in commands
    assert {"command": "show_codex_status", "description": "Mostrar estado Codex"} in commands
    assert {"command": "show_codex_budget", "description": "Mostrar presupuesto Codex"} in commands
    assert {"command": "show_codex_login_help", "description": "Mostrar ayuda de login Codex"} in commands


def test_telegram_control_config_allows_standalone_local_control_without_auth_token() -> None:
    config = TelegramControlConfig(
        enabled=True,
        bot_token="telegram-token",
        control_auth_token=None,
        operator_chat_ids=("999001",),
        control_auth_required=False,
    )

    assert config.configured is True


def test_long_poll_timeout_exceeds_poll_window() -> None:
    config = TelegramControlConfig(
        enabled=True,
        bot_token="telegram-token",
        control_auth_token=None,
        operator_chat_ids=("999001",),
        control_auth_required=False,
        long_poll_timeout_seconds=20,
        api_timeout_seconds=10.0,
    )

    assert config.long_poll_request_timeout_seconds >= 25.0


def test_format_response_includes_analysis_and_validation_summary() -> None:
    formatted = TelegramCommandCenterBot._format_response(
        {
            "command": "/status",
            "status": "COMPLETED",
            "action_taken": "READ_STATUS",
            "message": "ok",
            "reason_codes": ["POLICY_ACCEPTED"],
            "payload": {
                "command_center": {"mode": "live"},
                "runtime_mode_control": {
                    "current_mode": "DEMO",
                    "requested_mode": "REAL",
                    "active_mode": "DEMO",
                    "real_mode_locked": True,
                    "real_mode_unlock_reason": "env LOCAL_CONTROL_REAL_MODE_UNLOCK not enabled",
                    "last_reason_code": "REAL_LOCKED",
                },
                "codex_auth_status": "LOGGED_IN",
                "codex_auth_mode": "CHATGPT",
                "codex_limit_status": "OK",
                "codex_last_error": None,
                "telegram_delivery_scope": {"coordinator_only": True, "agent_direct_messages": False},
                "current_failover_mode": "REVIEW_REQUIRED",
                "blocking_summary": {
                    "headline": "Runtime is safely monitoring only until the active blockers clear.",
                    "monitoring_only": True,
                    "context_incomplete_detected": True,
                    "stale_bridge_detected": True,
                    "mt5_disconnected_detected": True,
                    "duplicate_runtime_processes_detected": True,
                    "daily_stop_active": True,
                    "daily_stop_reason_code": "DAILY_PROFIT_TARGET_REACHED",
                    "time_window_recommendation": {
                        "min_holding_minutes": 5,
                        "max_holding_minutes": 40,
                        "preferred_holding_window_minutes": 20,
                    },
                },
                "latest_news_gate_decision": {
                    "decision_gate": "REDUCE_RISK",
                    "impact_level": "medium",
                    "reasons": ["FRESH_RELEVANT_HEADLINES"],
                },
                "latest_analysis_chain": {
                    "decision_gate": "REVIEW",
                    "summary": "Profiles flagged context ambiguity.",
                    "executed_profiles": 4,
                    "completed_profiles": 3,
                    "timing_window": {
                        "min_holding_minutes": 5,
                        "max_holding_minutes": 40,
                        "preferred_holding_window_minutes": 20,
                    },
                },
                "local_analysis_agents": {
                    "active_count": 2,
                    "total_agents": 10,
                    "agents": [
                        {"agent_name": "market_watch", "active": True, "last_decision_gate": "ALLOW"},
                        {"agent_name": "spread_watch", "active": True, "last_decision_gate": "REDUCE_RISK"},
                    ],
                },
                "daily_pnl_management": {
                    "today_pnl_realized_usd": 14.5,
                    "daily_profit_target_usd": 30.0,
                    "daily_loss_limit_usd": 20.0,
                    "daily_trading_enabled": False,
                    "allowed_symbols_today": ["BTCUSD"],
                    "configured_symbols": ["BTCUSD", "XAUUSD"],
                    "profit_target_source": "override",
                    "loss_limit_source": "default",
                    "trading_day": "2026-04-06",
                    "trading_stopped_for_day": True,
                    "stop_reason_code": "DAILY_PROFIT_TARGET_REACHED",
                    "close_only_mode": True,
                    "resume_on_next_day": True,
                },
                "telegram_notifications": {
                    "notification_mode": "NORMAL",
                    "suppressed_notifications_count": 14,
                    "messages_last_hour": 4,
                    "max_messages_per_hour_per_chat": 24,
                    "last_notification_reason": "DUPLICATE_NOTIFICATION_COOLDOWN",
                    "publisher": {"runtime_mode": "live", "pid": 4242},
                },
                "items": [
                    {"name": "mt5_connectivity", "ok": True, "severity": "INFO"},
                    {"name": "bridge_outbound_state", "ok": False, "severity": "WARNING"},
                ],
            },
        }
    )

    assert "XM BOT | ESTADO" in formatted
    assert "Modo: DEMO" in formatted
    assert "Nuevas entradas: NO" in formatted
    assert "Close-only activo: SI" in formatted
    assert "Monitoreo seguro: SI" in formatted
    assert "Politica stop diaria: SI" in formatted
    assert "Stop diario disparado: SI" in formatted
    assert "Trading habilitado hoy: NO" in formatted
    assert "Estado stop diario: TRIGGERED" in formatted
    assert "Bloqueo actual: Daily stop triggered for the current trading day (DAILY_PROFIT_TARGET_REACHED)." in formatted
    assert "Bloqueo duro: SI" in formatted
    assert "Fuente bloqueo duro: POLICY" in formatted
    assert "Postura contextual: NORMAL" in formatted
    assert "Bloqueo operativo: N/A" in formatted
    assert "Bloqueo contextual: N/A" in formatted
    assert "Bridge stale: SI" in formatted
    assert "MT5 desconectado: SI" in formatted
    assert "Runtimes duplicados: SI" in formatted
    assert "Warnings info: N/A" in formatted
    assert "Accion operador: Espera al proximo trading day o ajusta los limites diarios con cuidado." in formatted
    assert "Ventana recomendada: 5m-40m pref=20m" in formatted


def test_format_response_treats_status_like_payload_as_compact_status_card() -> None:
    formatted = TelegramCommandCenterBot._format_response(
        {
            "command": "",
            "status": "COMPLETED",
            "action_taken": "READ_STATUS",
            "message": "ok",
            "payload": {
                "process_state": None,
                "runtime_mode_control": {
                    "current_mode": "DEMO",
                    "active_mode": "DEMO",
                },
                "blocking_summary": {
                    "headline": "Runtime can evaluate new entries normally.",
                    "operational_blocker": None,
                    "contextual_blocker": None,
                    "stale_bridge_detected": False,
                    "mt5_disconnected_detected": False,
                    "duplicate_runtime_processes_detected": False,
                },
                "operator_policy_state": {
                    "new_entries_allowed": True,
                    "close_only_active": False,
                    "monitoring_only": False,
                    "daily_stop_policy_enabled": True,
                    "daily_stop_triggered": False,
                    "trading_enabled_today": True,
                    "daily_stop_state": "ARMED",
                    "current_blocker_summary": "Runtime can evaluate new entries normally.",
                },
            },
        }
    )

    assert "XM BOT | ESTADO" in formatted
    assert "Modo: DEMO" in formatted
    assert "Nuevas entradas: SI" in formatted


def test_format_response_distinguishes_soft_context_from_hard_block() -> None:
    formatted = TelegramCommandCenterBot._format_response(
        {
            "command": "/status",
            "status": "COMPLETED",
            "action_taken": "READ_STATUS",
            "message": "ok",
            "payload": {
                "runtime_mode_control": {
                    "current_mode": "DEMO",
                    "active_mode": "DEMO",
                },
                "blocking_summary": {
                    "headline": "Reduced-risk context active: REDUCE_RISK (EMPTY_NEWS_FALLBACK, MARKET_SPREAD_ELEVATED).",
                    "monitoring_only": False,
                    "new_entries_allowed": True,
                    "hard_block_active": False,
                    "hard_block_source": "NONE",
                    "soft_context_active": True,
                    "soft_context_summary": "REDUCE_RISK (EMPTY_NEWS_FALLBACK, MARKET_SPREAD_ELEVATED)",
                    "informational_warning_codes": ["PUBLICATION_HYGIENE"],
                    "operator_action": "Espera a que el spread de BTCUSD baje por debajo de 4800 pts.",
                    "operational_blocker": None,
                    "contextual_blocker": {
                        "decision_gate": "REDUCE_RISK",
                        "reason_codes": ["EMPTY_NEWS_FALLBACK", "MARKET_SPREAD_ELEVATED"],
                    },
                    "stale_bridge_detected": False,
                    "mt5_disconnected_detected": False,
                    "duplicate_runtime_processes_detected": False,
                },
                "operator_policy_state": {
                    "daily_stop_policy_enabled": True,
                    "daily_stop_triggered": False,
                    "daily_stop_state": "ARMED",
                    "close_only_after_stop": True,
                    "close_only_active": False,
                    "monitoring_only": False,
                    "new_entries_allowed": True,
                    "trading_enabled_today": True,
                    "current_blocker_summary": "Reduced-risk context active: REDUCE_RISK (EMPTY_NEWS_FALLBACK, MARKET_SPREAD_ELEVATED).",
                    "hard_block_active": False,
                    "hard_block_source": "NONE",
                    "soft_context_active": True,
                    "soft_context_summary": "REDUCE_RISK (EMPTY_NEWS_FALLBACK, MARKET_SPREAD_ELEVATED)",
                    "informational_warning_codes": ["PUBLICATION_HYGIENE"],
                    "operator_action": "Espera a que el spread de BTCUSD baje por debajo de 4800 pts.",
                },
            },
        }
    )

    assert "XM BOT | ESTADO" in formatted
    assert "Nuevas entradas: SI" in formatted
    assert "Monitoreo seguro: NO" in formatted
    assert "Bloqueo duro: NO" in formatted
    assert "Fuente bloqueo duro: NONE" in formatted
    assert "Postura contextual: REDUCE_RISK (EMPTY_NEWS_FALLBACK, MARKET_SPREAD_ELEVATED)" in formatted
    assert "Bloqueo contextual: REDUCE_RISK (EMPTY_NEWS_FALLBACK, MARKET_SPREAD_ELEVATED)" in formatted
    assert "Warnings info: PUBLICATION_HYGIENE" in formatted
    assert "Accion operador: Espera a que el spread de BTCUSD baje por debajo de 4800 pts." in formatted


def test_format_response_includes_codex_launcher_help_when_requested() -> None:
    formatted = TelegramCommandCenterBot._format_response(
        {
            "command": "/show-codex-login-help",
            "status": "COMPLETED",
            "action_taken": "READ_CODEX_LOGIN_HELP",
            "message": "Codex login help loaded.",
            "reason_codes": ["POLICY_ACCEPTED"],
            "payload": {
                "codex_auth_status": "LOGGED_OUT",
                "codex_auth_mode": "NONE",
                "codex_limit_status": "UNKNOWN",
                "codex_last_error": "Codex is logged out.",
                "codex_operator_help": {
                    "recommended_action": "Double-click Codex Manual Login.cmd to authenticate.",
                    "recovery_summary": "Codex is logged out and needs manual authentication.",
                    "launchers": {
                        "manual_login": {
                            "name": "Codex Manual Login.cmd",
                            "path": r"C:\Users\<your-username>\bugbounty\Codex Manual Login.cmd",
                        },
                        "switch_account": {
                            "name": "Codex Switch Account.cmd",
                            "path": r"C:\Users\<your-username>\bugbounty\Codex Switch Account.cmd",
                        },
                        "login_status": {
                            "name": "Codex Login Status.cmd",
                            "path": r"C:\Users\<your-username>\bugbounty\Codex Login Status.cmd",
                        },
                    },
                },
            },
        }
    )

    assert "Codex ayuda: Double-click Codex Manual Login.cmd to authenticate." in formatted
    assert "Launcher login: Codex Manual Login.cmd" in formatted
    assert r"Ruta login: C:\Users\<your-username>\bugbounty\Codex Manual Login.cmd" in formatted
    assert "Launcher switch: Codex Switch Account.cmd" in formatted
    assert "Launcher status: Codex Login Status.cmd" in formatted


def test_format_response_renders_dashboard_cards() -> None:
    account_formatted = TelegramCommandCenterBot._format_response(
        {
            "command": "/show-account",
            "status": "COMPLETED",
            "action_taken": "READ_ACCOUNT",
            "message": "ok",
            "reason_codes": ["POLICY_ACCEPTED"],
            "payload": {
                **_normalized_policy_payload(),
                "account_summary": {
                    "balance": 1025.5,
                    "equity": 1031.75,
                    "free_margin": 980.0,
                    "strategy_capital_usd": 500.0,
                    "current_mode": "DEMO",
                    "active_symbols": ["BTCUSD"],
                    "open_positions_count": 1,
                    "trading_enabled_today": True,
                    "daily_stop_policy_enabled": True,
                    "daily_stop_triggered": False,
                    "close_only_after_stop": True,
                    "close_only_active": False,
                    "monitoring_only": False,
                    "new_entries_allowed": True,
                    "current_blocker_summary": "Runtime can evaluate reduced-risk entries while context remains elevated.",
                    "floating_pnl": 6.25,
                    "current_chart_symbol": "BTCUSD",
                    "current_chart_timeframe": "M5",
                    "operational_blocker": {"mode": "NO_NEW_TRADES", "reason_codes": ["STALE_BRIDGE_MESSAGES"]},
                    "contextual_blocker": {
                        "decision_gate": "REDUCE_RISK",
                        "reason_codes": ["EMPTY_NEWS_FALLBACK", "MARKET_SPREAD_ELEVATED"],
                    },
                }
            },
        }
    )
    performance_formatted = TelegramCommandCenterBot._format_response(
        {
            "command": "/show-performance",
            "status": "COMPLETED",
            "action_taken": "READ_PERFORMANCE",
            "message": "ok",
            "reason_codes": ["POLICY_ACCEPTED"],
            "payload": {
                "performance_summary": {
                    "trades_closed_today": 3,
                    "wins": 2,
                    "losses": 1,
                    "win_rate": 2 / 3,
                    "realized_pnl_today": 14.5,
                    "floating_pnl": 2.25,
                    "best_trade_today": {
                        "timestamp": "2026-04-05T12:00:00+00:00",
                        "symbol": "BTCUSD",
                        "side": "BUY",
                        "pnl": 12.0,
                        "close_reason": "TAKE_PROFIT",
                        "execution_mode": "DEMO",
                    },
                    "worst_trade_today": {
                        "timestamp": "2026-04-05T10:30:00+00:00",
                        "symbol": "BTCUSD",
                        "side": "SELL",
                        "pnl": -3.5,
                        "close_reason": "STOP_LOSS",
                        "execution_mode": "DEMO",
                    },
                    "last_closed_trade": {
                        "timestamp": "2026-04-05T12:00:00+00:00",
                        "symbol": "BTCUSD",
                        "side": "BUY",
                        "pnl": 12.0,
                        "close_reason": "TAKE_PROFIT",
                        "execution_mode": "DEMO",
                    },
                }
            },
        }
    )
    risk_formatted = TelegramCommandCenterBot._format_response(
        {
            "command": "/show-risk",
            "status": "COMPLETED",
            "action_taken": "READ_RISK",
            "message": "ok",
            "reason_codes": ["POLICY_ACCEPTED"],
            "payload": {
                **_normalized_policy_payload(),
                "daily_risk_summary": {
                    "available": True,
                    "daily_profit_target_usd": 25.0,
                    "daily_loss_limit_usd": 20.0,
                    "today_pnl_realized_usd": 14.5,
                    "daily_stop_policy_enabled": True,
                    "daily_stop_triggered": False,
                    "daily_stop_state": "ARMED",
                    "target_reached": False,
                    "loss_limit_reached": False,
                    "remaining_distance_to_target_usd": 10.5,
                    "remaining_distance_to_loss_limit_usd": 20.0,
                    "trading_enabled_today": True,
                    "monitoring_only": False,
                    "new_entries_allowed": True,
                    "close_only_after_stop": True,
                    "close_only_active": False,
                    "current_blocker_summary": "Runtime can evaluate reduced-risk entries while context remains elevated.",
                    "hard_block_active": False,
                    "hard_block_source": "NONE",
                    "soft_context_active": True,
                    "soft_context_summary": "REDUCE_RISK (EMPTY_NEWS_FALLBACK, MARKET_SPREAD_ELEVATED)",
                    "informational_warning_codes": ["PUBLICATION_HYGIENE"],
                    "operator_action": "Espera a que el spread de BTCUSD baje por debajo de 4800 pts.",
                    "close_only_mode": True,
                    "resume_on_next_day": True,
                }
            },
        }
    )
    symbols_formatted = TelegramCommandCenterBot._format_response(
        {
            "command": "/show-symbols",
            "status": "COMPLETED",
            "action_taken": "READ_SYMBOLS",
            "message": "ok",
            "reason_codes": ["POLICY_ACCEPTED"],
            "payload": {
                "symbols_summary": {
                    "allowed_symbols_today": ["BTCUSD", "XAUUSD"],
                    "currently_monitored_symbols": ["BTCUSD"],
                    "current_chart_symbol": "BTCUSD",
                    "current_chart_timeframe": "M5",
                    "open_position_symbols": ["BTCUSD"],
                    "current_symbol_eligible_today": True,
                    "data_source_mode": "LIVE",
                }
            },
        }
    )
    recent_trades_formatted = TelegramCommandCenterBot._format_response(
        {
            "command": "/show-recent-trades",
            "status": "COMPLETED",
            "action_taken": "READ_RECENT_TRADES",
            "message": "ok",
            "reason_codes": ["POLICY_ACCEPTED"],
            "payload": {
                "recent_trades": {
                    "count": 1,
                    "data_source_mode": "DEMO",
                    "trades": [
                        {
                            "timestamp": "2026-04-05T12:00:00+00:00",
                            "symbol": "BTCUSD",
                            "side": "BUY",
                            "entry_price": None,
                            "exit_price": 68250.0,
                            "pnl": 12.0,
                            "close_reason": "TAKE_PROFIT",
                            "execution_mode": "DEMO",
                        }
                    ],
                }
            },
        }
    )
    codex_budget_formatted = TelegramCommandCenterBot._format_response(
        {
            "command": "/show-codex-budget",
            "status": "COMPLETED",
            "action_taken": "READ_CODEX_BUDGET",
            "message": "ok",
            "reason_codes": ["POLICY_ACCEPTED"],
            "payload": {
                "codex_budget": {
                    "codex_auth_status": "LOGGED_IN",
                    "codex_auth_mode": "CHATGPT",
                    "codex_limit_status": "OK",
                    "codex_last_error": None,
                    "codex_model": "gpt-5.4",
                    "codex_budget_state": "UNKNOWN",
                    "codex_tokens_remaining": None,
                    "codex_budget_summary": "UNKNOWN: the current Codex status output does not expose remaining tokens.",
                    "last_transition_state": "RECOVERED",
                    "last_transition_at": "2026-04-05T12:01:00+00:00",
                    "launcher_paths": {
                        "manual_login": {
                            "name": "Codex Manual Login.cmd",
                            "path": r"C:\Users\<your-username>\bugbounty\Codex Manual Login.cmd",
                        },
                        "switch_account": {
                            "name": "Codex Switch Account.cmd",
                            "path": r"C:\Users\<your-username>\bugbounty\Codex Switch Account.cmd",
                        },
                        "login_status": {
                            "name": "Codex Login Status.cmd",
                            "path": r"C:\Users\<your-username>\bugbounty\Codex Login Status.cmd",
                        },
                    },
                }
            },
        }
    )

    assert "XM BOT | CUENTA" in account_formatted
    assert "Balance broker: 1025.50 USD" in account_formatted
    assert "Capital estrategia: 500.00 USD" in account_formatted
    assert "Nuevas entradas: SI" in account_formatted
    assert "Bloqueo operativo: NO_NEW_TRADES (STALE_BRIDGE_MESSAGES)" in account_formatted
    assert "Bloqueo contextual: REDUCE_RISK (EMPTY_NEWS_FALLBACK, MARKET_SPREAD_ELEVATED)" in account_formatted
    assert "Fuente bloqueo duro: NONE" in account_formatted
    assert "Postura contextual: REDUCE_RISK (EMPTY_NEWS_FALLBACK, MARKET_SPREAD_ELEVATED)" in account_formatted
    assert "Warnings info: PUBLICATION_HYGIENE" in account_formatted
    assert "Accion operador: Espera a que el spread de BTCUSD baje por debajo de 4800 pts." in account_formatted

    assert "XM BOT | RENDIMIENTO" in performance_formatted
    assert "Cerradas hoy: 3" in performance_formatted
    assert "Win rate: 66.67%" in performance_formatted
    assert "Mejor trade: 2026-04-05 12:00 | BTCUSD BUY | 12.00 USD | TAKE_PROFIT | DEMO" in performance_formatted

    assert "XM BOT | RIESGO HOY" in risk_formatted
    assert "Meta diaria: 25.00 USD" in risk_formatted
    assert "Falta a meta: 10.50 USD" in risk_formatted
    assert "Politica stop diaria: SI" in risk_formatted
    assert "Estado stop diario: ARMED" in risk_formatted
    assert "Nuevas entradas: SI" in risk_formatted
    assert "Stop diario: ACTIVE" not in risk_formatted
    assert "Fuente bloqueo duro: NONE" in risk_formatted
    assert "Postura contextual: REDUCE_RISK (EMPTY_NEWS_FALLBACK, MARKET_SPREAD_ELEVATED)" in risk_formatted
    assert "Warnings info: PUBLICATION_HYGIENE" in risk_formatted
    assert "Accion operador: Espera a que el spread de BTCUSD baje por debajo de 4800 pts." in risk_formatted

    assert "XM BOT | ACTIVOS" in symbols_formatted
    assert "Permitidos hoy: BTCUSD, XAUUSD" in symbols_formatted
    assert "Elegible hoy: SI" in symbols_formatted

    assert "XM BOT | ULTIMAS OPERACIONES" in recent_trades_formatted
    assert "Modo datos: DEMO" in recent_trades_formatted
    assert "1. 2026-04-05 12:00 | BTCUSD BUY | in UNAVAILABLE | out 68250.00 | 12.00 USD | TAKE_PROFIT | DEMO" in recent_trades_formatted

    assert "XM BOT | CODEX" in codex_budget_formatted
    assert "Modelo: gpt-5.4" in codex_budget_formatted
    assert "Tokens Codex: UNKNOWN" in codex_budget_formatted
    assert "Ruta login: C:\\Users\\<your-username>\\bugbounty\\Codex Manual Login.cmd" in codex_budget_formatted


def test_format_response_renders_stop_and_mode_cards_with_consistent_state() -> None:
    stop_formatted = TelegramCommandCenterBot._format_response(
        {
            "command": "/show-daily-stop-state",
            "status": "COMPLETED",
            "action_taken": "SHOW_DAILY_STOP_STATE",
            "message": "ok",
            "reason_codes": ["POLICY_ACCEPTED"],
            "payload": {
                "daily_risk_summary": {
                    "available": True,
                    "daily_stop_policy_enabled": True,
                    "daily_stop_triggered": True,
                    "daily_stop_state": "TRIGGERED",
                    "target_reached": True,
                    "loss_limit_reached": False,
                    "trading_enabled_today": False,
                    "new_entries_allowed": False,
                    "close_only_after_stop": True,
                    "close_only_active": True,
                    "monitoring_only": True,
                    "current_blocker_summary": "Runtime stopped new entries for the current trading day.",
                    "stop_reason_code": "DAILY_PROFIT_TARGET_REACHED",
                }
            },
        }
    )
    mode_formatted = TelegramCommandCenterBot._format_response(
        {
            "command": "/show-current-mode",
            "status": "COMPLETED",
            "action_taken": "SHOW_CURRENT_MODE",
            "message": "ok",
            "reason_codes": ["POLICY_ACCEPTED"],
            "payload": {
                "runtime_mode_control": {
                    "current_mode": "DEMO",
                    "requested_mode": "DEMO",
                    "active_mode": "DEMO",
                    "real_mode_locked": True,
                    "real_mode_unlock_reason": "unlock file missing",
                },
                "daily_risk_summary": {
                    "available": True,
                    "daily_stop_policy_enabled": True,
                    "daily_stop_triggered": False,
                    "daily_stop_state": "ARMED",
                    "trading_enabled_today": True,
                    "new_entries_allowed": False,
                    "close_only_after_stop": True,
                    "close_only_active": False,
                    "monitoring_only": True,
                    "current_blocker_summary": "Runtime is safely monitoring only until the active blockers clear.",
                },
                "autostart_status": {
                    "telegram": {
                        "status": "STARTED",
                        "message": "Telegram control bot started successfully.",
                    },
                    "runtime": {
                        "status": "BLOCKED_REAL_LOCKED",
                        "message": "REAL autostart is blocked. Telegram control may run, but trading runtime will not auto-start.",
                    },
                },
            },
        }
    )

    assert "XM BOT | STOP DIARIO" in stop_formatted
    assert "Politica stop diaria: SI" in stop_formatted
    assert "Estado stop diario: TRIGGERED" in stop_formatted
    assert "Close-only activo: SI" in stop_formatted
    assert "Nuevas entradas: NO" in stop_formatted
    assert "XM BOT | MODO ACTUAL" in mode_formatted
    assert "Modo activo: DEMO" in mode_formatted
    assert "REAL locked: SI" in mode_formatted
    assert "Monitoreo seguro: SI" in mode_formatted
    assert "Bloqueo actual: Runtime is safely monitoring only until the active blockers clear." in mode_formatted
    assert "Autostart Telegram: STARTED" in mode_formatted
    assert "Autostart runtime: BLOCKED_REAL_LOCKED" in mode_formatted
    assert "Autostart detalle: REAL autostart is blocked." in mode_formatted


def test_status_card_includes_autostart_lines_when_present() -> None:
    formatted = TelegramCommandCenterBot._format_response(
        {
            "command": "/status",
            "status": "COMPLETED",
            "action_taken": "READ_STATUS",
            "message": "ok",
            "payload": {
                **_normalized_policy_payload(),
                "runtime_mode_control": {
                    "current_mode": "DEMO",
                    "requested_mode": "DEMO",
                    "active_mode": "DEMO",
                },
                "autostart_status": {
                    "telegram": {
                        "status": "STARTED",
                    },
                    "runtime": {
                        "status": "STARTED",
                        "message": "DEMO runtime started successfully.",
                    },
                },
            },
        }
    )

    assert "XM BOT | ESTADO" in formatted
    assert "Autostart Telegram: STARTED" in formatted
    assert "Autostart runtime: STARTED" in formatted


def test_account_and_risk_cards_share_normalized_policy_state() -> None:
    shared_payload = _normalized_policy_payload()
    account_formatted = TelegramCommandCenterBot._format_response(
        {
            "command": "/show-account",
            "status": "COMPLETED",
            "action_taken": "READ_ACCOUNT",
            "message": "ok",
            "payload": {
                **shared_payload,
                "account_summary": {
                    "balance": 1000.0,
                    "equity": 1005.0,
                    "free_margin": 990.0,
                    "current_mode": "DEMO",
                    "active_symbols": ["BTCUSD"],
                    "open_positions_count": 0,
                    "trading_enabled_today": True,
                    "daily_stop_policy_enabled": True,
                    "daily_stop_triggered": False,
                    "daily_stop_state": "ARMED",
                    "close_only_after_stop": True,
                    "close_only_active": False,
                    "monitoring_only": False,
                    "new_entries_allowed": True,
                    "current_blocker_summary": shared_payload["operator_policy_state"]["current_blocker_summary"],
                    "floating_pnl": 0.0,
                    "operational_blocker": None,
                    "contextual_blocker": shared_payload["blocking_summary"]["contextual_blocker"],
                },
            },
        }
    )
    risk_formatted = TelegramCommandCenterBot._format_response(
        {
            "command": "/show-risk",
            "status": "COMPLETED",
            "action_taken": "READ_RISK",
            "message": "ok",
            "payload": {
                **shared_payload,
                "daily_risk_summary": {
                    "available": True,
                    "daily_profit_target_usd": 25.0,
                    "daily_loss_limit_usd": 20.0,
                    "today_pnl_realized_usd": 0.0,
                    "daily_stop_policy_enabled": True,
                    "daily_stop_triggered": False,
                    "daily_stop_state": "ARMED",
                    "target_reached": False,
                    "loss_limit_reached": False,
                    "remaining_distance_to_target_usd": 25.0,
                    "remaining_distance_to_loss_limit_usd": 20.0,
                    "trading_enabled_today": True,
                    "monitoring_only": False,
                    "new_entries_allowed": True,
                    "close_only_after_stop": True,
                    "close_only_active": False,
                    "current_blocker_summary": shared_payload["operator_policy_state"]["current_blocker_summary"],
                    "operational_blocker": None,
                    "contextual_blocker": shared_payload["blocking_summary"]["contextual_blocker"],
                    "hard_block_source": "NONE",
                    "soft_context_summary": "REDUCE_RISK (EMPTY_NEWS_FALLBACK, MARKET_SPREAD_ELEVATED)",
                    "informational_warning_codes": ["PUBLICATION_HYGIENE"],
                    "operator_action": "Espera a que el spread de BTCUSD baje por debajo de 4800 pts.",
                    "close_only_mode": True,
                    "resume_on_next_day": True,
                },
            },
        }
    )

    for text in (
        "Fuente bloqueo duro: NONE",
        "Postura contextual: REDUCE_RISK (EMPTY_NEWS_FALLBACK, MARKET_SPREAD_ELEVATED)",
        "Warnings info: PUBLICATION_HYGIENE",
        "Accion operador: Espera a que el spread de BTCUSD baje por debajo de 4800 pts.",
    ):
        assert text in account_formatted
        assert text in risk_formatted


def test_account_and_risk_actions_do_not_fall_through_to_status_card_when_payload_looks_like_status() -> None:
    shared_payload = _normalized_policy_payload()
    account_formatted = TelegramCommandCenterBot._format_response(
        {
            "command": "/show-account",
            "status": "COMPLETED",
            "action_taken": "READ_ACCOUNT",
            "message": "ok",
            "payload": {
                **shared_payload,
                "account_summary": {
                    "balance": 1000.0,
                    "equity": 1005.0,
                    "free_margin": 990.0,
                    "current_mode": "DEMO",
                    "active_symbols": ["BTCUSD"],
                    "open_positions_count": 0,
                    "floating_pnl": 0.0,
                    "current_blocker_summary": shared_payload["operator_policy_state"]["current_blocker_summary"],
                    "operational_blocker": None,
                    "contextual_blocker": shared_payload["blocking_summary"]["contextual_blocker"],
                },
            },
        }
    )
    risk_formatted = TelegramCommandCenterBot._format_response(
        {
            "command": "/show-risk",
            "status": "COMPLETED",
            "action_taken": "READ_RISK",
            "message": "ok",
            "payload": {
                **shared_payload,
                "daily_risk_summary": {
                    "available": True,
                    "daily_profit_target_usd": 25.0,
                    "daily_loss_limit_usd": 20.0,
                    "today_pnl_realized_usd": 0.0,
                    "target_reached": False,
                    "loss_limit_reached": False,
                    "remaining_distance_to_target_usd": 25.0,
                    "remaining_distance_to_loss_limit_usd": 20.0,
                    "close_only_mode": True,
                    "resume_on_next_day": True,
                    "current_blocker_summary": shared_payload["operator_policy_state"]["current_blocker_summary"],
                    "operational_blocker": None,
                    "contextual_blocker": shared_payload["blocking_summary"]["contextual_blocker"],
                },
            },
        }
    )

    assert account_formatted.startswith("XM BOT | CUENTA")
    assert "Balance broker: 1000.00 USD" in account_formatted
    assert "XM BOT | ESTADO" not in account_formatted

    assert risk_formatted.startswith("XM BOT | RIESGO HOY")
    assert "Meta diaria: 25.00 USD" in risk_formatted
    assert "XM BOT | ESTADO" not in risk_formatted
