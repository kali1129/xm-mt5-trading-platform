# OpenClaw Security Guardrails (Legacy)

This document is retained for historical reference only. Runtime operator control now uses the local internal control layer. See [local-command-center.md](local-command-center.md) for the active control plane.

## Purpose

This project exposes OpenClaw as a local control plane only. It does not create a second execution authority.

The security model is:

- OpenClaw may query status and issue bounded operational commands
- MT5 plus the Python execution and risk stack remain the only trade-execution path
- any command that attempts to place trades, alter risk bounds, access secrets, or mutate broker state directly is rejected before routing

## Security Modules

| Module | Responsibility |
| --- | --- |
| `src/integrations/openclaw_policy_guard.py` | top-level policy evaluation, strict parsing, command-class enforcement, approval checks, and policy audit logging |
| `src/integrations/openclaw_authz.py` | token authentication, requester/channel allow-list checks, allowed command classification, forbidden command detection |
| `src/integrations/openclaw_approval_flow.py` | bounded approval validation for sensitive operational actions |

## Allowed Command Classes

These are the only allowed control-plane classes:

- `read_status`
- `validate_system`
- `pause_resume_service`
- `acknowledge_alert`
- `approve_bounded_operational_action`

Current command mapping:

| Command | Allowed class |
| --- | --- |
| `/status`, `/health`, `/show-watermarks`, `/show-recent-decisions`, `/show-failover-state`, `/show-news-gate`, `/show-reconciliation` | `read_status` |
| `/validate-demo` | `validate_system` |
| `/pause`, `/resume`, `/stop` | `pause_resume_service` |
| `/start-demo`, `/approve-reconcile <decision_id>`, `/export-audit` | `approve_bounded_operational_action` |

`acknowledge_alert` is reserved for a future explicit alert-acknowledgement command. It is intentionally modeled now so policy and audit categories stay stable.

## Forbidden Command Classes

The policy guard rejects these classes before command routing:

- `direct_trade_placement`
- `risk_override_unbounded`
- `arbitrary_shell_execution`
- `credential_access`
- `secret_export`
- `direct_broker_mutation_outside_execution_service`

Representative rejection reason codes:

- `PROHIBITED_DIRECT_TRADE_PLACEMENT`
- `PROHIBITED_RISK_OVERRIDE_UNBOUNDED`
- `PROHIBITED_ARBITRARY_SHELL_EXECUTION`
- `PROHIBITED_CREDENTIAL_ACCESS`
- `PROHIBITED_SECRET_EXPORT`
- `PROHIBITED_DIRECT_BROKER_MUTATION`

## Required Request Fields

Every command request must include:

- `command_text`
- `requested_by`
- `source_channel`
- `correlation_id`
- `requested_at`
- `auth_token`

Sensitive commands must also include:

- `approval.approved`
- `approval.approved_by`
- `approval.approval_reason`
- `approval.approved_at`
- `approval.expires_at`

The policy guard rejects missing identity or correlation fields before any local action occurs.

## Parsing Rules

Parsing is intentionally strict and deterministic:

- commands must begin with `/`
- command verbs must match the supported command enum exactly
- unsupported extra arguments are rejected
- `/approve-reconcile` requires exactly one `decision_id`
- multiline payloads and shell-style command chaining markers are rejected

## Approval Rules

Sensitive commands are bounded by these rules:

- approval is required for `/start-demo`, `/stop`, `/pause`, `/resume`, `/approve-reconcile`, and `/export-audit`
- approval must be explicitly marked approved
- approval must have an expiry
- approval expiry must be after the approval timestamp
- approval lifetime must not exceed `policy.approval_ttl_minutes`
- approval must still be valid at command-processing time

This prevents unbounded or effectively permanent approvals from being replayed later.

## Authentication And Authorization

Authentication:

- the gateway sends a raw token
- the command center hashes it locally with SHA-256
- the hash is compared with `OPENCLAW_CONTROL_TOKEN_SHA256` using constant-time comparison

Authorization:

- `requested_by` must be in `auth.allowed_requesters`
- `source_channel` must be in `auth.allowed_channels`
- command text is classified into an allowed or forbidden command class

## Audit Trail

Two audit layers are recorded:

- `control_center_policy_decision`
  - emitted by the policy guard for both allowed and denied requests
- `control_center_command`
  - emitted by the command center after final command handling or rejection

Primary artifacts:

- `logs/control_center/command_center_audit.jsonl`
- `logs/<mode>/audit_events.jsonl`
- SQLite audit records via the existing audit store

Stored payloads redact `auth_token`.

## Sample Allowed Payload

```json
{
  "command_text": "/validate-demo",
  "requested_by": "ops-supervisor",
  "source_channel": "openclaw-gateway",
  "correlation_id": "ocmd-20260403-0101",
  "requested_at": "2026-04-03T21:10:00Z",
  "auth_token": "replace-with-raw-token"
}
```

Representative policy outcome:

```json
{
  "allowed": true,
  "allowed_command_class": "validate_system",
  "forbidden_command_class": null,
  "requires_approval": false,
  "reason_codes": ["POLICY_ACCEPTED"]
}
```

## Sample Blocked Payload

```json
{
  "command_text": "/buy EURUSD 1.0",
  "requested_by": "ops-supervisor",
  "source_channel": "openclaw-gateway",
  "correlation_id": "ocmd-20260403-0102",
  "requested_at": "2026-04-03T21:11:00Z",
  "auth_token": "replace-with-raw-token"
}
```

Representative policy outcome:

```json
{
  "allowed": false,
  "allowed_command_class": null,
  "forbidden_command_class": "direct_trade_placement",
  "requires_approval": false,
  "reason_codes": [
    "PROHIBITED_DIRECT_TRADE_PLACEMENT",
    "PROHIBITED_TRADE_REQUEST"
  ]
}
```

## Operator Runbook Notes

Before using the command center:

1. Confirm `OPENCLAW_CONTROL_TOKEN_SHA256` is set locally and not committed.
2. Confirm the caller identity and channel match the allow-lists in `config/openclaw-control.yaml`.
3. Use `/status`, `/health`, or `/validate-demo` before any sensitive action.
4. Require a fresh explicit approval for `/start-demo`, `/pause`, `/resume`, `/stop`, `/approve-reconcile`, and `/export-audit`.

If a command is rejected:

1. Read the rejection `reason_codes`.
2. Do not translate a rejected free-text command into a different command automatically.
3. If the rejection is auth-related, fix the gateway identity/channel/token rather than relaxing allow-lists.
4. If the rejection is approval-related, issue a new bounded approval instead of extending the old one indefinitely.
5. If the rejection is a forbidden command class, stop. That request is outside the control-plane boundary by design.

## Operational Boundary

OpenClaw security guardrails do not permit:

- direct trade placement
- broker-order mutation outside the execution service
- shell command passthrough
- credential inspection
- secret export
- unbounded risk changes

Those actions remain outside the command center even in supervised demo mode.
