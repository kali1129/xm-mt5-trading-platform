# Guardas de Seguridad OpenClaw (Legacy)

Este documento se conserva únicamente como referencia histórica. El control activo del operador en runtime ahora usa la capa de control interna local. Consulta [local-command-center.md](local-command-center.md) para el plano de control activo.

## Propósito

Este proyecto expone OpenClaw como un plano de control local únicamente. No crea una segunda autoridad de ejecución.

El modelo de seguridad es:

- OpenClaw puede consultar el estado y emitir comandos operativos acotados
- MT5 más el stack de ejecución y riesgo de Python siguen siendo la única ruta de ejecución de operaciones
- cualquier comando que intente colocar operaciones, alterar límites de riesgo, acceder a secretos o mutar el estado del broker directamente es rechazado antes del enrutamiento

## Módulos de Seguridad

| Módulo | Responsabilidad |
| --- | --- |
| `src/integrations/openclaw_policy_guard.py` | evaluación de política de nivel superior, análisis estricto, aplicación de clase de comando, comprobaciones de aprobación y registro de auditoría de política |
| `src/integrations/openclaw_authz.py` | autenticación de token, comprobaciones de lista de permitidos de solicitante/canal, clasificación de comandos permitidos, detección de comandos prohibidos |
| `src/integrations/openclaw_approval_flow.py` | validación de aprobación acotada para acciones operativas sensibles |

## Clases de Comandos Permitidas

Estas son las únicas clases de plano de control permitidas:

- `read_status`
- `validate_system`
- `pause_resume_service`
- `acknowledge_alert`
- `approve_bounded_operational_action`

Mapeo de comandos actual:

| Comando | Clase permitida |
| --- | --- |
| `/status`, `/health`, `/show-watermarks`, `/show-recent-decisions`, `/show-failover-state`, `/show-news-gate`, `/show-reconciliation` | `read_status` |
| `/validate-demo` | `validate_system` |
| `/pause`, `/resume`, `/stop` | `pause_resume_service` |
| `/start-demo`, `/approve-reconcile <decision_id>`, `/export-audit` | `approve_bounded_operational_action` |

`acknowledge_alert` está reservado para un futuro comando explícito de reconocimiento de alertas. Se modela intencionalmente ahora para que las categorías de política y auditoría permanezcan estables.

## Clases de Comandos Prohibidas

El guardián de política rechaza estas clases antes del enrutamiento de comandos:

- `direct_trade_placement`
- `risk_override_unbounded`
- `arbitrary_shell_execution`
- `credential_access`
- `secret_export`
- `direct_broker_mutation_outside_execution_service`

Códigos de razón de rechazo representativos:

- `PROHIBITED_DIRECT_TRADE_PLACEMENT`
- `PROHIBITED_RISK_OVERRIDE_UNBOUNDED`
- `PROHIBITED_ARBITRARY_SHELL_EXECUTION`
- `PROHIBITED_CREDENTIAL_ACCESS`
- `PROHIBITED_SECRET_EXPORT`
- `PROHIBITED_DIRECT_BROKER_MUTATION`

## Campos de Solicitud Requeridos

Cada solicitud de comando debe incluir:

- `command_text`
- `requested_by`
- `source_channel`
- `correlation_id`
- `requested_at`
- `auth_token`

Los comandos sensibles también deben incluir:

- `approval.approved`
- `approval.approved_by`
- `approval.approval_reason`
- `approval.approved_at`
- `approval.expires_at`

El guardián de política rechaza los campos de identidad o correlación faltantes antes de que ocurra cualquier acción local.

## Reglas de Análisis

El análisis es intencionalmente estricto y determinista:

- los comandos deben comenzar con `/`
- los verbos de comando deben coincidir exactamente con el enum de comandos admitidos
- los argumentos adicionales no admitidos son rechazados
- `/approve-reconcile` requiere exactamente un `decision_id`
- los payloads de múltiples líneas y los marcadores de encadenamiento de comandos al estilo shell son rechazados

## Reglas de Aprobación

Los comandos sensibles están acotados por estas reglas:

- se requiere aprobación para `/start-demo`, `/stop`, `/pause`, `/resume`, `/approve-reconcile` y `/export-audit`
- la aprobación debe estar explícitamente marcada como aprobada
- la aprobación debe tener una caducidad
- la caducidad de la aprobación debe ser posterior a la marca de tiempo de aprobación
- la vida útil de la aprobación no debe exceder `policy.approval_ttl_minutes`
- la aprobación todavía debe ser válida en el momento del procesamiento del comando

Esto evita que aprobaciones no acotadas o efectivamente permanentes sean repetidas más tarde.

## Autenticación y Autorización

Autenticación:

- el gateway envía un token sin procesar
- el centro de comandos lo hash localmente con SHA-256
- el hash se compara con `OPENCLAW_CONTROL_TOKEN_SHA256` usando comparación en tiempo constante

Autorización:

- `requested_by` debe estar en `auth.allowed_requesters`
- `source_channel` debe estar en `auth.allowed_channels`
- el texto del comando se clasifica en una clase de comando permitida o prohibida

## Rastro de Auditoría

Se registran dos capas de auditoría:

- `control_center_policy_decision`
  - emitido por el guardián de política tanto para solicitudes permitidas como denegadas
- `control_center_command`
  - emitido por el centro de comandos después del manejo final del comando o rechazo

Artefactos principales:

- `logs/control_center/command_center_audit.jsonl`
- `logs/<mode>/audit_events.jsonl`
- registros de auditoría SQLite mediante el almacén de auditoría existente

Los payloads almacenados redactan `auth_token`.

## Ejemplo de Payload Permitido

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

Resultado de política representativo:

```json
{
  "allowed": true,
  "allowed_command_class": "validate_system",
  "forbidden_command_class": null,
  "requires_approval": false,
  "reason_codes": ["POLICY_ACCEPTED"]
}
```

## Ejemplo de Payload Bloqueado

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

Resultado de política representativo:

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

## Notas del Runbook del Operador

Antes de usar el centro de comandos:

1. Confirma que `OPENCLAW_CONTROL_TOKEN_SHA256` está configurado localmente y no confirmado.
2. Confirma que la identidad del llamante y el canal coinciden con las listas de permitidos en `config/openclaw-control.yaml`.
3. Usa `/status`, `/health` o `/validate-demo` antes de cualquier acción sensible.
4. Requiere una nueva aprobación explícita para `/start-demo`, `/pause`, `/resume`, `/stop`, `/approve-reconcile` y `/export-audit`.

Si se rechaza un comando:

1. Lee los `reason_codes` de rechazo.
2. No traduzcas automáticamente un comando de texto libre rechazado a un comando diferente.
3. Si el rechazo está relacionado con la autenticación, corrige la identidad/canal/token del gateway en lugar de relajar las listas de permitidos.
4. Si el rechazo está relacionado con la aprobación, emite una nueva aprobación acotada en lugar de extender la antigua indefinidamente.
5. Si el rechazo es una clase de comando prohibida, detente. Esa solicitud está fuera del límite del plano de control por diseño.

## Límite Operativo

Las guardas de seguridad de OpenClaw no permiten:

- colocación directa de operaciones
- mutación de órdenes del broker fuera del servicio de ejecución
- paso a través de comandos de shell
- inspección de credenciales
- exportación de secretos
- cambios de riesgo no acotados

Esas acciones permanecen fuera del centro de comandos incluso en modo demo supervisado.
