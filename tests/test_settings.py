from __future__ import annotations

import json
from pathlib import Path

from control.local_runtime import load_local_command_center_config
from settings.loader import load_settings
import settings.startup_self_check as startup_self_check_module
from settings.startup_self_check import (
    extract_nonblocking_startup_reason_codes,
    extract_runtime_failover_startup_reason_codes,
    run_startup_self_check,
)
from settings.validation import validate_settings


def test_load_settings_merges_mode_and_env(tmp_path: Path, monkeypatch) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "base.yaml").write_text(
        """
app:
  name: demo-bot
  mode: demo
  timezone: UTC
  demo_seed: 7
  loop_interval_seconds: 1
broker:
  kind: paper
  symbol: EURUSD
  timeframe: M5
  magic_number: 1
  mt5_path_env: XM_MT5_PATH
  login_env: XM_MT5_LOGIN
  password_env: XM_MT5_PASSWORD
  server_env: XM_MT5_SERVER
  max_deviation_points: 10
strategy:
  name: deterministic_momentum
  fast_period: 5
  slow_period: 20
  min_signal_strength: 0.1
  allow_short: true
  params:
    mode: consensus
    allowed_sessions: [LONDON, NEW_YORK]
filters:
  max_spread_points: 25
  allowed_weekdays: [0, 1, 2, 3, 4]
  start_hour_utc: 6
  end_hour_utc: 20
risk:
  max_risk_per_trade_pct: 0.01
  max_daily_loss_pct: 0.02
  max_drawdown_pct: 0.08
  strategy_capital_usd: 2500.0
  max_open_positions: 1
  stop_loss_pct: 0.002
  default_stop_loss_atr_multiple: 1.5
  reward_to_risk: 1.5
  max_position_units: 100000
  min_position_units: 1000
  cooldown_after_loss_minutes: 15
  max_consecutive_losses: 2
  reduced_risk_mode: true
  reduced_risk_factor: 0.5
  kill_switch_enabled: true
  kill_switch_file: data/test.kill
  max_symbol_exposure_units:
    default: 100000
    XAUUSD: 500
  max_spread_points_by_symbol:
    default: 25
    XAUUSD: 80
  allowed_sessions_by_symbol:
    default: [LONDON, NEW_YORK]
    XAUUSD: [LONDON, NEW_YORK, US_CLOSE]
  contract_size_by_symbol:
    default: 100000
    XAUUSD: 100
  min_lot_by_symbol:
    default: 0.01
  max_lot_by_symbol:
    default: 1.0
  lot_step_by_symbol:
    default: 0.01
  min_stop_distance_price_by_symbol:
    default: 0.0005
  max_stop_distance_price_by_symbol:
    default: 0.01
news:
  enabled: true
  stale_after_seconds: 900
  block_high_impact_minutes_before: 30
  block_high_impact_minutes_after: 30
  reduce_medium_impact: true
execution:
  dry_run: false
  comment_prefix: TEST
  bridge_inbound_dir: mql5/Files/inbound
  bridge_outbound_dir: mql5/Files/outbound
monitoring:
  log_level_env: BOT_LOG_LEVEL
  audit_db_path_env: BOT_AUDIT_DB_PATH
  logs_dir: logs
integrations:
  codex_maintenance_enabled_env: CODEX_MAINTENANCE_ENABLED
  local_control_enabled_env: LOCAL_CONTROL_ENABLED
""",
        encoding="utf-8",
    )
    (config_dir / "paper.yaml").write_text(
        """
app:
  mode: paper
broker:
  kind: paper
execution:
  dry_run: true
""",
        encoding="utf-8",
    )

    monkeypatch.setenv("BOT_LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("BOT_AUDIT_DB_PATH", "data/test.sqlite3")
    settings = load_settings(mode="paper", config_dir=config_dir)

    assert settings.app.mode.value == "paper"
    assert settings.execution.dry_run is True
    assert settings.monitoring.log_level == "DEBUG"
    assert settings.monitoring.audit_db_path.name == "test.sqlite3"
    assert settings.strategy.params["mode"] == "consensus"
    assert settings.strategy.params["allowed_sessions"] == ["LONDON", "NEW_YORK"]
    assert settings.risk.max_drawdown_pct == 0.08
    assert settings.risk.strategy_capital_usd == 2500.0
    assert settings.risk.reduced_risk_mode is True
    assert settings.risk.max_symbol_exposure_units["XAUUSD"] == 500
    assert settings.risk.allowed_sessions_by_symbol["XAUUSD"] == ["LONDON", "NEW_YORK", "US_CLOSE"]
    assert settings.integrations.failover_policy_file.name == "failover.yaml"
    assert settings.integrations.telegram_notification_mode == "NORMAL"
    assert settings.integrations.telegram_panel_refresh_cooldown_seconds == 120
    assert settings.integrations.telegram_live_summary_cooldown_seconds == 3600
    assert settings.integrations.telegram_demo_summary_cooldown_seconds == 14400
    assert settings.integrations.telegram_single_runtime_publisher is True
    assert settings.integrations.telegram_publisher_lease_seconds == 120
    assert settings.integrations.telegram_event_max_age_seconds == 1800
    audit_log = settings.monitoring.logs_dir / "audit_events.jsonl"
    assert audit_log.exists()
    records = [json.loads(line) for line in audit_log.read_text(encoding="utf-8").splitlines()]
    assert any(record["event_type"] == "config_load" for record in records)


def test_validate_settings_reports_missing_policy_files(tmp_path: Path, monkeypatch) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    repo_config = Path(__file__).resolve().parents[1] / "config"
    for name in ["base.yaml", "demo.yaml"]:
        (config_dir / name).write_text((repo_config / name).read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setenv("BOT_AUDIT_DB_PATH", str(tmp_path / "audit.sqlite3"))

    settings = load_settings(mode="demo", config_dir=config_dir)
    report = validate_settings(
        settings,
        news_config_path=config_dir / "news.yaml",
        failover_policy_path=config_dir / "failover.yaml",
    )

    assert report.has_errors is True
    assert any(issue.code == "NEWS_CONFIG_MISSING" for issue in report.issues)
    assert any(issue.code == "FAILOVER_POLICY_MISSING" for issue in report.issues)


def test_startup_self_check_creates_runtime_directories(tmp_path: Path, monkeypatch) -> None:
    repo_config = Path(__file__).resolve().parents[1] / "config"
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    for name in ["base.yaml", "paper.yaml", "news.yaml", "failover.yaml"]:
        (config_dir / name).write_text((repo_config / name).read_text(encoding="utf-8"), encoding="utf-8")

    monkeypatch.setenv("BOT_AUDIT_DB_PATH", str(tmp_path / "audit.sqlite3"))
    monkeypatch.setenv("BOT_LOG_LEVEL", "INFO")
    settings = load_settings(mode="paper", config_dir=config_dir)
    report = run_startup_self_check(
        settings,
        news_config_path=config_dir / "news.yaml",
        failover_policy_path=config_dir / "failover.yaml",
    )

    assert report.has_errors is False
    assert settings.monitoring.logs_dir.exists()
    assert settings.execution.bridge_inbound_dir.exists()
    assert settings.execution.bridge_outbound_dir.exists()


def test_startup_self_check_warns_about_local_publication_artifacts(
    tmp_path: Path,
    monkeypatch,
) -> None:
    repo_config = Path(__file__).resolve().parents[1] / "config"
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    for name in ["base.yaml", "paper.yaml", "news.yaml", "failover.yaml"]:
        (config_dir / name).write_text((repo_config / name).read_text(encoding="utf-8"), encoding="utf-8")

    (tmp_path / ".env").write_text("XM_MT5_LOGIN=demo-user\n", encoding="utf-8")
    (tmp_path / "data").mkdir(exist_ok=True)
    (tmp_path / "data" / "local.sqlite3").write_text("placeholder", encoding="utf-8")
    (tmp_path / "reports").mkdir(exist_ok=True)
    (tmp_path / "reports" / "summary.json").write_text("{}", encoding="utf-8")

    monkeypatch.setenv("BOT_AUDIT_DB_PATH", str(tmp_path / "audit.sqlite3"))
    monkeypatch.setenv("BOT_LOG_LEVEL", "INFO")
    settings = load_settings(mode="paper", config_dir=config_dir)
    report = run_startup_self_check(
        settings,
        news_config_path=config_dir / "news.yaml",
        failover_policy_path=config_dir / "failover.yaml",
        write_audit=False,
    )

    hygiene_item = next(item for item in report.items if item.name == "publication_hygiene")
    assert hygiene_item.ok is False
    assert hygiene_item.severity == "WARNING"
    assert ".env" in hygiene_item.details["artifacts"]


def test_runtime_failover_startup_reason_classification_ignores_publication_hygiene() -> None:
    payload = {
        "has_errors": False,
        "has_warnings": True,
        "validation": {"has_errors": False, "has_warnings": False, "issues": []},
        "items": [
            {
                "name": "publication_hygiene",
                "ok": False,
                "severity": "WARNING",
                "message": "Local runtime artifacts are present.",
            },
            {
                "name": "telegram_control",
                "ok": False,
                "severity": "WARNING",
                "message": "Telegram control is enabled but not fully configured.",
            },
        ],
    }

    assert extract_runtime_failover_startup_reason_codes(payload) == ()
    assert extract_nonblocking_startup_reason_codes(payload) == (
        "PUBLICATION_HYGIENE",
        "TELEGRAM_CONTROL",
    )


def test_load_settings_allows_bridge_paths_from_env(tmp_path: Path, monkeypatch) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "base.yaml").write_text(
        """
app:
  name: demo-bot
  mode: live
  timezone: UTC
  demo_seed: 7
  loop_interval_seconds: 5
broker:
  kind: mt5
  symbol: BTCUSD
  timeframe: M5
  magic_number: 1
  mt5_path_env: XM_MT5_PATH
  login_env: XM_MT5_LOGIN
  password_env: XM_MT5_PASSWORD
  server_env: XM_MT5_SERVER
  max_deviation_points: 5000
strategy:
  name: deterministic_momentum
  fast_period: 5
  slow_period: 20
  min_signal_strength: 0.1
  allow_short: true
  params: {}
filters:
  max_spread_points: 6000
  allowed_weekdays: [0, 1, 2, 3, 4, 5, 6]
  start_hour_utc: 0
  end_hour_utc: 24
risk:
  max_risk_per_trade_pct: 0.0025
  max_daily_loss_pct: 0.02
  max_drawdown_pct: 0.08
  max_open_positions: 1
  stop_loss_pct: 0.002
  default_stop_loss_atr_multiple: 1.5
  reward_to_risk: 1.5
  max_position_units: 1
  min_position_units: 1
  cooldown_after_loss_minutes: 15
  max_consecutive_losses: 2
  reduced_risk_mode: false
  reduced_risk_factor: 0.5
  kill_switch_enabled: true
  kill_switch_file: data/test.kill
  max_symbol_exposure_units:
    default: 1
  max_spread_points_by_symbol:
    default: 6000
  allowed_sessions_by_symbol:
    default: [ASIA, LONDON, NEW_YORK, US_CLOSE, OFF_HOURS, WEEKEND]
  contract_size_by_symbol:
    default: 1
  min_lot_by_symbol:
    default: 0.01
  max_lot_by_symbol:
    default: 1.0
  lot_step_by_symbol:
    default: 0.01
  min_stop_distance_price_by_symbol:
    default: 20
  max_stop_distance_price_by_symbol:
    default: 3000
news:
  enabled: true
  stale_after_seconds: 900
  block_high_impact_minutes_before: 30
  block_high_impact_minutes_after: 30
  reduce_medium_impact: true
execution:
  dry_run: false
  comment_prefix: TEST
  bridge_inbound_dir_env: XM_MT5_BRIDGE_INBOUND
  bridge_outbound_dir_env: XM_MT5_BRIDGE_OUTBOUND
  bridge_inbound_dir: mql5/Files/inbound
  bridge_outbound_dir: mql5/Files/outbound
monitoring:
  log_level_env: BOT_LOG_LEVEL
  audit_db_path_env: BOT_AUDIT_DB_PATH
  logs_dir: logs
integrations:
  codex_maintenance_enabled_env: CODEX_MAINTENANCE_ENABLED
  local_control_enabled_env: LOCAL_CONTROL_ENABLED
  failover_policy_file: config/failover.yaml
""",
        encoding="utf-8",
    )
    (config_dir / "live.yaml").write_text("app:\n  mode: live\n", encoding="utf-8")

    inbound = tmp_path / "terminal" / "MQL5" / "Files" / "inbound"
    outbound = tmp_path / "terminal" / "MQL5" / "Files" / "outbound"
    monkeypatch.setenv("XM_MT5_BRIDGE_INBOUND", str(inbound))
    monkeypatch.setenv("XM_MT5_BRIDGE_OUTBOUND", str(outbound))
    monkeypatch.setenv("BOT_LOG_LEVEL", "INFO")
    monkeypatch.setenv("BOT_AUDIT_DB_PATH", str(tmp_path / "audit.sqlite3"))

    settings = load_settings(mode="live", config_dir=config_dir)

    assert settings.execution.bridge_inbound_dir == inbound
    assert settings.execution.bridge_outbound_dir == outbound


def test_validate_settings_allows_manual_terminal_mode_without_credential_warning(tmp_path: Path, monkeypatch) -> None:
    repo_config = Path(__file__).resolve().parents[1] / "config"
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    for name in ["base.yaml", "live.yaml", "news.yaml", "failover.yaml"]:
        (config_dir / name).write_text((repo_config / name).read_text(encoding="utf-8"), encoding="utf-8")

    monkeypatch.setenv("BOT_AUDIT_DB_PATH", str(tmp_path / "audit.sqlite3"))
    monkeypatch.setenv("BOT_LOG_LEVEL", "INFO")
    monkeypatch.delenv("XM_MT5_LOGIN", raising=False)
    monkeypatch.delenv("XM_MT5_PASSWORD", raising=False)
    monkeypatch.delenv("XM_MT5_SERVER", raising=False)

    settings = load_settings(mode="live", config_dir=config_dir)
    report = validate_settings(
        settings,
        news_config_path=config_dir / "news.yaml",
        failover_policy_path=config_dir / "failover.yaml",
    )

    assert all(issue.code != "MT5_CREDENTIALS_UNSET" for issue in report.issues)
    assert all(issue.code != "MT5_CREDENTIALS_PARTIAL" for issue in report.issues)


def test_startup_self_check_reports_manual_connected_terminal_mode(
    tmp_path: Path,
    monkeypatch,
) -> None:
    repo_config = Path(__file__).resolve().parents[1] / "config"
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    for name in ["base.yaml", "live.yaml", "news.yaml", "failover.yaml"]:
        (config_dir / name).write_text((repo_config / name).read_text(encoding="utf-8"), encoding="utf-8")

    monkeypatch.setenv("BOT_AUDIT_DB_PATH", str(tmp_path / "audit.sqlite3"))
    monkeypatch.setenv("BOT_LOG_LEVEL", "INFO")
    monkeypatch.delenv("XM_MT5_LOGIN", raising=False)
    monkeypatch.delenv("XM_MT5_PASSWORD", raising=False)
    monkeypatch.delenv("XM_MT5_SERVER", raising=False)
    monkeypatch.setattr(
        startup_self_check_module,
        "_check_mt5_connectivity",
        lambda settings, result: result.add_item(
            name="mt5_connectivity",
            ok=True,
            severity="INFO",
            message="MT5 connectivity probe succeeded.",
            details={"login": 309780622, "server": "XM-Demo"},
        ),
    )

    settings = load_settings(mode="live", config_dir=config_dir)
    report = run_startup_self_check(
        settings,
        news_config_path=config_dir / "news.yaml",
        failover_policy_path=config_dir / "failover.yaml",
        write_audit=False,
    )

    login_mode_item = next(item for item in report.items if item.name == "mt5_login_mode")
    assert login_mode_item.ok is True
    assert login_mode_item.severity == "INFO"
    assert login_mode_item.details["mode"] == "MANUAL_CONNECTED_TERMINAL_MODE"


def test_startup_self_check_warns_when_telegram_enabled_without_full_config(
    tmp_path: Path,
    monkeypatch,
) -> None:
    repo_config = Path(__file__).resolve().parents[1] / "config"
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    for name in ["base.yaml", "paper.yaml", "news.yaml", "failover.yaml"]:
        (config_dir / name).write_text((repo_config / name).read_text(encoding="utf-8"), encoding="utf-8")

    monkeypatch.setenv("BOT_AUDIT_DB_PATH", str(tmp_path / "audit.sqlite3"))
    monkeypatch.setenv("BOT_LOG_LEVEL", "INFO")
    monkeypatch.setenv("TELEGRAM_NOTIFICATIONS_ENABLED", "true")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)

    settings = load_settings(mode="paper", config_dir=config_dir)
    report = run_startup_self_check(
        settings,
        news_config_path=config_dir / "news.yaml",
        failover_policy_path=config_dir / "failover.yaml",
        write_audit=False,
    )

    telegram_item = next(item for item in report.items if item.name == "telegram_notifications")
    assert telegram_item.ok is False
    assert telegram_item.severity == "WARNING"
    assert "TELEGRAM_BOT_TOKEN_MISSING" in telegram_item.details["reason_codes"]
    assert "TELEGRAM_CHAT_ID_MISSING" in telegram_item.details["reason_codes"]


def test_startup_self_check_warns_when_telegram_control_enabled_without_operator_config(
    tmp_path: Path,
    monkeypatch,
) -> None:
    repo_config = Path(__file__).resolve().parents[1] / "config"
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    for name in ["base.yaml", "paper.yaml", "news.yaml", "failover.yaml"]:
        (config_dir / name).write_text((repo_config / name).read_text(encoding="utf-8"), encoding="utf-8")

    monkeypatch.setenv("BOT_AUDIT_DB_PATH", str(tmp_path / "audit.sqlite3"))
    monkeypatch.setenv("BOT_LOG_LEVEL", "INFO")
    monkeypatch.setenv("TELEGRAM_CONTROL_ENABLED", "true")
    monkeypatch.delenv("LOCAL_CONTROL_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_OPERATOR_CHAT_IDS", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)

    settings = load_settings(mode="paper", config_dir=config_dir)
    report = run_startup_self_check(
        settings,
        news_config_path=config_dir / "news.yaml",
        failover_policy_path=config_dir / "failover.yaml",
        write_audit=False,
    )

    control_item = next(item for item in report.items if item.name == "telegram_control")
    assert control_item.ok is False
    assert control_item.severity == "WARNING"
    assert "TELEGRAM_OPERATOR_CHAT_IDS_MISSING" in control_item.details["reason_codes"]


def test_startup_self_check_accepts_telegram_control_without_local_token_when_auth_not_required(
    tmp_path: Path,
    monkeypatch,
) -> None:
    repo_config = Path(__file__).resolve().parents[1] / "config"
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    for name in ["base.yaml", "paper.yaml", "news.yaml", "failover.yaml", "control-center.yaml"]:
        (config_dir / name).write_text((repo_config / name).read_text(encoding="utf-8"), encoding="utf-8")

    monkeypatch.setenv("BOT_AUDIT_DB_PATH", str(tmp_path / "audit.sqlite3"))
    monkeypatch.setenv("BOT_LOG_LEVEL", "INFO")
    monkeypatch.setenv("TELEGRAM_CONTROL_ENABLED", "true")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "telegram-token")
    monkeypatch.setenv("TELEGRAM_OPERATOR_CHAT_IDS", "123456")
    monkeypatch.delenv("LOCAL_CONTROL_TOKEN", raising=False)

    settings = load_settings(mode="paper", config_dir=config_dir)
    report = run_startup_self_check(
        settings,
        news_config_path=config_dir / "news.yaml",
        failover_policy_path=config_dir / "failover.yaml",
        write_audit=False,
    )

    control_item = next(item for item in report.items if item.name == "telegram_control")
    assert control_item.ok is True
    assert control_item.severity == "INFO"
    assert control_item.details["auth_required"] is False


def test_local_control_config_loads_autostart_state_file(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    for name in ["control-center.yaml"]:
        (config_dir / name).write_text((repo_root / "config" / name).read_text(encoding="utf-8"), encoding="utf-8")

    config = load_local_command_center_config(
        config_dir / "control-center.yaml",
        root_path=tmp_path,
    )

    assert config.autostart_state_file == (tmp_path / "data" / "control_center" / "autostart_status.json").resolve()
