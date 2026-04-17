"""Run the Telegram button panel for the local command center."""

from __future__ import annotations

import argparse
import atexit
import os
from pathlib import Path

from control.local_command_center import LocalCommandCenter
from control.local_runtime import load_local_command_center_config
from integrations.telegram_command_center import TelegramCommandCenterBot, TelegramControlConfig
from logger.setup import configure_logging
from monitoring.telegram_notifier import process_is_alive
from settings.loader import load_settings


def _write_pid_file(pid_path: Path) -> None:
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    if pid_path.exists():
        try:
            recorded = pid_path.read_text(encoding="utf-8").strip()
            existing_pid = int(recorded) if recorded else None
        except (OSError, ValueError):
            existing_pid = None
        if existing_pid and existing_pid != os.getpid() and process_is_alive(existing_pid):
            raise RuntimeError(
                "Telegram control bot already running "
                f"(pid={existing_pid}). Stop the existing process before starting another one."
            )
    pid_path.write_text(str(os.getpid()), encoding="utf-8")


def _remove_pid_file(pid_path: Path) -> None:
    try:
        if pid_path.exists():
            recorded = pid_path.read_text(encoding="utf-8").strip()
            if recorded == str(os.getpid()):
                pid_path.unlink()
    except OSError:
        return


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the Telegram control panel for the XM MT5 bot.")
    parser.add_argument("--mode", default="live")
    parser.add_argument("--config-dir", default="config")
    parser.add_argument("--env-file", default=None)
    parser.add_argument("--force-main-menu", action="store_true")
    parser.add_argument("--chat-id", default=None)
    parser.add_argument("--menu-text", default=None)
    args = parser.parse_args()

    settings = load_settings(mode=args.mode, config_dir=args.config_dir, env_file=args.env_file)
    logger = configure_logging(settings.monitoring)
    control_logs_dir = settings.root_path / "logs" / "control_center"
    pid_path = control_logs_dir / "telegram_control_bot.pid"
    _write_pid_file(pid_path)
    atexit.register(_remove_pid_file, pid_path)
    control_config = load_local_command_center_config(
        settings.root_path / "config" / "control-center.yaml",
        root_path=settings.root_path,
    )
    telegram_config = TelegramControlConfig.from_env(
        control_auth_required=control_config.auth_required,
        panel_refresh_cooldown_seconds=settings.integrations.telegram_panel_refresh_cooldown_seconds,
    )
    if not telegram_config.enabled:
        logger.warning("Telegram control panel is disabled by TELEGRAM_CONTROL_ENABLED=false.")
        return 0

    center = LocalCommandCenter(settings, control_config)
    bot = TelegramCommandCenterBot(telegram_config, center, logger=logger)
    try:
        if args.force_main_menu:
            target_chat_id = str(args.chat_id or (telegram_config.operator_chat_ids[0] if telegram_config.operator_chat_ids else "")).strip()
            if not target_chat_id:
                raise RuntimeError("No operator chat is configured for Telegram main-menu recovery.")
            bot.ensure_polling_ready()
            bot.force_main_menu(target_chat_id, text=args.menu_text)
            logger.info("telegram force main menu completed chat_id=%s", target_chat_id)
            return 0
        bot.run_forever()
    finally:
        center.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
