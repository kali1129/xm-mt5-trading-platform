"""YAML and environment-backed settings loader."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

from common.enums import RuntimeMode
from monitoring.audit_logger import AuditLogger
from settings.models import (
    AppSection,
    AppSettings,
    BrokerSettings,
    ExecutionSettings,
    FilterSettings,
    IntegrationSettings,
    MonitoringSettings,
    NewsSettings,
    OpportunitySettings,
    RiskSettings,
    StrategySettings,
)


def _read_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _path_from_value(root_path: Path, raw_value: str) -> Path:
    candidate = Path(raw_value)
    if candidate.is_absolute():
        return candidate
    return root_path / candidate


def _path_from_env_or_value(
    *,
    root_path: Path,
    raw_value: str,
    env_name: str | None = None,
) -> Path:
    if env_name:
        env_value = os.getenv(env_name)
        if env_value:
            return _path_from_value(root_path, env_value)
    return _path_from_value(root_path, raw_value)


def _mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    return {}


def _int_mapping(value: Any, default: dict[str, int]) -> dict[str, int]:
    data = _mapping(value)
    if not data:
        return dict(default)
    return {str(key): int(raw) for key, raw in data.items()}


def _float_mapping(value: Any, default: dict[str, float]) -> dict[str, float]:
    data = _mapping(value)
    if not data:
        return dict(default)
    return {str(key): float(raw) for key, raw in data.items()}


def _optional_float(value: Any) -> float | None:
    if value in {None, ""}:
        return None
    return float(value)


def _string_list_mapping(value: Any, default: dict[str, list[str]]) -> dict[str, list[str]]:
    data = _mapping(value)
    if not data:
        return {key: list(values) for key, values in default.items()}
    result: dict[str, list[str]] = {}
    for key, raw in data.items():
        if isinstance(raw, list):
            result[str(key)] = [str(item) for item in raw]
        else:
            result[str(key)] = [str(raw)]
    return result


def load_settings(
    mode: str | None = None,
    config_dir: str | Path = "config",
    env_file: str | Path | None = None,
) -> AppSettings:
    """Load settings from YAML and optional environment overrides."""

    config_path = Path(config_dir).resolve()
    root_path = config_path.parent
    dotenv_path = Path(env_file).resolve() if env_file is not None else root_path / ".env"
    if dotenv_path.exists():
        load_dotenv(dotenv_path)

    base_data = _read_yaml(config_path / "base.yaml")
    requested_mode = mode or str(base_data.get("app", {}).get("mode", RuntimeMode.DEMO.value))
    override_path = config_path / f"{requested_mode}.yaml"
    override_data = _read_yaml(override_path) if override_path.exists() else {}
    raw = _deep_merge(base_data, override_data)

    runtime_mode = RuntimeMode(str(raw["app"]["mode"]))
    broker_raw = raw["broker"]
    monitoring_raw = raw["monitoring"]
    integrations_raw = raw["integrations"]
    execution_raw = raw["execution"]
    strategy_raw = raw["strategy"]
    opportunity_raw = _mapping(raw.get("opportunity"))

    settings = AppSettings(
        root_path=root_path,
        app=AppSection(
            name=str(raw["app"]["name"]),
            mode=runtime_mode,
            timezone=str(raw["app"]["timezone"]),
            demo_seed=int(raw["app"]["demo_seed"]),
            loop_interval_seconds=int(raw["app"]["loop_interval_seconds"]),
        ),
        broker=BrokerSettings(
            kind=str(broker_raw["kind"]),
            symbol=str(broker_raw["symbol"]),
            timeframe=str(broker_raw["timeframe"]),
            magic_number=int(broker_raw["magic_number"]),
            max_deviation_points=int(broker_raw["max_deviation_points"]),
            mt5_path=os.getenv(str(broker_raw["mt5_path_env"])),
            login=os.getenv(str(broker_raw["login_env"])),
            password=os.getenv(str(broker_raw["password_env"])),
            server=os.getenv(str(broker_raw["server_env"])),
        ),
        strategy=StrategySettings(
            name=str(strategy_raw["name"]),
            fast_period=int(strategy_raw["fast_period"]),
            slow_period=int(strategy_raw["slow_period"]),
            min_signal_strength=float(strategy_raw["min_signal_strength"]),
            allow_short=bool(strategy_raw["allow_short"]),
            params=_mapping(strategy_raw.get("params")),
        ),
        filters=FilterSettings(
            max_spread_points=int(raw["filters"]["max_spread_points"]),
            allowed_weekdays=[int(value) for value in raw["filters"]["allowed_weekdays"]],
            start_hour_utc=int(raw["filters"]["start_hour_utc"]),
            end_hour_utc=int(raw["filters"]["end_hour_utc"]),
        ),
        risk=RiskSettings(
            max_risk_per_trade_pct=float(raw["risk"]["max_risk_per_trade_pct"]),
            max_daily_loss_pct=float(raw["risk"]["max_daily_loss_pct"]),
            max_drawdown_pct=float(raw["risk"].get("max_drawdown_pct", 0.08)),
            default_daily_profit_target_usd=float(raw["risk"].get("default_daily_profit_target_usd", 25.0)),
            default_daily_loss_limit_usd=float(raw["risk"].get("default_daily_loss_limit_usd", 25.0)),
            strategy_capital_usd=_optional_float(raw["risk"].get("strategy_capital_usd")),
            allowed_symbols=[
                str(item).upper()
                for item in raw["risk"].get("allowed_symbols", [str(broker_raw["symbol"]).upper()])
            ],
            max_open_positions=int(raw["risk"]["max_open_positions"]),
            stop_loss_pct=float(raw["risk"]["stop_loss_pct"]),
            default_stop_loss_atr_multiple=float(raw["risk"].get("default_stop_loss_atr_multiple", 1.5)),
            reward_to_risk=float(raw["risk"]["reward_to_risk"]),
            max_position_units=int(raw["risk"]["max_position_units"]),
            min_position_units=int(raw["risk"]["min_position_units"]),
            cooldown_after_loss_minutes=int(raw["risk"].get("cooldown_after_loss_minutes", 0)),
            max_consecutive_losses=int(raw["risk"].get("max_consecutive_losses", 0)),
            reduced_risk_mode=bool(raw["risk"].get("reduced_risk_mode", False)),
            reduced_risk_factor=float(raw["risk"].get("reduced_risk_factor", 0.5)),
            kill_switch_enabled=bool(raw["risk"].get("kill_switch_enabled", False)),
            kill_switch_file=root_path / str(raw["risk"].get("kill_switch_file", "data/kill_switch.flag")),
            daily_pnl_state_file=root_path / str(raw["risk"].get("daily_pnl_state_file", "data/daily_pnl_state.json")),
            daily_stop_close_only_mode=bool(raw["risk"].get("daily_stop_close_only_mode", True)),
            max_symbol_exposure_units=_int_mapping(
                raw["risk"].get("max_symbol_exposure_units"),
                {"default": int(raw["risk"]["max_position_units"])},
            ),
            max_spread_points_by_symbol=_float_mapping(
                raw["risk"].get("max_spread_points_by_symbol"),
                {"default": float(raw["filters"]["max_spread_points"])},
            ),
            allowed_sessions_by_symbol=_string_list_mapping(
                raw["risk"].get("allowed_sessions_by_symbol"),
                {"default": ["LONDON", "NEW_YORK"]},
            ),
            contract_size_by_symbol=_int_mapping(
                raw["risk"].get("contract_size_by_symbol"),
                {"default": 100000},
            ),
            min_lot_by_symbol=_float_mapping(
                raw["risk"].get("min_lot_by_symbol"),
                {"default": 0.01},
            ),
            max_lot_by_symbol=_float_mapping(
                raw["risk"].get("max_lot_by_symbol"),
                {"default": 1.0},
            ),
            lot_step_by_symbol=_float_mapping(
                raw["risk"].get("lot_step_by_symbol"),
                {"default": 0.01},
            ),
            min_stop_distance_price_by_symbol=_float_mapping(
                raw["risk"].get("min_stop_distance_price_by_symbol"),
                {"default": 0.0005},
            ),
            max_stop_distance_price_by_symbol=_float_mapping(
                raw["risk"].get("max_stop_distance_price_by_symbol"),
                {"default": 0.01},
            ),
            min_signal_conviction=float(raw["risk"].get("min_signal_conviction", 0.10)),
        ),
        news=NewsSettings(
            enabled=bool(raw["news"]["enabled"]),
            stale_after_seconds=int(raw["news"]["stale_after_seconds"]),
            block_high_impact_minutes_before=int(raw["news"]["block_high_impact_minutes_before"]),
            block_high_impact_minutes_after=int(raw["news"]["block_high_impact_minutes_after"]),
            reduce_medium_impact=bool(raw["news"]["reduce_medium_impact"]),
        ),
        execution=ExecutionSettings(
            dry_run=bool(execution_raw["dry_run"]),
            comment_prefix=str(execution_raw["comment_prefix"]),
            bridge_inbound_dir=_path_from_env_or_value(
                root_path=root_path,
                raw_value=str(execution_raw["bridge_inbound_dir"]),
                env_name=str(execution_raw.get("bridge_inbound_dir_env", "")).strip() or None,
            ),
            bridge_outbound_dir=_path_from_env_or_value(
                root_path=root_path,
                raw_value=str(execution_raw["bridge_outbound_dir"]),
                env_name=str(execution_raw.get("bridge_outbound_dir_env", "")).strip() or None,
            ),
        ),
        monitoring=MonitoringSettings(
            log_level=os.getenv(str(monitoring_raw["log_level_env"]), "INFO"),
            audit_db_path=root_path
            / os.getenv(str(monitoring_raw["audit_db_path_env"]), "data/xm_bot.sqlite3"),
            logs_dir=root_path / str(monitoring_raw["logs_dir"]),
        ),
        integrations=IntegrationSettings(
            codex_maintenance_enabled=_env_bool(
                str(integrations_raw["codex_maintenance_enabled_env"]),
                True,
            ),
            codex_model_name=(
                os.getenv(str(integrations_raw.get("codex_model_name_env", "CODEX_MODEL_NAME")))
                or None
            ),
            local_control_enabled=_env_bool(
                str(integrations_raw.get("local_control_enabled_env", "LOCAL_CONTROL_ENABLED")),
                True,
            ),
            failover_policy_file=root_path
            / str(integrations_raw.get("failover_policy_file", "config/failover.yaml")),
            telegram_enabled=_env_bool(
                str(integrations_raw.get("telegram_enabled_env", "TELEGRAM_NOTIFICATIONS_ENABLED")),
                False,
            ),
            telegram_bot_token=os.getenv(
                str(integrations_raw.get("telegram_bot_token_env", "TELEGRAM_BOT_TOKEN"))
            ),
            telegram_chat_id=os.getenv(
                str(integrations_raw.get("telegram_chat_id_env", "TELEGRAM_CHAT_ID"))
            ),
            telegram_heartbeat_interval_seconds=int(
                integrations_raw.get("telegram_heartbeat_interval_seconds", 900)
            ),
            telegram_notification_mode=str(
                integrations_raw.get("telegram_notification_mode", "NORMAL")
            ).upper(),
            telegram_max_messages_per_hour_per_chat=int(
                integrations_raw.get("telegram_max_messages_per_hour_per_chat", 24)
            ),
            telegram_failover_cooldown_seconds=int(
                integrations_raw.get("telegram_failover_cooldown_seconds", 1800)
            ),
            telegram_blocked_trade_cooldown_seconds=int(
                integrations_raw.get("telegram_blocked_trade_cooldown_seconds", 1800)
            ),
            telegram_summary_cooldown_seconds=int(
                integrations_raw.get("telegram_summary_cooldown_seconds", 1800)
            ),
            telegram_live_summary_cooldown_seconds=int(
                integrations_raw.get("telegram_live_summary_cooldown_seconds", 3600)
            ),
            telegram_demo_summary_cooldown_seconds=int(
                integrations_raw.get("telegram_demo_summary_cooldown_seconds", 14400)
            ),
            telegram_paper_summary_cooldown_seconds=int(
                integrations_raw.get("telegram_paper_summary_cooldown_seconds", 14400)
            ),
            telegram_reconciliation_cooldown_seconds=int(
                integrations_raw.get("telegram_reconciliation_cooldown_seconds", 1800)
            ),
            telegram_panel_refresh_cooldown_seconds=int(
                integrations_raw.get("telegram_panel_refresh_cooldown_seconds", 120)
            ),
            telegram_single_runtime_publisher=bool(
                integrations_raw.get("telegram_single_runtime_publisher", True)
            ),
            telegram_publisher_lease_seconds=int(
                integrations_raw.get("telegram_publisher_lease_seconds", 120)
            ),
            telegram_event_max_age_seconds=int(
                integrations_raw.get("telegram_event_max_age_seconds", 1800)
            ),
        ),
        opportunity=OpportunitySettings(
            enabled=bool(opportunity_raw.get("enabled", True)),
            scan_interval_seconds=int(opportunity_raw.get("scan_interval_seconds", 5)),
            min_opportunity_score=float(opportunity_raw.get("min_opportunity_score", 0.55)),
            min_signal_strength=float(
                opportunity_raw.get("min_signal_strength", strategy_raw.get("min_signal_strength", 0.0))
            ),
            min_rotation_score_advantage=float(
                opportunity_raw.get("min_rotation_score_advantage", 0.08)
            ),
            rotation_cooldown_seconds=int(opportunity_raw.get("rotation_cooldown_seconds", 300)),
            max_secondary_watch_symbols=int(opportunity_raw.get("max_secondary_watch_symbols", 3)),
            trend_weight=float(opportunity_raw.get("trend_weight", 0.24)),
            volatility_weight=float(opportunity_raw.get("volatility_weight", 0.12)),
            session_weight=float(opportunity_raw.get("session_weight", 0.08)),
            news_context_weight=float(opportunity_raw.get("news_context_weight", 0.18)),
            risk_context_weight=float(opportunity_raw.get("risk_context_weight", 0.16)),
            execution_health_weight=float(opportunity_raw.get("execution_health_weight", 0.14)),
            spread_penalty_weight=float(opportunity_raw.get("spread_penalty_weight", 0.18)),
            context_weak_penalty=float(opportunity_raw.get("context_weak_penalty", 0.12)),
            execution_health_penalty=float(opportunity_raw.get("execution_health_penalty", 0.18)),
            reconciliation_penalty=float(opportunity_raw.get("reconciliation_penalty", 0.12)),
            open_position_focus_bias=float(opportunity_raw.get("open_position_focus_bias", 0.05)),
        ),
    )
    AuditLogger(settings.monitoring.logs_dir / "audit_events.jsonl").record_config_load(
        trace_id="config-load",
        mode=settings.app.mode.value,
        config_dir=str(config_path),
        env_file=str(dotenv_path) if env_file is not None or dotenv_path.exists() else None,
        loaded_files=[
            str(config_path / "base.yaml"),
            str(override_path),
            str(settings.integrations.failover_policy_file),
        ],
    )
    return settings
