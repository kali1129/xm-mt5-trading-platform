# Integración de OpenClaw (Legacy)

Este documento se conserva únicamente como referencia histórica. OpenClaw ya no es una dependencia de runtime para el bot de trading MT5. La ruta de control activa del operador es la capa de control interna local documentada en [local-command-center.md](local-command-center.md).

## Propósito

OpenClaw es la capa de orquestación y supervisión para los flujos de trabajo operativos en torno al sistema de trading. Está intencionalmente separado de la autoridad de trading.

## Responsabilidades Permitidas

- resumen de incidentes
- agregación de paquetes de noticias
- recopilación de dashboards
- enrutamiento de tareas para la automatización no crítica
- solicitudes de revisión de contexto en cola
- reenvío de alertas a canales externos

## Responsabilidades Prohibidas

- colocar o modificar operaciones
- eludir la autoridad de ejecución de MT5
- cambiar los límites de riesgo rígidos
- anular decisiones de ejecución bloqueadas
- emitir comandos específicos del broker

## Componentes

| Módulo | Responsabilidad |
| --- | --- |
| `src/integrations/openclaw_adapter.py` | Construye eventos y solicitudes de despacho tipados de OpenClaw |
| `src/integrations/openclaw_event_bus.py` | Proporciona transporte de eventos seguro para colas respaldado por archivos con protección de duplicados |
| `src/integrations/openclaw_task_router.py` | Mapea los tipos de eventos permitidos a colas operativas y bloquea las directivas prohibidas |

Para el plano de control orientado al operador, consulta `docs/openclaw-command-center.md`.
Para la configuración del espacio de trabajo local, raíz del repositorio y latido, consulta `docs/openclaw-setup.md`.

## Modelo de Eventos

Cada evento de OpenClaw incluye:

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

Tipos de eventos admitidos:

- `INCIDENT_SUMMARY`
- `NEWS_PACKAGE`
- `DASHBOARD_SNAPSHOT`
- `TASK_ROUTE`
- `CONTEXT_REVIEW_REQUEST`
- `ALERT_FORWARD`

Comandos acotados admitidos:

- `SUMMARIZE_INCIDENT`
- `AGGREGATE_NEWS`
- `UPDATE_DASHBOARD`
- `ROUTE_NON_CRITICAL_TASK`
- `QUEUE_CONTEXT_REVIEW`
- `FORWARD_ALERT`

## Modelo de Cola

El bus de eventos predeterminado está respaldado por archivos:

```text
data/openclaw_queue/
  pending/
  acked/
  failed/
```

Comportamiento de cola:

- publicar crea un payload JSON inmutable por evento
- los valores de `event_id` duplicados se rechazan de forma segura
- `ack` mueve un mensaje a `acked`
- `fail` mueve un mensaje a `failed`
- el reintento incrementa los metadatos de entrega sin cambiar el conjunto de comandos acotados

## Separación Operativa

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

## Jerarquía de Decisiones

1. Las decisiones de trading son producidas localmente por los módulos de estrategia, riesgo y ejecución.
2. Los módulos de monitoreo y puerta pueden publicar eventos operativos.
3. El enrutador de OpenClaw valida el tipo de evento y los comandos acotados.
4. Cualquier evento que contenga directivas de trading es bloqueado.
5. Los consumidores de OpenClaw pueden resumir o enrutar tareas pero no pueden enviar comandos de ejecución de vuelta a la ruta del broker.

## Categorías de Eventos de Muestra

- incidente de orden rechazada
- paquete de deriva de reconciliación
- solicitud de revisión de conflicto de noticias
- resumen del dashboard diario
- reenvío de alerta de modo de failover

## Suposiciones de Despliegue

- despliegue con Windows como plataforma principal con acceso al sistema de archivos local
- directorios de cola en el mismo disco local para movimientos de archivos seguros
- los trabajadores de OpenClaw son procesos separados del bucle de trading principal
- la integración puede deshabilitarse sin cambiar el comportamiento del trading

## Expectativas de Auditoría

La actividad relacionada con OpenClaw debe permanecer observable a través de:

- `logs/<mode>/audit_events.jsonl`
- `logs/<mode>/alerts.jsonl`
- archivos de cola de OpenClaw bajo `data/openclaw_queue/`

Los IDs de correlación deben preservarse desde el evento de origen hasta el resumen de incidente aguas abajo.
