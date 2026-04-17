# Perfiles de Análisis

## Propósito

Los perfiles de análisis locales proporcionan contexto pre-trade acotado sin crear ninguna nueva autoridad de ejecución.

Están diseñados para:

- ejecutarse dentro del runtime de Python existente
- producir solo salidas estructuradas
- admitir una ruta de integración acotada
- permanecer deterministas y auditables
- nunca colocar operaciones directamente
- nunca anular los controles de riesgo rígidos

Salidas permitidas para cada perfil y cadena:

- `ALLOW`
- `BLOCK`
- `REDUCE_RISK`
- `REVIEW`

## Posición en Runtime

La ruta de runtime activa es:

1. datos de mercado y recopilación de noticias
2. puerta pre-trade acotada
3. cadena de perfiles de análisis locales
4. revisión de contexto de Codex acotada opcional
5. motor de riesgo rígido
6. servicio de ejecución

Los perfiles solo afectan al paso 3. Pueden hacer la puerta más estricta, pero no pueden relajar una decisión más estricta de aguas arriba.

## Perfiles Locales

Configurados en [analysis-profiles.yaml](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/config/analysis-profiles.yaml):

- `market_watch`
- `news_scan`
- `macro_window`
- `anomaly_check`
- `log_review`
- `pretrade_context`
- `spread_watch`
- `reconcile_watch`
- `risk_review`
- `session_watch`

## Modelo de Ejecución

Cada perfil tiene:

- `required_inputs`
- `timeout_seconds`
- `missing_input_gate`
- `timeout_gate`
- `error_gate`
- parámetros de reglas deterministas

Los perfiles pueden ejecutarse:

- de forma independiente mediante `ProfileRunner.run_profile(...)`
- como cadena mediante `ProfileRunner.run_chain(...)`
- en la cadena pre-trade predeterminada mediante `ProfileRunner.run_default_chain(...)`

## Comportamiento de Respaldo

Si un perfil no puede ejecutarse normalmente, no falla de forma silenciosa.

Rutas degradadas admitidas:

- entradas faltantes -> `missing_input_gate` configurado
- tiempo de espera -> `timeout_gate` configurado
- error interno -> `error_gate` configurado
- perfil deshabilitado -> `skip_gate` configurado

Cada resultado degradado se emite como un resultado de perfil estructurado con:

- `execution_status`
- `used_fallback`
- `missing_inputs`
- `summary`
- `reasons`

## Integración con la Puerta Pre-Trade

La puerta pre-trade ahora carga [analysis-profiles.yaml](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/config/analysis-profiles.yaml) automáticamente cuando [news.yaml](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/config/news.yaml) se usa a través de la ruta de runtime normal.

El coordinador pasa contexto local acotado a la puerta, incluyendo:

- spread de mercado y antigüedad de cotización
- estado de aprobación/rechazo de sesión
- recuentos de cartera de reconciliación
- contexto del modo de riesgo reducido
- sugerencias de conectividad del terminal

El resumen de la cadena resultante se adjunta a la decisión de la puerta acotada y se escribe en el payload de auditoría de noticias.

## Ejemplo de Resultado Estructurado

```json
{
  "chain_name": "default",
  "decision_gate": "REDUCE_RISK",
  "impact_level": "medium",
  "reason_codes": [
    "MARKET_SPREAD_ELEVATED",
    "RISK_CONTEXT_REDUCED_MODE"
  ],
  "profile_results": [
    {
      "profile_name": "market_watch",
      "decision_gate": "REDUCE_RISK",
      "execution_status": "COMPLETED"
    },
    {
      "profile_name": "risk_review",
      "decision_gate": "REDUCE_RISK",
      "execution_status": "COMPLETED"
    }
  ]
}
```

## Ejemplo de Uso Directo

```python
from datetime import datetime, UTC

from analysis import AnalysisProfileContext, ProfileRunner

runner = ProfileRunner.from_yaml("config/analysis-profiles.yaml")
context = AnalysisProfileContext(
    symbol="EURUSD",
    timestamp=datetime.now(UTC),
    timeframe="M5",
    context_age_seconds=12.0,
    market_data={"spread_points": 18, "quote_age_seconds": 1, "terminal_connected": True},
    operational_state={"session_allowed": True, "open_positions": 0, "max_open_positions": 1},
    collected_headlines=(),
    relevant_headlines=(),
    stale_headlines=(),
    active_events=(),
    anomaly_signals=(),
    log_lines=(),
)
result = runner.run_default_chain(context=context)
print(result.to_dict())
```

## Notas del Operador

- Los perfiles son locales y deterministas; no requieren múltiples sesiones de Codex.
- Los perfiles son seguros para mantener habilitados en modo demo porque la ejecución degradada es explícita.
- Si `analysis-profiles.yaml` falta, la cadena se deshabilita de forma segura y la puerta pre-trade sigue ejecutándose.
- Los controles de riesgo rígidos siguen siendo autoritativos incluso cuando un perfil devuelve `ALLOW`.
