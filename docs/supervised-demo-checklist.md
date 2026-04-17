# Lista de Verificación de Demo XM Supervisada

## Propósito

Usa esta lista de verificación antes de permitir que el sistema se ejecute contra una cuenta demo de XM en modo `live` bajo supervisión del operador.

## Lista de Verificación Pre-Lanzamiento

1. Confirma que la cuenta demo de XM está conectada y las cotizaciones se están actualizando en MetaTrader 5.
2. Confirma que `XMBridgeEA.mq5` compiló correctamente en MetaEditor y está adjunto al gráfico configurado.
3. Ejecuta:

```powershell
.\scripts\run_self_check.ps1 --mode live
```

4. Confirma que la autoverificación no reporta errores.
5. Ejecuta el validador supervisado:

```powershell
.\scripts\run_live_validation.ps1 -OperatorSummary
```

6. Confirma que estas comprobaciones están en verde:
   - `mt5_connectivity`
   - `bridge_inbound_activity`
   - `bridge_outbound_state`
   - `runtime_watermark` una vez que se ha procesado la primera barra live
   - `telegram_control` si el control por comandos de Telegram está habilitado
   - `reconciliation_health`
   - `latest_analysis_chain`

## Pasos de Lanzamiento

1. Inicia el coordinador live contra la cuenta demo de XM:

```powershell
.\scripts\run_live.ps1
```

2. Espera al menos un ciclo completo de decisión live.
3. Captura una línea base de deduplicación de reinicio:

```powershell
.\scripts\validate_restart_dedupe.ps1 -Action capture -OperatorSummary
```

4. Detén el coordinador live antes de que cierre la siguiente barra.
5. Reinicia el coordinador live:

```powershell
.\scripts\run_live.ps1
```

6. Antes de que llegue una nueva barra, compara la línea base:

```powershell
.\scripts\validate_restart_dedupe.ps1 -Action compare -OperatorSummary
```

7. Confirma que `restart_dedupe_check` pasa. Esta es la confirmación supervisada de que la marca de agua persistida sobrevivió el reinicio y la misma barra no fue procesada dos veces.

## Verificación de Registros

Comprueba estos artefactos durante la primera sesión supervisada:

- `logs/live/audit_events.jsonl`
- `logs/live/news_gate_audit.jsonl`
- `logs/live/alerts.jsonl`
- `data/xm_bot.sqlite3`
- `mql5/Files/inbound`
- `mql5/Files/outbound`

Confirma:

- El `decision_id` de la última marca de agua coincide con cualquier decisión de puente correspondiente, resultado de ejecución y registros de reconciliación.
- No aparece un segundo `execution_attempt` para el mismo `decision_id` después de un reinicio en la misma barra.
- Las reducciones de noticias o contexto aparecen como actividad de auditoría `news_gate` / `blocked_trade` y no como omisiones silenciosas.
- Los eventos de failover son visibles como entradas de `failover_event` más alertas cuando la revisión de contexto de Codex no está disponible.
- El último resultado de la cadena de análisis acotado es visible en el estado local y refleja la puerta esperada, el recuento de perfiles y el resumen.
- Los resultados de reconciliación avanzan a un estado concreto o permanecen explícitamente diferidos/pendientes; no deben asumirse silenciosamente.

## Condiciones de Espera

No continúes la sesión supervisada si ocurre alguno de estos:

- `bridge_outbound_state` está obsoleto o faltante
- `mt5_connectivity` falla
- la comparación de deduplicación de reinicio es inconclusa porque llegó una nueva barra antes de la comparación
- la reconciliación permanece pendiente en múltiples ciclos de decisión
- el failover permanece activo y el operador no lo comprende
- el EA compila pero no aparecen archivos `state_*.json`
