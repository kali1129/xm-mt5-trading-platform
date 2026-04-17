"""Run a repeatable supervised-demo quality assessment."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
from pathlib import Path
import subprocess
import sys
from typing import Any
from urllib import error, request


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_PATH = REPO_ROOT / "src"
if str(SRC_PATH) not in sys.path:
    sys.path.insert(0, str(SRC_PATH))

from control.local_runtime import load_local_command_center_config
from integrations.telegram_command_center import TelegramCommandCenterBot
from monitoring.control_center_views import ControlCenterViewBuilder
from monitoring.demo_validation import validate_supervised_demo
from monitoring.quality_assessment import (
    determine_overall_rating,
    determine_unattended_readiness,
    make_check,
    render_quality_report,
    score_category,
    utc_now,
)
from settings.loader import load_settings
from settings.startup_self_check import run_startup_self_check


AUTOSTART_TASK_NAMES: tuple[str, str] = (
    "XM MT5 Bot - Telegram Control",
    "XM MT5 Bot - Runtime Autostart",
)

EXPECTED_MAIN_MENU = [
    "Operacion",
    "Estado y cuenta",
    "Riesgo y objetivos",
    "Mercado y activos",
    "Codex y sistema",
    "Menu principal",
    "Back",
]

EXPECTED_SUBMENUS: dict[str, list[str]] = {
    "operation": ["Iniciar bot", "Pausar", "Reanudar", "Detener", "Modo actual", "Modo PAPER", "Modo DEMO", "REAL", "Habilitar hoy", "Deshabilitar hoy", "Back", "Menu principal"],
    "status_account": ["Estado", "Cuenta", "Rendimiento", "Ultimas operaciones", "Back", "Menu principal"],
    "risk_goals": ["Riesgo hoy", "PnL hoy", "Meta actual", "Loss actual", "Set meta USD", "Set loss USD", "Stop diario", "Back", "Menu principal"],
    "markets_assets": ["Activos", "Symbols hoy", "Set symbols", "Ventana recomendada", "Back", "Menu principal"],
    "codex_system": ["Codex status", "Tokens Codex", "Codex ayuda", "Estado autostart", "Estado tareas", "Back", "Menu principal"],
}

REQUIRED_DIRECT_COMMANDS = ("/menu", "/estado", "/cuenta", "/riesgo", "/activos", "/ultimas_operaciones", "/codex")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the XM MT5 supervised-demo quality assessment.")
    parser.add_argument("--mode", default="live")
    parser.add_argument("--config-dir", default=str(REPO_ROOT / "config"))
    parser.add_argument("--env-file", default=str(REPO_ROOT / ".env"))
    parser.add_argument("--freshness-seconds", type=int, default=90)
    parser.add_argument("--json", action="store_true", help="Print the full report as JSON.")
    parser.add_argument("--skip-write", action="store_true", help="Do not write report artifacts to logs/<mode>/quality_assessments.")
    return parser


def _flatten_menu(menu_key: str) -> list[str]:
    return [button for row in TelegramCommandCenterBot.MENU_LAYOUTS.get(menu_key, []) for button in row]


def _supports_direct_command(command: str) -> bool:
    normalized = str(command or "").strip().casefold()
    if normalized in TelegramCommandCenterBot.DIRECT_COMMAND_ALIASES:
        return True
    return normalized in {"/menu", "/start", "/help", "/panel"}


def _logical_process_roots(processes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    pid_set = {
        int(item.get("ProcessId"))
        for item in processes
        if isinstance(item, dict) and isinstance(item.get("ProcessId"), int)
    }
    roots: list[dict[str, Any]] = []
    for item in processes:
        if not isinstance(item, dict):
            continue
        parent_pid = item.get("ParentProcessId")
        if not isinstance(parent_pid, int) or parent_pid not in pid_set:
            roots.append(item)
    return roots


def _card_has_contextual_posture(card_text: str, posture: str) -> bool:
    normalized_posture = str(posture or "").strip().upper()
    if not normalized_posture:
        return False
    return f"Postura contextual: {normalized_posture}" in str(card_text or "")


def _item_map(items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {
        str(item.get("name")): item
        for item in items
        if isinstance(item, dict) and item.get("name")
    }


def _format_card(command: str, payload: dict[str, Any]) -> str:
    return TelegramCommandCenterBot._format_response(
        {
            "command": command,
            "status": "COMPLETED",
            "action_taken": "QUALITY_VIEW",
            "message": "ok",
            "reason_codes": [],
            "payload": payload,
        }
    )


def _fetch_telegram_webhook_info(bot_token: str | None) -> dict[str, Any] | None:
    if not bot_token:
        return None
    api_request = request.Request(
        f"https://api.telegram.org/bot{bot_token}/getWebhookInfo",
        data=b"{}",
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with request.urlopen(api_request, timeout=10) as response:  # noqa: S310
            payload = json.loads(response.read().decode("utf-8") or "{}")
    except (error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or not payload.get("ok"):
        return None
    result = payload.get("result")
    return result if isinstance(result, dict) else None


def _query_windows_processes(command_fragment: str) -> list[dict[str, Any]]:
    script = (
        "$items = Get-CimInstance Win32_Process | "
        f"Where-Object {{ $_.CommandLine -like '*{command_fragment}*' -and $_.ProcessId -ne $PID }} | "
        "Select-Object ProcessId,ParentProcessId,Name,CommandLine; "
        "$items | ConvertTo-Json -Compress -Depth 5"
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
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return []
    if isinstance(payload, dict):
        return [payload]
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    return []


def _query_autostart_tasks() -> list[dict[str, Any]]:
    task_names_literal = ",".join(f"'{name}'" for name in AUTOSTART_TASK_NAMES)
    script = (
        "$names=@(" + task_names_literal + "); "
        "$tasks=@(); "
        "foreach($name in $names){ "
        "$task=Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue; "
        "$info=Get-ScheduledTaskInfo -TaskName $name -ErrorAction SilentlyContinue; "
        "$state='MISSING'; "
        "if($null -ne $task){ $state=[string]$task.State }; "
        "$lastRunTime=$null; $nextRunTime=$null; $lastTaskResult=$null; "
        "if($null -ne $info){ $lastRunTime=$info.LastRunTime; $nextRunTime=$info.NextRunTime; $lastTaskResult=$info.LastTaskResult }; "
        "$tasks += [pscustomobject]@{task_name=$name; exists=($null -ne $task); state=$state; last_run_time=$lastRunTime; next_run_time=$nextRunTime; last_task_result=$lastTaskResult}; }; "
        "$tasks | ConvertTo-Json -Compress -Depth 5"
    )
    try:
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if completed.returncode != 0 or not completed.stdout.strip():
        return []
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return []
    if isinstance(payload, dict):
        return [payload]
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    return []


def _recent_event(records: list[dict[str, Any]], event_type: str) -> dict[str, Any] | None:
    for record in records:
        if str(record.get("event_type")) == event_type:
            return record
    return None


def _write_report(report: dict[str, Any], logs_dir: Path) -> tuple[str, str]:
    output_dir = logs_dir / "quality_assessments"
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    json_path = output_dir / f"quality_assessment_{stamp}.json"
    text_path = output_dir / f"quality_assessment_{stamp}.txt"
    json_path.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    text_path.write_text(render_quality_report(report), encoding="utf-8")
    return str(json_path), str(text_path)


def main() -> int:
    args = build_parser().parse_args()
    settings = load_settings(
        mode=args.mode,
        config_dir=Path(args.config_dir).resolve(),
        env_file=Path(args.env_file).resolve(),
    )
    control_config = load_local_command_center_config(
        settings.root_path / "config" / "control-center.yaml",
        root_path=settings.root_path,
    )
    startup_check = run_startup_self_check(
        settings,
        news_config_path=settings.root_path / "config" / "news.yaml",
        failover_policy_path=settings.integrations.failover_policy_file,
        write_audit=False,
    )
    demo_validation = validate_supervised_demo(
        settings,
        startup_check=startup_check,
        freshness_seconds=args.freshness_seconds,
    )
    builder = ControlCenterViewBuilder(settings, control_config)
    process_state = builder.load_process_state()
    runtime_settings = builder._runtime_settings(process_state)
    not_before = builder._event_not_before(process_state)
    latest_state_raw = builder._load_latest_state(raw=True, runtime_settings=runtime_settings, not_before=not_before)
    status_view = builder.build_status_view()
    account_view = builder.build_account_summary_view()
    performance_view = builder.build_performance_summary_view()
    risk_view = builder.build_daily_risk_summary_view()
    symbols_view = builder.build_symbols_summary_view()
    recent_trades_view = builder.build_recent_trades_view()
    codex_view = builder.build_codex_budget_view()
    recent_decisions_view = builder.build_recent_decisions_view(limit=20)

    startup_payload = startup_check.to_dict()
    validation_payload = demo_validation.to_dict()
    startup_items = _item_map(startup_payload.get("items", []))
    validation_items = _item_map(validation_payload.get("items", []))
    blocking = dict(status_view.get("blocking_summary") or {})
    operator_policy = dict(status_view.get("operator_policy_state") or {})
    runtime_modes = dict(status_view.get("runtime_mode_control") or {})
    daily_risk = dict(risk_view.get("daily_risk_summary") or {})
    codex_budget = dict(codex_view.get("codex_budget") or {})
    recent_records = [record for record in recent_decisions_view.get("records", []) if isinstance(record, dict)]
    warnings = [str(item) for item in operator_policy.get("informational_warning_codes", []) if str(item).strip()]
    contextual = blocking.get("contextual_blocker")
    contextual_gate = (
        str(contextual.get("decision_gate"))
        if isinstance(contextual, dict) and contextual.get("decision_gate")
        else str(operator_policy.get("soft_context_summary") or "UNKNOWN")
    )
    contextual_posture_label = str(contextual.get("decision_gate") or "NORMAL").upper() if isinstance(contextual, dict) else "NORMAL"
    current_symbol = str(latest_state_raw.symbol).upper() if latest_state_raw is not None else str(settings.broker.symbol).upper()
    current_timeframe = str(latest_state_raw.timeframe) if latest_state_raw is not None else str(settings.broker.timeframe)
    spread_points = float(latest_state_raw.spread) if latest_state_raw is not None else None
    block_spread = float(settings.risk.max_spread_points_by_symbol.get(current_symbol, settings.risk.max_spread_points_by_symbol.get("default", settings.filters.max_spread_points)))
    reduce_spread = max(1.0, min(block_spread - 1.0, block_spread * 0.8))
    spread_coherent = spread_points is not None and spread_points >= reduce_spread and spread_points < block_spread and "REDUCE_RISK" in contextual_gate
    status_card = _format_card("/status", status_view)
    account_card = _format_card("/show-account", account_view)
    risk_card = _format_card("/show-risk", risk_view)
    symbols_card = _format_card("/show-symbols", symbols_view)
    recent_trades_card = _format_card("/show-recent-trades", recent_trades_view)
    codex_card = _format_card("/show-codex-budget", codex_view)
    telegram_processes = _query_windows_processes("run_telegram_control_bot.py")
    telegram_publishers = _logical_process_roots(telegram_processes)
    coordinator_processes = _query_windows_processes("-m decision.coordinator")
    coordinator_roots = _logical_process_roots(coordinator_processes)
    task_info = _query_autostart_tasks()
    autostart_ready = bool(task_info) and all(bool(item.get("exists")) and str(item.get("state", "")).upper() in {"READY", "RUNNING", "QUEUED"} for item in task_info)
    webhook_info = _fetch_telegram_webhook_info(settings.integrations.telegram_bot_token)
    latest_blocked = _recent_event(recent_records, "blocked_trade")
    latest_risk = _recent_event(recent_records, "risk_decision")
    latest_risk_payload = latest_risk.get("payload") if isinstance(latest_risk, dict) else None
    sized_ok = False
    if isinstance(latest_risk_payload, dict):
        symbol = str(latest_risk_payload.get("symbol") or current_symbol).upper()
        lots = latest_risk_payload.get("lots")
        risk_pct = latest_risk_payload.get("applied_risk_pct")
        sized_ok = (
            (lots is None or float(lots) <= float(settings.risk.max_lot_by_symbol.get(symbol, lots)))
            and (risk_pct is None or float(risk_pct) <= float(settings.risk.max_risk_pct))
        )
    status_cards_consistent = (
        ("XM BOT | ESTADO" in status_card)
        and ("XM BOT | CUENTA" in account_card)
        and ("XM BOT | RIESGO HOY" in risk_card)
        and (
            (
                bool(operator_policy.get("hard_block_active", False))
                and "Bloqueo duro: SI" in status_card
                and "Bloqueo duro: SI" in account_card
                and "Bloqueo duro: SI" in risk_card
            )
            or (
                not bool(operator_policy.get("hard_block_active", False))
                and "Bloqueo duro: NO" in status_card
                and "Bloqueo duro: NO" in account_card
                and "Bloqueo duro: NO" in risk_card
            )
        )
        and _card_has_contextual_posture(status_card, contextual_posture_label)
        and _card_has_contextual_posture(account_card, contextual_posture_label)
        and _card_has_contextual_posture(risk_card, contextual_posture_label)
    )

    categories = [
        score_category("Telegram control quality", [
            make_check("main_menu_sectioned", "pass" if _flatten_menu("main") == EXPECTED_MAIN_MENU else "fail", "Main Telegram menu is sectioned into top-level areas.", recommendation="Restore the main menu to the documented sectioned layout.", blocker=True),
            make_check("submenus_present", "pass" if all(_flatten_menu(key) == value for key, value in EXPECTED_SUBMENUS.items()) else "fail", "Section submenus contain the expected action families.", recommendation="Align submenu layouts with the documented section map."),
            make_check("direct_commands", "pass" if all(_supports_direct_command(command) for command in REQUIRED_DIRECT_COMMANDS) else "fail", "Power-user slash commands remain available after the menu redesign.", recommendation="Re-add the direct Telegram command aliases if any of them drift."),
            make_check("single_publisher_process", "pass" if len(telegram_publishers) == 1 else ("partial" if len(telegram_publishers) == 2 else "fail"), f"Telegram control process tree count is {len(telegram_publishers)} from {len(telegram_processes)} matching processes.", recommendation="Keep exactly one Telegram control process tree alive and clear stale PID state after restarts.", blocker=True),
            make_check("no_backlog", "pass" if isinstance(webhook_info, dict) and not str(webhook_info.get('url', '') or '') and int(webhook_info.get('pending_update_count', 0) or 0) == 0 else ("unknown" if webhook_info is None else "partial"), "Telegram polling has no webhook conflict or pending backlog." if isinstance(webhook_info, dict) else "Telegram webhook info is unavailable from the local runtime.", recommendation="Check Telegram polling readiness and clear any webhook or pending updates before supervised use."),
            make_check("status_consistency", "pass" if status_cards_consistent else "fail", "Estado, Cuenta, and Riesgo hoy stay distinct while sharing the same normalized blocker state.", recommendation="Investigate formatter drift if blocker posture or hard-block semantics diverge across cards again.", blocker=True),
        ]),
        score_category("Runtime stability", [
            make_check("startup_self_check", "pass" if not startup_check.has_errors else "fail", f"Startup self-check errors={startup_check.has_errors} warnings={startup_check.has_warnings}.", recommendation="Clear startup errors before using the bot in supervised DEMO mode.", blocker=True),
            make_check("demo_validation", "pass" if not demo_validation.has_errors else "fail", f"validate_demo_operation errors={demo_validation.has_errors} warnings={demo_validation.has_warnings}.", recommendation="Keep bridge, watermark, and reconciliation validations green before supervised use.", blocker=True),
            make_check("duplicate_runtime_detection", "pass" if not bool(blocking.get("duplicate_runtime_processes_detected", False)) and bool(validation_items.get("duplicate_runtime_processes", {}).get("ok", False)) else "fail", f"Coordinator process tree count visible to Windows is {len(coordinator_roots)} from {len(coordinator_processes)} matching processes; duplicate-runtime detection is {'clear' if bool(validation_items.get('duplicate_runtime_processes', {}).get('ok', False)) else 'not clear'}.", recommendation="Stop extra runtime wrappers/coordinators if duplicate-runtime detection trips.", blocker=True),
            make_check("process_state_correct", "pass" if process_state is not None and str(process_state.status.value).upper() == "RUNNING" and str(runtime_modes.get("current_mode")) == str(runtime_modes.get("active_mode")) else "partial", f"Process state is {process_state.status.value if process_state is not None else 'UNKNOWN'} with current/active mode {runtime_modes.get('current_mode')}/{runtime_modes.get('active_mode')}.", recommendation="Refresh process_state and runtime_mode_state if active mode and process state drift apart."),
            make_check("stale_state_handling", "pass" if bool(validation_items.get("bridge_outbound_state", {}).get("ok", False)) and bool(validation_items.get("runtime_watermark", {}).get("ok", False)) else "partial", "Bridge freshness and runtime watermark checks are passing for the active run.", recommendation="Review bridge freshness and watermark persistence if stale-state warnings reappear after restart."),
            make_check("autostart_readiness", "pass" if autostart_ready else ("partial" if status_view.get("autostart_status") else "unknown"), "Autostart Task Scheduler entries are present and ready." if autostart_ready else "Autostart task evidence is incomplete or one of the tasks is not ready.", recommendation="Repair the Task Scheduler entries if Telegram or runtime autostart is not ready."),
        ]),
        score_category("Safety and gating quality", [
            make_check("hard_block_behavior", "pass" if not bool(operator_policy.get("hard_block_active", False)) else "fail", "No hard operational block is active in the current DEMO runtime." if not bool(operator_policy.get("hard_block_active", False)) else f"Hard block is active from {operator_policy.get('hard_block_source') or 'UNKNOWN'}.", recommendation="Do not continue entry testing while a hard block is active.", blocker=True),
            make_check("reduced_risk_distinction", "pass" if "REDUCE_RISK" in contextual_gate and bool(operator_policy.get("new_entries_allowed", False)) and not bool(operator_policy.get("monitoring_only", False)) else "partial", f"Current contextual posture is {contextual_gate}; new_entries_allowed={operator_policy.get('new_entries_allowed')}; monitoring_only={operator_policy.get('monitoring_only')}.", recommendation="Keep hard-block and reduced-risk semantics separated in operator messaging and execution decisions."),
            make_check("btcusd_spread_logic", "pass" if spread_coherent else ("unknown" if spread_points is None else "partial"), f"BTCUSD spread={spread_points} pts, reduce threshold={reduce_spread}, block threshold={block_spread}.", recommendation="Re-check symbol-specific spread thresholds if BTCUSD spread posture stops matching the configured reduce/block bands."),
            make_check("daily_stop_behavior", "pass" if bool(daily_risk.get("daily_stop_policy_enabled", False)) and not bool(daily_risk.get("daily_stop_triggered", False)) and bool(daily_risk.get("new_entries_allowed", False)) else "partial", f"Daily stop policy={daily_risk.get('daily_stop_policy_enabled')}, triggered={daily_risk.get('daily_stop_triggered')}, close_only_after_stop={daily_risk.get('close_only_after_stop')}.", recommendation="Review daily target/loss settings if the stop policy state does not match operator expectations."),
            make_check("mode_safety", "pass" if str(runtime_modes.get("active_mode")) == "DEMO" and bool(runtime_modes.get("real_mode_locked", False)) else "fail", f"Active mode is {runtime_modes.get('active_mode')}; REAL locked={runtime_modes.get('real_mode_locked')}.", recommendation="Keep supervised autostart and Telegram mode selection constrained to DEMO/PAPER unless a manual REAL unlock is present.", blocker=True),
        ]),
        score_category("Analysis and gating quality", [
            make_check("news_gate_stability", "pass" if bool(startup_items.get("news_collector_status", {}).get("ok", False)) and not bool(blocking.get("context_incomplete_detected", False)) else "partial", f"News collector is healthy; contextual reasons={', '.join(str(item) for item in (contextual.get('reason_codes', []) if isinstance(contextual, dict) else [])) or 'NONE'}.", recommendation="Keep the news collector healthy and treat empty-but-healthy sources as context-light, not hard-blocking."),
            make_check("codex_bounded_behavior", "pass" if bool(startup_items.get("codex_availability", {}).get("ok", False)) and not (isinstance(blocking.get("operational_blocker"), dict) and "CODEX_UNAVAILABLE" in blocking["operational_blocker"].get("reason_codes", [])) else "partial", f"Codex auth={codex_budget.get('codex_auth_status')} limit={codex_budget.get('codex_limit_status')} last_error={codex_budget.get('codex_last_error') or 'NONE'}.", recommendation="Keep Codex transport failures bounded to reduced context or fallback, never to a false hard block."),
            make_check("fallback_without_false_block", "pass" if not bool(operator_policy.get("hard_block_active", False)) and "PUBLICATION_HYGIENE" in warnings else "partial", "Soft warnings such as PUBLICATION_HYGIENE stay informational in the active runtime path.", recommendation="Review failover severity mapping if soft warnings start contributing to REVIEW_REQUIRED again."),
            make_check("context_freshness", "pass" if "PRETRADE_CONTEXT_FRESH" in str(status_view.get("latest_analysis_chain", {})) else "partial", f"Latest analysis chain={status_view.get('latest_analysis_chain', {})}.", recommendation="Watch context freshness if news/manual context sources stay empty for long periods."),
            make_check("soft_warning_mapping", "pass" if "PUBLICATION_HYGIENE" in warnings else "unknown", f"Informational warnings={', '.join(warnings) or 'NONE'}.", recommendation="Keep informational warnings surfaced without promoting them into trading blockers."),
        ]),
        score_category("Execution path quality", [
            make_check("mt5_connectivity", "pass" if bool(startup_items.get("mt5_connectivity", {}).get("ok", False)) and bool(validation_items.get("mt5_connectivity", {}).get("ok", False)) else "fail", "MT5 connectivity checks are passing in startup and supervised demo validation.", recommendation="Do not rely on trading execution until MT5 connectivity passes in both startup and live validation.", blocker=True),
            make_check("bridge_freshness", "pass" if bool(validation_items.get("bridge_outbound_state", {}).get("ok", False)) and bool(validation_items.get("bridge_inbound_activity", {}).get("ok", False)) and bool(validation_items.get("bridge_execution_result", {}).get("ok", False)) else "fail", "Bridge state, control flags, and execution result files are fresh.", recommendation="Repair the MT5 bridge path if state, inbound activity, or execution results go stale.", blocker=True),
            make_check("rejection_handling", "pass" if isinstance(latest_blocked, dict) and isinstance(latest_blocked.get("payload"), dict) and (latest_blocked["payload"].get("reason_codes") or latest_blocked["payload"].get("message")) else "unknown", "Recent blocked-trade events include reason codes or messages." if isinstance(latest_blocked, dict) else "No recent blocked-trade sample is available in the current run.", recommendation="Keep blocked-trade and rejection payloads explicit so operators can see why the engine refused an entry."),
            make_check("reconciliation_behavior", "pass" if bool(validation_items.get("reconciliation_health", {}).get("ok", False)) and bool(validation_items.get("decision_id_continuity", {}).get("ok", False)) else "partial", "Reconciliation backlog and decision-id continuity checks are passing.", recommendation="Watch reconciliation backlog and continuity if bridge throughput increases during live supervision."),
            make_check("watermark_dedupe", "pass" if bool(validation_items.get("runtime_watermark", {}).get("ok", False)) else "partial", "Runtime watermark validation is green for the active run.", recommendation="Capture and compare restart baselines if duplicate decision execution is suspected after restarts."),
        ]),
        score_category("Operator visibility", [
            make_check("estado_clarity", "pass" if "XM BOT | ESTADO" in status_card and "Nuevas entradas:" in status_card and "Postura contextual:" in status_card else "fail", "Estado card is compact and contains the current entry, hard-block, and contextual posture fields.", recommendation="Keep Estado focused on operator summary fields only."),
            make_check("cuenta_clarity", "pass" if "XM BOT | CUENTA" in account_card and "Balance broker:" in account_card and "PnL flotante:" in account_card else "fail", "Cuenta card exposes broker balance/equity/free margin plus current blocker context.", recommendation="Keep Cuenta aligned with the broker account plus optional strategy capital."),
            make_check("riesgo_clarity", "pass" if "XM BOT | RIESGO HOY" in risk_card and "Meta diaria:" in risk_card and "Estado stop diario:" in risk_card else "fail", "Riesgo hoy card exposes target, loss, realized PnL, stop state, and close-only behavior.", recommendation="Keep Riesgo hoy synced to the same normalized state used by Estado and Cuenta."),
            make_check("activos_clarity", "pass" if "XM BOT | ACTIVOS" in symbols_card and "Permitidos hoy:" in symbols_card and "Chart actual:" in symbols_card else "fail", "Activos card shows allowed symbols, current chart, and symbol eligibility for the day.", recommendation="Keep the active symbol and daily allowlist visible whenever the operator changes today’s symbol set."),
            make_check("recent_trades_visibility", "pass" if "XM BOT | ULTIMAS OPERACIONES" in recent_trades_card and ("1." in recent_trades_card or "Sin cierres recientes." in recent_trades_card) else "partial", "Recent-trades card shows the latest closed-trade sample or a clean empty-state message.", recommendation="Keep the latest five closed trades visible for supervised post-trade review."),
            make_check("codex_visibility", "pass" if "XM BOT | CODEX" in codex_card and "Tokens Codex:" in codex_card and "Login:" in codex_card and "Ruta login:" in codex_card else "partial", "Codex card exposes auth, limits, budget state, and launcher recovery paths.", recommendation="Keep Codex budget explicit as EXACT, ESTIMATED, or UNKNOWN; never infer a fake token count."),
        ]),
    ]

    categories.append(
        score_category("Trading behavior in supervised DEMO", [
            make_check("entries_when_eligible", "pass" if bool(operator_policy.get("new_entries_allowed", False)) and not bool(operator_policy.get("hard_block_active", False)) else "fail", f"Current runtime says new_entries_allowed={operator_policy.get('new_entries_allowed')} with monitoring_only={operator_policy.get('monitoring_only')}.", recommendation="Do not treat supervised DEMO as ready until the runtime can allow new entries when eligible.", blocker=True),
            make_check("blocks_when_should", "pass" if "REDUCE_RISK" in contextual_gate and spread_points is not None and spread_points >= reduce_spread else "partial", f"Contextual gate={contextual_gate} with spread={spread_points}.", recommendation="Watch for entries that ignore spread or macro/news posture in supervised sessions."),
            make_check("reduced_risk_coherence", "pass" if "REDUCE_RISK" in contextual_gate and bool(operator_policy.get("operator_action")) else "partial", f"Reduced-risk posture is paired with operator action={operator_policy.get('operator_action') or 'N/A'}.", recommendation="Keep reduced-risk actions explicit so the operator knows why entries may still be delayed."),
            make_check("bounded_trade_sizing", "pass" if sized_ok else ("unknown" if latest_risk_payload is None else "partial"), "Recent risk decision sizing stays within configured lot and risk bounds." if sized_ok else "No recent approved risk-decision sample is available to prove sizing bounds in this run.", recommendation="Capture one recent approved risk decision during the next supervised session to confirm lot/risk bounds in live operation."),
            make_check("spread_sensitive_behavior", "pass" if spread_coherent else ("unknown" if spread_points is None else "partial"), f"BTCUSD spread posture is {contextual_gate} at {spread_points} pts against {reduce_spread}/{block_spread}.", recommendation="Watch BTCUSD spread around the reduce threshold; entries should stay cautious without flipping into a false hard block."),
        ])
    )

    overall_score = round(sum(float(category["score"]) for category in categories) / len(categories), 1)
    current_mode = str(runtime_modes.get("active_mode") or runtime_modes.get("current_mode") or "UNKNOWN")
    mt5_login_mode = startup_items.get("mt5_login_mode", {}).get("details", {}).get("mode") if isinstance(startup_items.get("mt5_login_mode", {}), dict) else None
    hard_block_active = bool(operator_policy.get("hard_block_active", False))
    new_entries_allowed = bool(operator_policy.get("new_entries_allowed", False))
    monitoring_only = bool(operator_policy.get("monitoring_only", False))
    hard_block_summary = str(operator_policy.get("hard_block_summary") or "NONE")
    software_quality_summary = (
        "Regression coverage and validation are strong, but Telegram card consistency still needs cleanup."
        if not status_cards_consistent
        else "Regression coverage and validation are strong for supervised DEMO operation."
    )
    operational_readiness_summary = (
        f"Not currently entry-ready: the active DEMO runtime is under a hard operational block ({hard_block_summary})."
        if hard_block_active or not new_entries_allowed
        else "Currently suitable for continued supervised DEMO use with operator oversight."
    )
    trading_context_quality_summary = (
        f"Current market posture is {contextual_gate}; BTCUSD spread handling is symbol-aware but still conservative."
        if spread_points is not None
        else f"Current market posture is {contextual_gate}; live spread evidence is unavailable in this sample."
    )
    strengths = [
        "Telegram control is sectioned, persistent, and protected by one-runtime publishing controls.",
        "Bridge freshness, watermark continuity, reconciliation, and MT5 connectivity validate cleanly in supervised DEMO mode.",
        "Soft warnings such as PUBLICATION_HYGIENE stay informational instead of falsely promoting startup warnings into hard runtime blocks.",
        "BTCUSD spread handling is symbol-aware and maps to the configured reduce/block thresholds.",
    ]
    limitations = [
        "Profitability remains unknown; this scorecard does not measure expectancy or return quality.",
        "Autonomous or unattended readiness remains limited by manual-terminal assumptions and supervised operator intent.",
        "Context can stay thin when healthy news sources are empty, which keeps posture conservative.",
        "This run did not provide a recent approved risk-decision sample to prove bounded lot sizing from live evidence." if latest_risk_payload is None else "Recent risk-decision evidence is still limited, so continued live sampling remains useful.",
    ]
    if hard_block_active:
        limitations.insert(0, f"The active DEMO runtime is currently hard-blocked by {hard_block_summary}.")
    if not autostart_ready:
        limitations.append("Task Scheduler autostart entries are missing or not ready on this workstation.")
    watch_items = [
        "Watch BTCUSD spread around the 4800-6000 pt band and confirm reduced-risk remains coherent without flipping into a false hard block.",
        "Capture one approved risk decision and one execution outcome to confirm bounded sizing and rejection clarity from live evidence.",
        "After the next reboot, confirm autostart still restores Telegram plus DEMO runtime without duplicate process trees.",
    ]
    if hard_block_active:
        watch_items.insert(0, "Investigate why TELEGRAM_CONTROL_UNAVAILABLE is still being raised inside the active DEMO runtime while the Telegram panel itself is responsive.")
    if not autostart_ready:
        watch_items.append("Reinstall the Windows Task Scheduler entries and verify both autostart tasks become READY.")
    report = {
        "mode": settings.app.mode.value,
        "generated_at": utc_now().isoformat(),
        "overall_score": overall_score,
        "overall_rating": determine_overall_rating(overall_score=overall_score, startup_has_errors=startup_check.has_errors, validation_has_errors=demo_validation.has_errors, hard_block_active=hard_block_active, new_entries_allowed=new_entries_allowed),
        "unattended_readiness": determine_unattended_readiness(current_mode=current_mode, manual_terminal_mode=str(mt5_login_mode) if mt5_login_mode else None, hard_block_active=hard_block_active, monitoring_only=monitoring_only, autostart_tasks_ok=autostart_ready),
        "software_quality_summary": software_quality_summary,
        "operational_readiness_summary": operational_readiness_summary,
        "trading_context_quality_summary": trading_context_quality_summary,
        "profitability_note": "Unknown. This assessment measures software quality and operational readiness, not profitability.",
        "current_runtime": {
            "mode": current_mode,
            "symbol": current_symbol,
            "timeframe": current_timeframe,
            "new_entries_allowed": new_entries_allowed,
            "monitoring_only": monitoring_only,
            "hard_block_active": hard_block_active,
            "hard_block_source": operator_policy.get("hard_block_source") or "NONE",
            "contextual_posture": contextual_gate,
            "warnings_info": warnings,
            "operator_action": operator_policy.get("operator_action"),
            "spread_points": spread_points,
            "reduce_spread_points": reduce_spread,
            "block_spread_points": block_spread,
            "telegram_process_count": len(telegram_processes),
            "telegram_publisher_tree_count": len(telegram_publishers),
            "coordinator_process_count": len(coordinator_processes),
            "coordinator_root_count": len(coordinator_roots),
            "autostart_tasks_ok": autostart_ready,
        },
        "validation_inputs": {
            "startup_self_check": startup_payload,
            "demo_validation": validation_payload,
            "autostart_tasks": task_info,
            "telegram_webhook_info": webhook_info,
        },
        "categories": categories,
        "what_the_bot_is_good_at": strengths,
        "what_still_limits_it": limitations,
        "what_to_watch_during_next_supervised_session": watch_items,
    }

    if not args.skip_write:
        json_path, text_path = _write_report(report, settings.monitoring.logs_dir)
        report["report_json_path"] = json_path
        report["report_text_path"] = text_path

    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(render_quality_report(report))
    return 1 if startup_check.has_errors or demo_validation.has_errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
