# Testing and Validation

This repository uses layered validation so demo, paper, backtest, and live runs fail loudly when configuration or operational prerequisites are unsafe.

## Validation layers

- `config` validation:
  validates loaded settings, linked `news.yaml`, and `failover.yaml`
- `startup self-check`:
  validates configuration, creates required runtime directories, checks SQLite write access, and verifies failover queue readiness
- `unit and integration tests`:
  cover features, strategies, risk, execution, news gating, Codex parsing, failover behavior, monitoring, paper trading, backtesting, and decision-flow integration
- `lint and typing`:
  `ruff` and `mypy` are configured in [pyproject.toml](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/pyproject.toml)
- `CI placeholder`:
  Windows-focused workflow in [ci.yml](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.github/workflows/ci.yml)

## Commands

```powershell
.\scripts\run_self_check.ps1 --mode demo
.\scripts\run_checks.ps1
.\scripts\run_checks.ps1 --include-lint --include-types
python -m pytest -q
python -m ruff check .
python -m mypy src tests
```

## Startup self-check behavior

The self-check is available directly through [run_self_check.py](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/scripts/run_self_check.py) and is also enforced by the main runtime entrypoints before execution.

It validates:

- runtime loop configuration and mode-specific broker assumptions
- strategy and risk parameter bounds
- bridge directory safety
- SQLite audit-store writability
- `news.yaml` parseability
- `failover.yaml` parseability and queue directory readiness
- MT5 terminal probe in live mode

If any error-level finding is produced, startup exits conservatively before the trading loop begins.

## Test coverage focus

Targeted tests now include:

- feature schema and no-look-ahead behavior
- deterministic strategy decisions
- risk invariants and reduced-risk behavior
- execution schema validation, duplicate decision protection, and stale-state rejection
- news-gate bounded outputs
- malformed Codex response fallback
- failover queueing and no-new-trade degraded modes
- decision-flow integration in demo mode
- backtest sanity and state-reset behavior

## Operational diagnostics

Validation and runtime checks write audit data to the mode-specific log directories:

- `logs/<mode>/audit_events.jsonl`
- `logs/<mode>/daily_summaries/`
- `logs/<mode>/dashboards/`

Malformed trailing JSONL records are skipped during summary generation so an interrupted write does not break later demo or paper runs.
