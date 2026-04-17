# Centro de Comandos Local

## Propósito

El centro de comandos local es la capa de control operativo interno para el uso supervisado de este repositorio.

Reemplaza a OpenClaw como dependencia de runtime mientras preserva los límites de autoridad de trading existentes:

- MT5 más el EA siguen siendo la ruta de ejecución orientada al broker
- los controles de estrategia, noticias y riesgo de Python siguen siendo la ruta de decisión
- el centro de comandos local solo expone comandos operativos acotados y vistas de solo lectura

## Componentes de Runtime

| Módulo | Responsabilidad |
| --- | --- |
| `src/control/local_command_center.py` | Fachada de nivel superior para el manejo de solicitudes autenticadas y el registro de auditoría de comandos |
| `src/control/local_command_router.py` | Ejecuta comandos operativos acotados y consultas de solo lectura |
| `src/control/local_policy_guard.py` | Aplica análisis estricto, autenticación, ventanas de aprobación y bloqueo de comandos prohibidos |
| `src/control/local_command_models.py` | Contratos de solicitud, respuesta, política, configuración y estado de proceso tipados |
| `src/control/local_runtime.py` | Carga `config/control-center.yaml` y sondea la disponibilidad del plano de control local |
| `src/monitoring/control_center_views.py` | Construye vistas de estado, salud, failover, marca de agua, noticias, reconciliación y auditoría |

## Comandos Admitidos

Solo lectura:

- `/status`
- `/health`
- `/validate-demo`
- `/show-watermarks`
- `/show-recent-decisions`
- `/show-failover-state`
- `/show-news-gate`
- `/show-reconciliation`

Operativos acotados:

- `/pause`
- `/resume`
- `/stop`
- `/start-demo`
- `/approve-reconcile <decision_id>`
- `/export-audit`

## Comandos Prohibidos

El guardián de política local rechaza:

- colocación directa de operaciones
- mutación directa del broker fuera del servicio de ejecución
- anulaciones de riesgo no acotadas
- ejecución arbitraria de shell
- acceso a credenciales o tokens
- exportación de secretos

## Configuración

Configuración principal:

- `config/control-center.yaml`

Variables de entorno principales:

- `LOCAL_CONTROL_ENABLED`
- `LOCAL_CONTROL_TOKEN`
- `LOCAL_CONTROL_TOKEN_SHA256`

La configuración local predeterminada es independiente. No se requiere un latido de gateway a menos que `config/control-center.yaml` habilite el modo gateway. El token sin procesar está destinado a transportes de operador locales como Telegram. El hash permanece disponible para despliegues pre-hasheados o gestionados externamente.

## Salud y Modo Degradado

Las comprobaciones de arranque y las vistas de salud exponen `local_control_health`.

Si el plano de control no está disponible:

- la autoverificación de arranque reporta una advertencia en lugar de bloquear el arranque del trading
- la salud de runtime reporta disponibilidad degradada del plano de control
- MT5, el riesgo y la ejecución continúan operando normalmente
- los comandos del operador permanecen acotados y autenticados cuando Telegram u otro canal del operador está habilitado

## Telegram

Telegram sigue siendo compatible como interfaz del operador sobre el mismo centro de comandos local.

Consulta:

- [telegram-command-center.md](telegram-command-center.md)

## Solicitud de Muestra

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

## Respuesta de Muestra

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

## Salidas de Auditoría

- `logs/control_center/command_center_audit.jsonl`
- `logs/<mode>/audit_events.jsonl`
- `data/control_center/exports/`
