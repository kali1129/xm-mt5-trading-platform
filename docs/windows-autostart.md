# Inicio Automático de Windows

## Propósito

Este documento describe la ruta de inicio automático con el Programador de Tareas de Windows para la operación supervisada de XM MT5 después de un reinicio o inicio de sesión.

El inicio automático está acotado intencionalmente:

- `DEMO` y `PAPER` pueden iniciarse automáticamente
- `REAL` nunca inicia el trading automáticamente
- El control de Telegram puede iniciarse incluso cuando `REAL` está seleccionado
- El control local, la ejecución MT5 y los controles de riesgo de Python siguen siendo la única autoridad de ejecución

## Tareas Creadas

El script de instalación crea exactamente estas entradas en el Programador de Tareas para el usuario actual de Windows:

- `XM MT5 Bot - Telegram Control`
- `XM MT5 Bot - Runtime Autostart`

Ambas tareas usan disparadores `Al iniciar sesión` para que el contexto de la sesión de escritorio y el terminal MT5 estén disponibles.

## Scripts

- `scripts/install_autostart_tasks.ps1`
  - crea o recrea las tareas programadas
- `scripts/remove_autostart_tasks.ps1`
  - elimina las tareas programadas
- `scripts/show_autostart_task_status.ps1`
  - imprime el estado actual de la tarea más el JSON de estado de inicio automático más reciente
- `scripts/test_autostart.ps1`
  - ejecuta la misma lógica de orquestación de arranque sin reiniciar
- `scripts/start_on_boot.ps1`
  - orquesta el inicio de Telegram y el runtime
- `scripts/start_telegram_if_ready.ps1`
  - espera a que haya red, evita instancias duplicadas de Telegram, inicia el bot de control
- `scripts/start_demo_if_ready.ps1`
  - lee el modo guardado, bloquea `REAL`, espera la preparación, luego inicia el runtime seleccionado

## Flujo de Inicio

Después del inicio de sesión en Windows:

1. `XM MT5 Bot - Telegram Control` se inicia primero.
2. Espera a que haya conectividad de red básica.
3. Elimina el estado PID obsoleto de Telegram y omite si ya existe un bot de control activo.
4. Inicia el bot de control de Telegram y confirma el archivo PID activo.
5. `XM MT5 Bot - Runtime Autostart` se inicia después de un retraso mayor.
6. Lee `data/control_center/runtime_mode_state.json`.
7. Si el modo seleccionado es `REAL`, registra `BLOCKED_REAL_LOCKED` y no inicia el trading.
8. Si el modo seleccionado es `DEMO` o `PAPER`, espera los requisitos previos con reintentos acotados y retroceso.
9. Para `DEMO`, comprueba:
   - red
   - inicio de sesión/conectividad de MT5
   - rutas de entrada/salida del puente
   - salud del control local
   - guarda de runtime duplicado
10. Inicia el runtime a través del control local con `/start-demo`, preservando la ruta de inicio acotada existente.

## Estado Restaurado Tras Reinicio

El inicio automático se basa en el estado persistido normal ya usado por el plano de control:

- modo actual: `data/control_center/runtime_mode_state.json`
- estado del proceso gestionado: `data/control_center/process_state.json`
- estado de riesgo diario: `data/daily_pnl_state.json`
- estado de inicio automático: `data/control_center/autostart_status.json`

Esto significa que un reinicio preserva:

- el modo seleccionado si es `DEMO` o `PAPER`
- la configuración de objetivo/límite diario
- los símbolos permitidos hoy
- el modo y estado visibles por el operador

## Registros y Estado

El inicio automático escribe:

- JSON de estado: `data/control_center/autostart_status.json`
- registro de eventos: `logs/control_center/autostart/autostart_events.jsonl`
- stdout/stderr de Telegram:
  - `logs/control_center/autostart/telegram_control_bot.stdout.log`
  - `logs/control_center/autostart/telegram_control_bot.stderr.log`

Telegram y `Modo actual` / `Estado` local muestran un resumen conciso del inicio automático cuando está disponible.

## Comandos

Instalar o recrear tareas:

```powershell
cd C:\Users\<tu-usuario>\bugbounty\xm-mt5-trading-platform
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\install_autostart_tasks.ps1 -Recreate
```

Eliminar tareas:

```powershell
cd C:\Users\<tu-usuario>\bugbounty\xm-mt5-trading-platform
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\remove_autostart_tasks.ps1
```

Ver estado de tareas:

```powershell
cd C:\Users\<tu-usuario>\bugbounty\xm-mt5-trading-platform
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\show_autostart_task_status.ps1
```

Probar la ruta completa de inicio automático sin reiniciar:

```powershell
cd C:\Users\<tu-usuario>\bugbounty\xm-mt5-trading-platform
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test_autostart.ps1
```

## Requisitos Manuales Restantes

- MT5 todavía debe poder reconectarse al perfil de terminal demo previsto.
- Si `XM_MT5_PATH` está configurado, el inicio automático del runtime puede lanzar el proceso del terminal cuando no está presente.
- `REAL` sigue siendo solo manual:
  - sin inicio de trading automático
  - todavía se requiere desbloqueo local
  - el control de Telegram puede ejecutarse, pero se requiere intervención del operador antes de cualquier inicio del modo real
