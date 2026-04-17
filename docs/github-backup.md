# GitHub Backup Guide

## Purpose

Use GitHub as the primary code backup for this repository. Keep `main` as the primary protected branch, create timestamped backup tags for repeatable recovery points, and create an optional backup branch for major milestones.

## Backup Strategy

1. Keep `main` as the primary working and recovery branch.
2. Protect `main` in GitHub with at least:
   - pull request review requirements
   - required CI checks
   - force-push disabled
   - deletion disabled
3. Create a timestamped annotated backup tag before major milestones, supervised demo launches, or risky refactors.
4. Optionally create a backup branch for larger milestones where you want an easy branch-based restore target.
5. Never commit `.env`, broker credentials, tokens, session data, runtime databases, logs, or MT5 bridge artifacts.

## Pre-Push Checklist

1. Confirm [`.env.example`](../.env.example) contains placeholders only.
2. Confirm `.env` exists only locally and is excluded by `.gitignore`.
3. Confirm no broker credentials, API tokens, webhook URLs, session files, or account identifiers were added to `config/`, `docs/`, `scripts/`, or `tests/`.
4. Confirm runtime outputs under `data/`, `logs/`, `reports/`, and `mql5/Files/` are excluded.
5. Confirm generated metadata such as `*.egg-info/`, caches, and local virtual environments are excluded.
6. Review docs for generic paths only. Replace any user-specific `C:\Users\...` examples before publication.
7. Run the demo self-check and confirm there are no errors.
8. Run the test suite and confirm it passes.
9. Confirm the working tree is clean before tagging or pushing.
10. If the repository already had Git history, verify no sensitive files were previously committed. If they were, clean history before pushing.

## Recommended Validation Commands

```powershell
python .\scripts\run_self_check.py --mode demo --json
python -m pytest -q
git status --short --ignored
git check-ignore -v .env data\xm_bot.sqlite3 logs\demo\audit_events.jsonl reports\backtests\eurusd_m5\summary.json mql5\Files\inbound\control_flags.txt
```

## Create a Backup Snapshot

Python:

```powershell
python .\scripts\create_backup_tag.py --label pre-demo
python .\scripts\create_backup_tag.py --label milestone-a --create-branch
python .\scripts\create_backup_tag.py --label release-candidate --create-branch --push --run-tests
```

PowerShell:

```powershell
.\scripts\create_backup_tag.ps1 -Label pre-demo
.\scripts\create_backup_tag.ps1 -Label milestone-a -CreateBranch
.\scripts\create_backup_tag.ps1 -Label release-candidate -CreateBranch -Push -RunTests
```

Dry-run preview:

```powershell
python .\scripts\create_backup_tag.py --label smoke --dry-run
python .\scripts\create_backup_tag.py --label smoke --dry-run --allow-dirty
```

Tag format:

- `backup-YYYYMMDDTHHMMSSZ`
- `backup-YYYYMMDDTHHMMSSZ-label`

Optional branch format:

- `backup/YYYYMMDDTHHMMSSZ`
- `backup/YYYYMMDDTHHMMSSZ-label`

## Private GitHub Publication

Use placeholders exactly as shown below:

- `<GITHUB_OWNER>`
- `<REPO_NAME>`
- `<LOCAL_REPO_PATH>`

Preferred GitHub CLI flow:

```powershell
gh repo create <GITHUB_OWNER>/<REPO_NAME> --private --source <LOCAL_REPO_PATH> --remote origin --push
```

Important:

- Do not initialize the remote with a README, license, or `.gitignore` when pushing an existing local repository.
- Keep the target repository private.
- Run the command from the local repository root or pass the full local path.

## Idempotent Publish Flow

If `origin` does not exist yet:

```powershell
cd <LOCAL_REPO_PATH>
git status
git remote -v
gh auth login
gh repo create <GITHUB_OWNER>/<REPO_NAME> --private --source <LOCAL_REPO_PATH> --remote origin --push
```

If `origin` already exists and only the push is pending:

```powershell
cd <LOCAL_REPO_PATH>
git remote -v
git push -u origin main
git push --tags
```

If `origin` exists but points at the wrong repository:

```powershell
cd <LOCAL_REPO_PATH>
git remote set-url origin https://github.com/<GITHUB_OWNER>/<REPO_NAME>.git
git push -u origin main
git push --tags
```

If GitHub CLI is not installed:

```powershell
winget install --id GitHub.cli -e
gh auth login
```

## Verification Steps

```powershell
cd <LOCAL_REPO_PATH>
git status
git remote -v
git branch -vv
git ls-remote origin
git tag --sort=-creatordate | Select-Object -First 10
```

Expected result:

- `git status` shows a clean working tree
- `git remote -v` shows `origin`
- `git branch -vv` shows `main`
- `git ls-remote origin` returns remote refs without authentication or URL errors
- recent backup tags are visible locally and remotely after push

## Restore Guide

Restore the latest `main` branch:

```powershell
git clone https://github.com/<GITHUB_OWNER>/<REPO_NAME>.git
cd <REPO_NAME>
git checkout main
```

Restore a backup tag:

```powershell
git fetch --tags
git checkout tags/<BACKUP_TAG>
```

Restore from a backup tag into a new branch:

```powershell
git fetch --tags
git checkout -b restore/<BACKUP_TAG> tags/<BACKUP_TAG>
```

Restore a backup branch:

```powershell
git fetch origin
git checkout -b restore/<BACKUP_BRANCH> origin/<BACKUP_BRANCH>
```

## Safe Release Checklist

1. `main` is clean and up to date.
2. CI is passing or the latest local validation is green.
3. No `.env`, secrets, broker credentials, or runtime artifacts are staged.
4. The backup tag is created and optionally pushed.
5. The operator can restore from `main`, a tag, or a backup branch.
6. The target GitHub repository is private.

## If Sensitive Files Were Previously Tracked

Removing a file from the working tree is not enough. Remove it from the Git index and clean history before publication.

Suggested operator steps:

1. Untrack the file or directory from Git.
2. Rotate any exposed credential.
3. Rewrite history if the secret ever reached a commit.
4. Force-push only after confirming the cleaned history is correct.

## Review Focus Areas

- [README.md](../README.md)
- [docs/deployment.md](deployment.md)
- [docs/secrets-handling.md](secrets-handling.md)
- [config/base.yaml](../config/base.yaml)
- [config/control-center.yaml](../config/control-center.yaml)
