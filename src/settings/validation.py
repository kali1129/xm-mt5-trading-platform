"""Configuration validation helpers for safer startup and CI checks."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from common.enums import RuntimeMode
from decision.pretrade_gate import PreTradeGateConfig
from integrations.llm_failover import load_failover_policy
from settings.models import AppSettings


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class ConfigValidationIssue:
    """One configuration validation finding."""

    code: str
    severity: str
    message: str
    field_path: str | None = None

    def to_dict(self) -> dict[str, str | None]:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "field_path": self.field_path,
        }


@dataclass(slots=True)
class ConfigValidationResult:
    """Validation summary for loaded runtime settings."""

    mode: str
    checked_at: datetime = field(default_factory=_utc_now)
    issues: list[ConfigValidationIssue] = field(default_factory=list)

    @property
    def has_errors(self) -> bool:
        return any(issue.severity == "ERROR" for issue in self.issues)

    @property
    def has_warnings(self) -> bool:
        return any(issue.severity == "WARNING" for issue in self.issues)

    def add_error(self, code: str, message: str, *, field_path: str | None = None) -> None:
        self.issues.append(
            ConfigValidationIssue(
                code=code,
                severity="ERROR",
                message=message,
                field_path=field_path,
            )
        )

    def add_warning(self, code: str, message: str, *, field_path: str | None = None) -> None:
        self.issues.append(
            ConfigValidationIssue(
                code=code,
                severity="WARNING",
                message=message,
                field_path=field_path,
            )
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "mode": self.mode,
            "checked_at": self.checked_at.isoformat(),
            "has_errors": self.has_errors,
            "has_warnings": self.has_warnings,
            "issues": [issue.to_dict() for issue in self.issues],
        }

    def to_text(self) -> str:
        error_count = sum(1 for issue in self.issues if issue.severity == "ERROR")
        warning_count = sum(1 for issue in self.issues if issue.severity == "WARNING")
        lines = [
            f"Configuration validation for mode={self.mode}",
            f"Checked at: {self.checked_at.isoformat()}",
            f"Errors: {error_count}",
            f"Warnings: {warning_count}",
        ]
        for issue in self.issues:
            location = f" ({issue.field_path})" if issue.field_path else ""
            lines.append(f"- {issue.severity} {issue.code}{location}: {issue.message}")
        return "\n".join(lines)

    def raise_for_errors(self) -> None:
        if self.has_errors:
            raise ValueError(self.to_text())


def _validate_paths(settings: AppSettings, report: ConfigValidationResult) -> None:
    if settings.execution.bridge_inbound_dir.resolve() == settings.execution.bridge_outbound_dir.resolve():
        report.add_error(
            "BRIDGE_DIR_CONFLICT",
            "Inbound and outbound bridge directories must be different.",
            field_path="execution.bridge_inbound_dir",
        )

    if settings.monitoring.audit_db_path.suffix.lower() not in {".sqlite", ".sqlite3", ".db"}:
        report.add_warning(
            "AUDIT_DB_SUFFIX_UNUSUAL",
            "Audit database path does not use a common SQLite file suffix.",
            field_path="monitoring.audit_db_path",
        )


def _validate_runtime(settings: AppSettings, report: ConfigValidationResult) -> None:
    if not settings.app.name.strip():
        report.add_error("APP_NAME_EMPTY", "Application name must not be empty.", field_path="app.name")

    if settings.app.loop_interval_seconds < 0:
        report.add_error(
            "LOOP_INTERVAL_NEGATIVE",
            "Loop interval must be zero or positive.",
            field_path="app.loop_interval_seconds",
        )
    elif settings.app.mode in {RuntimeMode.LIVE, RuntimeMode.PAPER} and settings.app.loop_interval_seconds <= 0:
        report.add_error(
            "LOOP_INTERVAL_INVALID",
            "Live and paper modes require a positive loop interval.",
            field_path="app.loop_interval_seconds",
        )
    elif settings.app.mode in {RuntimeMode.DEMO, RuntimeMode.BACKTEST} and settings.app.loop_interval_seconds == 0:
        report.add_warning(
            "LOOP_INTERVAL_ZERO",
            "Zero loop interval is acceptable for offline/demo runs but not for looping services.",
            field_path="app.loop_interval_seconds",
        )

    if not settings.broker.symbol.strip():
        report.add_error("BROKER_SYMBOL_EMPTY", "Broker symbol must not be empty.", field_path="broker.symbol")
    if not settings.broker.timeframe.strip():
        report.add_error(
            "BROKER_TIMEFRAME_EMPTY",
            "Broker timeframe must not be empty.",
            field_path="broker.timeframe",
        )

    if settings.app.mode == RuntimeMode.LIVE and settings.broker.kind.lower() != "mt5":
        report.add_error(
            "LIVE_BROKER_KIND_INVALID",
            "Live mode requires broker.kind=mt5.",
            field_path="broker.kind",
        )

    if settings.app.mode == RuntimeMode.LIVE and not settings.broker.mt5_path:
        report.add_warning(
            "MT5_PATH_UNSET",
            "XM_MT5_PATH is not set; live mode will rely on default terminal discovery.",
            field_path="broker.mt5_path",
        )

    live_credentials = [settings.broker.login, settings.broker.password, settings.broker.server]
    configured_live_credentials = sum(1 for value in live_credentials if value)
    if settings.app.mode == RuntimeMode.LIVE and 0 < configured_live_credentials < len(live_credentials):
        report.add_warning(
            "MT5_CREDENTIALS_PARTIAL",
            "Live mode has partial MT5 credentials configured. Use either full explicit credentials or a manually connected terminal session.",
            field_path="broker.login",
        )

    if settings.app.mode == RuntimeMode.LIVE and settings.execution.dry_run:
        report.add_warning(
            "LIVE_DRY_RUN",
            "Live mode is configured with dry_run=true; startup will not place broker orders.",
            field_path="execution.dry_run",
        )


def _validate_strategy(settings: AppSettings, report: ConfigValidationResult) -> None:
    if settings.strategy.fast_period <= 0:
        report.add_error(
            "FAST_PERIOD_INVALID",
            "Strategy fast_period must be positive.",
            field_path="strategy.fast_period",
        )
    if settings.strategy.slow_period <= 0:
        report.add_error(
            "SLOW_PERIOD_INVALID",
            "Strategy slow_period must be positive.",
            field_path="strategy.slow_period",
        )
    if settings.strategy.fast_period >= settings.strategy.slow_period:
        report.add_error(
            "STRATEGY_PERIOD_ORDER_INVALID",
            "Strategy fast_period must be less than slow_period for deterministic feature generation.",
            field_path="strategy.fast_period",
        )
    if settings.strategy.min_signal_strength < 0.0:
        report.add_error(
            "MIN_SIGNAL_STRENGTH_INVALID",
            "Strategy min_signal_strength must be zero or positive.",
            field_path="strategy.min_signal_strength",
        )


def _validate_filters(settings: AppSettings, report: ConfigValidationResult) -> None:
    weekdays = settings.filters.allowed_weekdays
    if not weekdays:
        report.add_error(
            "FILTER_WEEKDAYS_EMPTY",
            "At least one allowed weekday is required.",
            field_path="filters.allowed_weekdays",
        )
    if any(day < 0 or day > 6 for day in weekdays):
        report.add_error(
            "FILTER_WEEKDAY_INVALID",
            "Allowed weekdays must be within 0..6.",
            field_path="filters.allowed_weekdays",
        )
    if settings.filters.start_hour_utc < 0 or settings.filters.start_hour_utc > 23:
        report.add_error(
            "FILTER_START_HOUR_INVALID",
            "filters.start_hour_utc must be within 0..23.",
            field_path="filters.start_hour_utc",
        )
    if settings.filters.end_hour_utc < 0 or settings.filters.end_hour_utc > 24:
        report.add_error(
            "FILTER_END_HOUR_INVALID",
            "filters.end_hour_utc must be within 0..24.",
            field_path="filters.end_hour_utc",
        )


def _validate_risk(settings: AppSettings, report: ConfigValidationResult) -> None:
    risk = settings.risk
    if not 0.0 < risk.max_risk_per_trade_pct < 1.0:
        report.add_error(
            "MAX_RISK_PER_TRADE_INVALID",
            "max_risk_per_trade_pct must be between 0 and 1.",
            field_path="risk.max_risk_per_trade_pct",
        )
    if not 0.0 < risk.max_daily_loss_pct < 1.0:
        report.add_error(
            "MAX_DAILY_LOSS_INVALID",
            "max_daily_loss_pct must be between 0 and 1.",
            field_path="risk.max_daily_loss_pct",
        )
    if not 0.0 < risk.max_drawdown_pct < 1.0:
        report.add_error(
            "MAX_DRAWDOWN_INVALID",
            "max_drawdown_pct must be between 0 and 1.",
            field_path="risk.max_drawdown_pct",
        )
    if risk.max_daily_loss_pct > risk.max_drawdown_pct:
        report.add_error(
            "RISK_LIMIT_ORDER_INVALID",
            "max_daily_loss_pct must not exceed max_drawdown_pct.",
            field_path="risk.max_daily_loss_pct",
        )
    if risk.max_open_positions <= 0:
        report.add_error(
            "MAX_OPEN_POSITIONS_INVALID",
            "max_open_positions must be positive.",
            field_path="risk.max_open_positions",
        )
    if risk.min_position_units <= 0 or risk.max_position_units <= 0:
        report.add_error(
            "POSITION_UNITS_INVALID",
            "Position unit bounds must be positive.",
            field_path="risk.min_position_units",
        )
    if risk.min_position_units > risk.max_position_units:
        report.add_error(
            "POSITION_UNIT_RANGE_INVALID",
            "min_position_units must not exceed max_position_units.",
            field_path="risk.min_position_units",
        )
    if risk.reward_to_risk <= 0.0:
        report.add_error(
            "REWARD_TO_RISK_INVALID",
            "reward_to_risk must be positive.",
            field_path="risk.reward_to_risk",
        )
    if risk.reduced_risk_mode and not 0.0 < risk.reduced_risk_factor <= 1.0:
        report.add_error(
            "REDUCED_RISK_FACTOR_INVALID",
            "reduced_risk_factor must be within (0, 1] when reduced-risk mode is enabled.",
            field_path="risk.reduced_risk_factor",
        )
    if "default" not in risk.max_symbol_exposure_units:
        report.add_error(
            "SYMBOL_EXPOSURE_DEFAULT_MISSING",
            "max_symbol_exposure_units must define a default value.",
            field_path="risk.max_symbol_exposure_units",
        )
    if "default" not in risk.max_spread_points_by_symbol:
        report.add_error(
            "SPREAD_LIMIT_DEFAULT_MISSING",
            "max_spread_points_by_symbol must define a default value.",
            field_path="risk.max_spread_points_by_symbol",
        )
    if "default" not in risk.allowed_sessions_by_symbol:
        report.add_error(
            "SESSION_LIMIT_DEFAULT_MISSING",
            "allowed_sessions_by_symbol must define a default session list.",
            field_path="risk.allowed_sessions_by_symbol",
        )


def _validate_news_config(
    settings: AppSettings,
    report: ConfigValidationResult,
    *,
    news_config_path: Path | None,
) -> None:
    if not settings.news.enabled and news_config_path is None:
        return
    if news_config_path is None or not news_config_path.exists():
        report.add_error(
            "NEWS_CONFIG_MISSING",
            "The news gate configuration file is missing.",
            field_path="config/news.yaml",
        )
        return
    try:
        config = PreTradeGateConfig.from_yaml(news_config_path)
    except Exception as exc:
        report.add_error(
            "NEWS_CONFIG_INVALID",
            f"news.yaml could not be parsed: {exc}",
            field_path=str(news_config_path),
        )
        return
    if not 0.0 <= config.minimum_relevance_score <= 1.0:
        report.add_error(
            "NEWS_RELEVANCE_INVALID",
            "News minimum relevance score must be within 0..1.",
            field_path=str(news_config_path),
        )
    if config.headline_stale_after_minutes <= 0:
        report.add_error(
            "NEWS_STALENESS_INVALID",
            "Headline stale window must be positive.",
            field_path=str(news_config_path),
        )


def _validate_failover_policy(
    settings: AppSettings,
    report: ConfigValidationResult,
    *,
    failover_policy_path: Path | None,
) -> None:
    policy_path = failover_policy_path or settings.integrations.failover_policy_file
    if not policy_path.exists():
        report.add_error(
            "FAILOVER_POLICY_MISSING",
            "The LLM failover policy file is missing.",
            field_path=str(policy_path),
        )
        return
    try:
        policy = load_failover_policy(policy_path, root_path=settings.root_path)
    except Exception as exc:
        report.add_error(
            "FAILOVER_POLICY_INVALID",
            f"failover.yaml could not be parsed: {exc}",
            field_path=str(policy_path),
        )
        return
    if policy.stale_request_after_seconds <= 0:
        report.add_error(
            "FAILOVER_STALE_WINDOW_INVALID",
            "Failover stale_request_after_seconds must be positive.",
            field_path=str(policy_path),
        )
    if policy.backoff_policy.max_attempts <= 0:
        report.add_error(
            "FAILOVER_BACKOFF_INVALID",
            "Failover max_attempts must be positive.",
            field_path=str(policy_path),
        )
    if policy.reconciliation_pending_threshold <= 0:
        report.add_error(
            "FAILOVER_RECONCILIATION_PENDING_THRESHOLD_INVALID",
            "reconciliation_pending_threshold must be positive.",
            field_path=str(policy_path),
        )
    if policy.reconciliation_deferred_threshold <= 0:
        report.add_error(
            "FAILOVER_RECONCILIATION_DEFERRED_THRESHOLD_INVALID",
            "reconciliation_deferred_threshold must be positive.",
            field_path=str(policy_path),
        )
    if policy.duplicate_runtime_process_threshold <= 1:
        report.add_warning(
            "FAILOVER_DUPLICATE_PROCESS_THRESHOLD_LOW",
            "duplicate_runtime_process_threshold should usually be at least 2.",
            field_path=str(policy_path),
        )


def validate_settings(
    settings: AppSettings,
    *,
    news_config_path: Path | None = None,
    failover_policy_path: Path | None = None,
) -> ConfigValidationResult:
    """Validate loaded settings and linked policy/config files."""

    report = ConfigValidationResult(mode=settings.app.mode.value)
    _validate_runtime(settings, report)
    _validate_strategy(settings, report)
    _validate_filters(settings, report)
    _validate_risk(settings, report)
    _validate_paths(settings, report)
    _validate_news_config(settings, report, news_config_path=news_config_path)
    _validate_failover_policy(settings, report, failover_policy_path=failover_policy_path)
    return report
