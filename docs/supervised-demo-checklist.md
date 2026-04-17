# Supervised XM Demo Checklist

## Purpose

Use this checklist before allowing the system to run against an XM demo account in `live` mode under operator supervision.

## Pre-Launch Checklist

1. Confirm the XM demo account is logged in and quotes are updating in MetaTrader 5.
2. Confirm `XMBridgeEA.mq5` compiled successfully in MetaEditor and is attached to the configured chart.
3. Run:

```powershell
.\scripts\run_self_check.ps1 --mode live
```

4. Confirm the self-check reports no errors.
5. Run the supervised validator:

```powershell
.\scripts\run_live_validation.ps1 -OperatorSummary
```

6. Confirm these checks are green:
   - `mt5_connectivity`
   - `bridge_inbound_activity`
   - `bridge_outbound_state`
   - `runtime_watermark` once the first live bar has been processed
   - `telegram_control` if Telegram command control is enabled
   - `reconciliation_health`
   - `latest_analysis_chain`

## Launch Steps

1. Start the live coordinator against the XM demo account:

```powershell
.\scripts\run_live.ps1
```

2. Wait for at least one full live decision cycle.
3. Capture a restart-dedupe baseline:

```powershell
.\scripts\validate_restart_dedupe.ps1 -Action capture -OperatorSummary
```

4. Stop the live coordinator before the next bar closes.
5. Restart the live coordinator:

```powershell
.\scripts\run_live.ps1
```

6. Before a new bar arrives, compare the baseline:

```powershell
.\scripts\validate_restart_dedupe.ps1 -Action compare -OperatorSummary
```

7. Confirm `restart_dedupe_check` passes. This is the supervised confirmation that the persisted watermark survived the restart and the same bar was not processed twice.

## Log Verification

Check these artifacts during the first supervised session:

- `logs/live/audit_events.jsonl`
- `logs/live/news_gate_audit.jsonl`
- `logs/live/alerts.jsonl`
- `data/xm_bot.sqlite3`
- `mql5/Files/inbound`
- `mql5/Files/outbound`

Confirm:

- `decision_id` from the latest watermark metadata matches any corresponding bridge decision, execution outcome, and reconciliation records.
- No second `execution_attempt` appears for the same `decision_id` after a restart on the same bar.
- News or context reductions show up as `news_gate` / `blocked_trade` audit activity and not as silent skips.
- Failover events are visible as `failover_event` plus alert entries when Codex context review is unavailable.
- The latest bounded analysis chain result is visible in local status and reflects the expected gate, profile count, and summary.
- Reconciliation results move to a concrete status or remain explicitly deferred/pending; they should not be silently assumed.

## Hold Conditions

Do not continue the supervised session if any of these occur:

- `bridge_outbound_state` is stale or missing
- `mt5_connectivity` fails
- restart dedupe comparison is inconclusive because a new bar arrived before comparison
- reconciliation stays pending across multiple decision cycles
- failover remains active and is not understood by the operator
- the EA compiles but no `state_*.json` files appear
