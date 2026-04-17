# Integración de Codex

## Propósito

Codex está integrado como un servicio de análisis acotado. Puede revisar contexto, anomalías, registros e incidentes. No coloca operaciones, no modifica los límites de riesgo rígidos y no tiene dependencia de runtime de OpenClaw.

## Casos de Uso Permitidos

- revisión de titulares y contexto
- explicación de anomalías
- resumen de registros
- clasificación acotada de incidentes
- flujos de trabajo de sugerencia de parches fuera de la ruta de ejecución live

## Límites Explícitos

- sin colocación directa de órdenes
- sin modificación directa de la configuración de riesgo live
- sin ampliación de paradas, apalancamiento o límites de exposición
- sin elusión de la autoridad de ejecución de MT5 o MQL5
- sin control sobre los reintentos de ejecución

El motor de riesgo determinista y el enrutador de ejecución siguen siendo autoritativos.

## Componentes

| Módulo | Responsabilidad |
| --- | --- |
| `src/integrations/codex_prompt_builder.py` | Construye prompts estructurados con secciones estables y esquemas explícitos |
| `src/integrations/codex_response_parser.py` | Analiza y valida respuestas estructuradas |
| `src/integrations/codex_guardrails.py` | Aplica límites de esquema, valores predeterminados seguros y comprobaciones de valores permitidos |
| `src/integrations/codex_adapter.py` | Coordina la generación de prompts, invocación de transporte, registro y comportamiento de respaldo |

## Contrato de Contexto Live

Cuando Codex se usa en una ruta de decisión de contexto live, la respuesta debe resolverse a solo uno de estos valores:

- `ALLOW`
- `BLOCK`
- `REDUCE_RISK`
- `REVIEW`

Los campos adicionales están acotados al esquema de contexto live:

- `correlation_id`
- `impact_level`
- `reasons`
- `source_count`
- `valid_for_minutes`
- `summary`
- `confidence_info`

Las claves no admitidas o los valores malformados son rechazados.

El `correlation_id` de la respuesta debe coincidir exactamente con el `correlation_id` de la solicitud.

## Estructura del Prompt

Los prompts son deterministas y estructurados. El adaptador incluye:

1. rol y tipo de tarea
2. reglas de seguridad globales
3. instrucciones específicas de la tarea
4. esquema JSON explícito
5. contexto de solicitud serializado
6. un requisito de devolver-solo-JSON

Ejemplo de estructura:

```text
ROLE=CODEX_BOUNDED_ANALYST
PROMPT_VERSION=2026-04-05
TASK_TYPE=live_context_review
SCHEMA_NAME=codex_live_context_v2
CORRELATION_ID=<stable-id>
GLOBAL_RULES:
1. Advisory only.
2. Never place trades.
3. Never override hard risk limits.
4. Return JSON only.
TASK_RULES:
- Use only supplied context.
- If uncertain, prefer REVIEW.
- If request_summary.context_complete is false, return REVIEW with reason CONTEXT_INCOMPLETE.
- Echo the exact correlation_id in the response.
RESPONSE_SCHEMA_JSON:
{ ... }
REQUEST_SUMMARY_JSON:
{ ... }
REQUEST_CONTEXT_JSON:
{ ... }
RETURN_JSON_ONLY=true
```

## Ejemplo de Payload de Solicitud

```json
{
  "symbol": "BTCUSD",
  "headlines": [
    {
      "headline_id": "rss-001",
      "title": "ETF flows remain mixed ahead of weekend trading",
      "published_at": "2026-04-05T12:00:00+00:00"
    }
  ],
  "anomaly_signals": [],
  "recent_log_lines": [
    "spread_monitor state=normal spread_points=18"
  ],
  "market_context": {
    "symbol": "BTCUSD",
    "timeframe": "M5",
    "timestamp": "2026-04-05T12:05:00+00:00",
    "close": 84250.1,
    "spread_points": 18,
    "pretrade_gate": {
      "state": "ALLOW",
      "reason": "NO_RELEVANT_HEADLINES",
      "reduce_factor": 1.0
    },
    "headline_count": 1,
    "open_positions": 0
  },
  "input_summary": {
    "symbol": "BTCUSD",
    "headline_count": 1,
    "anomaly_signal_count": 0,
    "log_line_count": 1,
    "market_context_keys": [
      "close",
      "headline_count",
      "open_positions",
      "pretrade_gate",
      "spread_points",
      "symbol",
      "timeframe",
      "timestamp"
    ],
    "missing_market_fields": [],
    "has_signal_inputs": true,
    "context_complete": true
  }
}
```

## Ejemplo de Respuesta Live

```json
{
  "correlation_id": "codex-live-20260405T120500000000Z-abc123",
  "decision_gate": "REDUCE_RISK",
  "impact_level": "medium",
  "reasons": [
    "FRESH_HEADLINES_MIXED",
    "WEEKEND_LIQUIDITY_UNCERTAIN"
  ],
  "source_count": 2,
  "valid_for_minutes": 5,
  "summary": "Context is mixed and thin; conservative risk reduction is warranted.",
  "confidence_info": {
    "score": 0.42,
    "source": "codex",
    "notes": [
      "Structured sources were mixed.",
      "No execution authority granted."
    ]
  }
}
```

## Validación de Respuesta y Degradación Segura

El adaptador valida:

- claves de nivel superior permitidas
- campos requeridos
- valores de enum
- límites numéricos
- tipos de cadena y lista

Comportamiento de fallo:

- respuesta malformada -> respaldo conservador
- discrepancia de correlación -> respaldo conservador
- valores no admitidos -> respaldo conservador
- tiempo de espera -> reintento si está configurado, luego respaldo conservador
- transporte no disponible -> respaldo acotado con auditoría
- contexto live incompleto -> respaldo inmediato a `REVIEW` sin llamar al transporte

El comportamiento conservador predeterminado para el contexto live es `REVIEW`.

## Flujo Operativo

```mermaid
flowchart LR
    A["Structured Request Context"] --> B["codex_prompt_builder.py"]
    B --> C["Codex Transport"]
    C --> D["codex_response_parser.py"]
    D --> E["codex_guardrails.py"]
    E --> F["Bounded Result"]
    F --> G["News Gate / Monitoring / Incident Review"]
    C --> H["Failover Layer"]
    E --> I["Audit Log"]
```

## Registro y Correlación

Cada interacción se registra con:

- marca de tiempo
- ID de correlación
- tipo de tarea
- versión del prompt
- nombre del esquema
- número de intento
- duración
- prompt
- resumen de solicitud
- respuesta sin procesar
- respuesta analizada
- resultado acotado final
- resumen de resultado
- metadatos de error o respaldo

Destino de registro predeterminado:

- `logs/codex_interactions.jsonl`

Las vistas de estado de control local también exponen el resumen de la última interacción de Codex para que los operadores supervisados puedan confirmar si la última revisión live fue `success`, `retry`, `fallback` o `incomplete_context`.

## Modos Operativos

| Modo | Rol Típico de Codex |
| --- | --- |
| `demo` | Validación del comportamiento del prompt, parser y respaldo |
| `paper` | Revisión de contexto no ejecutable y explicación de anomalías |
| `backtest` | Resumen fuera de línea opcional y revisión de artefactos |
| `live` | Solo revisión consultiva acotada |

## Integración en Runtime

- La puerta de noticias pre-trade se ejecuta primero y permanece determinista.
- Si la revisión de contexto live en runtime está habilitada, el coordinador pasa el contexto de mercado acotado más el resultado actual de la puerta pre-trade a Codex.
- La salida de Codex se fusiona de vuelta en la puerta como una decisión consultiva acotada solo.
- Si Codex no está disponible o no es válido, la capa de failover determina si se debe poner el análisis en cola, requerir revisión, bloquear nuevas entradas o pausar el servicio.

## Ayudantes de Inicio de Sesión Global Único

Esta estación de trabajo usa solo un inicio de sesión global de Codex. Los lanzadores de conveniencia viven fuera del repositorio en:

- `C:\Users\<your-username>\bugbounty\Codex Manual Login.cmd`
- `C:\Users\<your-username>\bugbounty\Codex Switch Account.cmd`
- `C:\Users\<your-username>\bugbounty\Codex Login Status.cmd`

Todos apuntan al mismo directorio de inicio global de Codex:

- `C:\Users\<your-username>\.codex`

Ningún espacio adicional, ninguna cuenta paralela de Codex y ninguna sesión de autenticación adicional son creados por estos lanzadores.

## Guía de Recuperación de Telegram

Telegram expone dos acciones de operador de solo lectura para Codex:

- `Show Codex status`
- `Show Codex login help`

Cuando la autenticación o los límites de Codex se degradan, Telegram emite una alerta de solo cambio de estado para:

- `LOGGED_OUT`
- `AUTH_INVALID`
- `RATE_LIMITED`
- `USAGE_EXHAUSTED`
- `RECOVERED`

Cada alerta incluye:

- `codex_auth_status`
- `codex_limit_status`
- el último resumen de error
- los nombres exactos del lanzador y las rutas absolutas de Windows
- el siguiente lanzador recomendado para usar manualmente

La guía de recuperación permanece manual y acotada:

- `LOGGED_OUT`
  - haz doble clic en `C:\Users\<your-username>\bugbounty\Codex Manual Login.cmd`
- `AUTH_INVALID`
  - haz doble clic en `C:\Users\<your-username>\bugbounty\Codex Switch Account.cmd`
- `RATE_LIMITED`
  - haz doble clic en `C:\Users\<your-username>\bugbounty\Codex Login Status.cmd`
  - confirma la sesión activa, luego espera a que el límite se limpie
- `USAGE_EXHAUSTED`
  - haz doble clic en `C:\Users\<your-username>\bugbounty\Codex Switch Account.cmd` solo si otra cuenta autorizada está disponible
- `RECOVERED`
  - haz doble clic en `C:\Users\<your-username>\bugbounty\Codex Login Status.cmd` si quieres confirmar el estado restaurado

Telegram nunca intenta la autenticación del navegador por sí mismo.

## Visibilidad de Autenticación

La vista de estado de control local ahora muestra:

- `codex_auth_status`
- `codex_auth_mode`
- `codex_limit_status`
- `codex_last_error`

El runtime monitorea la sesión global de Codex desde WSL/Kali y escribe la última observación en:

- `logs/<mode>/codex_auth_state.json`

Telegram solo emite notificaciones de autenticación de Codex cuando el estado cambia materialmente:

- `LOGGED_OUT`
- `AUTH_INVALID`
- `RATE_LIMITED`
- `USAGE_EXHAUSTED`
- `RECOVERED`

Los estados de autenticación idénticos repetidos se mantienen locales y no generan spam de Telegram.

## Manejo de Incidentes

Cuando Codex devuelve una salida inutilizable:

1. rechaza la respuesta en la capa del parser o de las guardas
2. registra el fallo con metadatos de correlación
3. invoca la política de failover configurada
4. continúa solo bajo el modo de respaldo acotado

## Suposiciones de Despliegue

- las credenciales de transporte están configuradas fuera del control de código fuente
- el transporte específico del proveedor es opcional y puede deshabilitarse
- las sugerencias de parches requieren revisión humana y están fuera de la ejecución live
- la disponibilidad de Codex no es requerida para la estrategia determinista, las reglas de seguridad de riesgo o del broker
