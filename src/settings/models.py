"""Typed application settings."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from common.enums import RuntimeMode


@dataclass(slots=True)
class AppSection:
    name: str
    mode: RuntimeMode
    timezone: str
    demo_seed: int
    loop_interval_seconds: int


@dataclass(slots=True)
class BrokerSettings:
    kind: str
    symbol: str
    timeframe: str
    magic_number: int
    max_deviation_points: int
    mt5_path: str | None
    login: str | None
    password: str | None
    server: str | None


@dataclass(slots=True)
class StrategySettings:
    name: str
    fast_period: int
    slow_period: int
    min_signal_strength: float
    allow_short: bool
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class FilterSettings:
    max_spread_points: int
    allowed_weekdays: list[int]
    start_hour_utc: int
    end_hour_utc: int


@dataclass(slots=True)
class RiskSettings:
    max_risk_per_trade_pct: float
    max_daily_loss_pct: float
    max_drawdown_pct: float
    default_daily_profit_target_usd: float
    default_daily_loss_limit_usd: float
    strategy_capital_usd: float | None
    allowed_symbols: list[str]
    max_open_positions: int
    stop_loss_pct: float
    default_stop_loss_atr_multiple: float
    reward_to_risk: float
    max_position_units: int
    min_position_units: int
    cooldown_after_loss_minutes: int
    max_consecutive_losses: int
    reduced_risk_mode: bool
    reduced_risk_factor: float
    kill_switch_enabled: bool
    kill_switch_file: Path
    daily_pnl_state_file: Path
    daily_stop_close_only_mode: bool
    max_symbol_exposure_units: dict[str, int]
    max_spread_points_by_symbol: dict[str, float]
    allowed_sessions_by_symbol: dict[str, list[str]]
    contract_size_by_symbol: dict[str, int]
    min_lot_by_symbol: dict[str, float]
    max_lot_by_symbol: dict[str, float]
    lot_step_by_symbol: dict[str, float]
    min_stop_distance_price_by_symbol: dict[str, float]
    max_stop_distance_price_by_symbol: dict[str, float]
    min_signal_conviction: float = 0.10


@dataclass(slots=True)
class NewsSettings:
    enabled: bool
    stale_after_seconds: int
    block_high_impact_minutes_before: int
    block_high_impact_minutes_after: int
    reduce_medium_impact: bool


@dataclass(slots=True)
class ExecutionSettings:
    dry_run: bool
    comment_prefix: str
    bridge_inbound_dir: Path
    bridge_outbound_dir: Path


@dataclass(slots=True)
class MonitoringSettings:
    log_level: str
    audit_db_path: Path
    logs_dir: Path


@dataclass(slots=True)
class IntegrationSettings:
    codex_maintenance_enabled: bool
    codex_model_name: str | None
    local_control_enabled: bool
    failover_policy_file: Path
    telegram_enabled: bool
    telegram_bot_token: str | None
    telegram_chat_id: str | None
    telegram_heartbeat_interval_seconds: int
    telegram_notification_mode: str
    telegram_max_messages_per_hour_per_chat: int
    telegram_failover_cooldown_seconds: int
    telegram_blocked_trade_cooldown_seconds: int
    telegram_summary_cooldown_seconds: int
    telegram_live_summary_cooldown_seconds: int
    telegram_demo_summary_cooldown_seconds: int
    telegram_paper_summary_cooldown_seconds: int
    telegram_reconciliation_cooldown_seconds: int
    telegram_panel_refresh_cooldown_seconds: int
    telegram_single_runtime_publisher: bool
    telegram_publisher_lease_seconds: int
    telegram_event_max_age_seconds: int


@dataclass(slots=True)
class OpportunitySettings:
    enabled: bool
    scan_interval_seconds: int
    min_opportunity_score: float
    min_signal_strength: float
    min_rotation_score_advantage: float
    rotation_cooldown_seconds: int
    max_secondary_watch_symbols: int
    trend_weight: float
    volatility_weight: float
    session_weight: float
    news_context_weight: float
    risk_context_weight: float
    execution_health_weight: float
    spread_penalty_weight: float
    context_weak_penalty: float
    execution_health_penalty: float
    reconciliation_penalty: float
    open_position_focus_bias: float


@dataclass(slots=True)
class AppSettings:
    """Complete application settings object."""

    root_path: Path
    app: AppSection
    broker: BrokerSettings
    strategy: StrategySettings
    filters: FilterSettings
    risk: RiskSettings
    news: NewsSettings
    execution: ExecutionSettings
    monitoring: MonitoringSettings
    integrations: IntegrationSettings
    opportunity: OpportunitySettings
