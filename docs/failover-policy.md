# Failover Policy

## Purpose

This policy governs degraded operation when Codex context, news collection, MT5 connectivity, reconciliation, Telegram control, or the local control plane becomes unreliable. It is conservative by design:

- hard risk limits remain in force
- execution authority remains in MT5 plus Python risk and execution controls
- no failover path may place trades outside the normal execution service
- every failover decision is written to `logs/llm_failover_audit.jsonl`

## Active Modules

| Module | Responsibility |
| --- | --- |
| `src/integrations/fallback_modes.py` | Defines allowed degraded modes and strictness order |
| `src/integrations/backoff_policy.py` | Bounded retry schedule for retryable LLM failures |
| `src/integrations/llm_failover.py` | Classifies failures, evaluates runtime degradation, selects fallback mode, and writes audit records |
| `src/monitoring/failover_audit.py` | Dedicated failover audit records and summaries |
| `src/monitoring/control_center_views.py` | Exposes current failover state to the local command center and Telegram control layer |

## Fallback Modes

| Mode | New Entries | Open Position Management | Service State |
| --- | --- | --- | --- |
| `QUANT_ONLY` | Allowed under existing hard rules | Allowed | Service remains active |
| `QUEUE_CONTEXT_ANALYSIS` | Blocked | Allowed | Queue request for later bounded analysis |
| `REVIEW_REQUIRED` | Blocked | Allowed under existing hard rules | Operator review required |
| `NO_NEW_TRADES` | Blocked | Allowed under existing hard rules | Monitoring continues |
| `MANAGE_OPEN_POSITIONS_ONLY` | Blocked | Allowed | Runtime is close-only in practice |
| `PAUSE_SERVICE` | Blocked | Blocked | Kill switch and pause behavior are applied |

## Failover Matrix

The repository default matrix is defined in `config/failover.yaml`.

| Reason Code | Default Mode | Intent |
| --- | --- | --- |
| `RATE_LIMIT` | `QUEUE_CONTEXT_ANALYSIS` | Retry safely, then queue context if still unavailable |
| `TIMEOUT` | `REVIEW_REQUIRED` | Treat delayed context as unreliable |
| `UNAVAILABLE` | `NO_NEW_TRADES` | Block fresh entries when service status is unclear |
| `MALFORMED_RESPONSE` | `REVIEW_REQUIRED` | Invalid bounded output requires human review |
| `STALE_REQUEST` | `NO_NEW_TRADES` | Expired context must not influence entries |
| `UNKNOWN_ERROR` | `REVIEW_REQUIRED` | Conservative fallback for uncategorized failures |
| `CODEX_UNAVAILABLE` | `NO_NEW_TRADES` | Block fresh entries if Codex context path is unavailable |
| `NEWS_COLLECTOR_UNAVAILABLE` | `NO_NEW_TRADES` | Block fresh entries if approved news sources are fully unavailable |
| `MT5_DISCONNECTED` | `PAUSE_SERVICE` | Pause runtime when broker connectivity is unhealthy |
| `STALE_BRIDGE_MESSAGES` | `NO_NEW_TRADES` | Reject fresh entries on stale bridge state |
| `REPEATED_RECONCILIATION_PENDING` | `MANAGE_OPEN_POSITIONS_ONLY` | Stop opening new positions when execution state is not reconciling cleanly |
| `REPEATED_RECONCILIATION_DEFERRED` | `MANAGE_OPEN_POSITIONS_ONLY` | Restrict runtime until reconciliation stabilizes |
| `TELEGRAM_CONTROL_UNAVAILABLE` | `REVIEW_REQUIRED` | Preserve supervised-demo posture when operator chat control is degraded |
| `STARTUP_SELF_CHECK_DEGRADED` | `REVIEW_REQUIRED` | Escalate only when startup findings are operationally relevant to runtime safety |
| `DUPLICATE_RUNTIME_PROCESSES` | `PAUSE_SERVICE` | Pause on multiple supervised runtime processes |
| `LOCAL_CONTROL_PLANE_DEGRADED` | `REVIEW_REQUIRED` | Require review when the local control interface is degraded |
| `LOCAL_CONTROL_AUTH_UNAVAILABLE` | `REVIEW_REQUIRED` | Require review when control-plane auth is unavailable |

## Deterministic Escalation Rules

Strictness order, from least restrictive to most restrictive:

1. `QUANT_ONLY`
2. `QUEUE_CONTEXT_ANALYSIS`
3. `REVIEW_REQUIRED`
4. `NO_NEW_TRADES`
5. `MANAGE_OPEN_POSITIONS_ONLY`
6. `PAUSE_SERVICE`

If multiple reasons are active at once, the strictest mode wins. The selected decision also carries the full `reason_codes` list so the operator can see the complete cause set.

## Runtime Integration

The live coordinator evaluates failover in two places:

1. LLM request path: bounded Codex context review
2. Runtime operational path: MT5 connectivity, bridge freshness, reconciliation backlog, Telegram control readiness, and local control-plane readiness

If runtime degradation is active, the coordinator applies the failover gate before the risk engine approves a new entry. In `PAUSE_SERVICE`, control flags are written with `kill_switch=true`.

The operational snapshot now includes:

- latest startup self-check audit payload
- current MT5 bridge connectivity and message age
- reconciliation pending and deferred counters
- Telegram control readiness
- local control-plane readiness
- duplicate supervised runtime process count

Publication-only warnings such as `PUBLICATION_HYGIENE` stay visible in startup and release checks, but they do not escalate runtime failover for supervised live-demo trading.

## Thresholds

Default thresholds in `config/failover.yaml`:

- `stale_request_after_seconds: 20`
- `reconciliation_pending_threshold: 3`
- `reconciliation_deferred_threshold: 2`
- `duplicate_runtime_process_threshold: 2`

## Context Safety Rule

`critical_context_required_for_new_entries: true` means the controller will not allow new entries when critical context is missing, even if a configured reason would otherwise resolve to a less restrictive mode.

## Audit Outputs

Primary failover artifacts:

- `logs/llm_failover_audit.jsonl`
- `logs/<mode>/audit_events.jsonl`
- `logs/<mode>/alerts.jsonl`

Each failover record includes:

- `correlation_id`
- `event_type`
- `source`
- `mode`
- `reason_codes`
- `summary`
- payload with request or runtime context

Operator-facing summaries are generated directly in the failover decision so Telegram notifications, audit logs, and local control views all describe the same mode, reason set, and new-entry posture.

## Operator View

`/show-failover-state` in the local command center now shows:

- loaded failover policy
- reason-to-mode matrix
- queue depth
- dedicated failover audit summary
- current runtime failover assessment
- local control-plane status
- reconciliation pending/deferred counts

## Backoff Rules

Bounded retries apply only to configured retryable reasons. Default policy:

- retries: `RATE_LIMIT`, `TIMEOUT`
- maximum attempts: `2`
- exponential delay: `1s`, then `2s`, capped at `10s`

No retry path may bypass service limits or rotate identities, sessions, or providers.
