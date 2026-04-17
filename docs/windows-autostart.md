# Windows Autostart

## Purpose

This document describes the supported Windows Task Scheduler autostart path for supervised XM MT5 operation after a reboot or sign-in.

Autostart is intentionally bounded:

- `DEMO` and `PAPER` may auto-start
- `REAL` never auto-starts trading
- Telegram control may still start when `REAL` is selected
- local control, MT5 execution, and Python risk controls remain the only execution authority

## Created tasks

The install script creates exactly these Task Scheduler entries for the current Windows user:

- `XM MT5 Bot - Telegram Control`
- `XM MT5 Bot - Runtime Autostart`

Both tasks use `At log on` triggers so the desktop session and MT5 terminal context are available.

## Scripts

- `scripts/install_autostart_tasks.ps1`
  - creates or recreates the scheduled tasks
- `scripts/remove_autostart_tasks.ps1`
  - removes the scheduled tasks
- `scripts/show_autostart_task_status.ps1`
  - prints current task state plus the latest autostart status JSON
- `scripts/test_autostart.ps1`
  - runs the same boot orchestration logic without rebooting
- `scripts/start_on_boot.ps1`
  - orchestrates Telegram and runtime startup
- `scripts/start_telegram_if_ready.ps1`
  - waits for network, prevents duplicate Telegram instances, starts the control bot
- `scripts/start_demo_if_ready.ps1`
  - reads the saved mode, blocks `REAL`, waits for readiness, then starts the selected runtime

## Startup flow

After Windows sign-in:

1. `XM MT5 Bot - Telegram Control` starts first.
2. It waits for basic network readiness.
3. It removes stale Telegram PID state and skips if one live control bot already exists.
4. It starts the Telegram control bot and confirms the live PID file.
5. `XM MT5 Bot - Runtime Autostart` starts after a longer delay.
6. It reads `data/control_center/runtime_mode_state.json`.
7. If the selected mode is `REAL`, it records `BLOCKED_REAL_LOCKED` and does not start trading.
8. If the selected mode is `DEMO` or `PAPER`, it waits for prerequisites with bounded retry and backoff.
9. For `DEMO`, it checks:
   - network
   - MT5 login/connectivity
   - bridge inbound/outbound paths
   - local control health
   - duplicate runtime guard
10. It starts the runtime through local control with `/start-demo`, preserving the existing bounded startup path.

## Persistence restored after reboot

Autostart relies on the normal persisted state already used by the control plane:

- current mode: `data/control_center/runtime_mode_state.json`
- managed process state: `data/control_center/process_state.json`
- daily risk state: `data/daily_pnl_state.json`
- autostart status: `data/control_center/autostart_status.json`

That means a reboot preserves:

- selected mode if it is `DEMO` or `PAPER`
- daily target/loss settings
- allowed symbols today
- operator-visible mode and status

## Logs and status

Autostart writes:

- status JSON: `data/control_center/autostart_status.json`
- event log: `logs/control_center/autostart/autostart_events.jsonl`
- Telegram stdout/stderr:
  - `logs/control_center/autostart/telegram_control_bot.stdout.log`
  - `logs/control_center/autostart/telegram_control_bot.stderr.log`

Telegram and local `Modo actual` / `Estado` surface a concise autostart summary when present.

## Commands

Install or recreate tasks:

```powershell
cd C:\Users\<your-username>\bugbounty\xm-mt5-trading-platform
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\install_autostart_tasks.ps1 -Recreate
```

Remove tasks:

```powershell
cd C:\Users\<your-username>\bugbounty\xm-mt5-trading-platform
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\remove_autostart_tasks.ps1
```

Show task status:

```powershell
cd C:\Users\<your-username>\bugbounty\xm-mt5-trading-platform
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\show_autostart_task_status.ps1
```

Test the full autostart path without reboot:

```powershell
cd C:\Users\<your-username>\bugbounty\xm-mt5-trading-platform
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test_autostart.ps1
```

## Remaining manual requirements

- MT5 must still be able to reconnect to the intended demo terminal profile.
- If `XM_MT5_PATH` is configured, the runtime autostart can launch the terminal process when missing.
- `REAL` remains manual-only:
  - no automatic trading startup
  - local unlock still required
  - Telegram control may run, but operator intervention is required before any real-mode trading start
