# Política de Failover

## Propósito

Esta política rige la operación degradada cuando el contexto de Codex, la recopilación de noticias, la conectividad de MT5, la reconciliación, el control de Telegram o el plano de control local se vuelve poco confiable. Es conservadora por diseño:

- los límites de riesgo rígidos permanecen en vigor
- la autoridad de ejecución permanece en MT5 más los controles de riesgo y ejecución de Python
- ninguna ruta de failover puede colocar operaciones fuera del servicio de ejecución normal
- cada decisión de failover se escribe en `logs/llm_failover_audit.jsonl`

## Módulos Activos

| Módulo | Responsabilidad |
| --- | --- |
| `src/integrations/fallback_modes.py` | Define los modos degradados permitidos y el orden de restricción |
| `src/integrations/backoff_policy.py` | Programa de reintentos acotado para fallos LLM reintentables |
| `src/integrations/llm_failover.py` | Clasifica fallos, evalúa la degradación del runtime, selecciona el modo de respaldo y escribe registros de auditoría |
| `src/monitoring/failover_audit.py` | Registros de auditoría de failover dedicados y resúmenes |
| `src/monitoring/control_center_views.py` | Expone el estado de failover actual al centro de comandos local y a la capa de control de Telegram |

## Modos de Respaldo

| Modo | Nuevas Entradas | Gestión de Posiciones Abiertas | Estado del Servicio |
| --- | --- | --- | --- |
| `QUANT_ONLY` | Permitidas bajo reglas rígidas existentes | Permitida | El servicio permanece activo |
| `QUEUE_CONTEXT_ANALYSIS` | Bloqueadas | Permitida | Solicitud en cola para análisis acotado posterior |
| `REVIEW_REQUIRED` | Bloqueadas | Permitida bajo reglas rígidas existentes | Revisión del operador requerida |
| `NO_NEW_TRADES` | Bloqueadas | Permitida bajo reglas rígidas existentes | El monitoreo continúa |
| `MANAGE_OPEN_POSITIONS_ONLY` | Bloqueadas | Permitida | El runtime es en la práctica solo de cierre |
| `PAUSE_SERVICE` | Bloqueadas | Bloqueada | Se aplican el comportamiento de kill switch y pausa |

## Matriz de Failover

La matriz predeterminada del repositorio está definida en `config/failover.yaml`.

| Código de Razón | Modo Predeterminado | Intención |
| --- | --- | --- |
| `RATE_LIMIT` | `QUEUE_CONTEXT_ANALYSIS` | Reintentar de forma segura, luego poner en cola el contexto si todavía no está disponible |
| `TIMEOUT` | `REVIEW_REQUIRED` | Tratar el contexto demorado como poco confiable |
| `UNAVAILABLE` | `NO_NEW_TRADES` | Bloquear nuevas entradas cuando el estado del servicio es incierto |
| `MALFORMED_RESPONSE` | `REVIEW_REQUIRED` | La salida acotada inválida requiere revisión humana |
| `STALE_REQUEST` | `NO_NEW_TRADES` | El contexto caducado no debe influir en las entradas |
| `UNKNOWN_ERROR` | `REVIEW_REQUIRED` | Respaldo conservador para fallos no categorizados |
| `CODEX_UNAVAILABLE` | `NO_NEW_TRADES` | Bloquear nuevas entradas si la ruta de contexto de Codex no está disponible |
| `NEWS_COLLECTOR_UNAVAILABLE` | `NO_NEW_TRADES` | Bloquear nuevas entradas si las fuentes de noticias aprobadas están completamente no disponibles |
| `MT5_DISCONNECTED` | `PAUSE_SERVICE` | Pausar el runtime cuando la conectividad del broker no es saludable |
| `STALE_BRIDGE_MESSAGES` | `NO_NEW_TRADES` | Rechazar nuevas entradas con estado del puente obsoleto |
| `REPEATED_RECONCILIATION_PENDING` | `MANAGE_OPEN_POSITIONS_ONLY` | Dejar de abrir nuevas posiciones cuando el estado de ejecución no se está reconciliando correctamente |
| `REPEATED_RECONCILIATION_DEFERRED` | `MANAGE_OPEN_POSITIONS_ONLY` | Restringir el runtime hasta que la reconciliación se estabilice |
| `TELEGRAM_CONTROL_UNAVAILABLE` | `REVIEW_REQUIRED` | Preservar la postura supervisada de demo cuando el control de chat del operador está degradado |
| `STARTUP_SELF_CHECK_DEGRADED` | `REVIEW_REQUIRED` | Escalar solo cuando los hallazgos del arranque son operativamente relevantes para la seguridad del runtime |
| `DUPLICATE_RUNTIME_PROCESSES` | `PAUSE_SERVICE` | Pausar con múltiples procesos de runtime supervisados |
| `LOCAL_CONTROL_PLANE_DEGRADED` | `REVIEW_REQUIRED` | Requerir revisión cuando la interfaz de control local está degradada |
| `LOCAL_CONTROL_AUTH_UNAVAILABLE` | `REVIEW_REQUIRED` | Requerir revisión cuando la autenticación del plano de control no está disponible |

## Reglas de Escalada Deterministas

Orden de restricción, de menos restrictivo a más restrictivo:

1. `QUANT_ONLY`
2. `QUEUE_CONTEXT_ANALYSIS`
3. `REVIEW_REQUIRED`
4. `NO_NEW_TRADES`
5. `MANAGE_OPEN_POSITIONS_ONLY`
6. `PAUSE_SERVICE`

Si múltiples razones están activas al mismo tiempo, el modo más restrictivo gana. La decisión seleccionada también lleva la lista completa de `reason_codes` para que el operador pueda ver el conjunto de causas completo.

## Integración en Runtime

El coordinador live evalúa el failover en dos lugares:

1. Ruta de solicitud LLM: revisión de contexto de Codex acotada
2. Ruta operativa de runtime: conectividad MT5, frescura del puente, cartera de reconciliación, preparación del control de Telegram y preparación del plano de control local

Si la degradación del runtime está activa, el coordinador aplica la puerta de failover antes de que el motor de riesgo apruebe una nueva entrada. En `PAUSE_SERVICE`, los indicadores de control se escriben con `kill_switch=true`.

La instantánea operativa ahora incluye:

- último payload de auditoría de la autoverificación de arranque
- conectividad del puente MT5 actual y antigüedad del mensaje
- contadores de reconciliación pendiente y diferida
- preparación del control de Telegram
- preparación del plano de control local
- recuento de procesos de runtime supervisados duplicados

Las advertencias solo de publicación como `PUBLICATION_HYGIENE` permanecen visibles en las comprobaciones de arranque y versión, pero no escalan el failover del runtime para el trading live-demo supervisado.

## Umbrales

Umbrales predeterminados en `config/failover.yaml`:

- `stale_request_after_seconds: 20`
- `reconciliation_pending_threshold: 3`
- `reconciliation_deferred_threshold: 2`
- `duplicate_runtime_process_threshold: 2`

## Regla de Seguridad del Contexto

`critical_context_required_for_new_entries: true` significa que el controlador no permitirá nuevas entradas cuando falte el contexto crítico, incluso si una razón configurada se resolvería de otra manera a un modo menos restrictivo.

## Salidas de Auditoría

Artefactos principales de failover:

- `logs/llm_failover_audit.jsonl`
- `logs/<mode>/audit_events.jsonl`
- `logs/<mode>/alerts.jsonl`

Cada registro de failover incluye:

- `correlation_id`
- `event_type`
- `source`
- `mode`
- `reason_codes`
- `summary`
- payload con contexto de solicitud o runtime

Los resúmenes orientados al operador se generan directamente en la decisión de failover para que las notificaciones de Telegram, los registros de auditoría y las vistas de control local describan todos el mismo modo, conjunto de razones y postura de nuevas entradas.

## Vista del Operador

`/show-failover-state` en el centro de comandos local ahora muestra:

- política de failover cargada
- matriz de razón a modo
- profundidad de la cola
- resumen de auditoría de failover dedicado
- evaluación de failover del runtime actual
- estado del plano de control local
- recuentos de reconciliación pendiente/diferida

## Reglas de Retroceso

Los reintentos acotados solo se aplican a las razones reintentables configuradas. Política predeterminada:

- reintentos: `RATE_LIMIT`, `TIMEOUT`
- intentos máximos: `2`
- demora exponencial: `1s`, luego `2s`, con un límite de `10s`

Ninguna ruta de reintento puede eludir los límites del servicio ni rotar identidades, sesiones o proveedores.
