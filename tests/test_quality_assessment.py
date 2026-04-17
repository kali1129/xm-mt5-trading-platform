from __future__ import annotations

import importlib.util
from pathlib import Path

from monitoring.quality_assessment import (
    determine_overall_rating,
    determine_unattended_readiness,
    make_check,
    render_quality_report,
    score_category,
)


SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "run_quality_assessment.py"
SPEC = importlib.util.spec_from_file_location("run_quality_assessment", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
run_quality_assessment = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(run_quality_assessment)


def test_score_category_collects_strengths_weaknesses_and_actions() -> None:
    category = score_category(
        "Telegram control quality",
        [
            make_check("menu", "pass", "Main menu is sectioned."),
            make_check("publisher", "partial", "Two publisher processes were observed.", recommendation="Reduce to one process."),
            make_check("backlog", "fail", "Pending updates are not zero.", recommendation="Clear pending updates.", blocker=True),
        ],
    )

    assert category["score"] == 5.5
    assert "Main menu is sectioned." in category["strengths"]
    assert "Two publisher processes were observed." in category["weaknesses"]
    assert "Pending updates are not zero." in category["blockers"]
    assert category["recommended_next_actions"] == ["Reduce to one process.", "Clear pending updates."]


def test_determine_overall_rating_prefers_supervised_demo_ready_when_safe() -> None:
    rating = determine_overall_rating(
        overall_score=7.8,
        startup_has_errors=False,
        validation_has_errors=False,
        hard_block_active=False,
        new_entries_allowed=True,
    )

    assert rating == "SUPERVISED DEMO READY"


def test_determine_unattended_readiness_blocks_manual_terminal_mode() -> None:
    readiness = determine_unattended_readiness(
        current_mode="DEMO",
        manual_terminal_mode="MANUAL_CONNECTED_TERMINAL_MODE",
        hard_block_active=False,
        monitoring_only=False,
        autostart_tasks_ok=True,
    )

    assert readiness == "NOT READY FOR UNATTENDED"


def test_render_quality_report_includes_runtime_and_scores() -> None:
    text = render_quality_report(
        {
            "mode": "live",
            "generated_at": "2026-04-07T08:00:00+00:00",
            "overall_score": 8.2,
            "overall_rating": "SUPERVISED DEMO READY",
            "unattended_readiness": "NOT READY FOR UNATTENDED",
            "current_runtime": {
                "mode": "DEMO",
                "symbol": "BTCUSD",
                "timeframe": "M5",
                "new_entries_allowed": True,
                "monitoring_only": False,
                "hard_block_active": False,
                "contextual_posture": "REDUCE_RISK",
                "operator_action": "Wait for lower spread.",
                "spread_points": 5000,
                "reduce_spread_points": 4800,
                "block_spread_points": 6000,
            },
            "categories": [{"name": "Telegram control quality", "score": 9.1, "strengths": [], "weaknesses": [], "blockers": [], "recommended_next_actions": []}],
            "what_the_bot_is_good_at": ["Telegram is stable."],
            "what_still_limits_it": ["Profitability is unknown."],
            "what_to_watch_during_next_supervised_session": ["Watch BTCUSD spread."],
            "software_quality_summary": "Good.",
            "operational_readiness_summary": "Supervised only.",
            "trading_context_quality_summary": "Conservative.",
            "profitability_note": "Unknown.",
        }
    )

    assert "Overall rating: SUPERVISED DEMO READY" in text
    assert "- Symbol/timeframe: BTCUSD M5" in text
    assert "- Telegram control quality: 9.1/10" in text


def test_supports_direct_command_accepts_menu_and_aliases() -> None:
    assert run_quality_assessment._supports_direct_command("/menu") is True
    assert run_quality_assessment._supports_direct_command("/estado") is True
    assert run_quality_assessment._supports_direct_command("/missing") is False


def test_logical_process_roots_collapses_parent_child_tree() -> None:
    roots = run_quality_assessment._logical_process_roots(
        [
            {"ProcessId": 10, "ParentProcessId": 1},
            {"ProcessId": 11, "ParentProcessId": 10},
            {"ProcessId": 12, "ParentProcessId": 11},
        ]
    )

    assert [item["ProcessId"] for item in roots] == [10]


def test_card_has_contextual_posture_matches_exact_label() -> None:
    card = "XM BOT | ESTADO\nPostura contextual: REDUCE_RISK"

    assert run_quality_assessment._card_has_contextual_posture(card, "REDUCE_RISK") is True
    assert run_quality_assessment._card_has_contextual_posture(card, "NORMAL") is False
