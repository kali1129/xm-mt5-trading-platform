"""Dry-run validation — 3 trade scenarios.

Scenarios:
  1. WIN  — signal fires, order filled, price hits TP, trade closes with profit
  2. LOSS — signal fires, order filled, price hits SL, trade closes with loss
  3. KILL SWITCH — cumulative daily loss reaches 10% → all new entries blocked

All assertions confirm:
  - Telegram messages are correctly formatted per LOGGER group rules
  - MT5 receives orders with SL+TP on every non-HOLD action
  - Kill switch halts execution on scenario 3
  - Memory layer writes correct CLAUDE.md entries

Run with:  pytest tests/test_dry_run_scenarios.py -v
"""

from __future__ import annotations

import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import tempfile
from pathlib import Path
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch
import pytest

from integrations.slot_groups import (
    NewsGroupState,
    MarketGroupState,
    DecisionGroupState,
    normalize_news_output,
    build_market_output,
    normalize_decision_output,
    build_execution_payload,
    format_logger_event,
    is_high_news_blackout_active,
)
from monitoring.memory_layer import write_trade_memory, write_daily_summary, read_memory_context
from risk.trailing_stop import TrailingStopManager


# ─────────────────────────────────────────────────────────────────────────────
# Fixtures
# ─────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def tmp_root(tmp_path):
    return tmp_path


@pytest.fixture
def news_state():
    return NewsGroupState()


@pytest.fixture
def market_state():
    return MarketGroupState()


@pytest.fixture
def decision_state():
    return DecisionGroupState()


# ─────────────────────────────────────────────────────────────────────────────
# SCENARIO 1: WIN TRADE
# ─────────────────────────────────────────────────────────────────────────────

class TestScenario1Win:
    """Full win trade cycle: signal → order → TP hit → close → Telegram → memory."""

    def test_news_group_emits_bull_signal(self, news_state):
        raw = {"asset": "BTCUSD", "impact": "HIGH", "bias": "BULL", "deviation": True}
        out = normalize_news_output(raw, news_state)
        assert out is not None
        assert out["impact"] == "HIGH"
        assert out["bias"] == "BULL"
        assert out["deviation"] is True

    def test_low_impact_returns_none(self, news_state):
        raw = {"asset": "BTCUSD", "impact": "LOW", "bias": "BULL", "deviation": False}
        out = normalize_news_output(raw, news_state)
        assert out is None, "LOW impact news must return None (skip rule)"

    def test_market_group_emits_up_trend(self, market_state):
        out = build_market_output(
            price=74215.0,
            spread_points=5000.0,
            rsi=62.0,
            atr=150.0,
            normalized_trend_gap=0.0005,  # positive → UP
            max_spread_points=8000.0,
            session_open=True,
            state=market_state,
        )
        assert out is not None
        assert out["trend"] == "UP"
        assert out["price"] == 74215.0
        assert out["rsi14"] == 62.0

    def test_market_group_null_on_high_spread(self, market_state):
        out = build_market_output(
            price=74215.0,
            spread_points=9000.0,  # > 8000 max
            rsi=62.0,
            atr=150.0,
            normalized_trend_gap=0.0005,
            max_spread_points=8000.0,
            session_open=True,
            state=market_state,
        )
        assert out is None, "High spread must return None (MARKET filter rule)"

    def test_decision_group_buy_with_valid_rr(self, decision_state, news_state):
        raw = {"action": "BUY", "sl_pips": 100.0, "tp_pips": 200.0, "lot_size": 0.02}
        out = normalize_decision_output(
            raw,
            news_state=news_state,
            balance=100.0,
            price=74215.0,
            state=decision_state,
        )
        assert out is not None
        assert out["action"] == "BUY"
        assert out["rr"] >= 1.8, f"RR {out['rr']} must be >= 1.8"
        assert out["lot_size"] >= 0.01

    def test_execution_payload_has_sl_tp(self):
        decision = {"action": "BUY", "sl_pips": 100.0, "tp_pips": 200.0, "lot_size": 0.02}
        payload = build_execution_payload(decision, current_price=74215.0, symbol="BTCUSD")
        assert payload is not None
        assert payload["bridge_action"] == "BUY"
        assert payload["stop_loss"] < payload["entry_price"], "SL must be below entry for BUY"
        assert payload["take_profit"] > payload["entry_price"], "TP must be above entry for BUY"
        assert payload["stop_loss"] is not None
        assert payload["take_profit"] is not None

    def test_logger_trade_open_format(self):
        msg = format_logger_event("trade_open", {
            "symbol": "BTCUSD", "direction": "BUY",
            "entry_price": 74215.0, "stop_loss": 74115.0,
            "take_profit": 74415.0, "lot_size": 0.02,
        })
        assert msg is not None
        assert "OPEN" in msg
        assert "BTCUSD" in msg
        assert "BUY" in msg
        # Single line — no newlines
        assert "\n" not in msg.strip(), "LOGGER event must be single line"

    def test_logger_trade_close_win_format(self):
        msg = format_logger_event("trade_close", {
            "symbol": "BTCUSD", "direction": "BUY",
            "exit_price": 74415.0, "pnl_usd": 4.0,
        })
        assert msg is not None
        assert "CLOSE" in msg
        assert "WIN" in msg
        assert "+4.00" in msg

    def test_memory_layer_writes_win_trade(self, tmp_root):
        write_trade_memory(
            tmp_root,
            symbol="BTCUSD",
            direction="BUY",
            entry_price=74215.0,
            exit_price=74415.0,
            stop_loss=74115.0,
            take_profit=74415.0,
            pnl_usd=4.0,
            signal_reason="ema_crossover_rsi62",
        )
        claude_md = (tmp_root / "CLAUDE.md").read_text(encoding="utf-8")
        assert "WIN" in claude_md
        assert "BTCUSD" in claude_md
        assert "+4.00" in claude_md

    def test_trailing_stop_activates_at_1_1(self):
        manager = TrailingStopManager()
        manager.register_position(
            ticket="T001",
            symbol="BTCUSD",
            direction="BUY",
            entry_price=74000.0,
            stop_loss=73900.0,   # sl_distance = 100
            take_profit=74200.0,
        )
        # Below activation (74100): no update
        updates = manager.process_tick(74050.0, "BTCUSD")
        assert updates == []

        # At activation (74100 = entry + sl_distance): SL moves
        updates = manager.process_tick(74100.0, "BTCUSD")
        assert len(updates) == 1
        assert updates[0]["ticket"] == "T001"
        new_sl = updates[0]["new_sl"]
        assert new_sl > 73900.0, "SL must move upward on activation"
        assert new_sl == pytest.approx(74000.0, abs=1.0), "SL should move to ~entry (breakeven)"


# ─────────────────────────────────────────────────────────────────────────────
# SCENARIO 2: LOSS TRADE
# ─────────────────────────────────────────────────────────────────────────────

class TestScenario2Loss:
    """Loss trade cycle: signal → order → SL hit → close → Telegram → memory."""

    def test_decision_group_enforces_rr_floor(self, decision_state, news_state):
        # Provide poor RR (1:1 = 1.0 < 1.8 minimum)
        raw = {"action": "SELL", "sl_pips": 100.0, "tp_pips": 100.0, "lot_size": 0.02}
        out = normalize_decision_output(
            raw,
            news_state=news_state,
            balance=100.0,
            price=74215.0,
            state=decision_state,
        )
        assert out is not None
        assert out["action"] == "SELL"
        # TP must have been scaled up to meet 1.8 floor
        assert out["tp_pips"] >= 100.0 * 1.8, "tp_pips must be scaled to meet RR floor"
        assert out["rr"] >= 1.8

    def test_execution_sl_hit_telegram(self):
        msg = format_logger_event("sl_hit", {
            "symbol": "BTCUSD",
            "pnl_usd": -2.0,
        })
        assert msg is not None
        assert "SL HIT" in msg
        assert "BTCUSD" in msg
        assert "-2.00" in msg
        assert "\n" not in msg.strip()

    def test_memory_layer_writes_loss_trade(self, tmp_root):
        write_trade_memory(
            tmp_root,
            symbol="BTCUSD",
            direction="SELL",
            entry_price=74215.0,
            exit_price=74315.0,
            stop_loss=74315.0,
            take_profit=74015.0,
            pnl_usd=-2.0,
            signal_reason="ema_crossover_rsi41",
        )
        claude_md = (tmp_root / "CLAUDE.md").read_text(encoding="utf-8")
        assert "LOSS" in claude_md
        assert "-2.00" in claude_md

    def test_execution_payload_sell_has_correct_sl_tp(self):
        decision = {"action": "SELL", "sl_pips": 100.0, "tp_pips": 180.0, "lot_size": 0.02}
        payload = build_execution_payload(decision, current_price=74215.0, symbol="BTCUSD")
        assert payload is not None
        assert payload["stop_loss"] > payload["entry_price"], "SL must be above entry for SELL"
        assert payload["take_profit"] < payload["entry_price"], "TP must be below entry for SELL"

    def test_hold_produces_no_execution_payload(self):
        decision = {"action": "HOLD", "sl_pips": 0.0, "tp_pips": 0.0, "lot_size": 0.0}
        payload = build_execution_payload(decision, current_price=74215.0, symbol="BTCUSD")
        assert payload is None, "HOLD must not generate an execution payload"

    def test_execution_raises_if_sl_missing(self):
        decision = {"action": "BUY", "sl_pips": 0.0, "tp_pips": 200.0, "lot_size": 0.02}
        with pytest.raises(ValueError, match="SL .* mandatory"):
            build_execution_payload(decision, current_price=74215.0, symbol="BTCUSD")


# ─────────────────────────────────────────────────────────────────────────────
# SCENARIO 3: KILL SWITCH (10% daily loss)
# ─────────────────────────────────────────────────────────────────────────────

class TestScenario3KillSwitch:
    """10% daily loss triggers kill switch — all new entries blocked."""

    def test_10pct_daily_loss_exceeds_threshold(self):
        """Confirm the 10% threshold is configured correctly in live.yaml."""
        import yaml
        config_path = Path(__file__).parent.parent / "config" / "live.yaml"
        with open(config_path) as f:
            config = yaml.safe_load(f)
        assert config["risk"]["max_daily_loss_pct"] == pytest.approx(0.10), \
            "max_daily_loss_pct must be 0.10 (10%) in live.yaml"

    def test_drawdown_guard_blocks_at_10pct(self):
        from risk.drawdown_guard import evaluate_drawdown_guard
        from common.models import AccountSnapshot
        from settings.models import RiskSettings

        settings = MagicMock(spec=RiskSettings)
        settings.max_daily_loss_pct = 0.10
        settings.max_drawdown_pct = 0.15
        settings.max_consecutive_losses = 3
        settings.cooldown_after_loss_minutes = 0

        account = MagicMock(spec=AccountSnapshot)
        account.day_start_equity = 100.0
        account.equity = 89.0        # 11% daily loss → exceeds 10%
        account.balance = 89.0
        account.peak_equity = 100.0
        account.consecutive_losses = 1
        account.last_loss_at = None

        result = evaluate_drawdown_guard(
            account=account,
            settings=settings,
            as_of=datetime.now(tz=UTC),
        )
        assert result.blocked is True
        assert "MAX_DAILY_LOSS_REACHED" in result.reason_codes, \
            "Must block with MAX_DAILY_LOSS_REACHED when daily loss >= 10%"

    def test_drawdown_guard_allows_below_10pct(self):
        from risk.drawdown_guard import evaluate_drawdown_guard
        from common.models import AccountSnapshot
        from settings.models import RiskSettings

        settings = MagicMock(spec=RiskSettings)
        settings.max_daily_loss_pct = 0.10
        settings.max_drawdown_pct = 0.15
        settings.max_consecutive_losses = 3
        settings.cooldown_after_loss_minutes = 0

        account = MagicMock(spec=AccountSnapshot)
        account.day_start_equity = 100.0
        account.equity = 95.0        # 5% daily loss → within 10%
        account.balance = 95.0
        account.peak_equity = 100.0
        account.consecutive_losses = 1
        account.last_loss_at = None

        result = evaluate_drawdown_guard(
            account=account,
            settings=settings,
            as_of=datetime.now(tz=UTC),
        )
        assert result.blocked is False
        assert "MAX_DAILY_LOSS_REACHED" not in result.reason_codes

    def test_news_blackout_blocks_decision_after_high_news(self, news_state, decision_state):
        """HIGH news → DECISION group blocks for 30s blackout window."""
        # Emit a HIGH news event (sets last_high_impact_at = now)
        raw_news = {"asset": "BTCUSD", "impact": "HIGH", "bias": "BULL", "deviation": True}
        normalize_news_output(raw_news, news_state)

        # Immediately try to make a decision → must be blocked
        raw_decision = {"action": "BUY", "sl_pips": 100.0, "tp_pips": 200.0, "lot_size": 0.02}
        out = normalize_decision_output(
            raw_decision,
            news_state=news_state,
            balance=100.0,
            price=74215.0,
            state=decision_state,
        )
        assert out is not None
        assert out["action"] == "HOLD", "Must HOLD within 30s of HIGH news event"

    def test_memory_layer_daily_summary_with_kill_switch(self, tmp_root):
        write_daily_summary(
            tmp_root,
            date="2026-04-15",
            total_trades=5,
            wins=1,
            total_pnl_usd=-10.50,
            avg_rr=0.8,
            max_single_loss_usd=2.50,
            kill_switch_triggered=True,
        )
        claude_md = (tmp_root / "CLAUDE.md").read_text(encoding="utf-8")
        assert "YES" in claude_md, "kill_switch=YES must appear in daily summary"
        assert "-10.50" in claude_md
        assert "20%" in claude_md  # win rate 1/5

    def test_logger_daily_summary_format(self):
        msg = format_logger_event("daily_summary", {
            "trades": 5, "wins": 1,
            "pnl_usd": -10.50,
            "avg_rr": 0.8,
        })
        assert msg is not None
        assert "DAY END" in msg
        assert "trades=5" in msg
        assert "-10.50" in msg
        assert "\n" not in msg.strip()

    def test_logger_filters_non_loggable_events(self):
        """heartbeat and other events must NOT be sent."""
        for evt in ["heartbeat", "failover", "live_summary", "blocked_trade"]:
            msg = format_logger_event(evt, {})
            assert msg is None, f"Event '{evt}' must be filtered by LOGGER group"


# ─────────────────────────────────────────────────────────────────────────────
# RISK PARAM VALIDATION
# ─────────────────────────────────────────────────────────────────────────────

class TestRiskParamValidation:
    """Confirm all risk params are wired correctly for $100 demo."""

    def test_live_config_risk_params(self):
        import yaml
        config_path = Path(__file__).parent.parent / "config" / "live.yaml"
        with open(config_path) as f:
            config = yaml.safe_load(f)
        risk = config["risk"]
        assert risk["max_risk_per_trade_pct"] == pytest.approx(0.02), "2% risk per trade"
        assert risk["max_daily_loss_pct"] == pytest.approx(0.10), "10% daily loss kill switch"
        assert risk["reward_to_risk"] >= 1.8, "RR >= 1.8"

    def test_2pct_risk_on_100_balance(self, news_state, decision_state):
        """With $100 balance, 2% risk = $2. Lot size must respect this."""
        raw = {"action": "BUY", "sl_pips": 100.0, "tp_pips": 200.0, "lot_size": 5.0}
        out = normalize_decision_output(
            raw,
            news_state=news_state,
            balance=100.0,
            price=74215.0,
            state=decision_state,
        )
        # Max risk: 2% of $100 = $2. sl_pips=100, pip_value=1 → max_lots = $2/(100*1) = 0.02
        assert out is not None
        assert out["lot_size"] <= 0.02, f"Lot {out['lot_size']} exceeds 2% risk cap on $100"


# ─────────────────────────────────────────────────────────────────────────────
# MEMORY LAYER CONTEXT READ
# ─────────────────────────────────────────────────────────────────────────────

class TestMemoryLayer:
    """CLAUDE.md round-trip and context extraction."""

    def test_read_context_empty_if_no_file(self, tmp_root):
        ctx = read_memory_context(tmp_root)
        assert ctx == ""

    def test_context_stays_under_300_tokens(self, tmp_root):
        # Write 20 trades to memory
        for i in range(20):
            write_trade_memory(
                tmp_root,
                symbol="BTCUSD",
                direction="BUY" if i % 2 == 0 else "SELL",
                entry_price=74000.0 + i,
                exit_price=74200.0 + i,
                stop_loss=73900.0 + i,
                take_profit=74200.0 + i,
                pnl_usd=2.0 if i % 2 == 0 else -1.5,
                signal_reason=f"test_signal_{i}",
            )
        ctx = read_memory_context(tmp_root, n_days=7)
        # Rough token estimate: 4 chars ≈ 1 token
        approx_tokens = len(ctx) / 4
        assert approx_tokens <= 300, f"Context ~{approx_tokens:.0f} tokens exceeds 300-token budget"
