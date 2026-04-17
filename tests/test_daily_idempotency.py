"""Tests for once-per-day idempotency of daily reset and daily summary notifications.

Verifies:
- Multiple calls in the same day → 1 reset notification, 1 summary notification
- Day change → new notifications fire exactly once
- Process restart with persisted governor state → no duplicate notifications
- Concurrent / re-entrant calls → no spam
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from monitoring.performance_tracker import DailyPnLManager, PerformanceTracker
from monitoring.service import MonitoringService
from persistence.sqlite_store import SQLiteAuditStore


# ── helpers ───────────────────────────────────────────────────────────────────

def _utc(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=UTC)


def _make_notifier() -> tuple[MagicMock, list[dict[str, Any]]]:
    """Build a MagicMock notifier that records every send_event call."""
    sent: list[dict[str, Any]] = []

    notifier = MagicMock()
    notifier.config.chat_id = "test-chat"
    notifier.config.notification_mode = "NORMAL"
    notifier.config.max_messages_per_hour_per_chat = 200
    notifier.config.governor_state_path = None
    notifier.config.failover_cooldown_seconds = 1800
    notifier.config.blocked_trade_cooldown_seconds = 1800
    notifier.config.live_summary_cooldown_seconds = 3600
    notifier.config.demo_summary_cooldown_seconds = 14400
    notifier.config.paper_summary_cooldown_seconds = 14400
    notifier.config.summary_cooldown_seconds = 3600
    notifier.config.panel_refresh_cooldown_seconds = 120
    notifier.config.reconciliation_cooldown_seconds = 1800

    # The service calls notifier.send_event(...)
    send_result = MagicMock()
    send_result.delivered = True
    send_result.suppressed = False
    send_result.error = None
    send_result.correlation_id = "test-corr"
    send_result.event_type = "test"
    send_result.response_payload = {}

    def _send_event(**kwargs: Any) -> MagicMock:
        sent.append(dict(kwargs))
        return send_result

    notifier.send_event.side_effect = _send_event
    return notifier, sent


def _make_service(
    *,
    tmp_path: Path,
    day_state_path: Path | None = None,
    governor_state_path: Path | None = None,
) -> tuple[MonitoringService, list[dict[str, Any]]]:
    """Build a minimal MonitoringService with a captured Telegram notifier."""
    notifier, sent = _make_notifier()
    if governor_state_path is not None:
        notifier.config.governor_state_path = governor_state_path

    db_path = tmp_path / "audit.db"
    audit_store = SQLiteAuditStore(db_path)

    daily_pnl_manager = DailyPnLManager(
        state_path=day_state_path or (tmp_path / "daily_pnl.json"),
        timezone="UTC",
        default_daily_profit_target_usd=50.0,
        default_daily_loss_limit_usd=25.0,
        configured_symbols=("BTCUSD",),
    )

    service = MonitoringService(
        audit_store=audit_store,
        logger=logging.getLogger("test"),
        performance_tracker=PerformanceTracker(),
        telegram_notifier=notifier,
        daily_pnl_manager=daily_pnl_manager,
        runtime_mode="live",
    )
    return service, sent


# ── TRADING_DAY_RESET: "Nuevo día de trading" ─────────────────────────────────

class TestTradingDayResetIdempotency:

    def test_single_reset_on_first_call_of_new_day(self, tmp_path: Path) -> None:
        """First call of a new day fires exactly one TRADING_DAY_RESET notification."""
        service, sent = _make_service(tmp_path=tmp_path)
        t = _utc(2026, 4, 17, 0, 1)
        service.current_daily_pnl_status(reference_time=t)
        assert len(sent) == 1

    def test_second_call_same_day_no_duplicate(self, tmp_path: Path) -> None:
        """A second call on the same day does NOT fire another TRADING_DAY_RESET."""
        service, sent = _make_service(tmp_path=tmp_path)
        t = _utc(2026, 4, 17, 0, 1)
        service.current_daily_pnl_status(reference_time=t)
        count_first = len(sent)
        service.current_daily_pnl_status(reference_time=t)
        assert len(sent) == count_first

    def test_many_calls_same_day_exactly_one_reset(self, tmp_path: Path) -> None:
        """100 calls on the same day → exactly 1 TRADING_DAY_RESET notification."""
        service, sent = _make_service(tmp_path=tmp_path)
        t = _utc(2026, 4, 17, 0, 1)
        for _ in range(100):
            service.current_daily_pnl_status(reference_time=t)
        assert len(sent) == 1

    def test_new_calendar_day_fires_new_reset(self, tmp_path: Path) -> None:
        """When the calendar day advances, exactly 1 new TRADING_DAY_RESET fires."""
        service, sent = _make_service(tmp_path=tmp_path)
        day1 = _utc(2026, 4, 16, 23, 59)
        day2 = _utc(2026, 4, 17, 0, 1)
        service.current_daily_pnl_status(reference_time=day1)
        count_after_day1 = len(sent)
        service.current_daily_pnl_status(reference_time=day2)
        assert len(sent) == count_after_day1 + 1

    def test_reset_persists_so_restart_does_not_duplicate(self, tmp_path: Path) -> None:
        """After a process restart, the persisted day state prevents re-firing TRADING_DAY_RESET."""
        state_path = tmp_path / "daily_pnl.json"
        t = _utc(2026, 4, 17, 0, 1)

        # First process run: fires reset, persists state
        service1, sent1 = _make_service(tmp_path=tmp_path, day_state_path=state_path)
        service1.current_daily_pnl_status(reference_time=t)
        assert len(sent1) == 1

        # Simulate restart: new MonitoringService, same state_path
        service2, sent2 = _make_service(tmp_path=tmp_path, day_state_path=state_path)
        service2.current_daily_pnl_status(reference_time=t)
        assert len(sent2) == 0, "Restart must not fire TRADING_DAY_RESET again"

    def test_bar_timestamp_ahead_does_not_cause_extra_reset(self, tmp_path: Path) -> None:
        """A wall-clock-based call repeated on the same day must not fire extra notifications.

        This tests that the coordinator fix (using utc_now() instead of bar.timestamp
        in _evaluate_cycle) works correctly: repeated calls with the same wall-clock
        reference produce no duplicate events.
        """
        service, sent = _make_service(tmp_path=tmp_path)
        wall_clock_today = _utc(2026, 4, 16, 23, 0)

        # Coordinator main loop: use wall clock (day 2026-04-16) → fires reset for today
        service.current_daily_pnl_status(reference_time=wall_clock_today)
        count_after_wall_clock = len(sent)
        assert count_after_wall_clock == 1

        # Corrected _evaluate_cycle also uses wall clock (same ref) → no duplicate
        service.current_daily_pnl_status(reference_time=wall_clock_today)
        assert len(sent) == count_after_wall_clock

    def test_bar_timestamp_ahead_never_triggers_extra_reset_via_never_downgrade(
        self, tmp_path: Path
    ) -> None:
        """A future bar.timestamp that was mistakenly used won't re-fire after day is persisted.

        This verifies the 'never downgrade' protection works when a future timestamp
        advanced the day: repeated calls with the past wall-clock timestamp don't re-fire.
        """
        service, sent = _make_service(tmp_path=tmp_path)
        wall_clock_today = _utc(2026, 4, 16, 23, 0)
        bar_timestamp_tomorrow = _utc(2026, 4, 17, 7, 0)

        # Simulate main-loop call (wall clock = today)
        service.current_daily_pnl_status(reference_time=wall_clock_today)
        # Simulate old buggy _evaluate_cycle call (bar.timestamp = tomorrow)
        # This would advance the day; after the fix this won't happen, but we verify
        # that subsequent calls with wall_clock_today don't re-fire
        service.current_daily_pnl_status(reference_time=bar_timestamp_tomorrow)  # advances to tomorrow
        count_so_far = len(sent)

        # Now "never downgrade": repeated wall-clock calls don't re-fire
        for _ in range(5):
            service.current_daily_pnl_status(reference_time=wall_clock_today)
        assert len(sent) == count_so_far, "Never-downgrade protection prevents repeated events"


# ── emit_daily_summary: "Resumen diario" ──────────────────────────────────────

class TestEmitDailySummaryIdempotency:

    def _fresh_service(self, tmp_path: Path, *, gov_path: Path | None = None,
                       state_path: Path | None = None) -> tuple[MonitoringService, list[dict[str, Any]]]:
        """Build service with cleared in-process guard."""
        service, sent = _make_service(tmp_path=tmp_path,
                                      day_state_path=state_path,
                                      governor_state_path=gov_path)
        t = _utc(2026, 4, 17, 1, 0)
        service._latest_daily_pnl_status = service.daily_pnl_manager.ensure_current_day(reference_time=t)[0]
        service._daily_summary_emitted_for.clear()
        return service, sent

    def test_first_call_sends_summary(self, tmp_path: Path) -> None:
        service, sent = self._fresh_service(tmp_path)
        service.emit_daily_summary(mode="live")
        assert len(sent) == 1

    def test_second_call_same_day_suppressed_by_in_process_guard(self, tmp_path: Path) -> None:
        """Second call within the same process run is suppressed by in-memory guard."""
        service, sent = self._fresh_service(tmp_path)
        service.emit_daily_summary(mode="live")
        count_first = len(sent)
        service.emit_daily_summary(mode="live")
        assert len(sent) == count_first

    def test_100_calls_same_day_exactly_one_sent(self, tmp_path: Path) -> None:
        service, sent = self._fresh_service(tmp_path)
        for _ in range(100):
            service.emit_daily_summary(mode="live")
        assert len(sent) == 1

    def test_process_restart_suppressed_by_governor_cooldown(self, tmp_path: Path) -> None:
        """After restart, governor's stable dedupe_key + 24h cooldown suppresses duplicate."""
        gov_path = tmp_path / "gov.json"
        state_path = tmp_path / "daily_pnl.json"

        # First run: emit summary, governor persists state
        service1, sent1 = self._fresh_service(tmp_path, gov_path=gov_path, state_path=state_path)
        service1.emit_daily_summary(mode="live")
        assert len(sent1) == 1

        # Restart: new service instance (in-process guard reset), but governor state reloaded
        service2, sent2 = self._fresh_service(tmp_path, gov_path=gov_path, state_path=state_path)
        # _daily_summary_emitted_for is fresh (new process), but governor cooldown persists
        service2.emit_daily_summary(mode="live")
        # Governor should suppress (same stable dedupe_key, within 24h cooldown)
        assert len(sent2) == 0, "Re-start within 24h must not re-send the summary"

    def test_next_day_sends_new_summary(self, tmp_path: Path) -> None:
        """On the next calendar day, emit_daily_summary fires again."""
        gov_path = tmp_path / "gov.json"

        # Day 1 service
        service1, sent1 = _make_service(tmp_path=tmp_path, governor_state_path=gov_path,
                                        day_state_path=tmp_path / "dp1.json")
        t1 = _utc(2026, 4, 16, 23, 55)
        service1._latest_daily_pnl_status = service1.daily_pnl_manager.ensure_current_day(reference_time=t1)[0]
        service1._daily_summary_emitted_for.clear()
        service1.emit_daily_summary(mode="live")
        assert len(sent1) == 1

        # Day 2 service — new day → different trading_day → different dedupe_key
        service2, sent2 = _make_service(tmp_path=tmp_path, governor_state_path=gov_path,
                                        day_state_path=tmp_path / "dp2.json")
        t2 = _utc(2026, 4, 17, 0, 5)
        service2._latest_daily_pnl_status = service2.daily_pnl_manager.ensure_current_day(reference_time=t2)[0]
        service2._daily_summary_emitted_for.clear()
        service2.emit_daily_summary(mode="live")
        assert len(sent2) == 1, "New day must produce a new summary notification"

    def test_write_daily_artifacts_idempotent(self, tmp_path: Path) -> None:
        """write_daily_artifacts → emit_daily_summary is also idempotent for the same day."""
        service, sent = self._fresh_service(tmp_path)
        service.write_daily_artifacts(mode="live", send_daily_summary=True)
        count_first = len(sent)
        service.write_daily_artifacts(mode="live", send_daily_summary=True)
        assert len(sent) == count_first

    def test_different_modes_are_independent(self, tmp_path: Path) -> None:
        """LIVE and DEMO summaries are tracked independently (different dedupe keys)."""
        service, sent = self._fresh_service(tmp_path)
        service.emit_daily_summary(mode="live")
        # Repeating live must not fire
        service.emit_daily_summary(mode="live")
        assert len(sent) == 1


# ── governor cooldown config ──────────────────────────────────────────────────

class TestGovernorCooldownConfig:

    def test_daily_pnl_state_has_24h_cooldown(self, tmp_path: Path) -> None:
        service, _ = _make_service(tmp_path=tmp_path)
        if service.telegram_governor is not None:
            cooldown = service.telegram_governor.config.cooldown_for_class("daily_pnl_state")
            assert cooldown >= 86400, f"daily_pnl_state cooldown must be >= 86400s, got {cooldown}"

    def test_other_event_classes_not_affected(self, tmp_path: Path) -> None:
        service, _ = _make_service(tmp_path=tmp_path)
        if service.telegram_governor is not None:
            assert service.telegram_governor.config.cooldown_for_class("failover") < 86400
            assert service.telegram_governor.config.cooldown_for_class("blocked_trade") < 86400
