# Windows Deployment And Local Setup Guide

## Scope

This guide is for a local Windows setup with these assumptions:

- Windows machine
- MetaTrader 5 installed locally
- XM demo account available
- Python 3.11 or newer installed
- repository already cloned locally
- intended run order is backtest, then paper mode, then live mode against the XM demo account

In this repository, "demo live mode" means the application runs in `live` mode but the connected XM account is a demo account.

## 1. Python Environment Setup

Open PowerShell and move into the repository root:

```powershell
Set-Location <repo-root>
```

Check Python:

```powershell
python --version
```

Expected result:

- Python 3.11 or newer is available on `PATH`

Create the virtual environment if it does not already exist:

```powershell
python -m venv .venv
```

Activate it when you want to run commands manually:

```powershell
.\.venv\Scripts\Activate.ps1
```

## 2. Dependency Installation

The repository includes a bootstrap script that performs the standard local setup:

```powershell
.\scripts\bootstrap_windows.ps1
```

What it does:

- creates `.venv` if needed
- upgrades `pip`
- installs the project and dev dependencies
- copies `.env.example` to `.env` if `.env` is missing
- initializes the local SQLite database

If you prefer to install manually:

```powershell
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

## 3. MT5 Terminal Preparation

Prepare MetaTrader 5 before attempting any live bridge workflow:

1. Start MetaTrader 5 manually.
2. Log in to the XM demo account.
3. Confirm the correct account type is shown in the terminal.
4. Open the symbol and timeframe you plan to use, for example `EURUSD` on `M5`.
5. Enable algorithmic trading in MT5.
6. Keep the terminal running while you test the Python side.

Recommended checks inside MT5:

- `Tools -> Options -> Expert Advisors`:
  - allow algorithmic trading
  - allow imports only if your EA setup requires them
- `Tools -> Options -> Community / Server`:
  - confirm the terminal is connected and updating

## 4. EA Installation In MetaTrader 5

The preferred MT5 bridge EA in this repository is:

- `mql5/Experts/XMBridgeEA.mq5`

Install it as follows:

1. Open MetaEditor from MetaTrader 5.
2. Open `XMBridgeEA.mq5`.
3. Compile the EA.
4. Confirm there are no compile errors.
5. Attach the EA to the target chart in MetaTrader 5.
6. Make sure the chart symbol and timeframe match your config.

After attaching the EA:

- the EA should begin writing state payloads to the MT5 `MQL5\Files` area
- the Python process should later be able to consume those state files

## 5. Folder Permissions For The File-Based Bridge

This repository uses a file-based local bridge between MT5 and Python.

Repository bridge directories:

- `mql5/Files/inbound`
- `mql5/Files/outbound`

What to verify:

1. The Windows user running MT5 and PowerShell can read and write these directories.
2. The MT5 terminal can access its own `MQL5\Files` folder.
3. The EA and Python process agree on the same local file locations.

Recommended checks:

- create and delete a test file in both bridge directories from PowerShell
- confirm MT5 is not installed under a location with restrictive permissions that block file writes
- avoid placing the repository under a synchronized folder that may lock JSON files during writes

## 6. Environment Variable Setup

Copy `.env.example` to `.env` if bootstrap did not already do it:

```powershell
Copy-Item .env.example .env
```

Populate at minimum:

```text
XM_MT5_LOGIN=<your-xm-demo-login>
XM_MT5_PASSWORD=<your-xm-demo-password>
XM_MT5_SERVER=<your-xm-demo-server>
XM_MT5_PATH=C:\Path\To\MetaTrader 5\terminal64.exe
BOT_AUDIT_DB_PATH=data\xm_bot.sqlite3
BOT_LOG_LEVEL=INFO
CODEX_MAINTENANCE_ENABLED=true
LOCAL_CONTROL_ENABLED=true
```

Notes:

- use the actual MT5 executable path installed on your machine
- keep `.env` out of source control
- `LOCAL_CONTROL_TOKEN` is only needed when `config/control-center.yaml` sets `auth.required: true`
- `config/control-center.yaml` defaults to standalone local control, so a gateway heartbeat is not required for normal local startup
- review `docs/secrets-handling.md` before publishing the repository or sharing screenshots
- an XM demo account is still used with repository `live` mode if real broker execution is intended against the demo account
- `data/news/rss_primary.json` and `data/news/manual_ops.json` can safely stay as `[]` until you have a local approved headline feed; the self-check will then report a healthy-empty source instead of a missing source

## 7. YAML Config Setup

Review these files before running:

- `config/base.yaml`
- `config/backtest.yaml`
- `config/paper.yaml`
- `config/live.yaml`
- `config/news.yaml`
- `config/failover.yaml`

At minimum, confirm:

- `broker.symbol`
- `broker.timeframe`
- `risk.*` limits
- `execution.bridge_inbound_dir`
- `execution.bridge_outbound_dir`
- `monitoring.logs_dir`
- `integrations.failover_policy_file`
- `config/control-center.yaml` if local operator control is enabled
- leave `connectivity.gateway_enabled: false` unless you intentionally run an external local gateway

For a first local run, keep settings conservative:

- one symbol only
- default risk values
- no manual expansion of spread or exposure limits

## 8. Backtest Execution

Run the startup checks first:

```powershell
.\scripts\run_self_check.ps1 --mode backtest
```

Then run the backtest:

```powershell
.\scripts\run_backtest.ps1
```

What to review after the run:

- generated report files under `reports\backtests\`
- trade log export
- equity curve output
- any failure reason summaries

This is the safest first execution path because it does not require live MT5 interaction.

## 9. Paper Trading Execution

Run the self-check:

```powershell
.\scripts\run_self_check.ps1 --mode paper
```

Then start paper mode:

```powershell
.\scripts\run_paper.ps1
```

Paper mode reuses the live decision pipeline but does not place broker orders. Use it to confirm:

- strategy output looks reasonable
- news gate behavior is sane
- risk blocks occur when expected
- simulated fills and logs are written correctly

## 10. Demo Live Mode Execution

Use this only after backtest and paper mode are behaving as expected.

First, confirm MT5 connectivity:

```powershell
.\scripts\run_self_check.ps1 --mode live
```

The startup self-check now reports these operator-facing items directly:

- MT5 connectivity
- Telegram notification status
- Telegram control status
- Codex availability
- news collector status
- failover mode
- duplicate runtime process detection
- reconciliation health
- local control health

Then start live mode:

```powershell
.\scripts\run_live.ps1
```

Important clarification:

- this repository's `live` mode means the Python process expects MT5 connectivity and may publish live execution decisions
- if your XM account is a demo account, you are still safely testing on a broker demo environment even though the repo mode is `live`

Before starting live mode:

- MT5 must already be open
- the XM demo account must already be logged in
- the EA must already be attached to the correct chart
- bridge directories must already be writable

## 10A. Supervised XM Demo Launch

For the first supervised XM demo session, use this sequence instead of launching `live` mode and walking away.

1. Run the live self-check:

```powershell
.\scripts\run_self_check.ps1 --mode live
```

2. Run the supervised validator before launch:

```powershell
.\scripts\run_live_validation.ps1 -OperatorSummary
```

3. Start the live coordinator:

```powershell
.\scripts\run_live.ps1
```

4. After the first processed live bar, capture a restart baseline:

```powershell
.\scripts\validate_restart_dedupe.ps1 -Action capture -OperatorSummary
```

5. Stop and restart the live coordinator before the next bar closes.
6. Compare the restart baseline:

```powershell
.\scripts\validate_restart_dedupe.ps1 -Action compare -OperatorSummary
```

7. Continue supervised operation only if `restart_dedupe_check` passes.

## 11. Logs And Dashboard Checks

After each run, inspect:

- `logs\<mode>\audit_events.jsonl`
- `logs\<mode>\alerts.jsonl`
- `logs\<mode>\news_gate_audit.jsonl`
- `logs\<mode>\daily_summaries\`
- `logs\<mode>\dashboards\`
- `data\xm_bot.sqlite3`

What to look for:

- startup self-check completion
- config load audit entry
- signal creation
- risk decisions
- blocked-trade reasons
- execution attempt and outcome records
- failover or news-gate alerts

For live mode specifically, also confirm:

- fresh `state_*.json` files appear in the outbound bridge location
- `decision_*.json` files appear in the inbound bridge location when trades are approved
- `execution_*.json` files are produced by the EA after decision handling

## 11A. Log Verification Guidance

During supervised XM demo operation, verify the following:

- Decision ID continuity:
  - inspect the latest watermark in `data\xm_bot.sqlite3`
  - confirm the same `decision_id` appears in the bridge decision record when an order was routed
  - confirm the same `decision_id` appears in `execution_*.json`, execution outcome storage, and reconciliation storage
- Duplicate suppression:
  - after a controlled restart on the same bar, run `.\scripts\validate_demo_operation.ps1 --mode live --compare-baseline ...`
  - confirm `restart_dedupe_check` passes and no extra `execution_attempt` was recorded for the same `decision_id`
- News blocking or reduced-risk decisions:
  - inspect `logs\live\news_gate_audit.jsonl`
  - inspect `logs\live\audit_events.jsonl` for `news_gate`, `risk_decision`, and `blocked_trade`
  - confirm reduced-risk or review-required reasons are explicit and time-bounded
  - confirm the latest bounded analysis chain is visible in `/status` or the local control status export
- Failover behavior:
  - inspect `logs\live\audit_events.jsonl` for `failover_event`
  - inspect `logs\live\alerts.jsonl` for the matching failover alert
  - confirm the active fallback mode matches the expected no-new-trades or review-required behavior
- Reconciliation outcomes:
  - inspect the latest execution reconciliation rows in `data\xm_bot.sqlite3`
  - confirm status is `confirmed`, `mismatch`, or `deferred`
  - treat repeated `deferred` or `pending` outcomes as an operational incident

## 12. Common Troubleshooting

### MT5 connectivity not detected

Check:

- MT5 is open
- the XM demo account is logged in
- `XM_MT5_PATH` matches the installed terminal
- `.\scripts\run_self_check.ps1 --mode live` succeeds

### EA is attached but no state files appear

Check:

- algorithmic trading is enabled
- the EA compiled successfully
- the chart symbol and timeframe match config
- the EA has permission to write files
- the terminal was restarted after EA changes if needed

### Python live mode runs but reports stale or missing state

Check:

- `mql5/Files/outbound` is receiving fresh files
- Windows Defender or another tool is not locking JSON files
- repository and MT5 bridge directories match the configured paths
- the system clock is correct

### Orders are blocked immediately

Check:

- news gate output
- spread limits
- session filter
- drawdown and daily loss guards
- kill switch file presence
- duplicate `decision_id` conditions from prior runs

### SQLite or log writes fail

Check:

- folder permissions
- disk space
- whether the repo is inside a restricted or sync-locked folder

## Known Pitfalls On Windows Paths

- Paths with spaces are supported, but quote them when running manual commands.
- `XM_MT5_PATH` must point to the actual `terminal64.exe` in the installed MT5 location.
- Avoid mixing forward and backward slashes inside `.env` unless you are consistent.
- Avoid very long nested paths when possible.
- If the repo is under `OneDrive`, Dropbox, or another synced folder, file locks can interfere with the bridge.

## Terminal Restart Notes

Restart MT5 when any of the following changes occur:

- the EA source was recompiled
- the bridge directories changed
- the account login changed
- the terminal stopped updating quotes
- expert permissions were changed

After restart:

1. log back into the XM demo account
2. reopen the target chart
3. reattach the EA if needed
4. verify state files are being produced again

## File Permission Notes

Use the same Windows user account for MT5 and PowerShell when possible. This avoids common issues where:

- Python can read a directory that MT5 cannot write
- MT5 writes to a terminal-local folder that the repo does not monitor
- antivirus or Windows security features block rapid JSON file creation

If needed, test bridge access manually by writing a small file to both bridge directories from PowerShell.

## How To Verify MT5 Connectivity

Use all of the following:

1. In MT5, confirm quotes are updating.
2. In MT5, confirm the XM demo account is connected.
3. Run:

```powershell
.\scripts\run_self_check.ps1 --mode live
```

4. Confirm the self-check does not report MT5 terminal probe errors.
5. Confirm fresh `state_*.json` files are appearing in the bridge outbound directory.

## Safe First-Run Checklist

Use this exact order:

1. run bootstrap
2. populate `.env`
3. review `config/base.yaml`, `config/news.yaml`, and `config/failover.yaml`
4. verify MT5 login on the XM demo account
5. compile and attach `XMBridgeEA.mq5`
6. confirm bridge directory permissions
7. run `.\scripts\run_self_check.ps1 --mode backtest`
8. run `.\scripts\run_backtest.ps1`
9. run `.\scripts\run_self_check.ps1 --mode paper`
10. run `.\scripts\run_paper.ps1`
11. review logs and reports
12. run `.\scripts\run_self_check.ps1 --mode live`
13. only then run `.\scripts\run_live.ps1`
14. for the first supervised XM demo session, run the validator and restart-dedupe sequence from `docs/supervised-demo-checklist.md`

## Related Documents

- `docs/architecture.md`
- `docs/execution-rules.md`
- `docs/risk-policy.md`
- `docs/runbook.md`
- `docs/mt5_bridge.md`
- `docs/secrets-handling.md`
- `docs/github-backup.md`
- `docs/supervised-demo-checklist.md`
- `docs/local-command-center.md`
