# Inventario de Desacoplamiento de OpenClaw

## Propósito

Este inventario identifica cada dependencia actual de OpenClaw que todavía aparece en el código de runtime, código del plano de control, configuración, pruebas y documentación. El objetivo es eliminar la dependencia de OpenClaw de forma segura sin cambiar la autoridad de ejecución de MT5, la autoridad de riesgo de Python ni las características del operador de Telegram.

## Reglas de Clasificación

- `runtime critical`: requerido por la superficie de operador/control local actual o las comprobaciones de arranque/runtime
- `optional`: presente en runtime, pero no requerido para la ejecución de operaciones MT5 o la aplicación de riesgo
- `documentation only`: referencias en docs/config sin efecto directo en runtime
- `deprecated`: superficie de compatibilidad o configuración no utilizada que debe eliminarse después de que exista un reemplazo

## Archivos Inspeccionados

El alcance de búsqueda cubrió todos los archivos `*.py`, `*.md`, `*.yaml`, `*.yml` y `*.ps1` bajo:

- `src/decision`
- `src/integrations`
- `src/monitoring`
- `src/settings`
- `config`
- `docs`
- `scripts`
- `tests`

Archivos clave inspeccionados en detalle:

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

## Inventario de Dependencias

| Área | Archivos | Rol actual | Clasificación | Disposición siguiente |
| --- | --- | --- | --- | --- |
| Sondeo de runtime de arranque | `src/settings/startup_self_check.py`, `src/integrations/openclaw_runtime.py` | Reporta disponibilidad de `openclaw_control_plane` y requiere token/configuración de OpenClaw para la preparación del control de Telegram | `runtime critical` para las comprobaciones de operaciones actuales, no crítico para la ejecución de operaciones | `replace` con comprobación de preparación del plano de control local neutral |
| Registro de arranque del coordinador | `src/decision/coordinator.py` | Sondea el plano de control de OpenClaw y registra el evento de auditoría `openclaw_control_plane`; construye el payload de incidente de arranque a través de `OpenClawAdapter` | `optional` | `remove` después de que exista un evento de estado de plano de control neutral |
| Centro de comandos local central | `src/integrations/openclaw_command_center.py`, `src/integrations/openclaw_command_router.py`, `src/integrations/openclaw_command_models.py`, `src/integrations/openclaw_policy_guard.py`, `src/integrations/openclaw_authz.py`, `src/integrations/openclaw_approval_flow.py` | Plano de control local real usado por Telegram y solicitudes del operador local | `runtime critical` para el flujo de trabajo del operador actual | `replace` con nombres y configuración `local_command_center` neutral, preservando el comportamiento |
| Panel de operador de Telegram | `src/integrations/telegram_command_center.py`, `scripts/run_telegram_control_bot.py` | El panel de Telegram delega cada acción del operador al stack del centro de comandos de OpenClaw y usa `OPENCLAW_CONTROL_TOKEN` | `runtime critical` para el control de Telegram | `replace` su dependencia con el centro de comandos local neutral, preservando la UX de Telegram |
| Vistas del centro de control | `src/monitoring/control_center_views.py` | Construye vistas de estado/salud/exportación usando el estado/configuración/proceso de OpenClaw | `runtime critical` para el centro de comandos actual | `replace` con vistas del centro de control neutral |
| Redacción de salud | `src/monitoring/healthcheck.py` | Solo tiene redacción específica del plano de control de OpenClaw | `optional` | `replace` la redacción con redacción del plano de control local neutral |
| Configuración de runtime de OpenClaw | `config/openclaw-control.yaml`, `src/integrations/openclaw_runtime.py` | Configuración del plano de control local, hash de token, latido, estado de proceso, exportaciones | `runtime critical` para el centro de comandos actual | `replace` con `control-center.yaml` neutral; mantener alias de cargador temporal durante la migración |
| Controles de configuración/entorno | `config/base.yaml`, `src/settings/models.py`, `src/settings/loader.py` | Lleva `OPENCLAW_ENABLED` y `OPENCLAW_WEBHOOK_URL` a la configuración de la aplicación | `optional` | `remove` o `stub` después de que se introduzca la configuración del plano de control neutral |
| Adaptador de orquestación | `src/integrations/openclaw_adapter.py` | Empaquetado de eventos acotados y payloads de compatibilidad de arranque; sin autoridad de ejecución | `optional` | `remove` |
| Bus de eventos y enrutador de tareas | `src/integrations/openclaw_event_bus.py`, `src/integrations/openclaw_task_router.py` | Enrutamiento de eventos/orquestación estilo cola para flujos de trabajo de OpenClaw | `optional` | `remove` a menos que se mantenga explícitamente una abstracción de cola local genérica |
| Exportaciones de integración | `src/integrations/__init__.py` | Reexporta tipos y clases de adaptador de OpenClaw | `deprecated` | `remove` después de que se reconfiguren las importaciones |
| Superficie de entorno de token/hash | `OPENCLAW_CONTROL_TOKEN`, `OPENCLAW_CONTROL_TOKEN_SHA256` en código/docs/pruebas | Autenticación para el centro de comandos local actual y el panel de Telegram | `runtime critical` hoy, pero el nombre está acoplado al proveedor | `replace` con nombres de token de control local neutral; mantener alias temporalmente |
| Superficie de entorno de webhook | `OPENCLAW_WEBHOOK_URL` en configuración/docs | Cargado en configuración pero no usado en el flujo de runtime activo | `deprecated` | `remove` |
| Docs de OpenClaw | `docs/openclaw-command-center.md`, `docs/openclaw-integration.md`, `docs/openclaw-security.md`, `docs/openclaw-setup.md` | Docs de operador y arquitectura para el plano de control específico de OpenClaw | `documentation only` | `remove` o `replace` con docs del centro de control local neutral |
| Docs mixtos con menciones de OpenClaw | `docs/architecture.md`, `docs/deployment.md`, `docs/operations.md`, `docs/monitoring-audit.md`, `docs/telegram-command-center.md`, `docs/secrets-handling.md`, `docs/github-backup.md` | Referencias cruzadas, ejemplos de entorno, notas de respaldo y seguridad | `documentation only` | `replace` referencias específicas después de la migración del runtime |
| Pruebas para el stack de OpenClaw | `tests/test_openclaw_command_center.py`, `tests/test_openclaw_integration.py`, `tests/test_openclaw_policy_guard.py`, `tests/test_openclaw_runtime.py` | Cobertura para el centro de comandos y el stack de orquestación con nombre de OpenClaw actual | `optional` | `replace` con pruebas genéricas del centro de comandos local; eliminar pruebas solo de orquestación si la característica es eliminada |
| Pruebas con indicadores de OpenClaw | `tests/test_settings.py`, `tests/test_coordinator_live_service.py`, `tests/test_decision_flow_integration.py`, `tests/test_backtest*.py`, `tests/test_paper_simulator.py`, `tests/test_telegram_command_center.py` | Usan `OPENCLAW_ENABLED` o suposiciones de token/configuración de OpenClaw en fixtures y aserciones | `optional` | `replace` como parte de la migración de configuración y Telegram |

## Evaluación de Seguridad Actual

### Lo que no es crítico para OpenClaw

- Puente MT5
- motor de estrategia
- motor de riesgo
- enrutamiento de órdenes
- lógica de reconciliación
- motor de política de failover
- lógica de puerta de noticias
- autoridad de ejecución

OpenClaw no está en la ruta de ejecución del broker. Actualmente es una dependencia del operador/plano de control y una dependencia de arranque/reporte.

### Lo que está actualmente acoplado

- El control de Telegram está acoplado a los modelos de solicitud, autenticación, política y enrutamiento con nombre de OpenClaw.
- Las comprobaciones de arranque y los dashboards todavía usan nombres de estado específicos de OpenClaw y lógica de preparación.
- El coordinador todavía emite un evento de auditoría de arranque de OpenClaw aunque la ejecución de operaciones no lo requiera.

## Qué Debe Cambiar Después

Estos son los archivos exactos que deben cambiar en el próximo pase de implementación.

### Primera oleada: neutralizar el plano de control sin cambiar el comportamiento

- `src/integrations/openclaw_command_center.py`
- `src/integrations/openclaw_command_router.py`
- `src/integrations/openclaw_command_models.py`
- `src/integrations/openclaw_policy_guard.py`
- `src/integrations/openclaw_authz.py`
- `src/integrations/openclaw_approval_flow.py`
- `src/integrations/telegram_command_center.py`
- `scripts/run_telegram_control_bot.py`
- `config/openclaw-control.yaml`

Acción recomendada:

- introducir reemplazos neutrales como `local_command_center.py`, `local_command_router.py`, `local_command_models.py` y `config/control-center.yaml`
- mantener los módulos con nombre de OpenClaw como envoltorios o alias temporalmente para que Telegram y las pruebas sigan funcionando durante la migración

### Segunda oleada: eliminar el acoplamiento de runtime/estado

- `src/settings/models.py`
- `src/settings/loader.py`
- `src/settings/startup_self_check.py`
- `src/monitoring/control_center_views.py`
- `src/monitoring/healthcheck.py`
- `src/decision/coordinator.py`

Acción recomendada:

- reemplazar `openclaw_enabled` y `openclaw_webhook_url`
- reemplazar el elemento de salud `openclaw_control_plane` con un elemento del plano de control local neutral o del centro de comandos
- eliminar la dependencia del coordinador en el arranque de `OpenClawAdapter`

### Tercera oleada: eliminar los restos de orquestación opcionales

- `src/integrations/openclaw_adapter.py`
- `src/integrations/openclaw_event_bus.py`
- `src/integrations/openclaw_task_router.py`
- `src/integrations/__init__.py`

Acción recomendada:

- eliminar estos una vez que no queden referencias de runtime o docs

### Cuarta oleada: limpiar docs y pruebas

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
- pruebas relacionadas de configuración/Telegram/coordinador

## Orden de Desacoplamiento Seguro

1. **Crear primero módulos neutrales del centro de comandos local**
   - Mantener los módulos con nombre de OpenClaw existentes como envoltorios o alias.
   - No tocar la lógica de MT5, ejecución ni riesgo.

2. **Recablear Telegram al centro de comandos neutral**
   - Preservar los comandos, autenticación, aprobaciones y registro de auditoría actuales.
   - Introducir nombres de token neutros, pero mantener `OPENCLAW_CONTROL_TOKEN` como alias temporal.

3. **Reemplazar referencias de arranque y salud**
   - Reemplazar `openclaw_control_plane` con preparación del plano de control local neutral.
   - Mantener el comportamiento degradado seguro: si el centro de comandos no está disponible, el trading continúa sin acciones del plano de control.

4. **Eliminar payloads de arranque solo del coordinador de OpenClaw**
   - Eliminar el uso de `OpenClawAdapter` del arranque.
   - Preservar el registro de auditoría con un nombre de evento neutral.

5. **Eliminar código de orquestación/bus de eventos no utilizado**
   - Solo después de que no queden importaciones.

6. **Eliminar configuración/entorno/docs/pruebas específicas de OpenClaw**
   - Eliminar `OPENCLAW_ENABLED`
   - Eliminar `OPENCLAW_WEBHOOK_URL`
   - Renombrar el token de control y el archivo de configuración
   - Actualizar docs y pruebas al final

## Notas de Transición Segura

- El control de Telegram no debe eliminarse durante la transición. Debe moverse de un backend con nombre de OpenClaw a un backend del centro de comandos local neutral.
- El comportamiento de failover debe permanecer sin cambios. Está impulsado por `llm_failover.py` y no requiere OpenClaw.
- Los controles de seguridad manuales deben permanecer intactos:
  - archivo kill switch
  - indicadores de control del puente
  - autoverificación de arranque
  - registro de aprobación de reconciliación
  - registro de auditoría
- No se requieren cambios en el EA de MT5 para el pase de desacoplamiento de OpenClaw.

## Capa de Compatibilidad Temporal Recomendada

Preservar estos temporalmente durante la migración:

- `OPENCLAW_CONTROL_TOKEN` como alias a un token de control local neutral
- `config/openclaw-control.yaml` como una configuración de compatibilidad delgada que reenvía al cargador de configuración neutral
- Módulos de Python con nombre de OpenClaw como shims de importación que reenvían a clases neutras

Esto mantiene la operación de demo supervisada estable mientras la dependencia se elimina por etapas.
