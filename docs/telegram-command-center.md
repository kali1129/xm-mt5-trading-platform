# Centro de Comandos de Telegram

## Propósito

Este panel expone el centro de comandos local acotado a través de un teclado inferior persistente de Telegram más confirmaciones en línea para acciones sensibles.

Está destinado únicamente para operación supervisada.

No:

- coloca operaciones directamente
- envía solicitudes de compra o venta de texto libre
- elude la ruta de ejecución de MT5
- elude el motor de riesgo de Python

## Menú Principal Persistente

El bot mantiene un teclado inferior amigable para móviles disponible como un bot de operador comercial.

Diseño del menú principal:

- `Operacion`
- `Estado y cuenta`
- `Riesgo y objetivos`
- `Mercado y activos`
- `Codex y sistema`
- `Menu principal`
- `Back`

Submenús de sección:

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
  - `Back`
  - `Menu principal`
- `Estado y cuenta`
  - `Estado`
  - `Cuenta`
  - `Rendimiento`
  - `Ultimas operaciones`
  - `Back`
  - `Menu principal`
- `Riesgo y objetivos`
  - `Riesgo hoy`
  - `PnL hoy`
  - `Meta actual`
  - `Loss actual`
  - `Set meta USD`
  - `Set loss USD`
  - `Stop diario`
  - `Back`
  - `Menu principal`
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
  - `Ver detalle tecnico`
  - `Back`
  - `Menu principal`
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
  - `Back`
  - `Menu principal`

El teclado principal se restaura automáticamente en:

- `/start`
- `/menu`
- `/help`
- `hola`, `hello`, `hi`
- action responses
- invalid input
- `cancel`
- `Back`

Los botones del menú principal están globalmente reservados incluso mientras el bot espera entrada de texto.
Si el operador está dentro de `Set symbols`, `Set meta USD` o `Set loss USD` y presiona un botón de menú como `Estado`, `Symbols hoy` o `Cuenta`, la acción del menú tiene precedencia y la captura de texto pendiente se interrumpe de forma segura.

Si el operador oculta el teclado manualmente, se puede restaurar con:

- `/menu`
- `/help`
- `Menu principal`

## Botones y Acciones

Solo lectura:

- `Estado`
- `Cuenta`
- `Rendimiento`
- `Riesgo hoy`
- `Activos`
- `Universo de mercados`
- `Mercado elegido ahora`
- `Ranking actual`
- `Por que cambio`
- `Estado contexto`
- `Ultimas operaciones`
- `PnL hoy`
- `Stop diario`
- `Meta actual`
- `Loss actual`
- `Symbols hoy`
- `Ventana recomendada`
- `Modo actual`
- `REAL`
- `Codex status`
- `Tokens Codex`
- `Codex ayuda`
- `Estado autostart`
- `Estado tareas`
- `Ver detalle tecnico`
- `Modo simple`
- `Modo normal`
- `Modo verbose`

Navegación:

- `Menu principal`
- `Back`

Sensibles con confirmación explícita:

- `Iniciar bot`
- `Pausar`
- `Reanudar`
- `Detener`
- `Set meta USD`
- `Set loss USD`
- `Set symbols`
- `Modo PAPER`
- `Modo DEMO`

Los controles acotados adicionales siguen disponibles como comandos slash o acciones en línea legacy:

- `/health`
- `/validate-demo`
- `/show-news-gate`
- `/show-recent-decisions`
- `/show-reconciliation`
- `/show-failover-state`
- `/show-watermarks`
- `/enable-trading-today`
- `/disable-trading-today`
- `/set-mode-real`
- `/export-audit`

## Modelo de Seguridad

- Telegram solo actúa como interfaz del operador.
- Cada pulsación de botón se convierte en una solicitud de comando local estructurada.
- La navegación permanece en el teclado de respuesta persistente; solo las confirmaciones sensibles usan botones en línea.
- Cada solicitud lleva:
  - `correlation_id`
  - `requested_by`
  - `source_channel=telegram-bot`
  - token de control local
- Las acciones sensibles requieren una segunda pulsación de confirmación antes de la ejecución.
- El acceso del operador permitido está restringido por `chat_id`.
- Los cambios de límite de PnL diario son solo en USD, requieren confirmación y persisten a través de los reinicios.
- El trading para el día actual puede habilitarse o deshabilitarse manualmente sin debilitar los controles de riesgo rígidos.
- Los símbolos permitidos para el día actual deben permanecer dentro de la lista de permitidos de símbolos configurada.
- Cuando se alcanza el objetivo diario o el límite de pérdida diaria, el runtime deja de abrir nuevas operaciones para el día de trading actual.
- Si `daily_stop_close_only_mode=true`, el bot puede continuar la gestión acotada de posiciones ya abiertas.
- La capa de oportunidad ahora escanea solo el universo de símbolos permitidos configurado y la lista de permitidos del día actual.
- La IA elige un `primary_focus_symbol` acotado, mantiene una pequeña lista de seguimiento secundaria y puede rotar solo cuando las reglas de ventaja de puntuación y enfriamiento lo permiten.
- `Mercado elegido ahora`, `Ranking actual`, `Por que cambio` y `Estado contexto` exponen la selección de símbolos sin eludir la puerta de pretrade/noticias, el motor de riesgo, la autoridad de ejecución ni las comprobaciones de reconciliación.
- La selección del modo de cuenta de runtime está acotada a `PAPER`, `DEMO` y `REAL`.
- `PAPER` y `DEMO` pueden seleccionarse directamente desde Telegram con el flujo de confirmación normal.
- `REAL` es visible pero bloqueado por defecto, y Telegram por sí solo no puede desbloquearlo.
- `REAL` requiere ambos:
  - el flujo de confirmación normal de Telegram
  - una condición de desbloqueo manual local mediante el archivo configurado o la puerta de entorno
- La restauración del menú principal es idempotente durante la operación normal: las respuestas de acción reutilizan el mismo teclado persistente en lugar de volver a publicar un panel frágil.
- `Estado` siempre devuelve una tarjeta de estado compacta en lugar de un volcado de comandos genérico.
- `Back` y `Menu principal` cancelan cualquier flujo de entrada de texto pendiente y restauran el último estado seguro del menú.

## Entorno

Configura localmente en `.env`:

```env
TELEGRAM_CONTROL_ENABLED=true
TELEGRAM_BOT_TOKEN=<telegram-bot-token>
TELEGRAM_OPERATOR_CHAT_IDS=<comma-separated-chat-ids>
TELEGRAM_OPERATOR_NAME=telegram-operator
TELEGRAM_CONTROL_POLL_INTERVAL_SECONDS=3
LOCAL_CONTROL_TOKEN=<raw-local-control-token-for-local-gateways>
```

Notas:

- `LOCAL_CONTROL_TOKEN_SHA256` puede configurarse explícitamente.
- Si solo está presente `LOCAL_CONTROL_TOKEN`, el cargador del centro de comandos deriva el hash SHA-256 localmente.
- `TELEGRAM_CHAT_ID` se usa como entrada de lista de permitidos del operador de respaldo si `TELEGRAM_OPERATOR_CHAT_IDS` no está configurado.
- `TELEGRAM_PANEL_REFRESH_COOLDOWN_SECONDS` es opcional. Si no está configurado, el cooldown de actualización del panel proviene de `config/base.yaml`.
- `config/control-center.yaml` define los valores predeterminados del modo de runtime y las puertas de desbloqueo de `REAL`:
  - `local_control.runtime_modes.default_mode`
  - `local_control.real_mode_unlock.unlock_file`
  - `local_control.real_mode_unlock.unlock_env`

## Comandos

Las sugerencias de comandos de Telegram se actualizan con:

- `/start`
- `/menu`
- `/help`
- `/status`
- `/estado`
- `/cuenta`
- `/riesgo`
- `/activos`
- `/ultimas_operaciones`
- `/codex`
- `/mercado`
- `/ranking`
- `/contexto`
- `/detalle`
- `/debug`
- `/show_market_universe`
- `/show_market_focus`
- `/show_opportunity_ranking`
- `/show_market_rotation`
- `/show_context_state`
- `/show_current_mode`
- `/show_codex_status`
- `/show_codex_budget`
- `/show_codex_login_help`
- `/modo_simple`
- `/modo_normal`
- `/modo_verbose`

Telegram solo acepta nombres de comandos de bot con letras minúsculas, dígitos y guiones bajos.
El runtime todavía acepta los alias con guion más antiguos como `/show-current-mode`, pero las sugerencias de comandos usan formas con guion bajo para evitar fallos en `setMyCommands`.

## Mensajería del Operador

Telegram usa ahora un modelo de mensajería de operador de dos capas.

Vista predeterminada del operador:

- `SIMPLE`
- corta
- basada en emojis
- español claro
- enfocada en:
  - si el bot operó o no
  - si ganó o perdió
  - si está bloqueado o permitido
  - qué debe hacer el operador ahora

Modos de presentación disponibles:

- `Modo simple`
  - mensajes más cortos dirigidos al operador
- `Modo normal`
  - mensajes cortos dirigidos al operador con una línea de contexto adicional
- `Modo verbose`
  - tarjetas técnicas y salida de notificaciones detallada

El chat del operador actual tiene como valor predeterminado `SIMPLE`.

Profundización técnica:

- botón: `Ver detalle tecnico`
- comandos: `/detalle` y `/debug`

`/detalle` y `/debug` muestran el último detalle técnico almacenado para el chat actual, incluyendo:

- códigos de razón
- estado de la puerta
- bloqueadores contextuales y operativos
- IDs de trace / correlación
- estado de reconciliación cuando está disponible
- detalle de autenticación/límite de Codex
- rutas de lanzadores cuando es relevante

Tarjetas simplificadas predeterminadas:

- `Estado`
  - emoji de estado general
  - modo
  - si se permiten nuevas entradas
  - si el stop diario se activó
  - símbolo principal
  - limitación principal en español claro
  - acción del operador ahora
- `Cuenta`
  - saldo / patrimonio / margen libre del broker
  - capital de estrategia opcional
  - símbolo principal
  - posiciones abiertas
  - PnL flotante
  - si se permiten nuevas entradas
  - limitación principal
  - acción del operador ahora
- `Riesgo hoy`
  - PnL realizado
  - objetivo / pérdida
  - si el stop diario se activó
  - si se permiten nuevas entradas
  - limitación principal
  - acción del operador ahora
- `Rendimiento`
  - operaciones cerradas
  - victorias / pérdidas
  - tasa de victorias
  - PnL realizado
  - mejor operación
  - última operación cerrada
- `Activos`
  - símbolos permitidos hoy
  - símbolos monitoreados
  - gráfico actual
  - símbolos con posiciones abiertas
  - elegibilidad hoy
- `Universo de mercados`
  - universo permitido configurado
  - símbolos habilitados hoy
  - lista de seguimiento activa
- `Mercado elegido ahora`
  - símbolo de enfoque principal
  - principales alternativas
  - razón en una línea
  - qué está limitando actualmente la entrada
- `Ranking actual`
  - símbolos clasificados
  - puntuación de oportunidad
  - banda de confianza
  - acción de selección actual
- `Por que cambio`
  - última rotación de enfoque
  - símbolo anterior
  - símbolo actual
  - por qué el bot cambió de opinión
- `Estado contexto`
  - calidad de noticias/contexto
  - salud de ejecución
  - salud de reconciliación
  - si el bot debe permitir, reducir riesgo, esperar o revisar
- `Ultimas operaciones`
  - solo líneas cortas de operaciones recientes
- `Codex status` / `Tokens Codex`
  - conectado o no
  - límite ok o no
  - acción necesaria o no
  - ruta del lanzador solo cuando es necesaria

Las notificaciones en vivo también usan por defecto texto simplificado para el operador en operación normal.
El detalle técnico de notificaciones sigue disponible a través de la misma ruta de profundización.

## Panel del Operador

Tarjetas de panel de solo lectura disponibles desde Telegram y el control local:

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
  - PnL flotante si está disponible
  - mejor operación hoy
  - peor operación hoy
  - resumen de última operación cerrada
- `Riesgo hoy`
  - objetivo diario en USD
  - límite de pérdida diaria en USD
  - PnL realizado hoy
  - política de stop diario habilitada
  - estado del stop diario
  - stop diario activado
  - objetivo alcanzado
  - límite de pérdida alcanzado
  - distancia restante al objetivo
  - distancia restante al límite de pérdida
  - si se permiten nuevas entradas ahora
  - si el close-only está activo ahora
- `Activos`
  - símbolos permitidos hoy
  - símbolo(s) actualmente monitoreados
  - símbolo y marco temporal del gráfico actual
  - símbolos con posiciones abiertas
  - elegibilidad del símbolo actual
- `Ultimas operaciones`
  - últimas cinco operaciones cerradas donde estén disponibles
  - marca de tiempo
  - símbolo
  - dirección
  - entrada y salida cuando estén disponibles
  - PnL
  - razón de cierre
  - modo de ejecución
- `Codex status` y `Tokens Codex`
  - estado de autenticación
  - modo de autenticación
  - estado de límite
  - último error
  - modelo si se conoce
  - presupuesto de tokens como `EXACT`, `ESTIMATED` o `UNKNOWN`
  - última transición de autenticación o límite
  - nombres de lanzadores y rutas absolutas de Windows

Si el presupuesto de tokens de Codex no está expuesto por la salida instalada de `codex login status`, el bot muestra `UNKNOWN` explícitamente en lugar de inventar un número.

## Gobernador de Notificaciones

La salida de Telegram en runtime está ahora gobernada de forma centralizada para que el bot se comporte como una consola del operador, no como un flujo de registro por barra.

Modo predeterminado: `NORMAL`

Modos:

- `QUIET`: solo cambios críticos de runtime más apertura/cierre de operaciones
- `NORMAL`: arranque una vez, cambios críticos de failover, apertura/cierre de operaciones, cambios de bloqueadores, digest periódico
- `VERBOSE`: la misma ruta acotada con menos supresiones, todavía sujeta a deduplicación y límites de mensajes

El gobernador deduplica por huella operativa y solo envía de nuevo cuando:

- el bloqueador efectivo cambia
- la severidad cambia
- el modo de failover cambia
- el cooldown configurado expira

Las clases de cooldown se configuran en `config/base.yaml`:

- `failover`
- `blocked_trade`
- `live_summary`
- `demo_summary`
- `paper_summary`
- `panel_refresh`
- `reconciliation`

Protecciones adicionales:

- una única concesión de publicador de runtime compartida, para que solo un coordinador/runtime pueda notificar a Telegram a la vez por defecto
- el modo `NORMAL` solo emite resúmenes periódicos desde `live`; los resúmenes de `demo` y `paper` permanecen suprimidos a menos que `VERBOSE` esté habilitado
- límite de mensajes por hora por chat
- contadores de eventos suprimidos
- resúmenes digest en lugar de alertas idénticas repetidas
- los agentes de análisis locales son solo del coordinador para la salida de Telegram
- el teclado principal se restaura sin reposts adicionales del panel durante el manejo normal de comandos

El estado del gobernador en runtime se escribe en:

- `logs/telegram_notification_state.json`

La concesión del publicador de runtime compartido se escribe en:

- `data/telegram_notification_publisher.json`

## Lanzamiento

Windows:

```powershell
cd C:\Users\<tu-usuario>\bugbounty\xm-mt5-trading-platform
powershell -ExecutionPolicy Bypass -File .\scripts\run_telegram_control_bot.ps1
```

Python directamente:

```powershell
cd C:\Users\<tu-usuario>\bugbounty\xm-mt5-trading-platform
.\.venv\Scripts\python.exe .\scripts\run_telegram_control_bot.py --mode live
```

Forzar una restauración del menú principal al chat del operador configurado:

```powershell
cd C:\Users\<tu-usuario>\bugbounty\xm-mt5-trading-platform
powershell -ExecutionPolicy Bypass -File .\scripts\run_telegram_control_bot.ps1 -Mode live -ForceMainMenu
```

## Flujo Recomendado del Operador

1. Abre Telegram y presiona `/start`.
2. Usa el bot en un chat privado. Los teclados de respuesta están destinados a chats privados, no a canales.
3. Si el teclado está oculto, usa `/menu`, `/help` o `Menu principal`.
4. Si el runtime no responde, ejecuta `powershell -ExecutionPolicy Bypass -File .\scripts\run_telegram_control_bot.ps1 -Mode live -ForceMainMenu` localmente para enviar un teclado persistente fresco al chat del operador configurado.
5. Usa `Estado` primero. Ya resume failover, bloqueadores, estado de Codex, cadena de análisis y controles diarios.
6. Usa `Cuenta`, `Rendimiento`, `Riesgo hoy`, `Activos` y `Ultimas operaciones` para las tarjetas del panel del operador.
7. Usa `PnL hoy`, `Meta actual`, `Loss actual` y `Stop diario` para confirmar los umbrales de stop del día de trading antes del trading supervisado.
8. Usa `Symbols hoy` para confirmar qué símbolos configurados son elegibles hoy.
9. Usa `Modo actual` para verificar qué modo de runtime está seleccionado antes de iniciar el bot.
10. Usa `Modo PAPER` o `Modo DEMO` para cambiar el modo de runtime seleccionado, luego confirma.
11. Usa `REAL` para inspeccionar el estado de bloqueo actual. Usa `/set-mode-real` solo después de que esté presente un desbloqueo local/manual.
12. Usa `Codex status`, `Tokens Codex` y `Codex ayuda` para diagnosticar la disponibilidad acotada de Codex y la recuperación.
13. Usa `Set meta USD`, `Set loss USD` o `Set symbols` para cambios acotados del operador, luego confirma el prompt de seguimiento.
14. Si cambias de opinión mientras un prompt de entrada está activo, presiona cualquier botón del menú, `Back` o `Menu principal`; la acción del menú tiene precedencia sobre la entrada pendiente.
15. Usa `Iniciar bot` solo después de que el puente MT5 esté activo y el EA esté emitiendo estado.
16. Usa `Pausar` o `Detener` en lugar de editar indicadores manualmente.
17. Usa los comandos slash adicionales solo cuando necesites una inspección más profunda más allá del menú principal.

## Controles Diarios de PnL

Telegram expone estos controles de trading diario orientados al operador:

- `PnL hoy`: muestra el PnL realizado para el día de trading actual en USD
- `Meta actual`: muestra el objetivo de beneficio diario activo en USD
- `Loss actual`: muestra el límite de pérdida diaria activo en USD
- `Stop diario`: muestra si las nuevas entradas están detenidas para el día de trading actual
- `Stop diario` también muestra:
  - si la política de stop está habilitada
  - si el stop ya se activó
  - si el close-only está configurado después del stop
  - si el close-only está activo ahora
  - si el runtime está en modo de solo monitoreo
- `Symbols hoy`: muestra qué símbolos configurados siguen siendo elegibles para el día de trading actual

Cambios de límites:

- `Set meta USD`: solicita el objetivo de beneficio diario de hoy en USD, luego requiere confirmación explícita
- `Set loss USD`: solicita el límite de pérdida diaria de hoy en USD, luego requiere confirmación explícita
- `Set symbols`: solicita los símbolos permitidos de hoy, luego requiere confirmación explícita
- `Modo actual`: muestra `current_mode`, `requested_mode` y si `REAL` está bloqueado
- `REAL`: muestra si `REAL` está `REAL_LOCKED` o disponible para activación supervisada
- `Modo PAPER`: selecciona `PAPER` para el próximo inicio supervisado, luego requiere confirmación explícita
- `Modo DEMO`: selecciona `DEMO` para el próximo inicio supervisado, luego requiere confirmación explícita
- `/set-mode-real`: solicita `REAL`, luego requiere confirmación explícita y una puerta de desbloqueo local

## Vocabulario de Estado

Las tarjetas de Telegram usan ahora el mismo vocabulario de estado en todas partes:

- `Politica stop diaria`: si las reglas de stop diario están armadas para el día
- `Estado stop diario`: `DISABLED`, `ARMED` o `TRIGGERED`
- `Stop diario disparado`: si un stop de objetivo o pérdida ya se activó hoy
- `Trading habilitado hoy`: palanca de política del operador para el día
- `Nuevas entradas`: si el runtime puede abrir nuevas posiciones ahora mismo
- `Close-only tras stop`: si el runtime está configurado para gestionar posiciones abiertas después de un stop diario
- `Close-only activo`: si el runtime está actualmente restringido a la gestión acotada de posiciones abiertas
- `Monitoreo seguro`: si el runtime es solo de observación porque los bloqueadores activos todavía impiden nuevas entradas

Reglas:

- solo se aceptan cantidades positivas en USD
- solo se aceptan símbolos configurados en `Set symbols`
- los valores persisten entre reinicios del runtime en el archivo de estado de PnL diario local
- los cambios de objetivo/pérdida son acciones auditables del control local
- los cambios de habilitación/deshabilitación del trading diario y de la lista de símbolos son acciones auditables del control local
- el estado del stop se restablece automáticamente el siguiente día de trading
- el siguiente día de trading también restaura `daily_trading_enabled=true` y los símbolos de hoy de vuelta a la lista predeterminada configurada
- el objetivo de beneficio diario es una condición de stop, no un objetivo de rentabilidad
- solo un modo de runtime está activo a la vez
- un modo en ejecución debe detenerse antes de cambiar a un modo diferente
- si `REAL` está bloqueado, Telegram muestra:
  - `REAL_LOCKED`
  - la razón del desbloqueo
  - el modo activo actual
- el modo seleccionado persiste entre reinicios del runtime en el directorio de estado del centro de control

## Salidas de Auditoría

- `logs/control_center/command_center_audit.jsonl`
- `logs/<mode>/audit_events.jsonl`
- `logs/<mode>/telegram_control_audit.jsonl`
- `logs/telegram_notification_state.json`
- `data/telegram_notification_publisher.json`

## Limitación Importante

El panel de Telegram no incluye un botón directo de `cerrar todas las posiciones`.

Esta omisión es intencional. La mutación directa del broker fuera de la ruta de ejecución acotada no está expuesta a través de Telegram.
