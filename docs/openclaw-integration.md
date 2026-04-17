# OpenClaw Integration (Legacy)

This document is retained for historical reference only. OpenClaw is no longer a runtime dependency for the MT5 trading bot. The active operator control path is the local internal control layer documented in [local-command-center.md](local-command-center.md).

## Purpose

OpenClaw is the orchestration and supervision layer for operational workflows around the trading system. It is intentionally separated from trading authority.

## Allowed Responsibilities

- incident summarization
- news package aggregation
- dashboard collection
- task routing for non-critical automation
- queueing context review requests
- forwarding alerts to external channels

## Prohibited Responsibilities

- placing or modifying trades
- bypassing MT5 execution authority
- changing hard risk limits
- overriding blocked execution decisions
- issuing broker-specific commands

## Components

| Module | Responsibility |
| --- | --- |
| `src/integrations/openclaw_adapter.py` | Builds typed OpenClaw events and dispatch requests |
| `src/integrations/openclaw_event_bus.py` | Provides file-backed queue-safe event transport with duplicate protection |
| `src/integrations/openclaw_task_router.py` | Maps allowed event types to operational queues and blocks prohibited directives |

For the operator-facing control plane, see `docs/openclaw-command-center.md`.
For local workspace, repo-root, and heartbeat setup, see `docs/openclaw-setup.md`.

## Event Model

Every OpenClaw event includes:

- `event_id`
- `correlation_id`
- `created_at`
- `event_type`
- `source_system`
- `summary`
- `priority`
- `payload`
- `bounded_commands`
- `tags`

Supported event types:

- `INCIDENT_SUMMARY`
- `NEWS_PACKAGE`
- `DASHBOARD_SNAPSHOT`
- `TASK_ROUTE`
- `CONTEXT_REVIEW_REQUEST`
- `ALERT_FORWARD`

Supported bounded commands:

- `SUMMARIZE_INCIDENT`
- `AGGREGATE_NEWS`
- `UPDATE_DASHBOARD`
- `ROUTE_NON_CRITICAL_TASK`
- `QUEUE_CONTEXT_REVIEW`
- `FORWARD_ALERT`

## Queue Model

The default event bus is file-backed:

```text
data/openclaw_queue/
  pending/
  acked/
  failed/
```

Queue behavior:

- publish creates one immutable JSON payload per event
- duplicate `event_id` values are rejected safely
- `ack` moves a message to `acked`
- `fail` moves a message to `failed`
- retry increments delivery metadata without changing the bounded command set

## Operational Separation

```mermaid
flowchart LR
    A["Monitoring"] --> B["OpenClaw Adapter"]
    C["News Gate"] --> B
    D["Failover Layer"] --> B
    B --> E["OpenClaw Event Bus"]
    E --> F["Operational Queues"]
    F --> G["Dashboards / Alert Channels / Incident Workers"]

    H["Execution Router"] -. "No direct path" .-> B
    I["Risk Engine"] -. "No direct override" .-> B
```

## Decision Hierarchy

1. Trading decisions are produced locally by strategy, risk, and execution modules.
2. Monitoring and gate modules may publish operational events.
3. The OpenClaw router validates event type and bounded commands.
4. Any event containing trading directives is blocked.
5. OpenClaw consumers may summarize or route tasks but cannot feed execution commands back into the broker path.

## Sample Event Categories

- rejected-order incident
- reconciliation drift package
- news conflict review request
- daily dashboard summary
- failover-mode alert forwarding

## Deployment Assumptions

- Windows-first deployment with local filesystem access
- queue directories on the same local disk for safe file moves
- OpenClaw workers are separate processes from the main trading loop
- the integration can be disabled without changing trading behavior

## Audit Expectations

OpenClaw-related activity should remain observable through:

- `logs/<mode>/audit_events.jsonl`
- `logs/<mode>/alerts.jsonl`
- OpenClaw queue files under `data/openclaw_queue/`

Correlation IDs should be preserved from originating event to downstream incident summary.
