"""Run repo validation checks with clear diagnostics for local and CI use."""

from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys


REPO_ROOT = Path(__file__).resolve().parents[1]
VENV_PYTHON = REPO_ROOT / ".venv" / "Scripts" / "python.exe"


def _python_executable() -> str:
    if VENV_PYTHON.exists():
        return str(VENV_PYTHON)
    return sys.executable


def _run(command: list[str], *, description: str) -> int:
    print(f"[checks] {description}: {' '.join(command)}")
    completed = subprocess.run(command, cwd=REPO_ROOT)
    if completed.returncode != 0:
        print(f"[checks] failed: {description}")
    return int(completed.returncode)


def _module_available(name: str, *, python_executable: str) -> bool:
    probe = subprocess.run(
        [
            python_executable,
            "-c",
            (
                "import importlib.util, sys; "
                f"sys.exit(0 if importlib.util.find_spec({name!r}) else 1)"
            ),
        ],
        cwd=REPO_ROOT,
    )
    return probe.returncode == 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run self-check, tests, lint, and typing gates.")
    parser.add_argument("--skip-self-check", action="store_true")
    parser.add_argument("--skip-tests", action="store_true")
    parser.add_argument("--include-lint", action="store_true")
    parser.add_argument("--include-types", action="store_true")
    parser.add_argument("--mode", default="demo")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    failures: list[str] = []
    python_executable = _python_executable()

    if not args.skip_self_check:
        if _run(
            [python_executable, "scripts/run_self_check.py", "--mode", args.mode],
            description="startup self-check",
        ):
            failures.append("startup self-check")

    if not args.skip_tests:
        if _run([python_executable, "-m", "pytest", "-q"], description="pytest"):
            failures.append("pytest")

    if args.include_lint:
        if not _module_available("ruff", python_executable=python_executable):
            print("[checks] failed: ruff is not installed. Run `python -m pip install -e .[dev]`.")
            failures.append("ruff")
        elif _run([python_executable, "-m", "ruff", "check", "."], description="ruff"):
            failures.append("ruff")

    if args.include_types:
        if not _module_available("mypy", python_executable=python_executable):
            print("[checks] failed: mypy is not installed. Run `python -m pip install -e .[dev]`.")
            failures.append("mypy")
        elif _run([python_executable, "-m", "mypy", "src", "tests"], description="mypy"):
            failures.append("mypy")

    if failures:
        print(f"[checks] completed with failures: {', '.join(failures)}")
        return 1
    print("[checks] all validation gates passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
