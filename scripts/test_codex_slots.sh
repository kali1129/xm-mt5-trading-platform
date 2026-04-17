#!/usr/bin/env bash
# =============================================================================
# test_codex_slots.sh — XM Bot Codex slot login verification
#
# Run from WSL/Kali after logging in all 40 slots:
#   bash /mnt/c/Users/Anderson\ Lora/bugbounty/xm-mt5-trading-platform/scripts/test_codex_slots.sh
#
# Output: PASS/FAIL per slot, then a combined summary.
# =============================================================================
set -uo pipefail

PASS=0
FAIL=0
FAIL_LIST=()
TOTAL=40

_check_slot() {
  local label="$1"
  local codex_home="$2"
  local output
  output=$(CODEX_HOME="$codex_home" codex login status 2>&1)
  local exit_code=$?
  # codex login status prints "Logged in" or similar on success
  if echo "$output" | grep -qi "logged in\|authenticated\|active\|ok"; then
    echo "  [PASS] $label"
    PASS=$((PASS + 1))
  elif [ $exit_code -eq 0 ]; then
    echo "  [PASS] $label (exit 0)"
    PASS=$((PASS + 1))
  else
    echo "  [FAIL] $label — $(echo "$output" | head -1)"
    FAIL=$((FAIL + 1))
    FAIL_LIST+=("$label")
  fi
}

echo ""
echo "============================================================"
echo "  XM Bot — Codex Slot Login Tests (40 slots)"
echo "  $(date -u '+%Y-%m-%d %H:%M:%S UTC')"
echo "============================================================"

# ── NEWS ─────────────────────────────────────────────────────────────────────
echo ""
echo "[ NEWS — 5 slots ]"
_check_slot "news-slot1" "/mnt/c/Users/Anderson Lora/.codex-xmbot-news-slot1"
_check_slot "news-slot2" "/mnt/c/Users/Anderson Lora/.codex-xmbot-news-slot2"
_check_slot "news-slot3" "/mnt/c/Users/Anderson Lora/.codex-xmbot-news-slot3"
_check_slot "news-slot4" "/mnt/c/Users/Anderson Lora/.codex-xmbot-news-slot4"
_check_slot "news-slot5" "/mnt/c/Users/Anderson Lora/.codex-xmbot-news-slot5"

# ── ANALYSIS ─────────────────────────────────────────────────────────────────
echo ""
echo "[ ANALYSIS — 5 slots ]"
_check_slot "analysis-slot1" "/mnt/c/Users/Anderson Lora/.codex-xmbot-analysis-slot1"
_check_slot "analysis-slot2" "/mnt/c/Users/Anderson Lora/.codex-xmbot-analysis-slot2"
_check_slot "analysis-slot3" "/mnt/c/Users/Anderson Lora/.codex-xmbot-analysis-slot3"
_check_slot "analysis-slot4" "/mnt/c/Users/Anderson Lora/.codex-xmbot-analysis-slot4"
_check_slot "analysis-slot5" "/mnt/c/Users/Anderson Lora/.codex-xmbot-analysis-slot5"

# ── DECISION ─────────────────────────────────────────────────────────────────
echo ""
echo "[ DECISION — 5 slots ]"
_check_slot "decision-slot1" "/mnt/c/Users/Anderson Lora/.codex-xmbot-decision-slot1"
_check_slot "decision-slot2" "/mnt/c/Users/Anderson Lora/.codex-xmbot-decision-slot2"
_check_slot "decision-slot3" "/mnt/c/Users/Anderson Lora/.codex-xmbot-decision-slot3"
_check_slot "decision-slot4" "/mnt/c/Users/Anderson Lora/.codex-xmbot-decision-slot4"
_check_slot "decision-slot5" "/mnt/c/Users/Anderson Lora/.codex-xmbot-decision-slot5"

# ── SPREAD_REGIME_GATE ───────────────────────────────────────────────────────
echo ""
echo "[ SPREAD_REGIME_GATE — 5 slots ]"
_check_slot "spread-slot1" "/mnt/c/Users/Anderson Lora/.codex-xmbot-spread-slot1"
_check_slot "spread-slot2" "/mnt/c/Users/Anderson Lora/.codex-xmbot-spread-slot2"
_check_slot "spread-slot3" "/mnt/c/Users/Anderson Lora/.codex-xmbot-spread-slot3"
_check_slot "spread-slot4" "/mnt/c/Users/Anderson Lora/.codex-xmbot-spread-slot4"
_check_slot "spread-slot5" "/mnt/c/Users/Anderson Lora/.codex-xmbot-spread-slot5"

# ── REGIME_CLASSIFIER ────────────────────────────────────────────────────────
echo ""
echo "[ REGIME_CLASSIFIER — 5 slots ]"
_check_slot "regime-slot1" "/mnt/c/Users/Anderson Lora/.codex-xmbot-regime-slot1"
_check_slot "regime-slot2" "/mnt/c/Users/Anderson Lora/.codex-xmbot-regime-slot2"
_check_slot "regime-slot3" "/mnt/c/Users/Anderson Lora/.codex-xmbot-regime-slot3"
_check_slot "regime-slot4" "/mnt/c/Users/Anderson Lora/.codex-xmbot-regime-slot4"
_check_slot "regime-slot5" "/mnt/c/Users/Anderson Lora/.codex-xmbot-regime-slot5"

# ── POST_TRADE_DEBRIEF ───────────────────────────────────────────────────────
echo ""
echo "[ POST_TRADE_DEBRIEF — 5 slots ]"
_check_slot "debrief-slot1" "/mnt/c/Users/Anderson Lora/.codex-xmbot-debrief-slot1"
_check_slot "debrief-slot2" "/mnt/c/Users/Anderson Lora/.codex-xmbot-debrief-slot2"
_check_slot "debrief-slot3" "/mnt/c/Users/Anderson Lora/.codex-xmbot-debrief-slot3"
_check_slot "debrief-slot4" "/mnt/c/Users/Anderson Lora/.codex-xmbot-debrief-slot4"
_check_slot "debrief-slot5" "/mnt/c/Users/Anderson Lora/.codex-xmbot-debrief-slot5"

# ── STOP_TP_ADVISOR ──────────────────────────────────────────────────────────
echo ""
echo "[ STOP_TP_ADVISOR — 5 slots ]"
_check_slot "stoptp-slot1" "/mnt/c/Users/Anderson Lora/.codex-xmbot-stoptp-slot1"
_check_slot "stoptp-slot2" "/mnt/c/Users/Anderson Lora/.codex-xmbot-stoptp-slot2"
_check_slot "stoptp-slot3" "/mnt/c/Users/Anderson Lora/.codex-xmbot-stoptp-slot3"
_check_slot "stoptp-slot4" "/mnt/c/Users/Anderson Lora/.codex-xmbot-stoptp-slot4"
_check_slot "stoptp-slot5" "/mnt/c/Users/Anderson Lora/.codex-xmbot-stoptp-slot5"

# ── TRADE_SIZING_REVIEW ──────────────────────────────────────────────────────
echo ""
echo "[ TRADE_SIZING_REVIEW — 5 slots ]"
_check_slot "sizing-slot1" "/mnt/c/Users/Anderson Lora/.codex-xmbot-sizing-slot1"
_check_slot "sizing-slot2" "/mnt/c/Users/Anderson Lora/.codex-xmbot-sizing-slot2"
_check_slot "sizing-slot3" "/mnt/c/Users/Anderson Lora/.codex-xmbot-sizing-slot3"
_check_slot "sizing-slot4" "/mnt/c/Users/Anderson Lora/.codex-xmbot-sizing-slot4"
_check_slot "sizing-slot5" "/mnt/c/Users/Anderson Lora/.codex-xmbot-sizing-slot5"

# ── SUMMARY ──────────────────────────────────────────────────────────────────
echo ""
echo "============================================================"
echo "  RESULT: $PASS/$TOTAL slots OK  |  $FAIL failed"
if [ ${#FAIL_LIST[@]} -gt 0 ]; then
  echo ""
  echo "  Failed slots:"
  for f in "${FAIL_LIST[@]}"; do
    echo "    - $f"
  done
fi
echo "============================================================"
echo ""

if [ $FAIL -eq 0 ]; then
  echo "  All $TOTAL slots authenticated. Bot is ready."
  exit 0
else
  echo "  Some slots need login. Run the corresponding .cmd file."
  exit 1
fi
