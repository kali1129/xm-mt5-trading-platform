# Monitoring And Audit Layer

## Purpose

This layer provides operational visibility, conservative alerting, and compliance-style audit trails for the MT5 trading bot ecosystem. It is designed to observe the system, not to bypass execution authority or hard risk controls.

## Implemented Components

- `src/monitoring/healthcheck.py`
  - MT5 terminal, account, market-data, reconciliation, and runtime-mode health checks.
- `src/monitoring/alerts.py`
  - Structured alerts, anomaly counters, and incident-report generation.
- `src/monitoring/performance_tracker.py`
  - In-memory counters for signals, blocked trades, executions, news-gate blocks, and failover events.
- `src/monitoring/dashboards.py`
  - JSON and text dashboard snapshots for operator review.
- `src/monitoring/audit_logger.py`
  - Append-only audit logging with rolling daily summaries.
- `src/monitoring/news_audit_log.py`
  - Dedicated append-only audit log and summaries for news-gate decisions.

## Monitored Areas

- MT5 terminal health
- account connectivity
- stale data detection
- spread anomalies
- rejected orders
- failover mode activation
- daily risk breaches
- news gate blocks
- drift between internal and broker state
- paper/live/demo/backtest mode status

## Audit Coverage

The audit logger now supports explicit records for:

- every signal
- every risk decision
- every blocked trade
- every execution attempt
- every execution outcome
- every LLM context decision
- every failover event
- every configuration load
- every manual override when used

The runtime path wires the logger into settings load, coordinator signal/risk flow, execution attempts, execution outcomes, and heartbeats.

## Outputs

### JSON logs

- `logs/audit_events.jsonl`
- `logs/news_gate_audit.jsonl`
- `logs/alerts.jsonl`

### Human-readable summaries

- `logs/daily_summaries/audit-summary-YYYY-MM-DD.txt`
- `logs/daily_summaries/news-audit-summary-YYYY-MM-DD.txt`
- dashboard text snapshots
- incident report text files

### Structured summaries

- dashboard JSON snapshots
- audit daily summary JSON
- news daily summary JSON
- structured incident report JSON

## Daily Summaries

The audit logger and news audit logger can build rolling daily summaries that include:

- total events
- counts by event type
- counts by severity
- anomaly counters
- counts by news decision gate

## Alerts

The alert manager emits bounded operational alerts only. Examples:

- `SPREAD_ANOMALY`
- `REJECTED_ORDER`
- `FAILOVER_MODE_ACTIVE`
- `DAILY_RISK_BREACH`
- `NEWS_GATE_BLOCK`
- `RECONCILIATION_DRIFT`
- health-derived alerts such as `HEALTH_MT5_TERMINAL`

Alerts can be combined into structured incident reports for operator review.

## Dashboard Snapshots

Dashboard snapshots combine:

- current health snapshot
- performance counters
- recent alerts
- anomaly counters
- optional daily summaries

These snapshots are intended for dashboards, operator consoles, or local control views.

## Deployment Assumptions

- Windows-first deployment
- local filesystem available for JSONL logs and summaries
- SQLite remains the source of truth for append-only operational event storage already used by the bot
- JSONL monitoring logs complement, rather than replace, existing SQLite audit storage

## Safe Behavior

- monitoring never places trades
- alerts do not override execution
- health checks do not widen risk permissions
- dashboards are read-only outputs
- audit logs are append-only and deterministic
