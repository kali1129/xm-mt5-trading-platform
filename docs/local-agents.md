# Local Analysis Agents

## Purpose

This repository includes local bounded analysis agents that behave like convenient Windows launchers without creating multiple Codex logins, accounts, or authentication sessions.

These agents:

- run local analysis profiles only
- exchange structured outputs locally through state files and an append-only event bus
- remain bounded to `ALLOW`, `BLOCK`, `REDUCE_RISK`, or `REVIEW`
- do not place trades directly
- do not bypass the pre-trade gate, risk engine, or execution service

The live-demo path remains unchanged: MT5 plus Python risk controls remain the only execution authority on the DEMO terminal.

## Launcher Folder

Windows launchers are stored in:

- [`.codex-agents`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents)

Available launchers:

- [`Local Analysis Agent 01 - market_watch.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agent%2001%20-%20market_watch.cmd)
- [`Local Analysis Agent 02 - news_scan.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agent%2002%20-%20news_scan.cmd)
- [`Local Analysis Agent 03 - macro_window.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agent%2003%20-%20macro_window.cmd)
- [`Local Analysis Agent 04 - anomaly_check.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agent%2004%20-%20anomaly_check.cmd)
- [`Local Analysis Agent 05 - log_review.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agent%2005%20-%20log_review.cmd)
- [`Local Analysis Agent 06 - pretrade_context.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agent%2006%20-%20pretrade_context.cmd)
- [`Local Analysis Agent 07 - spread_watch.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agent%2007%20-%20spread_watch.cmd)
- [`Local Analysis Agent 08 - reconcile_watch.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agent%2008%20-%20reconcile_watch.cmd)
- [`Local Analysis Agent 09 - risk_review.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agent%2009%20-%20risk_review.cmd)
- [`Local Analysis Agent 10 - session_watch.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agent%2010%20-%20session_watch.cmd)
- [`Local Analysis Agents - start_all.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agents%20-%20start_all.cmd)
- [`Local Analysis Agents - stop_all.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agents%20-%20stop_all.cmd)
- [`Local Analysis Agents - status.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agents%20-%20status.cmd)

All launchers are distinct from the legacy OpenClaw launcher names and require no extra Codex login flow.

## What Each Launcher Does

Each launcher:

- activates the repo venv
- sets `PYTHONPATH` to the repo `src` tree
- uses the same single local integration path already validated in this repository
- starts one bounded agent in the background through [agent_coordinator.py](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/src/analysis/agent_coordinator.py)
- writes per-agent stdout and stderr logs

The default mode is `live`. You can override it by setting `XM_LOCAL_AGENT_MODE` before launching or by passing the mode as the first argument when starting from a shell.

Examples:

```powershell
cd C:\Users\<your-username>\bugbounty\xm-mt5-trading-platform
.\.codex-agents\Local Analysis Agent 07 - spread_watch.cmd
.\.codex-agents\Local Analysis Agents - start_all.cmd
.\.codex-agents\Local Analysis Agents - status.cmd
.\.codex-agents\Local Analysis Agents - stop_all.cmd
```

## Structured Outputs

Agents write structured outputs only. Allowed result classes remain:

- `ALLOW`
- `BLOCK`
- `REDUCE_RISK`
- `REVIEW`

Agents can run independently or as a coordinated chain. The pre-trade gate still runs the authoritative bounded chain inside the normal runtime; local agents are an internal observability and pre-analysis surface, not a second trading authority.

## Timing Window Fields

Each profile can carry bounded timing guidance:

- `min_holding_minutes`
- `max_holding_minutes`
- `preferred_holding_window_minutes`
- `time_based_exit_enabled`
- `session_end_exit_enabled`
- `volatility_exit_enabled`

These values are advisory context only. Final holding and exit behavior still remains subject to the pre-trade gate, risk engine, and execution service.

## Runtime Files

State, events, and logs are written locally:

- state snapshots: [`data/analysis_agents/state`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/data/analysis_agents/state)
- stop flags: [`data/analysis_agents/control`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/data/analysis_agents/control)
- event bus: [`agent_events.jsonl`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/data/analysis_agents/agent_events.jsonl)
- audit log: [`local_agents_audit.jsonl`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/logs/control_center/local_agents_audit.jsonl)
- per-agent stdout/stderr logs: [`logs/control_center/local_agents`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/logs/control_center/local_agents)

Stale or missing outputs degrade safely:

- stale agents are marked `STALE`
- missing state is treated as inactive, not as implicit approval
- the live runtime does not treat missing local-agent state as permission to trade

## Operator Visibility

Agent visibility is exposed through:

- local control `/status`
- Telegram status output

Both surfaces now show:

- latest analysis-chain decision
- timing-window summary when available
- how many local agents are active
- a short preview of active agent gates

## Exact Operator Steps

1. Keep the DEMO MT5 terminal active on account `309780622`.
2. Double-click one launcher in [`.codex-agents`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents) to start a single bounded analysis agent, or run [`Local Analysis Agents - start_all.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agents%20-%20start_all.cmd) to start the full set.
3. Check [`Local Analysis Agents - status.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agents%20-%20status.cmd) to see which agents are active.
4. Review the local control or Telegram `/status` output for the latest bounded analysis summary.
5. Stop them with [`Local Analysis Agents - stop_all.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agents%20-%20stop_all.cmd) when you are done.

## Chain Execution

If you want a one-off coordinated chain run from the shell:

```powershell
cd C:\Users\<your-username>\bugbounty\xm-mt5-trading-platform
.\.venv\Scripts\python.exe -m analysis.agent_coordinator --mode live --config-dir .\config --env-file .\.env run-chain --chain default
```

This produces one structured chain result and writes it to the local event bus and audit log.
