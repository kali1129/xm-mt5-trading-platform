"""Helpers for repeatable supervised-demo quality scoring."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal


CheckStatus = Literal["pass", "partial", "unknown", "fail"]

STATUS_POINTS: dict[CheckStatus, float] = {
    "pass": 1.0,
    "partial": 0.65,
    "unknown": 0.4,
    "fail": 0.0,
}


def utc_now() -> datetime:
    return datetime.now(UTC)


def make_check(
    name: str,
    status: CheckStatus,
    evidence: str,
    *,
    recommendation: str | None = None,
    blocker: bool = False,
    weight: float = 1.0,
) -> dict[str, Any]:
    return {
        "name": name,
        "status": status,
        "evidence": evidence,
        "recommendation": recommendation,
        "blocker": blocker,
        "weight": weight,
    }


def score_category(name: str, checks: list[dict[str, Any]]) -> dict[str, Any]:
    total_weight = sum(max(float(check.get("weight", 1.0)), 0.0) for check in checks) or 1.0
    weighted_points = sum(
        STATUS_POINTS[str(check.get("status", "unknown"))] * max(float(check.get("weight", 1.0)), 0.0)
        for check in checks
    )
    strengths = [str(check.get("evidence")) for check in checks if str(check.get("status")) == "pass"]
    weaknesses = [
        str(check.get("evidence"))
        for check in checks
        if str(check.get("status")) in {"partial", "unknown", "fail"}
    ]
    blockers = [
        str(check.get("evidence"))
        for check in checks
        if bool(check.get("blocker")) and str(check.get("status")) != "pass"
    ]
    next_actions: list[str] = []
    seen: set[str] = set()
    for check in checks:
        recommendation = check.get("recommendation")
        if str(check.get("status")) == "pass" or not recommendation:
            continue
        recommendation_text = str(recommendation)
        if recommendation_text in seen:
            continue
        seen.add(recommendation_text)
        next_actions.append(recommendation_text)
    return {
        "name": name,
        "score": round((weighted_points / total_weight) * 10.0, 1),
        "strengths": strengths,
        "weaknesses": weaknesses,
        "blockers": blockers,
        "recommended_next_actions": next_actions,
        "checks": checks,
    }


def determine_overall_rating(
    *,
    overall_score: float,
    startup_has_errors: bool,
    validation_has_errors: bool,
    hard_block_active: bool,
    new_entries_allowed: bool,
) -> str:
    if startup_has_errors or validation_has_errors:
        return "NOT READY"
    if hard_block_active and not new_entries_allowed:
        return "NOT READY"
    if overall_score >= 8.8:
        return "DEMO STRONG"
    if overall_score >= 7.0:
        return "SUPERVISED DEMO READY"
    return "NOT READY"


def determine_unattended_readiness(
    *,
    current_mode: str,
    manual_terminal_mode: str | None,
    hard_block_active: bool,
    monitoring_only: bool,
    autostart_tasks_ok: bool,
) -> str:
    if (
        current_mode == "REAL"
        or manual_terminal_mode == "MANUAL_CONNECTED_TERMINAL_MODE"
        or hard_block_active
        or monitoring_only
        or not autostart_tasks_ok
    ):
        return "NOT READY FOR UNATTENDED"
    return "SUPERVISED DEMO READY"


def render_quality_report(report: dict[str, Any]) -> str:
    lines = [
        f"XM MT5 quality assessment for mode={report.get('mode', 'unknown')}",
        f"Generated at: {report.get('generated_at', '')}",
        f"Overall score: {float(report.get('overall_score', 0.0)):.1f}/10",
        f"Overall rating: {report.get('overall_rating', 'UNKNOWN')}",
        f"Unattended readiness: {report.get('unattended_readiness', 'UNKNOWN')}",
        "",
        "Current runtime:",
    ]
    runtime = report.get("current_runtime", {})
    if isinstance(runtime, dict):
        lines.extend(
            [
                f"- Mode: {runtime.get('mode', 'UNKNOWN')}",
                f"- Symbol/timeframe: {runtime.get('symbol', 'UNKNOWN')} {runtime.get('timeframe', 'UNKNOWN')}",
                f"- New entries allowed: {'YES' if runtime.get('new_entries_allowed') else 'NO'}",
                f"- Monitoring only: {'YES' if runtime.get('monitoring_only') else 'NO'}",
                f"- Hard block: {'YES' if runtime.get('hard_block_active') else 'NO'}",
                f"- Contextual posture: {runtime.get('contextual_posture', 'UNKNOWN')}",
                f"- Operator action: {runtime.get('operator_action', 'N/A')}",
                f"- Spread now: {runtime.get('spread_points', 'UNKNOWN')}",
                f"- Spread reduce/block: {runtime.get('reduce_spread_points', 'UNKNOWN')} / {runtime.get('block_spread_points', 'UNKNOWN')}",
            ]
        )
    lines.append("")
    lines.append("Category scores:")
    for category in report.get("categories", []):
        if not isinstance(category, dict):
            continue
        lines.append(f"- {category.get('name', 'UNKNOWN')}: {float(category.get('score', 0.0)):.1f}/10")
        strengths = category.get("strengths", [])
        weaknesses = category.get("weaknesses", [])
        blockers = category.get("blockers", [])
        actions = category.get("recommended_next_actions", [])
        if strengths:
            lines.append(f"  Strengths: {'; '.join(str(item) for item in strengths[:3])}")
        if weaknesses:
            lines.append(f"  Weaknesses: {'; '.join(str(item) for item in weaknesses[:3])}")
        if blockers:
            lines.append(f"  Blockers: {'; '.join(str(item) for item in blockers[:3])}")
        if actions:
            lines.append(f"  Next actions: {'; '.join(str(item) for item in actions[:3])}")
    for section_name, key in (
        ("What the bot is good at", "what_the_bot_is_good_at"),
        ("What still limits it", "what_still_limits_it"),
        ("What to watch during next supervised session", "what_to_watch_during_next_supervised_session"),
    ):
        lines.append("")
        lines.append(f"{section_name}:")
        for item in report.get(key, []):
            lines.append(f"- {item}")
    lines.append("")
    lines.append("Readiness notes:")
    lines.append(f"- Software quality: {report.get('software_quality_summary', '')}")
    lines.append(f"- Operational readiness: {report.get('operational_readiness_summary', '')}")
    lines.append(f"- Trading-context quality: {report.get('trading_context_quality_summary', '')}")
    lines.append(f"- Profitability: {report.get('profitability_note', '')}")
    if report.get("report_json_path"):
        lines.append(f"- Report JSON: {report.get('report_json_path')}")
    if report.get("report_text_path"):
        lines.append(f"- Report text: {report.get('report_text_path')}")
    return "\n".join(lines)
