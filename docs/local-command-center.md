# Local Command Center

## Purpose

The local command center is the internal operational control layer for supervised use of this repository.

It replaces OpenClaw as a runtime dependency while preserving the existing trading authority boundaries:

- MT5 plus the EA remain the broker-facing execution path
- Python strategy, news, and risk controls remain the decision path
- the local command center only exposes bounded operational commands and read-only views

## Runtime Components

| Module | Responsibility |
| --- | --- |
| `src/control/local_command_center.py` | Top-level facade for authenticated request handling and command audit recording |
| `src/control/local_command_router.py` | Executes bounded operational commands and read-only queries |
| `src/control/local_policy_guard.py` | Enforces strict parsing, auth, approval windows, and forbidden-command blocking |
| `src/control/local_command_models.py` | Typed request, response, policy, config, and process-state contracts |
| `src/control/local_runtime.py` | Loads `config/control-center.yaml` and probes local control-plane availability |
| `src/monitoring/control_center_views.py` | Builds status, health, failover, watermark, news, reconciliation, and audit views |

## Supported Commands

Read-only:

- `/status`
- `/health`
- `/validate-demo`
- `/show-watermarks`
- `/show-recent-decisions`
- `/show-failover-state`
- `/show-news-gate`
- `/show-reconciliation`

Bounded operational:

- `/pause`
- `/resume`
- `/stop`
- `/start-demo`
- `/approve-reconcile <decision_id>`
- `/export-audit`

## Forbidden Commands

The local policy guard rejects:

- direct trade placement
- direct broker mutation outside the execution service
- unbounded risk overrides
- arbitrary shell execution
- credential or token access
- secret export

## Config

Primary config:

- `config/control-center.yaml`

Primary environment variables:

- `LOCAL_CONTROL_ENABLED`
- `LOCAL_CONTROL_TOKEN`
- `LOCAL_CONTROL_TOKEN_SHA256`

The default local setup is standalone. A gateway heartbeat is not required unless `config/control-center.yaml` enables gateway mode. The raw token is intended for local operator transports such as Telegram. The hash remains available for pre-hashed or externally managed deployments.

## Health And Degraded Mode

Startup checks and health views expose `local_control_health`.

If the control plane is unavailable:

- startup self-check reports a warning instead of blocking trading startup
- runtime health reports degraded control-plane availability
- MT5, risk, and execution continue operating normally
- operator commands remain bounded and authenticated when Telegram or another operator channel is enabled

## Telegram

Telegram remains supported as an operator interface over the same local command center.

See:

- [telegram-command-center.md](telegram-command-center.md)

## Sample Request

```json
{
  "command_text": "/status",
  "requested_by": "ops-supervisor",
  "source_channel": "local-gateway",
  "correlation_id": "lcmd-20260405-0001",
  "requested_at": "2026-04-05T16:00:00Z",
  "auth_token": "replace-with-raw-token"
}
```

## Sample Response

```json
{
  "command": "/status",
  "correlation_id": "lcmd-20260405-0001",
  "requested_by": "ops-supervisor",
  "source_channel": "local-gateway",
  "timestamp": "2026-04-05T16:00:00Z",
  "allowed": true,
  "status": "COMPLETED",
  "action_taken": "READ_STATUS",
  "message": "Status view generated.",
  "reason_codes": ["POLICY_ACCEPTED"],
  "payload": {
    "command_center": {
      "enabled": true
    }
  }
}
```

## Audit Outputs

- `logs/control_center/command_center_audit.jsonl`
- `logs/<mode>/audit_events.jsonl`
- `data/control_center/exports/`
