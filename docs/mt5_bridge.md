# Puente de Ejecución MT5

Este documento describe el puente JSON entre el motor de decisiones de Python y el Expert Advisor de MetaTrader 5 para XM.

## Supuestos de diseño

1. El EA está adjunto a un gráfico para el símbolo de ejecución activo.
2. El EA es el único componente autorizado a enviar solicitudes de operaciones en vivo.
3. Python escribe archivos de decisión acotados y nunca llama a `order_send` directamente en el flujo de puente preferido.
4. El puente usa directorios del sistema de archivos local bajo `MQL5\Files\inbound` y `MQL5\Files\outbound`.
5. El conector de Python trata los archivos `.json` como artefactos de auditoría inmutables y usa SQLite para rastrear qué IDs de mensaje ya han sido procesados.
6. El EA rechaza decisiones obsoletas usando `created_at_epoch + valid_for_seconds`.
7. El EA calcula el tamaño del lote a partir de `risk_pct`, el patrimonio actual y la distancia de stop para `OPEN_LONG` y `OPEN_SHORT`.
8. Para `REDUCE`, el EA interpreta `risk_pct` como la fracción de la exposición del símbolo actual a cerrar.
9. Para `CLOSE`, el EA cierra la exposición completa del símbolo abierto.
10. `HOLD` y `BLOCK` nunca colocan órdenes. Todavía producen payloads de resultado de ejecución para auditabilidad.
11. Los payloads de estado pueden producirse incluso cuando el terminal está desconectado o las cotizaciones son obsoletas. Python debe inspeccionar `terminal_status` y la frescura antes de producir decisiones.
12. El coordinador inicial actual todavía contiene componentes legacy de modo live. El contrato de puente y el conector introducidos aquí son el límite de ejecución live preferido.

## Archivos

- `mql5/Experts/XMBridgeEA.mq5`
- `mql5/Include/bridge_common.mqh`
- `src/brokers/mt5_connector.py`
- `src/decision/decision_contract.py`
- `src/execution/reconciliation.py`

## Flujo de mensajes

1. El EA escribe `outbound/state_<message_id>.json`
2. El conector de Python lee y valida el payload de estado
3. Python escribe `inbound/decision_<message_id>.json`
4. El EA valida la decisión, verifica el estado del terminal, verifica la frescura de las cotizaciones, verifica las paradas y las reglas del contrato, y ejecuta si está permitido
5. El EA escribe `outbound/execution_<message_id>.json`
6. La reconciliación de Python ingiere el resultado de ejecución y lo empareja con `decision_id`

## Ejemplo de payload de estado entrante

```json
{
  "schema_version": "1.0",
  "message_type": "state",
  "message_id": "state-20260403T071210Z-0001abcd",
  "created_at": "2026-04-03T07:12:10Z",
  "created_at_epoch": 1775200330,
  "symbol": "EURUSD",
  "timeframe": "M5",
  "timestamp": "2026-04-03T07:12:10Z",
  "timestamp_epoch": 1775200330,
  "bid": 1.08231,
  "ask": 1.08244,
  "spread": 13.0,
  "recent_bars": [
    {
      "timestamp": "2026-04-03T07:10:00Z",
      "timestamp_epoch": 1775200200,
      "open": 1.08212,
      "high": 1.08248,
      "low": 1.08202,
      "close": 1.08231,
      "volume": 1243.0
    }
  ],
  "open_positions": [
    {
      "ticket": 123456789,
      "symbol": "EURUSD",
      "direction": "BUY",
      "volume": 0.1,
      "open_price": 1.08195,
      "stop_loss": 1.08075,
      "take_profit": 1.08435,
      "profit": 12.7
    }
  ],
  "balance": 10000.0,
  "equity": 10012.7,
  "free_margin": 9760.4,
  "terminal_status": {
    "connected": true,
    "trade_allowed": true,
    "expert_enabled": true,
    "dlls_allowed": false,
    "trade_context_busy": false,
    "quote_age_seconds": 0,
    "session_status": "CONNECTED",
    "server": "XMGlobal-MT5 7",
    "company": "MetaQuotes Ltd.",
    "ping_ms": 42
  }
}
```

## Ejemplo de payload de decisión saliente

```json
{
  "schema_version": "1.0",
  "message_type": "decision",
  "message_id": "decision-20260403T071211Z-1e2a3b4c",
  "decision_id": "decision-20260403T071211Z-9f8e7d6c",
  "state_message_id": "state-20260403T071210Z-0001abcd",
  "created_at": "2026-04-03T07:12:11Z",
  "created_at_epoch": 1775200331,
  "symbol": "EURUSD",
  "timeframe": "M5",
  "action": "OPEN_LONG",
  "stop_loss": 1.0811,
  "take_profit": 1.0845,
  "risk_pct": 0.005,
  "reason_codes": ["STRATEGY_OK", "NEWS_CLEAR", "RISK_OK"],
  "confidence_info": {
    "score": 0.78,
    "source": "deterministic_python_engine",
    "notes": ["bounded", "no llm override"]
  },
  "valid_for_seconds": 15
}
```

## Ejemplo de payload de resultado de ejecución

```json
{
  "schema_version": "1.0",
  "message_type": "execution_result",
  "message_id": "execution-20260403T071212Z-0a1b2c3d",
  "decision_id": "decision-20260403T071211Z-9f8e7d6c",
  "state_message_id": "state-20260403T071210Z-0001abcd",
  "created_at": "2026-04-03T07:12:12Z",
  "created_at_epoch": 1775200332,
  "symbol": "EURUSD",
  "status": "FILLED",
  "reason": "Request executed",
  "broker_order_id": "983726451",
  "fill_price": 1.08244,
  "filled_volume": 0.1,
  "retcode": 10009,
  "error_code": 0,
  "confidence_info": {}
}
```

## Comportamientos de fallo

- Terminal desconectado: `TERMINAL_DISCONNECTED`
- Decisión obsoleta: `STALE_REJECTED`
- Cotización obsoleta: `REJECTED` con razón indicando cotización obsoleta
- Paradas inválidas o violación de contrato: `REJECTED`
- Metadatos de relleno inválidos después de la aceptación del broker: `INVALID_FILL`
- ID de decisión duplicado: `DUPLICATE_IGNORED`
- Acciones pasivas: `RECEIVED` para `HOLD`, `BLOCKED` para `BLOCK`

## Notas operativas

- Mantén los directorios de entrada y salida en el mismo disco local que el terminal MT5.
- No edites archivos JSON del puente en su lugar.
- Usa el almacén de reconciliación para resolver reintentos en lugar de reutilizar IDs de decisión.
- Revisa `processed_decisions.log` y `bridge_audit.log` para contexto de auditoría del lado del EA.
