"""Validate supervised XM demo operation using bridge, audit, and watermark artifacts."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_PATH = REPO_ROOT / "src"
if str(SRC_PATH) not in sys.path:
    sys.path.insert(0, str(SRC_PATH))

from monitoring.demo_validation import (
    DemoValidationBaseline,
    capture_demo_validation_baseline,
    validate_supervised_demo,
)
from settings.loader import load_settings
from settings.startup_self_check import run_startup_self_check


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Validate supervised XM demo operation.")
    parser.add_argument("--mode", default="live")
    parser.add_argument("--config-dir", default=str(REPO_ROOT / "config"))
    parser.add_argument("--env-file", default=str(REPO_ROOT / ".env"))
    parser.add_argument("--json", action="store_true", help="Print the full report as JSON.")
    parser.add_argument(
        "--freshness-seconds",
        type=int,
        default=90,
        help="Maximum allowed age for bridge activity and state files.",
    )
    parser.add_argument(
        "--write-baseline",
        default="",
        help="Optional path to save a restart-dedupe baseline snapshot.",
    )
    parser.add_argument(
        "--compare-baseline",
        default="",
        help="Optional path to a saved baseline snapshot for restart-dedupe validation.",
    )
    parser.add_argument(
        "--operator-summary",
        action="store_true",
        help="Print a short operator-facing summary after the report.",
    )
    return parser


def build_operator_summary(report: dict[str, object]) -> str:
    items = {
        str(item.get("name")): item
        for item in report.get("items", [])
        if isinstance(item, dict) and item.get("name")
    }
    lines = ["Live validation summary:"]
    for key in (
        "mt5_connectivity",
        "bridge_inbound_activity",
        "bridge_outbound_state",
        "runtime_watermark",
        "news_collector_status",
        "reconciliation_health",
        "telegram_control",
        "local_control_health",
        "failover_visibility",
        "latest_analysis_chain",
    ):
        item = items.get(key)
        if item is None:
            continue
        status = "OK" if item.get("ok") else str(item.get("severity", "WARN"))
        lines.append(f"- {key}: {status}")
    return "\n".join(lines)


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.write_baseline and args.compare_baseline:
        parser.error("--write-baseline and --compare-baseline are mutually exclusive.")

    settings = load_settings(
        mode=args.mode,
        config_dir=Path(args.config_dir).resolve(),
        env_file=Path(args.env_file).resolve(),
    )
    startup_check = run_startup_self_check(
        settings,
        news_config_path=settings.root_path / "config" / "news.yaml",
        failover_policy_path=settings.integrations.failover_policy_file,
        write_audit=False,
    )

    baseline: DemoValidationBaseline | None = None
    if args.compare_baseline:
        baseline = DemoValidationBaseline.load(Path(args.compare_baseline).resolve())

    report = validate_supervised_demo(
        settings,
        startup_check=startup_check,
        freshness_seconds=args.freshness_seconds,
        baseline=baseline,
    )

    if args.write_baseline:
        captured = capture_demo_validation_baseline(settings, startup_check=startup_check)
        target = Path(args.write_baseline).resolve()
        captured.save(target)
        if args.json:
            payload = {
                "report": report.to_dict(),
                "baseline_written_to": str(target),
                "baseline": captured.to_dict(),
            }
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            print(report.to_text())
            if args.operator_summary:
                print()
                print(build_operator_summary(report.to_dict()))
            print(f"\nBaseline written to: {target}")
        return 1 if report.has_errors else 0

    if args.json:
        print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    else:
        print(report.to_text())
        if args.operator_summary:
            print()
            print(build_operator_summary(report.to_dict()))
    return 1 if report.has_errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
