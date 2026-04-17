# Notificaciones de Telegram

## Propósito

Este proyecto puede emitir actualizaciones operativas en vivo a Telegram sin cambiar la autoridad de ejecución.

Las notificaciones de Telegram son solo informativas. No colocan operaciones, aprueban operaciones ni eluden los controles de riesgo.

## Eventos enviados

- intentos de ejecución de operaciones aprobadas y rellenos
- rechazos de ejecución o fallos del lado del broker
- operaciones bloqueadas con códigos de razón
- actualizaciones de operaciones cerradas con PnL neto y resumen de tasa de victorias
- eventos de activación de failover
- resúmenes periódicos de latido de runtime

## Variables de entorno

Configura localmente en `.env`:

```env
TELEGRAM_NOTIFICATIONS_ENABLED=true
TELEGRAM_BOT_TOKEN=<telegram-bot-token>
TELEGRAM_CHAT_ID=<telegram-chat-id>
```

## Notas

- Mantén el token del bot solo en `.env` local.
- No confirmes tokens de bot ni IDs de chat.
- Si un token fue pegado en el chat u otra ubicación insegura, revócalo y rótalo antes de usarlo.
- La autoverificación de arranque advierte cuando las notificaciones de Telegram están habilitadas pero no están completamente configuradas.

## Contenido de los mensajes

Los mensajes de ejecución incluyen:

- símbolo y marco temporal
- marca de tiempo UTC
- etiqueta de sesión
- estado de ejecución
- entrada, stop loss y take profit
- riesgo aplicado, lotes y unidades
- códigos de razón de estrategia y riesgo
- estado de la puerta y resultado de reconciliación cuando está disponible
- ID de decisión

Los mensajes de operaciones cerradas incluyen:

- símbolo y marco temporal
- marca de tiempo de cierre
- etiqueta de resultado
- precio de cierre
- PnL neto
- razón de cierre
- recuento acumulado de operaciones cerradas
- victorias y tasa de victorias
- PnL realizado

Los resúmenes de latido incluyen:

- modo de runtime
- símbolo y marco temporal activos
- último cierre y spread
- estado de la puerta y ejecución
- operaciones cerradas acumuladas
- victorias y tasa de victorias
- PnL realizado
- contadores de operaciones bloqueadas y failover
