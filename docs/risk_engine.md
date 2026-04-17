## Motor de Riesgo Estricto

La capa de riesgo es determinista y solo puede devolver:

- `ALLOW`
- `BLOCK`
- `REDUCE_RISK`

Los límites rígidos nunca son relajados por LLM o capas de orquestación. El modo de riesgo reducido solo puede reducir la exposición.

### Orden de reglas

1. Kill switch de emergencia
2. Resultado del filtro de sesión externo
3. Estados de bloqueo de la puerta de noticias/contexto
4. Comprobaciones de spread, sesión, posición abierta y exposición de símbolo
5. Guardas de pérdida diaria, drawdown total, enfriamiento y pérdidas consecutivas
6. Validación de stop-loss / take-profit o derivación determinista
7. Anulaciones de riesgo reducido
8. Dimensionamiento de posición de riesgo fijo

### Ejemplo EURUSD

```yaml
risk:
  max_risk_per_trade_pct: 0.005
  max_daily_loss_pct: 0.02
  max_drawdown_pct: 0.08
  max_open_positions: 1
  cooldown_after_loss_minutes: 30
  max_consecutive_losses: 3
  max_symbol_exposure_units:
    EURUSD: 100000
  max_spread_points_by_symbol:
    EURUSD: 25
  allowed_sessions_by_symbol:
    EURUSD: [LONDON, NEW_YORK]
  contract_size_by_symbol:
    EURUSD: 100000
  min_lot_by_symbol:
    EURUSD: 0.01
  max_lot_by_symbol:
    EURUSD: 1.00
  lot_step_by_symbol:
    EURUSD: 0.01
```

### Ejemplo XAUUSD

```yaml
risk:
  max_risk_per_trade_pct: 0.003
  max_daily_loss_pct: 0.015
  max_drawdown_pct: 0.06
  max_open_positions: 1
  cooldown_after_loss_minutes: 45
  max_consecutive_losses: 2
  max_symbol_exposure_units:
    XAUUSD: 500
  max_spread_points_by_symbol:
    XAUUSD: 80
  allowed_sessions_by_symbol:
    XAUUSD: [LONDON, NEW_YORK, US_CLOSE]
  contract_size_by_symbol:
    XAUUSD: 100
  min_lot_by_symbol:
    XAUUSD: 0.01
  max_lot_by_symbol:
    XAUUSD: 2.00
  lot_step_by_symbol:
    XAUUSD: 0.01
  min_stop_distance_price_by_symbol:
    XAUUSD: 2.0
  max_stop_distance_price_by_symbol:
    XAUUSD: 30.0
```
