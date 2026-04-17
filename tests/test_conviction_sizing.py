"""Tests for compute_conviction_multiplier — dynamic conviction-based sizing."""
from __future__ import annotations

import pytest

from risk.conviction_sizing import compute_conviction_multiplier, ConvictionSizingResult


def _compute(**kwargs) -> ConvictionSizingResult:
    defaults = dict(
        signal_strength=0.70,
        opportunity_score=0.65,
        setup_score=0.0,
        spread_ratio=0.20,
        session_quality=1.0,
        consecutive_symbol_losses=0,
    )
    defaults.update(kwargs)
    return compute_conviction_multiplier(**defaults)


# ── BLOCKED ────────────────────────────────────────────────────────────────────

def test_blocked_on_4_consecutive_losses():
    result = _compute(consecutive_symbol_losses=4)
    assert result.multiplier == 0.0
    assert result.conviction_label == "BLOCKED"
    assert result.size_label == "bloqueado"


def test_blocked_on_5_consecutive_losses():
    result = _compute(consecutive_symbol_losses=5)
    assert result.multiplier == 0.0
    assert result.conviction_label == "BLOCKED"


# ── HIGH conviction ────────────────────────────────────────────────────────────

def test_high_conviction_strong_signal():
    result = _compute(signal_strength=0.80, opportunity_score=0.75, setup_score=0.05)
    assert result.multiplier >= 1.05
    assert result.conviction_label == "HIGH"
    assert result.size_label == "alto"


def test_high_conviction_multiplier_capped_at_1_25():
    result = _compute(signal_strength=1.0, opportunity_score=1.0, setup_score=0.15)
    assert result.multiplier <= 1.25


# ── MEDIUM conviction ──────────────────────────────────────────────────────────

def test_medium_conviction_mid_range_signal():
    result = _compute(signal_strength=0.55, opportunity_score=0.55)
    assert 0.65 <= result.multiplier < 1.05
    assert result.conviction_label == "MEDIUM"


# ── LOW conviction ─────────────────────────────────────────────────────────────

def test_low_conviction_weak_signal():
    result = _compute(signal_strength=0.10, opportunity_score=0.30)
    assert result.multiplier < 0.65
    assert result.conviction_label == "LOW"
    assert result.size_label == "mínimo"


def test_low_conviction_very_weak_signal():
    result = _compute(signal_strength=0.05, opportunity_score=0.10)
    assert result.multiplier <= 0.25


# ── Consecutive losses hard cap ────────────────────────────────────────────────

def test_2_consecutive_losses_caps_at_0_50():
    result = _compute(signal_strength=0.90, opportunity_score=0.90, consecutive_symbol_losses=2)
    assert result.multiplier <= 0.50
    assert result.conviction_label == "LOW"


def test_3_consecutive_losses_caps_at_0_50():
    result = _compute(signal_strength=0.90, consecutive_symbol_losses=3)
    assert result.multiplier <= 0.50


def test_1_consecutive_loss_no_hard_cap():
    result = _compute(signal_strength=0.80, opportunity_score=0.80, consecutive_symbol_losses=1)
    # 1 loss → no loss_cap of 0.50; should be above LOW threshold
    assert result.multiplier > 0.50


# ── Spread cap ────────────────────────────────────────────────────────────────

def test_spread_above_80pct_block_caps_at_0_75():
    result = _compute(signal_strength=0.90, spread_ratio=0.85)
    assert result.multiplier <= 0.75


def test_spread_at_block_caps_at_0_50():
    result = _compute(signal_strength=0.90, spread_ratio=1.0)
    assert result.multiplier <= 0.50


def test_spread_above_55pct_caps_at_0_90():
    result = _compute(signal_strength=0.90, opportunity_score=0.90, spread_ratio=0.60)
    assert result.multiplier <= 0.90


def test_low_spread_no_cap():
    result = _compute(signal_strength=0.90, opportunity_score=0.90, spread_ratio=0.20)
    assert result.multiplier >= 1.05  # high conviction, no cap from spread


# ── Session quality cap ────────────────────────────────────────────────────────

def test_dead_session_reduces_multiplier():
    result_dead = _compute(signal_strength=0.80, session_quality=0.0)
    result_live = _compute(signal_strength=0.80, session_quality=1.0)
    assert result_dead.multiplier <= result_live.multiplier


def test_active_session_cap_is_1_25():
    result = _compute(signal_strength=0.90, opportunity_score=0.90, session_quality=1.0, spread_ratio=0.10)
    assert result.multiplier <= 1.25


# ── Setup score nudge ─────────────────────────────────────────────────────────

def test_positive_setup_score_increases_multiplier():
    base = _compute(signal_strength=0.55, opportunity_score=0.55, setup_score=0.0)
    boosted = _compute(signal_strength=0.55, opportunity_score=0.55, setup_score=0.10)
    assert boosted.multiplier >= base.multiplier


def test_negative_setup_score_decreases_multiplier():
    base = _compute(signal_strength=0.60, opportunity_score=0.60, setup_score=0.0)
    penalised = _compute(signal_strength=0.60, opportunity_score=0.60, setup_score=-0.20)
    assert penalised.multiplier <= base.multiplier


# ── Audit payload ─────────────────────────────────────────────────────────────

def test_audit_payload_keys_present():
    result = _compute()
    keys = {"signal_strength", "opportunity_score", "setup_score", "spread_ratio",
            "session_quality", "consecutive_symbol_losses", "multiplier", "conviction_label"}
    assert keys.issubset(result.audit_payload.keys())


# ── Result dataclass ──────────────────────────────────────────────────────────

def test_result_is_frozen_dataclass():
    result = _compute()
    with pytest.raises((AttributeError, TypeError)):
        result.multiplier = 999.0  # type: ignore[misc]


def test_multiplier_always_in_range():
    for s in [0.0, 0.1, 0.3, 0.5, 0.7, 0.9, 1.0]:
        for losses in range(6):
            result = _compute(signal_strength=s, consecutive_symbol_losses=losses)
            assert 0.0 <= result.multiplier <= 1.25, (
                f"multiplier={result.multiplier} out of range for signal={s}, losses={losses}"
            )
