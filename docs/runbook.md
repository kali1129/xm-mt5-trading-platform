# Runbook de Operaciones

## Propósito

Este runbook describe cómo iniciar, observar y solucionar problemas del bot de trading MT5/XM de forma segura.

## Secuencia Diaria del Operador

1. confirmar el modo de runtime previsto
2. verificar que se revisaron los cambios de `.env` y YAML
3. ejecutar la autoverificación de arranque
4. revisar los resúmenes diarios y alertas anteriores
5. iniciar el runtime seleccionado
6. monitorear la salud, alertas y salidas de auditoría
7. confirmar el objetivo de PnL diario de hoy y el límite de pérdida antes de dejar la sesión supervisada
8. confirmar `current_mode`, `requested_mode` y `real_mode_locked` antes de cualquier inicio supervisado

## Comprobaciones Pre-Inicio

Ejecuta:

```powershell
.\scripts\run_self_check.ps1 --mode demo
.\scripts\run_self_check.ps1 --mode paper
.\scripts\run_self_check.ps1 --mode live
```

Comprobaciones esperadas:

- validación de configuración
- directorios de runtime
- capacidad de escritura en SQLite
- conectividad MT5
- estado de notificación de Telegram
- estado de control de Telegram
- disponibilidad de Codex
- estado de autenticación de Codex / modo de autenticación / estado de límite
- estado del colector de noticias
- modo de failover
- salud de reconciliación
- salud del control local
- detección de procesos de runtime duplicados

Notas del operador de Telegram:

- las notificaciones de runtime están gobernadas y limitadas
- `NORMAL` es el modo de operador predeterminado
- solo un runtime/coordinador publica notificaciones de Telegram a la vez de forma predeterminada
- las alertas de failover y operaciones bloqueadas idénticas y repetidas se suprimen en contadores
- `live` recibe digestos periódicos en `NORMAL`; los resúmenes de `demo` y `paper` permanecen suprimidos a menos que `VERBOSE` esté habilitado
- los resúmenes de digesto reemplazan el spam de estado por ciclo
- el control de comandos de Telegram ahora usa un teclado inferior persistente
- `/start`, `/menu`, `/help`, `Menu principal` y saludos comunes restauran el teclado
- el teclado principal solo muestra las secciones de nivel superior; cada sección abre su propio submenú
- `Back` sale de forma segura de un flujo de entrada y regresa al submenú seguro anterior
- los botones del menú principal interrumpen de forma segura los flujos de entrada de texto pendientes, por lo que `Estado`, `Cuenta` o `Symbols hoy` siempre ganan sobre un prompt de `Set symbols` / `Set meta USD` / `Set loss USD` sin terminar
- las respuestas de comandos normales restauran el menú sin publicar un segundo mensaje de panel frágil
- la vista predeterminada del operador es ahora `SIMPLE`, con tarjetas cortas basadas en emojis y notificaciones
- usa `Ver detalle tecnico`, `/detalle` o `/debug` para el desglose técnico completo
- `Modo simple`, `Modo normal` y `Modo verbose` solo cambian la capa de presentación; no cambian los controles de riesgo ni la limitación de notificaciones
- las sugerencias de comandos de Telegram usan `/estado`, `/cuenta`, `/riesgo`, `/activos`, `/ultimas_operaciones`, `/codex`, más formas con guion bajo como `/show_current_mode`; el runtime todavía acepta los alias con guion más antiguos manualmente
- las alertas de autenticación de Codex son solo de cambio de estado
- Telegram expone `Show Codex status` y `Show Codex login help`
- el operador puede establecer el objetivo de beneficio diario de hoy y el límite de pérdida diaria en USD desde Telegram o el control local
- alcanzar cualquiera de los umbrales diarios detiene las nuevas entradas automáticamente por el resto del día de trading
- si `daily_stop_close_only_mode=true`, el runtime puede continuar la gestión acotada de posiciones ya abiertas
- el stop se restablece automáticamente al siguiente día de trading
- la capa de oportunidad acotada ahora escanea un universo de mercado configurable y elige un `primary_focus_symbol` más una pequeña lista de seguimiento secundaria
- el bot puede rotar el enfoque cuando otro símbolo permitido se vuelve materialmente mejor, pero solo después de comprobaciones de histéresis y enfriamiento
- la capa de decisión de IA puede recomendar `ALLOW`, `BLOCK`, `REDUCE_RISK`, `REVIEW`, `SELECT_SYMBOL`, `ROTATE_SYMBOL`, `CANCEL_ENTRY` o `HOLD_OFF`, pero la ejecución todavía depende de la autoridad de pretrade/noticias, riesgo, ejecución y reconciliación
- el operador puede cambiar `PAPER` y `DEMO` directamente desde Telegram con confirmación
- `REAL` permanece visible pero bloqueado a menos que el archivo de desbloqueo local configurado o la puerta de entorno estén presentes
- los cambios de modo son auditables y se persisten en el directorio de estado del control local

Ayudantes de inicio de sesión de Codex en esta estación de trabajo:

- `C:\Users\<your-username>\bugbounty\Codex Manual Login.cmd`
- `C:\Users\<your-username>\bugbounty\Codex Switch Account.cmd`
- `C:\Users\<your-username>\bugbounty\Codex Login Status.cmd`

Apuntan al directorio de inicio global único de Codex en `C:\Users\<your-username>\.codex` y no crean espacios adicionales.

Flujo de recuperación de Codex desde Telegram:

1. Usa `Codex status` para ver `codex_auth_status`, `codex_limit_status` y el último error.
2. Usa `Codex ayuda` para ver los nombres exactos del lanzador y las rutas absolutas.
3. Sigue el lanzador recomendado:
   - `Codex Manual Login.cmd` para `LOGGED_OUT`
   - `Codex Switch Account.cmd` para `AUTH_INVALID`
   - `Codex Login Status.cmd` para `RATE_LIMITED`
   - `Codex Switch Account.cmd` para `USAGE_EXHAUSTED` solo si otra cuenta autorizada está disponible
4. Espera la próxima alerta de cambio de estado o actualiza `Codex status`.

Menú principal persistente de Telegram:

- `Operacion`
- `Estado y cuenta`
- `Riesgo y objetivos`
- `Mercado y activos`
- `Codex y sistema`
- `Menu principal`
- `Back`

Submenús:

- `Operacion`
  - `Iniciar bot`
  - `Pausar`
  - `Reanudar`
  - `Detener`
  - `Modo actual`
  - `Modo PAPER`
  - `Modo DEMO`
  - `REAL`
  - `Habilitar hoy`
  - `Deshabilitar hoy`
- `Estado y cuenta`
  - `Estado`
  - `Cuenta`
  - `Rendimiento`
  - `Ultimas operaciones`
- `Riesgo y objetivos`
  - `Riesgo hoy`
  - `PnL hoy`
  - `Meta actual`
  - `Loss actual`
  - `Set meta USD`
  - `Set loss USD`
  - `Stop diario`
- `Mercado y activos`
  - `Activos`
  - `Universo de mercados`
  - `Mercado elegido ahora`
  - `Ranking actual`
  - `Por que cambio`
  - `Estado contexto`
  - `Symbols hoy`
  - `Set symbols`
  - `Ventana recomendada`
- `Codex y sistema`
  - `Codex status`
  - `Tokens Codex`
  - `Codex ayuda`
  - `Estado autostart`
  - `Estado tareas`
  - `Ver detalle tecnico`
  - `Modo simple`
  - `Modo normal`
  - `Modo verbose`

Vocabulario de estado usado en `Estado`, `Cuenta`, `Riesgo hoy`, `Stop diario` y `Modo actual`:

- `Politica stop diaria`: si las reglas de stop diario están armadas para el día
- `Estado stop diario`: `DISABLED`, `ARMED` o `TRIGGERED`
- `Stop diario disparado`: si un stop de objetivo o pérdida ya se activó hoy
- `Trading habilitado hoy`: palanca de política del operador para el día
- `Nuevas entradas`: si el runtime puede abrir nuevas posiciones ahora mismo
- `Close-only tras stop`: si el runtime está configurado para gestionar posiciones abiertas después de un stop diario
- `Close-only activo`: si el runtime está actualmente restringido a la gestión acotada de posiciones abiertas
- `Monitoreo seguro`: si el runtime es solo de observación porque los bloqueadores activos todavía impiden nuevas entradas

Tarjetas del dashboard del operador ahora disponibles desde Telegram y el control local:

- `Cuenta`
  - saldo del broker
  - patrimonio del broker
  - margen libre del broker
  - capital de estrategia opcional
  - modo actual
  - símbolos activos
  - recuento de posiciones abiertas
  - trading habilitado hoy
  - si se permiten nuevas entradas ahora
  - si el close-only está activo ahora
  - estado de solo monitoreo
  - bloqueador operativo
  - bloqueador contextual
- `Rendimiento`
  - operaciones cerradas hoy
  - victorias
  - pérdidas
  - tasa de victorias
  - PnL realizado hoy
  - PnL flotante cuando está disponible
  - mejor operación
  - peor operación
  - última operación cerrada
- `Riesgo hoy`
  - objetivo diario
  - límite de pérdida diaria
  - PnL realizado
  - política de stop diario habilitada
  - estado del stop diario
  - stop diario activado
  - objetivo alcanzado
  - límite de pérdida alcanzado
  - distancia restante al objetivo y al límite de pérdida
  - si se permiten nuevas entradas ahora
  - si el close-only está activo ahora
- `Activos`
  - símbolos permitidos hoy
  - símbolos actualmente monitoreados
  - símbolo y marco temporal del gráfico actual
  - símbolos con posiciones abiertas
  - elegibilidad del símbolo actual
- `Universo de mercados`
  - universo de mercado configurado
  - símbolos habilitados hoy
  - lista de seguimiento activa
- `Mercado elegido ahora`
  - símbolo de enfoque principal actual
  - alternativas
  - por qué fue elegido
  - qué limita actualmente la entrada
- `Ranking actual`
  - símbolos clasificados
  - puntuación de oportunidad
  - banda de confianza
  - acción de selección
- `Por que cambio`
  - última razón de rotación de enfoque
  - enfoque anterior
  - enfoque actual
- `Estado contexto`
  - calidad de noticias/contexto
  - salud de ejecución
  - salud de reconciliación
  - recomendación acotada actual
- `Ultimas operaciones`
  - las últimas 5 operaciones cerradas donde están disponibles
- `Codex status` y `Tokens Codex`
  - autenticación
  - límite
  - modelo
  - estado del presupuesto
  - último error
  - nombres de lanzadores y rutas de Windows

La redacción de Telegram orientada al operador está ahora intencionalmente dividida:

- vista simple predeterminada
  - corta
  - visual
  - primero el operador
- vista de detalle técnico
  - códigos completos
  - bloqueadores
  - trace ids
  - detalle de failover
  - detalle de reconciliación

El valor predeterminado simple debe responder rápidamente:

- ¿operó o no?
- ¿ganó o perdió?
- ¿está bloqueado o permitido?
- ¿qué debo hacer ahora?

Reglas de visibilidad del presupuesto de Codex:

- valor numérico exacto si la salida local de `codex login status` lo expone de forma confiable
- estimación de mejor esfuerzo si expone una relación de uso confiable
- de lo contrario, `UNKNOWN` explícito

El soporte de inicio automático de Windows también está disponible para la recuperación supervisada después de un reinicio:

- tarea del Programador de Tareas `XM MT5 Bot - Telegram Control`
- tarea del Programador de Tareas `XM MT5 Bot - Runtime Autostart`
- instalar con `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\install_autostart_tasks.ps1 -Recreate`
- eliminar con `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\remove_autostart_tasks.ps1`
- probar sin reinicio usando `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test_autostart.ps1`
- inspeccionar el estado usando `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\show_autostart_task_status.ps1`
- archivo de estado de inicio automático: `data/control_center/autostart_status.json`
- registro de eventos de inicio automático: `logs/control_center/autostart/autostart_events.jsonl`
- `DEMO` y `PAPER` pueden iniciarse automáticamente; `REAL` permanece bloqueado para el inicio automático del trading y solo restaura la ruta de control

Evaluación de calidad de DEMO supervisado repetible:

- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\run_quality_assessment.ps1 -Mode live`
- `.\.venv\Scripts\python.exe .\scripts\run_quality_assessment.py --mode live`
- los artefactos se escriben bajo `logs\live\quality_assessments\`

Controles de oportunidad multimercado:

- el universo configurado proviene de `risk.allowed_symbols`
- los símbolos elegibles de hoy todavía provienen de la lista de permitidos del día del operador
- la configuración de oportunidades vive bajo la nueva sección de configuración `opportunity`
- el runtime escanea el universo permitido, clasifica los símbolos, selecciona un símbolo de enfoque y mantiene el resto solo como lista de seguimiento
- la rotación requiere una ventaja de puntuación significativa y enfriamiento, por lo que el bot no cambia caóticamente entre mercados
- si ningún símbolo supera el umbral acotado, el runtime permanece explícitamente en `NO_TRADE`

## Comandos de Inicio

Demo:

```powershell
.\scripts\run_demo.ps1
```

Paper:

```powershell
.\scripts\run_paper.ps1
```

Backtest:

```powershell
.\scripts\run_backtest.ps1
```

Live:

```powershell
.\scripts\run_live.ps1
```

## Archivos a Observar

- `logs/<mode>/audit_events.jsonl`
- `logs/<mode>/alerts.jsonl`
- `logs/<mode>/news_gate_audit.jsonl`
- `logs/<mode>/daily_summaries/`
- `logs/<mode>/dashboards/`
- `data/xm_bot.sqlite3`
- `mql5/Files/inbound/`
- `mql5/Files/outbound/`

## Lista de Verificación de Demo Supervisado

Para la primera sesión de cuenta demo de XM en modo `live`:

1. Ejecuta `.\scripts\run_live_validation.ps1 -OperatorSummary`.
3. Inicia `.\scripts\run_live.ps1`.
4. Después de la primera barra live procesada, captura una línea base:

```powershell
.\scripts\validate_restart_dedupe.ps1 -Action capture -OperatorSummary
```

5. Reinicia el coordinador antes de que cierre la siguiente barra.
6. Compara la línea base:

```powershell
.\scripts\validate_restart_dedupe.ps1 -Action compare -OperatorSummary
```

7. Continúa solo si `restart_dedupe_check` pasa.

## Verificación de Registros

### Continuidad del ID de Decisión

Verifica que los últimos metadatos de marca de agua persistidos, la decisión del puente, el resultado de ejecución y la fila de reconciliación todos lleven el mismo `decision_id` cuando realmente se enrutó una entrada.

### Supresión de Duplicados

Después de un reinicio controlado en la misma barra, confirma:

- `restart_dedupe_check` pasa
- la marca de tiempo de la marca de agua no avanza
- no se registra un segundo `execution_attempt` para el mismo `decision_id`

### Bloqueo de Noticias y Riesgo Reducido

Inspecciona:

- `logs/live/news_gate_audit.jsonl`
- `logs/live/audit_events.jsonl`

Confirma que las entradas de `news_gate`, `risk_decision` y `blocked_trade` muestran razones explícitas como bloqueos de ventana de evento, contexto de riesgo reducido o comportamiento de revisión requerida.

### Comportamiento de Failover

Inspecciona:

- `logs/live/audit_events.jsonl`
- `logs/live/alerts.jsonl`

Confirma que una interrupción de Codex o del proveedor de contexto produce un `failover_event` y que el comportamiento del runtime coincide con el modo de respaldo activo.
También confirma que la última cadena de análisis acotado es visible en el estado local o Telegram `/status`.

### Estado del Stop de PnL Diario

Inspecciona:

- Botones de Telegram `PnL hoy`, `Meta actual`, `Loss actual`, `Stop diario`, `Symbols hoy`
- `logs/live/audit_events.jsonl`
- el archivo configurado en `risk.daily_pnl_state_file`

Confirma:

- el objetivo USD activo y el límite de pérdida son los valores previstos para hoy
- `today_pnl_realized_usd` realiza un seguimiento del PnL realizado de operaciones cerradas
- `daily_trading_enabled=true` cuando el bot tiene la intención de tomar nuevas entradas hoy
- `allowed_symbols_today` solo contiene símbolos acotados configurados
- `trading_stopped_for_day=true` solo después de que se alcance el objetivo o el límite de pérdida
- el siguiente día de trading limpia el stop automáticamente antes de que se reanuden las nuevas entradas
- el siguiente día de trading también restaura la lista de permitidos de símbolos predeterminada y vuelve a habilitar el trading diario a menos que una nueva acción manual lo cambie nuevamente

### Control del Modo de Runtime

Inspecciona:

- Botones de Telegram `Modo actual`, `Modo PAPER`, `Modo DEMO`, `REAL`, `Activar REAL`
- campo de estado del control local `runtime_mode_control`
- `data/control_center/runtime_mode_state.json`

Confirma:

- `current_mode` coincide con el modo de inicio previsto
- `requested_mode` refleja la última solicitud del operador
- `REAL` muestra `real_mode_locked=true` a menos que la condición de desbloqueo local esté presente
- `Activar REAL` se rechaza claramente cuando la puerta de desbloqueo está ausente
- el modo actualmente en ejecución se detiene antes de cambiar a un modo diferente

### Ruido de Telegram o Alertas Faltantes

Inspecciona:

- `logs/telegram_notification_state.json`
- `data/telegram_notification_publisher.json`
- `logs/live/audit_events.jsonl`

Confirma:

- `notification_mode` es el previsto
- `suppressed_notifications_count` solo aumenta durante condiciones idénticas repetidas
- `last_notification_reason` coincide con la supresión por enfriamiento, límite de mensajes o modo
- `messages_last_hour` permanece por debajo del límite configurado
- el contrato de publicador compartido apunta al modo de runtime y PID previstos

Si el operador quiere más salida para una sesión supervisada, prefiere el modo `VERBOSE` en lugar de acortar los controles de riesgo o failover.

### Menú de Telegram Faltante

Acción:

1. envía `/menu`
2. si es necesario, envía `/help`
3. si el teclado es visible pero estás dentro de un flujo de entrada, usa `Back`
4. si el teclado fue ocultado manualmente, usa `Menu principal` después de restaurarlo con `/menu`
5. confirma que estás en el chat privado con el bot
6. si el runtime en sí no responde, ejecuta `powershell -ExecutionPolicy Bypass -File .\scripts\run_telegram_control_bot.ps1 -Mode live -ForceMainMenu`

Confirma:

- la próxima respuesta del bot incluye el teclado inferior persistente
- las acciones sensibles todavía muestran botones de confirmar/cancelar en línea
- `logs/control_center/telegram_control_bot.stderr.log` muestra `telegram recognized menu restore command` y `telegram sendMessage success`

### Inicio Automático de Windows Después del Reinicio

Acción:

1. confirma el modo seleccionado en `Modo actual`
2. mantén `REAL` bloqueado a menos que intentes la activación manual supervisada más tarde
3. instala las tareas programadas con `.\scripts\install_autostart_tasks.ps1 -Recreate`
4. ejecuta `.\scripts\test_autostart.ps1` una vez antes de depender de la recuperación por reinicio
5. inspecciona `data/control_center/autostart_status.json`
6. inspecciona `logs/control_center/autostart/autostart_events.jsonl`

Confirma:

- el control de Telegram se inicia una vez
- el runtime `DEMO` o `PAPER` seleccionado se inicia una vez
- no se crean coordinadores duplicados
- `REAL` produce `BLOCKED_REAL_LOCKED` en lugar de iniciar el trading automáticamente
- `Estado` o `Modo actual` muestra el último resumen de inicio automático cuando está disponible

### Resultados de Reconciliación

Inspecciona los registros de reconciliación en `data/xm_bot.sqlite3` y confirma que la última decisión enrutada aterriza en un estado explícito como `confirmed`, `mismatch` o `deferred`. No trates los resultados diferidos repetidos como comportamiento estable aceptable.

## Respuesta a Incidentes

### La Autoverificación de Arranque Falla

Acción:

1. lee el error o advertencia reportado
2. corrige problemas de configuración, ruta o permisos
3. vuelve a ejecutar la autoverificación antes de iniciar el bucle

Interpreta los elementos de control local así:

1. `local_control_health` debe ser `PASS` para la operación local independiente normal.
2. `telegram_control` solo necesita ser `PASS` si realmente quieres el control de comandos de Telegram habilitado.
3. `LOCAL_CONTROL_TOKEN` solo es necesario cuando `config/control-center.yaml` habilita explícitamente `auth.required: true`.
4. Un latido de gateway faltante solo es relevante cuando `config/control-center.yaml` habilita explícitamente un gateway.

### Terminal MT5 Desconectado

Acción:

1. confirma que MT5 está abierto y ha iniciado sesión en la cuenta XM correcta
2. confirma que el trading algorítmico está habilitado
3. confirma que el EA está adjunto y activo
4. inspecciona la salida del puente para archivos de estado frescos
5. no reinicies la ejecución live hasta que la autoverificación pase

### Estado de Mercado o Cotizaciones Obsoletos

Acción:

1. inspecciona las marcas de tiempo de `state_*.json` en `mql5/Files/outbound`
2. confirma que el símbolo y el marco temporal del gráfico de MT5 coinciden con la configuración
3. confirma que ningún problema de permisos del sistema de archivos está bloqueando las escrituras del puente
4. mantén las nuevas entradas bloqueadas hasta que se recupere la frescura

### Órdenes Rechazadas

Acción:

1. inspecciona `alerts.jsonl` y `audit_events.jsonl`
2. identifica el código de razón de ejecución
3. confirma el estado del trade del terminal, el spread y la geometría SL/TP
4. trata los rechazos repetidos como un incidente

### Bloqueo de la Puerta de Noticias

Acción:

1. inspecciona `news_gate_audit.jsonl`
2. confirma si una ventana de evento o un conflicto activó el bloqueo
3. no eludes la puerta editando las reglas live ad hoc
4. espera a que expire la ventana de validez o revisa el conjunto de fuentes aprobadas

La salud de la fuente de noticias ahora se clasifica explícitamente durante el arranque:

- ninguna fuente configurada
- archivo de fuente aún no poblado
- fuente saludable pero vacía
- fuente obsoleta
- fuente saludable poblada

### Modo de Failover Activo

Acción:

1. inspecciona `logs/llm_failover_audit.jsonl`
2. identifica el código de razón del failover y el modo de respaldo activo
3. verifica si las nuevas entradas todavía están permitidas bajo la política
4. restaura la salud del proveedor antes de volver a la operación normal

### Deriva de Reconciliación

Acción:

1. inspecciona los registros de reconciliación en SQLite
2. compara las posiciones visibles del broker con el estado interno
3. pausa o bloquea las nuevas entradas si la deriva persiste
4. conserva los artefactos para la revisión del incidente

### La Reconciliación Permanece Pendiente o Diferida

Acción:

1. confirma que los archivos `state_*.json` frescos continúan llegando después de que se enrutó la decisión
2. inspecciona el último resultado de ejecución y el payload de reconciliación para el `decision_id` afectado
3. compara los tickets y el volumen de símbolo visibles del broker con la instantánea previa a la presentación
4. si el feed de estado no está avanzando, deja de asumir rellenos y mantén la ejecución supervisada
5. escala si la misma decisión permanece sin resolver en múltiples actualizaciones de estado fresco

### Codex o Transporte de Noticias No Disponible

Acción:

1. inspecciona las entradas de `failover_event` y alertas
2. confirma si el runtime pasó a `REVIEW_REQUIRED`, `NO_NEW_TRADES` u otro modo de respaldo configurado
3. continúa solo si el operador acepta el modo degradado y comprende las restricciones de nuevas entradas
4. restaura el transporte no disponible antes de quitar la supervisión

### Codex Con Sesión Cerrada o Límite de Tasa

Acción:

1. ejecuta `C:\Users\<your-username>\bugbounty\Codex Login Status.cmd`
2. si la sesión está cerrada o no es válida, ejecuta `C:\Users\<your-username>\bugbounty\Codex Manual Login.cmd`
3. si intencionalmente necesitas cambiar la cuenta global única, ejecuta `C:\Users\<your-username>\bugbounty\Codex Switch Account.cmd`
4. confirma que `/status` muestra `codex_auth_status=LOGGED_IN`
5. si Telegram reporta `RATE_LIMITED` o `USAGE_EXHAUSTED`, espera la recuperación o reduce la dependencia de las rutas consultivas respaldadas por Codex antes de quitar la supervisión

### El EA Compila Pero No Emite Estado

Acción:

1. confirma que el EA está adjunto al gráfico previsto y el indicador de smiley/activo es visible
2. confirma que el trading algorítmico está habilitado globalmente y para el gráfico
3. inspecciona `mql5/Files/outbound` para `state_*.json` frescos
4. inspecciona `terminal_status.txt` si está presente
5. verifica que las rutas del puente del repositorio y las rutas `MQL5\Files` del terminal todavía estén alineadas
6. reinicia MT5 después de la recompilación o los cambios de ruta antes de continuar

### Kill Switch Activado

Acción:

1. confirma si la activación fue intencional
2. mantén las nuevas entradas bloqueadas hasta que el operador limpie el indicador
3. documenta la razón en el rastro de auditoría si esta fue una acción manual

### Objetivo de Beneficio Diario o Límite de Pérdida Alcanzado

Acción:

1. verifica `PnL hoy`, `Meta actual`, `Loss actual` y `Stop diario`
2. confirma que la razón del stop es `DAILY_PROFIT_TARGET_REACHED` o `DAILY_LOSS_LIMIT_REACHED`
3. no esperes que las nuevas entradas se reanuden el mismo día de trading
4. deja que el restablecimiento del siguiente día de trading limpie el stop automáticamente
5. si el stop se activó inesperadamente, revisa los registros de auditoría de operaciones cerradas antes de cambiar los límites

### Trading Deshabilitado o Símbolos Restringidos Para Hoy

Acción:

1. verifica `Stop diario`, `Symbols hoy` y `/status`
2. confirma si `daily_trading_enabled=false` o `allowed_symbols_today` excluye el símbolo de runtime
3. usa `Habilitar hoy` solo si el trading supervisado debe reanudarse hoy
4. usa `Set symbols` solo con símbolos acotados configurados
5. si el runtime debe permanecer solo de observación, deja el trading deshabilitado y mantén los registros de monitoreo en ejecución

## Procedimiento de Apagado

Para un apagado normal:

1. detén el proceso de Python
2. confirma que no quedan archivos del puente parciales en progreso
3. conserva los registros actuales y los resúmenes diarios

Para una parada de emergencia:

1. activa el kill switch
2. deshabilita el EA o el trading algorítmico de MT5 si es necesario
3. detén el proceso de Python
4. captura los registros y los artefactos de la cola

## Gestión de Cambios

Antes de cambiar la configuración live:

1. realiza el cambio en YAML o `.env`
2. ejecuta la autoverificación
3. ejecuta al menos la validación de demo o paper si el cambio afecta a la estrategia, el riesgo, las noticias o la ejecución
4. registra la ventana de cambio y la identidad del operador fuera del runtime donde sea necesario

## Desencadenantes de Escalada

Escala para revisión cuando cualquiera de los siguientes persiste:

- estado obsoleto repetido
- rechazo de orden repetido
- discrepancia de reconciliación
- modo de failover permanece activo
- disparo de la guarda de pérdida diaria o drawdown
- fallos de escritura de auditoría o SQLite

## Documentos de Referencia

- `docs/architecture.md`
- `docs/risk-policy.md`
- `docs/execution-rules.md`
- `docs/news-gate.md`
- `docs/failover-policy.md`
- `docs/deployment.md`
