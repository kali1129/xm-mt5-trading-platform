# OpenClaw Decoupling Inventory

## Purpose

This inventory identifies every current OpenClaw dependency that still appears in runtime code, control-plane code, configuration, tests, and documentation. The goal is to remove the OpenClaw dependency safely without changing MT5 execution authority, Python risk authority, or Telegram operator features.

## Classification Rules

- `runtime critical`: required by the current local operator/control surface or startup/runtime checks
- `optional`: present at runtime, but not required for MT5 trade execution or risk enforcement
- `documentation only`: docs/config references with no direct runtime effect
- `deprecated`: compatibility surface or unused setting that should be removed after replacement exists

## Files Inspected

Search scope covered all `*.py`, `*.md`, `*.yaml`, `*.yml`, and `*.ps1` files under:

- `src/decision`
- `src/integrations`
- `src/monitoring`
- `src/settings`
- `config`
- `docs`
- `scripts`
- `tests`

Key files inspected in detail:

- `src/decision/coordinator.py`
- `src/settings/models.py`
- `src/settings/loader.py`
- `src/settings/startup_self_check.py`
- `src/integrations/openclaw_runtime.py`
- `src/integrations/openclaw_command_center.py`
- `src/integrations/openclaw_command_router.py`
- `src/integrations/openclaw_command_models.py`
- `src/integrations/openclaw_policy_guard.py`
- `src/integrations/openclaw_authz.py`
- `src/integrations/openclaw_approval_flow.py`
- `src/integrations/openclaw_adapter.py`
- `src/integrations/openclaw_event_bus.py`
- `src/integrations/openclaw_task_router.py`
- `src/integrations/telegram_command_center.py`
- `src/monitoring/control_center_views.py`
- `src/monitoring/healthcheck.py`
- `scripts/run_telegram_control_bot.py`
- `config/base.yaml`
- `config/openclaw-control.yaml`

## Dependency Inventory

| Area | Files | Current role | Classification | Next disposition |
| --- | --- | --- | --- | --- |
| Startup runtime probe | `src/settings/startup_self_check.py`, `src/integrations/openclaw_runtime.py` | Reports `openclaw_control_plane` availability and requires OpenClaw token/config for Telegram control readiness | `runtime critical` for current ops checks, not trade execution critical | `replace` with neutral local control-plane readiness check |
| Coordinator startup logging | `src/decision/coordinator.py` | Probes OpenClaw control plane and records `openclaw_control_plane` audit event; builds startup incident payload through `OpenClawAdapter` | `optional` | `remove` after neutral control-plane status event exists |
| Local command-center core | `src/integrations/openclaw_command_center.py`, `src/integrations/openclaw_command_router.py`, `src/integrations/openclaw_command_models.py`, `src/integrations/openclaw_policy_guard.py`, `src/integrations/openclaw_authz.py`, `src/integrations/openclaw_approval_flow.py` | Actual local control plane used by Telegram and local operator requests | `runtime critical` for current operator workflow | `replace` with neutral `local_command_center` naming and config, preserve behavior |
| Telegram operator panel | `src/integrations/telegram_command_center.py`, `scripts/run_telegram_control_bot.py` | Telegram panel delegates every operator action into the OpenClaw command-center stack and uses `OPENCLAW_CONTROL_TOKEN` | `runtime critical` for Telegram control | `replace` its dependency with the neutral local command center, preserve Telegram UX |
| Control-center views | `src/monitoring/control_center_views.py` | Builds status/health/export views using OpenClaw config/status/process state | `runtime critical` for current command center | `replace` with neutral control-center views |
| Health wording | `src/monitoring/healthcheck.py` | Has OpenClaw-specific control-plane wording only | `optional` | `replace` wording with neutral local control-plane wording |
| OpenClaw runtime config | `config/openclaw-control.yaml`, `src/integrations/openclaw_runtime.py` | Local control-plane config, token hash, heartbeat, process state, exports | `runtime critical` for current command center | `replace` with neutral `control-center.yaml`; keep temporary loader alias during migration |
| Settings/env knobs | `config/base.yaml`, `src/settings/models.py`, `src/settings/loader.py` | Carries `OPENCLAW_ENABLED` and `OPENCLAW_WEBHOOK_URL` into app settings | `optional` | `remove` or `stub` after neutral control-plane setting is introduced |
| Orchestration adapter | `src/integrations/openclaw_adapter.py` | Bounded event packaging and startup compatibility payloads; no execution authority | `optional` | `remove` |
| Event bus and task router | `src/integrations/openclaw_event_bus.py`, `src/integrations/openclaw_task_router.py` | Queue-style orchestration/event routing for OpenClaw workflows | `optional` | `remove` unless a generic local queue abstraction is explicitly kept |
| Integration exports | `src/integrations/__init__.py` | Re-exports OpenClaw types and adapter classes | `deprecated` | `remove` after imports are rewired |
| Token/hash env surface | `OPENCLAW_CONTROL_TOKEN`, `OPENCLAW_CONTROL_TOKEN_SHA256` in code/docs/tests | Auth for current local command center and Telegram panel | `runtime critical` today, but naming is vendor-coupled | `replace` with neutral local control token names; keep alias temporarily |
| Webhook env surface | `OPENCLAW_WEBHOOK_URL` in settings/docs | Loaded into settings but not used in the active runtime flow | `deprecated` | `remove` |
| OpenClaw docs | `docs/openclaw-command-center.md`, `docs/openclaw-integration.md`, `docs/openclaw-security.md`, `docs/openclaw-setup.md` | Operator and architecture docs for OpenClaw-specific control plane | `documentation only` | `remove` or `replace` with neutral local control-center docs |
| Mixed docs with OpenClaw mentions | `docs/architecture.md`, `docs/deployment.md`, `docs/operations.md`, `docs/monitoring-audit.md`, `docs/telegram-command-center.md`, `docs/secrets-handling.md`, `docs/github-backup.md` | Cross-references, env examples, backup and security notes | `documentation only` | `replace` targeted references after runtime migration |
| Tests for OpenClaw stack | `tests/test_openclaw_command_center.py`, `tests/test_openclaw_integration.py`, `tests/test_openclaw_policy_guard.py`, `tests/test_openclaw_runtime.py` | Coverage for current OpenClaw-named command center and orchestration stack | `optional` | `replace` with generic local command-center tests; remove orchestration-only tests if feature removed |
| Tests with OpenClaw flags | `tests/test_settings.py`, `tests/test_coordinator_live_service.py`, `tests/test_decision_flow_integration.py`, `tests/test_backtest*.py`, `tests/test_paper_simulator.py`, `tests/test_telegram_command_center.py` | Use `OPENCLAW_ENABLED` or OpenClaw token/config assumptions in fixtures and assertions | `optional` | `replace` as part of config and Telegram migration |

## Current Safety Assessment

### What is not OpenClaw-critical

- MT5 bridge
- strategy engine
- risk engine
- order routing
- reconciliation logic
- failover policy engine
- news gate logic
- execution authority

OpenClaw is not in the broker execution path. It is currently an operator/control-plane dependency and a startup/reporting dependency.

### What is currently coupled

- Telegram control is coupled to OpenClaw-named request, auth, policy, and routing models.
- Startup checks and dashboards still use OpenClaw-specific status names and readiness logic.
- The coordinator still emits an OpenClaw startup audit event even though trade execution does not require it.

## What Should Change Next

These are the exact files that should change in the next implementation pass.

### First wave: neutralize the control plane without changing behavior

- `src/integrations/openclaw_command_center.py`
- `src/integrations/openclaw_command_router.py`
- `src/integrations/openclaw_command_models.py`
- `src/integrations/openclaw_policy_guard.py`
- `src/integrations/openclaw_authz.py`
- `src/integrations/openclaw_approval_flow.py`
- `src/integrations/telegram_command_center.py`
- `scripts/run_telegram_control_bot.py`
- `config/openclaw-control.yaml`

Recommended action:

- introduce neutral replacements such as `local_command_center.py`, `local_command_router.py`, `local_command_models.py`, and `config/control-center.yaml`
- keep OpenClaw-named shims temporarily so Telegram and tests keep working during migration

### Second wave: remove runtime/status coupling

- `src/settings/models.py`
- `src/settings/loader.py`
- `src/settings/startup_self_check.py`
- `src/monitoring/control_center_views.py`
- `src/monitoring/healthcheck.py`
- `src/decision/coordinator.py`

Recommended action:

- replace `openclaw_enabled` and `openclaw_webhook_url`
- replace `openclaw_control_plane` health item with a neutral local control-plane or command-center item
- remove the coordinator startup dependency on `OpenClawAdapter`

### Third wave: remove optional orchestration remnants

- `src/integrations/openclaw_adapter.py`
- `src/integrations/openclaw_event_bus.py`
- `src/integrations/openclaw_task_router.py`
- `src/integrations/__init__.py`

Recommended action:

- delete these once no runtime or docs references remain

### Fourth wave: clean docs and tests

- `docs/openclaw-command-center.md`
- `docs/openclaw-integration.md`
- `docs/openclaw-security.md`
- `docs/openclaw-setup.md`
- `docs/architecture.md`
- `docs/deployment.md`
- `docs/operations.md`
- `docs/monitoring-audit.md`
- `docs/telegram-command-center.md`
- `docs/secrets-handling.md`
- `docs/github-backup.md`
- `tests/test_openclaw_command_center.py`
- `tests/test_openclaw_integration.py`
- `tests/test_openclaw_policy_guard.py`
- `tests/test_openclaw_runtime.py`
- related settings/Telegram/coordinator tests

## Safe Decoupling Order

1. **Create neutral local command-center modules first**
   - Keep the existing OpenClaw-named modules as wrappers or aliases.
   - Do not touch MT5, execution, or risk logic.

2. **Rewire Telegram to the neutral command center**
   - Preserve current commands, auth, approvals, and audit logging.
   - Introduce neutral token names, but keep `OPENCLAW_CONTROL_TOKEN` as a temporary alias.

3. **Replace startup and health references**
   - Replace `openclaw_control_plane` with neutral local control-plane readiness.
   - Keep degraded behavior safe: if the command center is unavailable, trading continues without control-plane actions.

4. **Remove coordinator startup-only OpenClaw payloads**
   - Delete `OpenClawAdapter` usage from startup.
   - Preserve audit logging with a neutral event name.

5. **Delete unused orchestration/event-bus code**
   - Only after no imports remain.

6. **Remove OpenClaw-specific config/env/docs/tests**
   - Remove `OPENCLAW_ENABLED`
   - Remove `OPENCLAW_WEBHOOK_URL`
   - Rename control token and config file
   - Update docs and tests last

## Safe Transition Notes

- Telegram control must not be removed during transition. It should move from an OpenClaw-named backend to a neutral local command-center backend.
- Failover behavior should remain unchanged. It is driven by `llm_failover.py` and does not require OpenClaw.
- Manual safety controls must remain intact:
  - kill switch file
  - bridge control flags
  - startup self-check
  - reconciliation approval log
  - audit logging
- No MT5 EA changes are required for the OpenClaw decoupling pass.

## Recommended Temporary Compatibility Layer

Preserve these temporarily while migrating:

- `OPENCLAW_CONTROL_TOKEN` as an alias to a neutral local control token
- `config/openclaw-control.yaml` as a thin compatibility config that forwards to the neutral config loader
- OpenClaw-named Python modules as import shims that forward to neutral classes

This keeps supervised demo operation stable while the dependency is removed in stages.
