"""Dynamic conviction-based position sizing multiplier.

Computes a risk_pct multiplier (0.25 – 1.25) from signal quality, context,
and historical setup performance.  The result is applied conservatively:
it can only LOWER the base risk_pct (multiplier > 1.0 is allowed but capped
so the hard daily/drawdown limits remain the true ceiling).

Design rules
────────────
HIGH conviction  (signal >= 0.65, opp >= 0.60, clean history)  → 1.10 – 1.25x
MEDIUM conviction (middle range)                                 → 0.70 – 1.00x
LOW conviction    (weak signal, bad context)                     → 0.25 – 0.50x
BLOCKED           (4+ consecutive losses on symbol)              → 0.0x

Additional caps:
- spread > 80 % of block threshold  → cap at 0.75x
- session_quality < 0.5 (e.g. dead session) → cap at 0.85x
- consecutive losses >= 2 → hard cap at 0.50x
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class ConvictionSizingResult:
    multiplier: float       # applied to base risk_pct; range 0.0 – 1.25
    conviction_label: str   # LOW | MEDIUM | HIGH | BLOCKED
    size_label: str         # mínimo | estándar | alto | bloqueado
    reason: str             # one-line human-readable summary
    audit_payload: dict[str, Any]


# ── public function ───────────────────────────────────────────────────────────

def compute_conviction_multiplier(
    *,
    signal_strength: float,
    opportunity_score: float = 0.5,
    setup_score: float = 0.0,
    spread_ratio: float,              # spread_points / spread_block_threshold
    session_quality: float,           # 1.0 = active, 0.0 = blocked
    consecutive_symbol_losses: int,
) -> ConvictionSizingResult:
    """Return a bounded sizing multiplier and conviction metadata."""

    s = max(0.0, min(float(signal_strength), 1.0))
    opp = max(0.0, min(float(opportunity_score), 1.0))
    setup = max(-0.25, min(float(setup_score), 0.15))
    spread = max(0.0, float(spread_ratio))
    session = max(0.0, min(float(session_quality), 1.0))
    consec = int(consecutive_symbol_losses)

    # --- Hard block on excessive consecutive losses ---
    if consec >= 4:
        return ConvictionSizingResult(
            multiplier=0.0,
            conviction_label="BLOCKED",
            size_label="bloqueado",
            reason=f"símbolo bloqueado: {consec} pérdidas consecutivas",
            audit_payload=_audit(s, opp, setup, spread, session, consec, 0.0, "BLOCKED"),
        )

    # --- Base score: blend signal (60 %) + opportunity (40 %) ---
    base = s * 0.60 + opp * 0.40

    # --- Setup history nudge ---
    adjusted = base + setup

    # --- Spread cap ---
    if spread >= 1.0:
        spread_cap = 0.50
    elif spread >= 0.80:
        spread_cap = 0.75
    elif spread >= 0.55:
        spread_cap = 0.90
    else:
        spread_cap = 1.25  # no cap

    # --- Session quality cap ---
    session_cap = 0.75 + session * 0.50   # 0.75 dead → 1.25 active

    # --- Consecutive losses hard cap (2 – 3 losses) ---
    loss_cap = 0.50 if consec >= 2 else 1.25

    # --- Derive raw multiplier from adjusted score ---
    raw = _score_to_multiplier(adjusted)

    # --- Apply caps (most restrictive wins) ---
    multiplier = min(raw, spread_cap, session_cap, loss_cap, 1.25)
    multiplier = max(0.0, multiplier)

    # --- Label ---
    if multiplier >= 1.05:
        conviction_label = "HIGH"
        size_label = "alto"
        reason = f"alta convicción: señal={s:.2f} opp={opp:.2f}"
    elif multiplier >= 0.65:
        conviction_label = "MEDIUM"
        size_label = "estándar"
        reason = f"convicción media: señal={s:.2f} opp={opp:.2f}"
    else:
        conviction_label = "LOW"
        size_label = "mínimo"
        if consec >= 2:
            reason = f"tamaño reducido: {consec} pérdidas consecutivas"
        elif spread >= 0.80:
            reason = f"baja convicción: spread alto ({spread:.0%} del límite)"
        elif s < 0.30:
            reason = f"baja convicción: señal débil ({s:.2f})"
        else:
            reason = f"baja convicción: señal={s:.2f} opp={opp:.2f}"

    return ConvictionSizingResult(
        multiplier=multiplier,
        conviction_label=conviction_label,
        size_label=size_label,
        reason=reason,
        audit_payload=_audit(s, opp, setup, spread, session, consec, multiplier, conviction_label),
    )


# ── helpers ───────────────────────────────────────────────────────────────────

def _score_to_multiplier(score: float) -> float:
    """Map a [0,1] quality score to discrete multiplier tiers."""
    if score >= 0.72:
        return 1.25
    if score >= 0.60:
        return 1.10
    if score >= 0.48:
        return 0.90
    if score >= 0.35:
        return 0.70
    if score >= 0.22:
        return 0.50
    return 0.25


def _audit(s: float, opp: float, setup: float, spread: float, session: float,
           consec: int, multiplier: float, label: str) -> dict[str, Any]:
    return {
        "signal_strength": s,
        "opportunity_score": opp,
        "setup_score": setup,
        "spread_ratio": spread,
        "session_quality": session,
        "consecutive_symbol_losses": consec,
        "multiplier": multiplier,
        "conviction_label": label,
    }


__all__ = ["ConvictionSizingResult", "compute_conviction_multiplier"]
