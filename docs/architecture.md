# Arquitectura del Bot de Trading MT5/XM

## Alcance

Este repositorio implementa un sistema de trading con Windows como plataforma principal para XM a través de MetaTrader 5. El diseño es intencionalmente conservador:

- generación de señales determinista
- revisión de contexto pre-trade acotada
- controles de riesgo rígidos
- MT5 y MQL5 como autoridad de ejecución
- registros de auditoría de solo adición para todas las decisiones importantes

Este proyecto es para fines de ingeniería y validación. No es asesoramiento financiero.

## Resumen del Sistema

```mermaid
flowchart LR
    A["MT5 Terminal + XM"] --> B["XMBridgeEA.mq5"]
    B --> C["JSON State Files"]
    C --> D["Market Data + Quality Checks"]
    D --> E["Feature Pipeline"]
    E --> F["Deterministic Strategies"]
    F --> G["Session Filter"]
    G --> H["News / Context Gate"]
    H --> I["Risk Engine"]
    I --> J["Execution Router"]
    J --> K["MT5 Execution Bridge"]
    K --> B
    B --> L["Execution Result Files"]
    L --> M["Reconciliation"]
    M --> N["Monitoring + Audit"]

    O["Codex"] --> H
    O --> N
    P["Local Command Center"] --> N
    P --> Q["Operational Commands"]
    R["LLM Failover"] --> H
    R --> N

    O -. "No trade placement" .-> J
    P -. "No risk bypass" .-> J
```

## Flujo de Runtime Principal

1. Carga `config/base.yaml`, luego aplica el archivo de anulación de modo como `config/live.yaml` o `config/paper.yaml`.
2. Carga los valores de `.env` y valida los archivos de política vinculados como `config/news.yaml` y `config/failover.yaml`.
3. Ejecuta autoverificaciones de arranque antes de que comience el bucle principal.
4. En modo live, el EA de MQL5 publica el estado del mercado, cuenta y terminal al directorio de salida del puente.
5. El coordinador de Python se ejecuta como un servicio de sondeo persistente, consume solo mensajes de estado del puente frescos y avanza una marca de agua de barra por símbolo y marco temporal persistida para que las instantáneas repetidas no vuelvan a activar la misma barra después del reinicio.
6. El motor de Python normaliza el estado, calcula características, evalúa señales de estrategia y aplica puertas de sesión, noticias y contexto live acotado.
7. El motor de riesgo decide `ALLOW`, `BLOCK` o `REDUCE_RISK` y calcula el tamaño más los niveles protectores.
8. El enrutador de ejecución valida la decisión aprobada, comprueba la frescura del estado y la salud del terminal, y envía una intención de orden acotada al puente mientras preserva el mismo `decision_id` de extremo a extremo.
9. El EA valida la decisión nuevamente contra las reglas del terminal y del contrato, envía la orden si está permitido y escribe un resultado de ejecución.
10. Los módulos de reconciliación, monitoreo y auditoría registran la ruta completa para revisión posterior.

## Responsabilidades de los Módulos

| Módulo | Responsabilidad | Notas |
| --- | --- | --- |
| `src/common` | Enums compartidos, IDs, modelos, marcos temporales y relojes | Contratos comunes usados en live, paper y backtest |
| `src/settings` | Carga y validación YAML y de entorno, autoverificaciones de arranque | Bloquea arranques inseguros de forma temprana |
| `src/logger` | Configuración del registro de aplicación | Registros de operador legibles por humanos |
| `src/brokers` | Adaptadores del broker y conector del puente MT5 | La ruta live está basada en puente, consciente del tamaño del contrato y conservadora |
| `src/market_data` | Recuperación de barras y ticks, comprobaciones de calidad, caché | Capa de infraestructura pura |
| `src/features` | Indicadores deterministas y ensamblaje de características | Sin anticipación por diseño |
| `src/strategies` | Solo generación de señales | Sin dimensionamiento de riesgo ni autoridad de ejecución |
| `src/filters` | Entradas de bloqueo de sesión y spread | Primera capa de higiene del trade |
| `src/news` | Recopilación de titulares, ventanas de eventos, clasificación de relevancia, decisión de puerta acotada | Solo filtro pre-trade |
| `src/decision` | Coordinador, contratos, orquestación pre-trade | Conecta el sistema |
| `src/risk` | Reglas de riesgo rígidas, dimensionamiento, paradas, aplicación de drawdown y kill-switch | Aprobación final antes de la ejecución |
| `src/execution` | Validación de contrato, enrutamiento de órdenes, validación SL/TP, lógica de seguimiento, reconciliación | Sin ejecución sin decisión de riesgo aprobada |
| `src/paper` | Simulador de paper-trading e interfaz compatible con broker | Refleja el flujo de decisiones live |
| `src/backtest` | Reproducción histórica, slippage, métricas, informes, evaluación walk-forward | Reutiliza la lógica de estrategia y riesgo live donde sea posible |
| `src/monitoring` | Comprobaciones de salud, alertas, dashboards, registro de auditoría, resúmenes de auditoría de noticias | Visibilidad operativa de solo lectura |
| `src/integrations` | Adaptadores acotados de Codex y failover | Fuera de la autoridad de ejecución; la degradación del contexto live se aplica a través de la política de failover respaldada |
| `src/control` | Modelos del centro de comandos local, política, enrutamiento y sondeo del plano de control | Solo interfaz del operador local; sin autoridad de colocación de operaciones |
| `src/persistence` | Ayudantes de persistencia SQLite | Almacén local principal para auditoría y reconciliación |
| `mql5/Experts` | Fuente del EA de MT5 | Recopila estado y ejecuta decisiones acotadas |
| `mql5/Include` | Tipos de puente MQL5 compartidos y ayudantes | Código de soporte del contrato |
| `mql5/Files` | Directorios del puente local | IPC basado en archivos entre MT5 y Python |

## Jerarquía de Decisiones

El sistema resuelve la intención de trade en este orden:

1. La validación de arranque y las autoverificaciones deben pasar.
2. La salud del runtime debe ser aceptable: directorios, persistencia, política de failover y en modo live la disponibilidad del terminal.
3. Los datos de mercado deben ser lo suficientemente frescos para construir una instantánea de características válida.
4. La lógica de estrategia produce una señal direccional determinista o un estado plano.
5. Los filtros de sesión y la puerta de noticias/contexto restringen cuándo se permiten nuevas entradas.
6. El motor de riesgo aplica las reglas de kill switch, exposición, drawdown, enfriamiento, spread, parada y dimensionamiento.
7. El enrutador de ejecución valida la marca de tiempo, protección de duplicados, frescura de cotizaciones, salud del terminal y geometría SL/TP.
8. El EA realiza una validación final del lado MT5 antes de la presentación al broker.
9. La reconciliación confirma o señala la deriva entre las expectativas internas y el estado visible del broker.

Cualquier paso fallido vuelve a un estado más seguro. El sistema bloquea o reduce nuevas entradas en lugar de inferir la intención.

## Modos Operativos

| Modo | Fuente de Datos de Mercado | Ruta de Ejecución | Uso Típico |
| --- | --- | --- | --- |
| `demo` | Feed sintético determinista | Simulación estilo paper | Arranque seguro y ejecuciones de humo de CI |
| `paper` | Datos en vivo o reproducidos | Solo simulador de paper | Validar el comportamiento operativo sin órdenes del broker |
| `backtest` | Reproducción histórica | Solo motor de backtest | Evaluación de estrategia y riesgo sobre datos anteriores |
| `live` | Instantáneas de estado del EA de MT5 en un bucle de servicio persistente | El EA de MT5 ejecuta decisiones acotadas | Operación live controlada con deduplicación de mensajes de estado y marcas de agua de barra persistidas |

## Rastro de Auditoría

El diseño de auditoría está en capas:

- SQLite almacena registros durables de reconciliación y flujo de decisiones.
- Los registros JSONL proporcionan trazas operativas de solo adición para señales, decisiones de riesgo, intentos de ejecución, resultados, eventos de failover y cargas de configuración.
- Los mensajes del puente de archivos son artefactos inmutables y no se editan en su lugar.

Identificadores clave:

- `trace_id`: un ID de correlación de flujo de decisiones a través de estrategia, riesgo y ejecución
- `decision_id`: identidad de decisión de ejecución aprobada
- `message_id`: identidad de mensaje del puente para payloads de estado, decisión y ejecución
- `correlation_id`: seguimiento de integración e incidentes entre sistemas

Artefactos principales:

- `data/xm_bot.sqlite3`
- `logs/<mode>/audit_events.jsonl`
- `logs/<mode>/news_gate_audit.jsonl`
- `logs/<mode>/alerts.jsonl`
- `logs/<mode>/daily_summaries/`

## Resumen de Configuración

La configuración está dividida por responsabilidad:

- `config/base.yaml`: valores predeterminados compartidos
- `config/demo.yaml`, `config/paper.yaml`, `config/backtest.yaml`, `config/live.yaml`: anulaciones específicas del modo
- `config/news.yaml`: recopilación de noticias, relevancia, obsolescencia y ventanas de eventos
- `config/failover.yaml`: política de failover de Codex y política de retroceso
- `.env`: secretos locales y valores específicos del entorno

Secciones de configuración principales:

- `app`
- `broker`
- `strategy`
- `filters`
- `risk`
- `news`
- `execution`
- `monitoring`
- `integrations`

## Resumen de Manejo de Fallos

| Condición | Comportamiento Esperado |
| --- | --- |
| Configuración faltante o inválida | El arranque falla antes de entrar al bucle |
| Estado de mercado obsoleto | Sin nueva ejecución |
| Instantánea de características inválida | La estrategia devuelve plano o el riesgo bloquea |
| Conflicto de noticias o ventana de evento | La puerta devuelve `REVIEW`, `REDUCE_RISK` o `BLOCK` |
| Brecha de pérdida diaria o drawdown | El motor de riesgo bloquea |
| `decision_id` duplicado | El enrutador de ejecución rechaza |
| Terminal MT5 desconectado | La ejecución live rechaza y alerta |
| LLM no disponible o con límite de tasa | Se aplica el modo de failover configurado |
| Deriva de reconciliación | Alerta, auditoría y revisión del operador requerida |

## Documentos Relacionados

- [Especificación de Estrategia](strategy-spec.md)
- [Política de Riesgo](risk-policy.md)
- [Reglas de Ejecución](execution-rules.md)
- [Puerta de Noticias](news-gate.md)
- [Integración de Codex](codex-integration.md)
- [Centro de Comandos Local](local-command-center.md)
- [Política de Failover](failover-policy.md)
- [Despliegue](deployment.md)
- [Runbook](runbook.md)
