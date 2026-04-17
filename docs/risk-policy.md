# Política de Riesgo

## Propósito

La capa de riesgo es la autoridad final para aprobar nuevas entradas antes de la ejecución. Traduce una señal de estrategia en una decisión acotada explícita o un bloqueo.

## Alcance

Entradas:

- señal de estrategia
- barra de mercado normalizada
- instantánea de cuenta
- resultado de la puerta de noticias
- estado de sesión
- instantánea de características para lógica de parada donde sea necesario

Salidas:

- `ALLOW`
- `BLOCK`
- `REDUCE_RISK`

Los campos de salida incluyen:

- acción
- símbolo
- marco temporal
- unidades
- lotes
- precio de entrada
- stop loss
- take profit
- porcentaje de riesgo aplicado
- códigos de razón
- payload de auditoría

## Reglas Rígidas

El motor aplica:

- riesgo máximo fijo por operación
- pérdida diaria máxima
- drawdown máximo
- máximo de posiciones abiertas
- exposición máxima de símbolo
- límites de spread por símbolo
- enfriamiento después de pérdidas
- máximo de pérdidas consecutivas
- restricciones de sesión
- modo de riesgo reducido opcional
- kill switch de emergencia

## Orden de Evaluación

La implementación actual evalúa las reglas en este orden:

1. rechazar `HOLD` como señal sin entrada
2. verificar el estado del kill switch
3. verificar la elegibilidad de sesión
4. aplicar restricciones de la puerta de noticias
5. evaluar los límites de exposición
6. evaluar la guarda de pérdida diaria y drawdown
7. resolver y validar los niveles de stop-loss y take-profit
8. aplicar anulaciones de riesgo como el modo de riesgo reducido
9. calcular el tamaño de posición y lotes

Cualquier regla fallida devuelve una decisión bloqueada inmediatamente.

## Dimensionamiento de Posición

El dimensionamiento es determinista y consciente del símbolo.

Entradas:

- patrimonio
- riesgo máximo por operación
- precio de entrada
- distancia de parada
- perfil del símbolo
- exposición del símbolo existente

Los valores del perfil del símbolo incluyen:

- tamaño del contrato
- lote mínimo
- lote máximo
- paso del lote
- distancia de parada mínima
- distancia de parada máxima

El motor calcula primero las unidades, luego deriva los lotes donde sea aplicable.

## Política de Parada

Se requieren niveles protectores para las acciones de apertura.

Comportamiento:

- derivar paradas del múltiplo ATR configurado cuando sea necesario
- aplicar distancia de parada mínima y máxima por símbolo
- derivar el take-profit del ratio recompensa-riesgo configurado
- rechazar operaciones con geometría de parada inválida o sin sentido

La capa de riesgo define o valida el plan de parada antes de que comience la ejecución.

## Modo de Riesgo Reducido

El modo de riesgo reducido es opcional y está controlado por la configuración.

Cuando está activo:

- el porcentaje de riesgo se multiplica por `reduced_risk_factor`
- la disposición se convierte en `REDUCE_RISK`
- los bloqueos rígidos siguen siendo bloqueos

El modo de riesgo reducido no permite operaciones que de otro modo violarían los límites rígidos.

## Kill Switch

El kill switch está respaldado por archivos y es determinista.

Configurado por:

- `risk.kill_switch_enabled`
- `risk.kill_switch_file`

Cuando el archivo de indicador está presente y la aplicación del kill switch está habilitada, el motor bloquea nuevas entradas.

## Resumen de Configuración

La configuración de riesgo se define en `config/base.yaml` y puede ser anulada por modo.

Configuraciones clave:

- `max_risk_per_trade_pct`
- `max_daily_loss_pct`
- `max_drawdown_pct`
- `max_open_positions`
- `stop_loss_pct`
- `default_stop_loss_atr_multiple`
- `reward_to_risk`
- `cooldown_after_loss_minutes`
- `max_consecutive_losses`
- `reduced_risk_mode`
- `reduced_risk_factor`
- `kill_switch_enabled`
- `kill_switch_file`
- `max_symbol_exposure_units`
- `max_spread_points_by_symbol`
- `allowed_sessions_by_symbol`
- `contract_size_by_symbol`
- `min_lot_by_symbol`
- `max_lot_by_symbol`
- `lot_step_by_symbol`
- `min_stop_distance_price_by_symbol`
- `max_stop_distance_price_by_symbol`

## Ejemplo de Política de Símbolo

```yaml
risk:
  max_symbol_exposure_units:
    default: 100000
    EURUSD: 100000
    XAUUSD: 500
  max_spread_points_by_symbol:
    default: 35
    EURUSD: 25
    XAUUSD: 80
  allowed_sessions_by_symbol:
    default: [LONDON, NEW_YORK]
    XAUUSD: [LONDON, NEW_YORK, US_CLOSE]
```

## Categorías de Códigos de Razón

Las categorías comunes incluyen:

- estado de señal: `NO_ENTRY_SIGNAL`
- sesión y puerta: `FILTER_SESSION_BLOCKED`, `NEWS_GATE_BLOCKED`, `MANUAL_REVIEW_REQUIRED`
- kill switch: códigos de razón del kill switch de `kill_switch.py`
- exposición y límites: bloqueos de máximo de posiciones abiertas o exposición de símbolo
- controles de drawdown y pérdida: bloqueos de pérdida diaria, drawdown, enfriamiento y pérdida consecutiva
- validación de parada: geometría de parada inválida o plan de parada faltante
- anotaciones de riesgo reducido: códigos de razón no bloqueantes que describen la reducción aplicada
- errores de dimensionamiento: tamaño, lote o ajuste de exposición inválidos

## Rastro de Auditoría

Cada evaluación emite un rastro de regla auditable a través del hook de auditoría configurado. Las salidas de runtime también se escriben en:

- almacenamiento de auditoría SQLite
- `logs/<mode>/audit_events.jsonl`
- resúmenes de monitoreo y contadores de anomalías

## Invariantes

La capa de riesgo está diseñada para preservar estos invariantes:

- sin entrada sin señal no plana
- sin entrada cuando el kill switch está activado
- sin entrada cuando se incumplen los umbrales de pérdida diaria o drawdown
- sin entrada sin niveles protectores válidos
- sin entrada cuando se violan los límites configurados de spread o exposición
- ningún componente LLM u orquestación puede anular los límites rígidos
