"""Tests for SetupMemory — per-setup and per-symbol performance tracking."""
from __future__ import annotations

import json
import pytest
from pathlib import Path

from risk.setup_memory import SetupMemory, SetupStats


# ── SetupStats unit tests ──────────────────────────────────────────────────────

def test_setup_stats_initial_win_rate():
    s = SetupStats()
    assert s.win_rate == 0.5
    assert s.total_trades == 0


def test_setup_stats_records_win():
    s = SetupStats()
    s.record(won=True, pnl=10.0)
    assert s.wins == 1
    assert s.losses == 0
    assert s.consecutive_losses == 0
    assert s.win_rate == 1.0


def test_setup_stats_records_loss():
    s = SetupStats()
    s.record(won=False, pnl=-5.0)
    assert s.wins == 0
    assert s.losses == 1
    assert s.consecutive_losses == 1
    assert s.win_rate == 0.0


def test_setup_stats_consecutive_losses_reset_on_win():
    s = SetupStats()
    s.record(won=False, pnl=-5.0)
    s.record(won=False, pnl=-5.0)
    s.record(won=True, pnl=10.0)
    assert s.consecutive_losses == 0


def test_setup_stats_serialization_roundtrip():
    s = SetupStats()
    s.record(won=True, pnl=20.0)
    s.record(won=False, pnl=-10.0)
    d = s.to_dict()
    s2 = SetupStats.from_dict(d)
    assert s2.wins == s.wins
    assert s2.losses == s.losses
    assert s2.total_pnl == s.total_pnl
    assert s2.consecutive_losses == s.consecutive_losses


# ── SetupMemory integration tests ─────────────────────────────────────────────

@pytest.fixture
def mem_path(tmp_path: Path) -> Path:
    return tmp_path / "setup_memory.json"


def test_setup_memory_setup_score_neutral_below_3_trades(mem_path):
    mem = SetupMemory(mem_path)
    mem.record_trade(symbol="BTCUSD", driver="rsi_cross", won=True, pnl=10.0)
    mem.record_trade(symbol="BTCUSD", driver="rsi_cross", won=True, pnl=10.0)
    # Only 2 trades → neutral prior
    assert mem.setup_score("BTCUSD", "rsi_cross") == 0.0


def test_setup_memory_setup_score_negative_low_winrate(mem_path):
    mem = SetupMemory(mem_path)
    for _ in range(5):
        mem.record_trade(symbol="BTCUSD", driver="rsi_cross", won=False, pnl=-5.0)
    score = mem.setup_score("BTCUSD", "rsi_cross")
    assert score < 0.0, f"Expected negative score, got {score}"


def test_setup_memory_setup_score_positive_high_winrate(mem_path):
    mem = SetupMemory(mem_path)
    for _ in range(5):
        mem.record_trade(symbol="BTCUSD", driver="rsi_cross", won=True, pnl=10.0)
    score = mem.setup_score("BTCUSD", "rsi_cross")
    assert score > 0.0, f"Expected positive score, got {score}"


def test_setup_memory_consecutive_losses_tracking(mem_path):
    mem = SetupMemory(mem_path)
    mem.record_trade(symbol="EURUSD", driver="macd", won=False, pnl=-5.0)
    mem.record_trade(symbol="EURUSD", driver="macd", won=False, pnl=-5.0)
    mem.record_trade(symbol="EURUSD", driver="macd", won=False, pnl=-5.0)
    assert mem.symbol_consecutive_losses("EURUSD") == 3


def test_setup_memory_symbol_should_reduce(mem_path):
    mem = SetupMemory(mem_path)
    mem.record_trade(symbol="EURUSD", driver="macd", won=False, pnl=-5.0)
    assert not mem.symbol_should_reduce("EURUSD")
    mem.record_trade(symbol="EURUSD", driver="macd", won=False, pnl=-5.0)
    assert mem.symbol_should_reduce("EURUSD")


def test_setup_memory_symbol_should_block(mem_path):
    mem = SetupMemory(mem_path)
    for _ in range(3):
        mem.record_trade(symbol="EURUSD", driver="macd", won=False, pnl=-5.0)
    assert not mem.symbol_should_block("EURUSD")
    mem.record_trade(symbol="EURUSD", driver="macd", won=False, pnl=-5.0)
    assert mem.symbol_should_block("EURUSD")


def test_setup_memory_consecutive_losses_reset_on_win(mem_path):
    mem = SetupMemory(mem_path)
    for _ in range(3):
        mem.record_trade(symbol="BTCUSD", driver="rsi", won=False, pnl=-5.0)
    mem.record_trade(symbol="BTCUSD", driver="rsi", won=True, pnl=20.0)
    assert mem.symbol_consecutive_losses("BTCUSD") == 0
    assert not mem.symbol_should_reduce("BTCUSD")
    assert not mem.symbol_should_block("BTCUSD")


def test_setup_memory_persists_across_reload(mem_path):
    mem1 = SetupMemory(mem_path)
    mem1.record_trade(symbol="BTCUSD", driver="rsi", won=False, pnl=-5.0)
    mem1.record_trade(symbol="BTCUSD", driver="rsi", won=False, pnl=-5.0)

    mem2 = SetupMemory(mem_path)
    assert mem2.symbol_consecutive_losses("BTCUSD") == 2
    assert mem2.symbol_should_reduce("BTCUSD")


def test_setup_memory_setup_key_and_symbol_key_independent(mem_path):
    mem = SetupMemory(mem_path)
    # 4 losses on one driver for BTCUSD
    for _ in range(4):
        mem.record_trade(symbol="BTCUSD", driver="driver_a", won=False, pnl=-5.0)
    # 0 losses on another driver — but symbol-level tracks ALL
    assert mem.symbol_should_block("BTCUSD")
    # driver_b has no trades yet
    assert mem.setup_score("BTCUSD", "driver_b") == 0.0


def test_setup_memory_history_note_blocked(mem_path):
    mem = SetupMemory(mem_path)
    for _ in range(4):
        mem.record_trade(symbol="BTCUSD", driver="rsi", won=False, pnl=-5.0)
    note = mem.setup_history_note("BTCUSD", "rsi")
    assert "bloqueado" in note or "pérdidas" in note


def test_setup_memory_history_note_streak(mem_path):
    mem = SetupMemory(mem_path)
    for _ in range(2):
        mem.record_trade(symbol="BTCUSD", driver="rsi", won=False, pnl=-5.0)
    note = mem.setup_history_note("BTCUSD", "rsi")
    # 2 losses but < 3 trades on this setup → empty note (neutral prior)
    # The note checks total_trades >= 3 before saying anything
    assert note == ""


def test_setup_memory_history_note_poor_winrate(mem_path):
    mem = SetupMemory(mem_path)
    for _ in range(5):
        mem.record_trade(symbol="BTCUSD", driver="rsi", won=False, pnl=-5.0)
    note = mem.setup_history_note("BTCUSD", "rsi")
    assert "débil" in note or "bloqueado" in note or "racha" in note


def test_setup_memory_corrupt_file_starts_fresh(tmp_path):
    path = tmp_path / "corrupt.json"
    path.write_text("NOT_JSON", encoding="utf-8")
    mem = SetupMemory(path)  # should not raise
    assert mem.symbol_consecutive_losses("BTCUSD") == 0


def test_setup_memory_missing_file_starts_fresh(tmp_path):
    path = tmp_path / "nonexistent.json"
    mem = SetupMemory(path)
    assert mem.setup_score("EURUSD", "signal") == 0.0
