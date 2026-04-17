# Reglas de Ejecución

## Propósito

La capa de ejecución acepta solo decisiones de riesgo aprobadas. Valida el contrato de ejecución, verifica la frescura del estado en vivo, mapea la intención a solicitudes compatibles con el broker y registra cada intento.

## Límites

- sin ejecución sin una decisión de riesgo aprobada válida
- sin ejecución sin marcas de tiempo
- sin ejecución con cotizaciones o estado obsoletos
- sin ejecución cuando el terminal o la salud de la cuenta es mala
- sin ejecución cuando se detecta un `decision_id` duplicado
- sin elusión del EA de MT5 en el flujo de puente live preferido

## Flujo de Ejecución

```mermaid
flowchart LR
    A["Approved RiskDecision"] --> B["ApprovedExecutionDecision"]
    B --> C["Duplicate Check"]
    C --> D["Latest State Read"]
    D --> E["State + Quote Freshness Checks"]
    E --> F["SL/TP Validation"]
    F --> G["TradeIntent / DecisionMessage"]
    G --> H["Broker Adapter or MT5 EA"]
    H --> I["Execution Outcome"]
    I --> J["Reconciliation"]
    J --> K["Audit + Alerts"]
```

## Entradas Aceptadas

El enrutador de ejecución requiere:

- `approved=True`
- `decision_id`
- `trace_id`
- `symbol`
- `timeframe`
- acción de `BUY` o `SELL`
- precio de entrada
- stop loss
- take profit
- valor de tamaño o lote positivo
- marca de tiempo de creación

Las decisiones inválidas son rechazadas antes de cualquier llamada al broker.

Se espera que el mismo `decision_id` permanezca intacto a través de la decisión de riesgo aprobada, la intención de ejecución, el archivo de decisión del puente, el procesamiento del lado del EA y el registro del resultado de ejecución.

## Comprobaciones Previas al Vuelo

La capa de ejecución realiza estas comprobaciones antes de la presentación:

1. validación del contrato de decisión
2. detección de `decision_id` duplicado
3. recuperación del estado más reciente
4. verificación de coincidencia de símbolo entre decisión y estado
5. comprobación de obsolescencia del estado
6. comprobación de la edad de la cotización
7. comprobación de conectividad del terminal
8. comprobaciones de trading habilitado y experto habilitado
9. comprobación de contexto de trade ocupado
10. comprobación de salud de cuenta
11. validación de geometría SL/TP usando la cotización más reciente

## Mapeo de Acciones

Las decisiones aprobadas internas se mapean de forma conservadora:

- `BUY` -> intención de compra de mercado o acción de puente `OPEN_LONG`
- `SELL` -> intención de venta de mercado o acción de puente `OPEN_SHORT`
- `HOLD` u otros estados sin entrada -> rechazados antes de la presentación

En modo de puente live:

- Python escribe un `DecisionMessage` acotado
- el EA realiza la validación final del lado MT5
- el EA escribe un `ExecutionResultMessage`

## Reglas de SL/TP

Antes de la presentación, el enrutador comprueba:

- las órdenes de compra requieren `stop_loss < entry < take_profit`
- las órdenes de venta requieren `take_profit < entry < stop_loss`
- las cotizaciones en vivo pueden ajustar la referencia de entrada enrutada
- los niveles protectores inválidos causan rechazo

## Política de Reintentos

Los reintentos solo están permitidos donde es seguro:

- las lecturas de estado más reciente pueden reintentarse según una política acotada
- la presentación de órdenes al broker no se reintenta ciegamente
- la protección de duplicados evita la re-ejecución accidental después de fallos parciales

## Manejo de Fallos Parciales

| Punto de Fallo | Comportamiento |
| --- | --- |
| contrato inválido | rechazar y auditar |
| decisión duplicada | rechazar y auditar |
| sin estado fresco | devolver resultado de error y alertar |
| cotización obsoleta | rechazar y auditar |
| terminal desconectado | rechazar y alertar |
| SL/TP inválido | rechazar y auditar |
| broker rechaza orden | registrar resultado rechazado |
| resultado faltante después de presentación | error de tiempo de espera y reconciliar después |
| discrepancia de reconciliación | registrar discrepancia, alertar y requerir revisión |

## Reconciliación

El almacén de reconciliación persiste:

- mensajes de estado del puente
- decisiones publicadas
- resultados de ejecución
- intentos de ejecución
- resultados finales de ejecución
- registros de estado de reconciliación

Esto admite:

- idempotencia
- prevención de duplicados
- revisión de incidentes diferida
- comprobaciones de estado interno vs. del broker usando IDs de mensaje de estado previos y posteriores a la presentación
- correlación de tickets y órdenes del broker donde está disponible
- comprobaciones de delta de volumen de símbolo para que una posición existente del mismo símbolo no cuente como una reconciliación exitosa por sí sola

## Requisitos de Auditoría

Cada intento y resultado debe ser observable a través de:

- tablas de reconciliación SQLite
- `logs/<mode>/audit_events.jsonl`
- `logs/<mode>/alerts.jsonl`

Familias de códigos de razón importantes:

- `STATE_STALE`
- `QUOTE_STALE`
- `TERMINAL_DISCONNECTED`
- `TERMINAL_TRADE_DISABLED`
- `TRADE_CONTEXT_BUSY`
- `ACCOUNT_HEALTH_BAD`
- `SLTP_INVALID`
- `DUPLICATE_DECISION_ID`
- `ORDER_REJECTED`
- `RECONCILIATION_MISMATCH`

## Comportamiento Específico por Modo

| Modo | Comportamiento de Ejecución |
| --- | --- |
| `demo` | Ejecución simulada a través de componentes compatibles con paper |
| `paper` | Enrutamiento de ejecución completo sin presentación al broker |
| `backtest` | Simulación de ejecución histórica dentro del motor de backtest |
| `live` | Publicación de decisión del puente MT5 y ejecución del lado del EA |

## Expectativas Operativas

- trata los rechazos repetidos como un incidente
- trata la discrepancia de reconciliación como un problema operativo de mayor severidad
- no reutilices valores de `decision_id`
- prefiere bloquear en lugar de reintentar cuando la frescura del estado es incierta
