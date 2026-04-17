from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable


PRIVATE_PATH_PREFIXES = (
    "data/",
    "logs/",
    "reports/",
    "mql5/Files/inbound/",
    "mql5/Files/outbound/",
)

PRIVATE_FILE_SUFFIXES = (
    ".sqlite",
    ".sqlite3",
    ".db",
    ".pem",
    ".key",
    ".crt",
    ".cer",
    ".pfx",
    ".p12",
)


class BackupError(RuntimeError):
    """Raised when backup preconditions fail."""


@dataclass(frozen=True)
class SnapshotPlan:
    tag_name: str
    branch_name: str | None
    commit_sha: str
    branch: str
    repo_root: Path


def run_git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run a git command and return completed process details."""

    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
    )


def git_stdout(args: list[str], cwd: Path) -> str:
    """Return stdout for a successful git command or raise a BackupError."""

    result = run_git(args, cwd)
    if result.returncode != 0:
        raise BackupError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout.strip()


def sanitize_label(label: str | None) -> str:
    """Convert a free-form label into a git-safe suffix."""

    if not label:
        return ""
    lowered = label.strip().lower().replace(" ", "-")
    sanitized = re.sub(r"[^a-z0-9._-]+", "-", lowered).strip("-._")
    return sanitized


def is_forbidden_tracked_path(path: str) -> bool:
    """Return True when a tracked path matches known private-runtime patterns."""

    normalized = path.replace("\\", "/")
    base_name = normalized.rsplit("/", 1)[-1]

    if normalized == ".env":
        return True
    if base_name.startswith(".env") and base_name != ".env.example":
        return True
    if normalized.endswith(PRIVATE_FILE_SUFFIXES):
        return True
    for prefix in PRIVATE_PATH_PREFIXES:
        if normalized.startswith(prefix) and base_name != ".gitkeep":
            return True
    return False


def validate_repo_state(
    repo_root: Path,
    run_tests: bool,
    allow_non_main: bool,
    allow_dirty: bool,
) -> tuple[str, str]:
    """Ensure the repository is safe to snapshot."""

    branch = git_stdout(["branch", "--show-current"], repo_root)
    if branch != "main" and not allow_non_main:
        raise BackupError(
            f"backups must be created from 'main' by default; current branch is '{branch}'"
        )

    status = git_stdout(["status", "--porcelain"], repo_root)
    if status and not allow_dirty:
        raise BackupError("working tree must be clean before creating a backup snapshot")

    tracked_files = git_stdout(["ls-files"], repo_root).splitlines()
    forbidden_paths = [path for path in tracked_files if is_forbidden_tracked_path(path)]
    if forbidden_paths:
        sample = ", ".join(forbidden_paths[:5])
        raise BackupError(f"tracked private files detected: {sample}")

    if run_tests:
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q"],
            cwd=repo_root,
            check=False,
            text=True,
        )
        if result.returncode != 0:
            raise BackupError("test suite failed; aborting backup snapshot creation")

    commit_sha = git_stdout(["rev-parse", "HEAD"], repo_root)
    return branch, commit_sha


def build_snapshot_plan(args: argparse.Namespace, repo_root: Path) -> SnapshotPlan:
    """Create the tag and optional branch names for the snapshot."""

    branch, commit_sha = validate_repo_state(
        repo_root=repo_root,
        run_tests=args.run_tests,
        allow_non_main=args.allow_non_main,
        allow_dirty=args.allow_dirty,
    )
    timestamp = args.timestamp or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    suffix = sanitize_label(args.label)
    tag_name = f"{args.tag_prefix}-{timestamp}"
    branch_name: str | None = None
    if suffix:
        tag_name = f"{tag_name}-{suffix}"
    if args.create_branch:
        branch_name = f"{args.branch_prefix}/{timestamp}"
        if suffix:
            branch_name = f"{branch_name}-{suffix}"
    return SnapshotPlan(
        tag_name=tag_name,
        branch_name=branch_name,
        commit_sha=commit_sha,
        branch=branch,
        repo_root=repo_root,
    )


def ensure_ref_missing(repo_root: Path, ref_type: str, ref_name: str) -> None:
    """Fail if a tag or branch already exists."""

    if not ref_name:
        return
    if ref_type == "tag":
        result = run_git(["rev-parse", "--verify", "--quiet", f"refs/tags/{ref_name}"], repo_root)
    else:
        result = run_git(["rev-parse", "--verify", "--quiet", f"refs/heads/{ref_name}"], repo_root)
    if result.returncode == 0:
        raise BackupError(f"{ref_type} '{ref_name}' already exists")


def create_tag(plan: SnapshotPlan) -> None:
    """Create an annotated backup tag."""

    ensure_ref_missing(plan.repo_root, "tag", plan.tag_name)
    message = (
        "Repository backup snapshot\n\n"
        f"Timestamp: {datetime.now(timezone.utc).isoformat()}\n"
        f"Commit: {plan.commit_sha}\n"
        f"Source branch: {plan.branch}\n"
    )
    result = run_git(["tag", "-a", plan.tag_name, "-m", message], plan.repo_root)
    if result.returncode != 0:
        raise BackupError(result.stderr.strip() or f"failed to create tag {plan.tag_name}")


def create_branch(plan: SnapshotPlan) -> None:
    """Create an optional branch pointing at the current HEAD."""

    if not plan.branch_name:
        return
    ensure_ref_missing(plan.repo_root, "branch", plan.branch_name)
    result = run_git(["branch", plan.branch_name, plan.commit_sha], plan.repo_root)
    if result.returncode != 0:
        raise BackupError(result.stderr.strip() or f"failed to create branch {plan.branch_name}")


def ensure_origin(repo_root: Path) -> str:
    """Return origin URL or fail if origin is missing."""

    return git_stdout(["remote", "get-url", "origin"], repo_root)


def push_refs(plan: SnapshotPlan) -> None:
    """Push the created tag and optional branch to origin."""

    ensure_origin(plan.repo_root)
    tag_push = run_git(["push", "origin", plan.tag_name], plan.repo_root)
    if tag_push.returncode != 0:
        raise BackupError(tag_push.stderr.strip() or f"failed to push tag {plan.tag_name}")
    if plan.branch_name:
        branch_push = run_git(["push", "-u", "origin", plan.branch_name], plan.repo_root)
        if branch_push.returncode != 0:
            raise BackupError(
                branch_push.stderr.strip() or f"failed to push branch {plan.branch_name}"
            )


def parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    """Parse command line flags for backup snapshot creation."""

    parser = argparse.ArgumentParser(
        description="Create a timestamped backup tag and optional backup branch."
    )
    parser.add_argument("--label", help="optional human label appended to the timestamp")
    parser.add_argument("--tag-prefix", default="backup", help="prefix for backup tags")
    parser.add_argument("--branch-prefix", default="backup", help="prefix for backup branches")
    parser.add_argument("--create-branch", action="store_true", help="create a backup branch")
    parser.add_argument("--push", action="store_true", help="push created refs to origin")
    parser.add_argument("--run-tests", action="store_true", help="run pytest before tagging")
    parser.add_argument(
        "--allow-non-main",
        action="store_true",
        help="allow snapshot creation from a branch other than main",
    )
    parser.add_argument(
        "--allow-dirty",
        action="store_true",
        help="allow dry-run or manual preview while the working tree is dirty",
    )
    parser.add_argument("--dry-run", action="store_true", help="print planned refs only")
    parser.add_argument("--timestamp", help="explicit UTC timestamp override")
    return parser.parse_args(list(argv) if argv is not None else None)


def main(argv: Iterable[str] | None = None) -> int:
    """Entry point for local backup-tag creation."""

    args = parse_args(argv)
    repo_root = Path(git_stdout(["rev-parse", "--show-toplevel"], Path.cwd()))
    try:
        plan = build_snapshot_plan(args, repo_root)
        if args.dry_run:
            print(f"repo_root={plan.repo_root}")
            print(f"branch={plan.branch}")
            print(f"commit={plan.commit_sha}")
            print(f"tag={plan.tag_name}")
            if plan.branch_name:
                print(f"backup_branch={plan.branch_name}")
            print("dry_run=true")
            return 0

        create_tag(plan)
        create_branch(plan)
        if args.push:
            push_refs(plan)

        print(f"Created backup tag: {plan.tag_name}")
        if plan.branch_name:
            print(f"Created backup branch: {plan.branch_name}")
        if args.push:
            print("Pushed backup refs to origin")
        else:
            print(f"Push tag with: git push origin {plan.tag_name}")
            if plan.branch_name:
                print(f"Push branch with: git push -u origin {plan.branch_name}")
        return 0
    except BackupError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
