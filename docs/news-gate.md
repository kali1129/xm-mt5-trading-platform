# Puerta de Noticias y Contexto

## Propósito

La puerta de noticias es un filtro de pre-trade acotado. No coloca operaciones, no modifica las reglas de riesgo ni elude los controles de ejecución. Su salida es consultiva para el motor de riesgo determinista.

## Responsabilidades

- ingerir titulares recientes de fuentes aprobadas
- normalizar registros en una estructura interna estable
- clasificar relevancia por símbolo, clase de activo y tema macro
- identificar ventanas de eventos del calendario configurado
- detectar contexto solo obsoleto
- detectar conjuntos de titulares conflictivos
- emitir una decisión de puerta acotada para filtrado pre-trade
- escribir registros de auditoría de solo adición

## Contrato de Decisión

La salida acotada contiene:

- `symbol`
- `timestamp`
- `decision_gate`
- `impact_level`
- `reasons`
- `source_count`
- `valid_for_minutes`
- `confidence_info`

Valores permitidos de `decision_gate`:

- `ALLOW`
- `BLOCK`
- `REDUCE_RISK`
- `REVIEW`

Comportamiento de runtime asignado:

- `ALLOW` -> sin restricción de puerta
- `BLOCK` -> sin nuevas entradas
- `REDUCE_RISK` -> puede aplicarse el modo de riesgo reducido
- `REVIEW` -> sin nueva entrada automática hasta que la política de nivel superior lo permita

## Flujo

```mermaid
flowchart LR
    A["Approved News Sources"] --> B["collector.py"]
    B --> C["headline_normalizer.py"]
    C --> D["relevance_ranker.py"]
    D --> E["event_calendar.py"]
    C --> F["sentiment_guard.py"]
    E --> G["codex_news_gate.py"]
    F --> G
    D --> G
    G --> H["pretrade_gate.py"]
    H --> I["Risk Engine"]
    H --> J["news_audit_log.py"]
```

## Responsabilidades de los Módulos

| Módulo | Responsabilidad |
| --- | --- |
| `src/news/collector.py` | Lee elementos recientes de fuentes JSON en memoria, archivo o HTTP aprobadas |
| `src/news/headline_normalizer.py` | Normaliza elementos de feed sin procesar en registros de titulares estructurados |
| `src/news/event_calendar.py` | Detecta si la hora actual cae dentro de las ventanas de eventos configuradas |
| `src/news/relevance_ranker.py` | Puntúa la relevancia del símbolo usando alias, clases de activos y temas macro |
| `src/news/sentiment_guard.py` | Marca conjuntos obsoletos y grupos de titulares conflictivos |
| `src/news/codex_news_gate.py` | Produce una evaluación de contexto acotada para registro y filtrado |
| `src/decision/pretrade_gate.py` | Combina resultados de colector, clasificación, calendario y guarda en una salida de puerta única |
| `src/monitoring/news_audit_log.py` | Escribe evaluaciones de puerta de noticias de solo adición y resúmenes diarios |

## Jerarquía de Decisiones

La puerta resuelve el contexto en este orden:

1. Confirma que el símbolo es conocido o degrada de forma segura para relevancia desconocida.
2. Carga titulares dentro de la ventana de retroceso configurada.
3. Elimina elementos obsoletos para la toma de decisiones activa mientras los retiene para auditoría.
4. Clasifica la relevancia para el símbolo objetivo.
5. Evalúa las ventanas de eventos configuradas.
6. Evalúa los grupos de titulares conflictivos.
7. Elige la salida acotada más conservadora entre la lógica de evento, conflicto, frescura y noticias vacías.

## Reglas de Decisión Predeterminadas

| Condición | Resultado de Puerta |
| --- | --- |
| Sin noticias relevantes o recientes | `ALLOW` con validez corta |
| Solo titulares relevantes obsoletos | `REVIEW` |
| Conjunto de titulares frescos conflictivos | `REVIEW` |
| Ventana de evento de alto impacto activa | `BLOCK` |
| Ventana de impacto medio activa | `REDUCE_RISK` |
| Titulares frescos relevantes no conflictivos sin bloqueo de evento | `ALLOW` o `REDUCE_RISK` según el impacto |

## Modos Operativos

| Modo | Uso Esperado |
| --- | --- |
| `demo` | Fixtures de noticias sintéticas o estáticas para validación de extremo a extremo |
| `paper` | Fuentes de noticias en vivo aprobadas sin ejecución de broker en vivo |
| `backtest` | Titulares reproducidos opcionales o respaldo de noticias vacías |
| `live` | Titulares recientes aprobados y ventanas de eventos antes de nuevas entradas |

El módulo se comporta de la misma manera en todos los modos. Solo los adaptadores de fuentes difieren.

## Resumen de Configuración

La puerta está impulsada por `config/news.yaml`.

El coordinador de runtime usa la ruta del proveedor respaldado por colector configurado de la puerta. En la práctica, las ejecuciones en vivo y paper leen las entradas `news.sources`, recopilan titulares recientes de esos adaptadores aprobados, derivan la marca de tiempo de contexto efectiva del elemento recopilado más fresco y luego aplican la puerta acotada antes de la evaluación de riesgo.

Grupos clave de configuración:

- `approved_sources`
- `sources`
- `collector.lookback_minutes`
- `collector.per_source_limit`
- `staleness.headline_stale_after_minutes`
- `validity.*`
- `relevance.minimum_score`
- `symbol_aliases`
- `asset_class_by_symbol`
- `macro_theme_keywords`
- `macro_themes_by_symbol`
- `calendar.events`

## Manejo de Incidentes

Usa la respuesta conservadora a continuación:

- fuente no disponible: continúa con las fuentes aprobadas restantes y audita el recuento de fuentes reducido
- elemento de titular malformado: omite el registro y audita el fallo de análisis
- contexto solo obsoleto: devuelve `REVIEW`
- símbolo desconocido: predeterminado a `ALLOW` de baja confianza o `REVIEW` según la superficie de política configurada
- conjunto de alta relevancia conflictivo: devuelve `REVIEW`
- fallo de análisis del calendario: bloquea el arranque mediante validación de configuración en lugar de ejecutar con temporización de eventos ambigua

## Rastro de Auditoría

Cada evaluación se escribe en:

- `logs/<mode>/news_gate_audit.jsonl`

Los resúmenes diarios se escriben en:

- `logs/<mode>/daily_summaries/news-audit-summary-YYYY-MM-DD.json`
- `logs/<mode>/daily_summaries/news-audit-summary-YYYY-MM-DD.txt`

Los registros incluyen:

- decisión de puerta
- nivel de impacto
- razones
- recuentos de fuentes
- metadatos de frescura y conflicto
- contexto de correlación cuando está disponible

## Notas de Seguridad

- La puerta de noticias nunca amplía los límites de riesgo.
- La interpretación direccional está acotada y no se ejecuta.
- El contexto vacío o malformado no otorga autoridad de trading adicional.
- La capa de ejecución aún realiza comprobaciones independientes de marca de tiempo, salud y duplicados.
