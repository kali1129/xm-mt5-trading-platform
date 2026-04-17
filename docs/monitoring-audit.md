# Capa de Monitoreo y Auditoría

## Propósito

Esta capa proporciona visibilidad operativa, alertas conservadoras y rastros de auditoría estilo cumplimiento para el ecosistema del bot de trading MT5. Está diseñada para observar el sistema, no para eludir la autoridad de ejecución o los controles de riesgo rígidos.

## Componentes Implementados

- `src/monitoring/healthcheck.py`
  - Comprobaciones de salud del terminal MT5, cuenta, datos de mercado, reconciliación y modo de runtime.
- `src/monitoring/alerts.py`
  - Alertas estructuradas, contadores de anomalías y generación de informes de incidentes.
- `src/monitoring/performance_tracker.py`
  - Contadores en memoria para señales, operaciones bloqueadas, ejecuciones, bloqueos de puerta de noticias y eventos de failover.
- `src/monitoring/dashboards.py`
  - Instantáneas de dashboard en JSON y texto para revisión del operador.
- `src/monitoring/audit_logger.py`
  - Registro de auditoría de solo adición con resúmenes diarios continuos.
- `src/monitoring/news_audit_log.py`
  - Registro de auditoría de solo adición dedicado y resúmenes para decisiones de la puerta de noticias.

## Áreas Monitoreadas

- salud del terminal MT5
- conectividad de cuenta
- detección de datos obsoletos
- anomalías de spread
- órdenes rechazadas
- activación del modo de failover
- brechas de riesgo diarias
- bloqueos de puerta de noticias
- deriva entre estado interno y del broker
- estado del modo paper/live/demo/backtest

## Cobertura de Auditoría

El registrador de auditoría ahora admite registros explícitos para:

- cada señal
- cada decisión de riesgo
- cada operación bloqueada
- cada intento de ejecución
- cada resultado de ejecución
- cada decisión de contexto LLM
- cada evento de failover
- cada carga de configuración
- cada anulación manual cuando se usa

La ruta de runtime conecta el registrador en la carga de configuración, el flujo de señal/riesgo del coordinador, los intentos de ejecución, los resultados de ejecución y los latidos.

## Salidas

### Registros JSON

- `logs/audit_events.jsonl`
- `logs/news_gate_audit.jsonl`
- `logs/alerts.jsonl`

### Resúmenes legibles por humanos

- `logs/daily_summaries/audit-summary-YYYY-MM-DD.txt`
- `logs/daily_summaries/news-audit-summary-YYYY-MM-DD.txt`
- instantáneas de texto del dashboard
- archivos de texto de informes de incidentes

### Resúmenes estructurados

- instantáneas JSON del dashboard
- JSON de resumen diario de auditoría
- JSON de resumen diario de noticias
- JSON de informe de incidente estructurado

## Resúmenes Diarios

El registrador de auditoría y el registrador de auditoría de noticias pueden construir resúmenes diarios continuos que incluyen:

- total de eventos
- recuentos por tipo de evento
- recuentos por severidad
- contadores de anomalías
- recuentos por puerta de decisión de noticias

## Alertas

El gestor de alertas emite solo alertas operativas acotadas. Ejemplos:

- `SPREAD_ANOMALY`
- `REJECTED_ORDER`
- `FAILOVER_MODE_ACTIVE`
- `DAILY_RISK_BREACH`
- `NEWS_GATE_BLOCK`
- `RECONCILIATION_DRIFT`
- alertas derivadas de salud como `HEALTH_MT5_TERMINAL`

Las alertas pueden combinarse en informes de incidentes estructurados para revisión del operador.

## Instantáneas de Dashboard

Las instantáneas de dashboard combinan:

- instantánea de salud actual
- contadores de rendimiento
- alertas recientes
- contadores de anomalías
- resúmenes diarios opcionales

Estas instantáneas están destinadas a dashboards, consolas del operador o vistas de control local.

## Suposiciones de Despliegue

- despliegue con Windows como plataforma principal
- sistema de archivos local disponible para registros JSONL y resúmenes
- SQLite sigue siendo la fuente de verdad para el almacenamiento de eventos operativos de solo adición ya utilizado por el bot
- los registros de monitoreo JSONL complementan, en lugar de reemplazar, el almacenamiento de auditoría SQLite existente

## Comportamiento Seguro

- el monitoreo nunca coloca operaciones
- las alertas no anulan la ejecución
- las comprobaciones de salud no amplían los permisos de riesgo
- los dashboards son salidas de solo lectura
- los registros de auditoría son de solo adición y deterministas
