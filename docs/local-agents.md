# Agentes de Análisis Locales

## Propósito

Este repositorio incluye agentes de análisis acotados locales que se comportan como lanzadores cómodos de Windows sin crear múltiples inicios de sesión, cuentas o sesiones de autenticación de Codex.

Estos agentes:

- ejecutan solo perfiles de análisis locales
- intercambian salidas estructuradas localmente a través de archivos de estado y un bus de eventos de solo adición
- permanecen acotados a `ALLOW`, `BLOCK`, `REDUCE_RISK` o `REVIEW`
- no colocan operaciones directamente
- no eluden la puerta pre-trade, el motor de riesgo ni el servicio de ejecución

La ruta live-demo permanece sin cambios: MT5 más los controles de riesgo de Python siguen siendo la única autoridad de ejecución en el terminal DEMO.

## Carpeta de Lanzadores

Los lanzadores de Windows se almacenan en:

- [`.codex-agents`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents)

Lanzadores disponibles:

- [`Local Analysis Agent 01 - market_watch.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agent%2001%20-%20market_watch.cmd)
- [`Local Analysis Agent 02 - news_scan.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agent%2002%20-%20news_scan.cmd)
- [`Local Analysis Agent 03 - macro_window.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agent%2003%20-%20macro_window.cmd)
- [`Local Analysis Agent 04 - anomaly_check.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agent%2004%20-%20anomaly_check.cmd)
- [`Local Analysis Agent 05 - log_review.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agent%2005%20-%20log_review.cmd)
- [`Local Analysis Agent 06 - pretrade_context.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agent%2006%20-%20pretrade_context.cmd)
- [`Local Analysis Agent 07 - spread_watch.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agent%2007%20-%20spread_watch.cmd)
- [`Local Analysis Agent 08 - reconcile_watch.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agent%2008%20-%20reconcile_watch.cmd)
- [`Local Analysis Agent 09 - risk_review.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agent%2009%20-%20risk_review.cmd)
- [`Local Analysis Agent 10 - session_watch.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agent%2010%20-%20session_watch.cmd)
- [`Local Analysis Agents - start_all.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agents%20-%20start_all.cmd)
- [`Local Analysis Agents - stop_all.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agents%20-%20stop_all.cmd)
- [`Local Analysis Agents - status.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agents%20-%20status.cmd)

Todos los lanzadores son distintos de los nombres de lanzadores legacy de OpenClaw y no requieren ningún flujo adicional de inicio de sesión de Codex.

## Lo Que Hace Cada Lanzador

Cada lanzador:

- activa el venv del repositorio
- establece `PYTHONPATH` en el árbol `src` del repositorio
- usa la misma ruta de integración local única ya validada en este repositorio
- inicia un agente acotado en segundo plano mediante [agent_coordinator.py](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/src/analysis/agent_coordinator.py)
- escribe registros de stdout y stderr por agente

El modo predeterminado es `live`. Puedes anularlo configurando `XM_LOCAL_AGENT_MODE` antes del lanzamiento o pasando el modo como primer argumento al iniciar desde un shell.

Ejemplos:

```powershell
cd C:\Users\<your-username>\bugbounty\xm-mt5-trading-platform
.\.codex-agents\Local Analysis Agent 07 - spread_watch.cmd
.\.codex-agents\Local Analysis Agents - start_all.cmd
.\.codex-agents\Local Analysis Agents - status.cmd
.\.codex-agents\Local Analysis Agents - stop_all.cmd
```

## Salidas Estructuradas

Los agentes escriben solo salidas estructuradas. Las clases de resultado permitidas son:

- `ALLOW`
- `BLOCK`
- `REDUCE_RISK`
- `REVIEW`

Los agentes pueden ejecutarse de forma independiente o como una cadena coordinada. La puerta pre-trade todavía ejecuta la cadena acotada autoritativa dentro del runtime normal; los agentes locales son una superficie de observabilidad y pre-análisis interno, no una segunda autoridad de trading.

## Campos de Ventana de Tiempo

Cada perfil puede llevar guía de tiempo acotada:

- `min_holding_minutes`
- `max_holding_minutes`
- `preferred_holding_window_minutes`
- `time_based_exit_enabled`
- `session_end_exit_enabled`
- `volatility_exit_enabled`

Estos valores son solo contexto consultivo. El comportamiento final de mantenimiento y salida sigue sujeto a la puerta pre-trade, el motor de riesgo y el servicio de ejecución.

## Archivos de Runtime

El estado, los eventos y los registros se escriben localmente:

- instantáneas de estado: [`data/analysis_agents/state`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/data/analysis_agents/state)
- indicadores de parada: [`data/analysis_agents/control`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/data/analysis_agents/control)
- bus de eventos: [`agent_events.jsonl`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/data/analysis_agents/agent_events.jsonl)
- registro de auditoría: [`local_agents_audit.jsonl`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/logs/control_center/local_agents_audit.jsonl)
- registros de stdout/stderr por agente: [`logs/control_center/local_agents`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/logs/control_center/local_agents)

Las salidas obsoletas o faltantes se degradan de forma segura:

- los agentes obsoletos se marcan como `STALE`
- el estado faltante se trata como inactivo, no como aprobación implícita
- el runtime live no trata el estado faltante del agente local como permiso para operar

## Visibilidad del Operador

La visibilidad del agente se expone a través de:

- control local `/status`
- salida de estado de Telegram

Ambas superficies ahora muestran:

- última decisión de la cadena de análisis
- resumen de la ventana de tiempo cuando está disponible
- cuántos agentes locales están activos
- una vista previa corta de las puertas de los agentes activos

## Pasos Exactos del Operador

1. Mantén el terminal DEMO MT5 activo en la cuenta `309780622`.
2. Haz doble clic en un lanzador en [`.codex-agents`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents) para iniciar un único agente de análisis acotado, o ejecuta [`Local Analysis Agents - start_all.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agents%20-%20start_all.cmd) para iniciar el conjunto completo.
3. Consulta [`Local Analysis Agents - status.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agents%20-%20status.cmd) para ver qué agentes están activos.
4. Revisa la salida de control local o Telegram `/status` para el último resumen de análisis acotado.
5. Deténlos con [`Local Analysis Agents - stop_all.cmd`](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.codex-agents/Local%20Analysis%20Agents%20-%20stop_all.cmd) cuando hayas terminado.

## Ejecución de Cadena

Si quieres una ejecución de cadena coordinada puntual desde el shell:

```powershell
cd C:\Users\<your-username>\bugbounty\xm-mt5-trading-platform
.\.venv\Scripts\python.exe -m analysis.agent_coordinator --mode live --config-dir .\config --env-file .\.env run-chain --chain default
```

Esto produce un resultado de cadena estructurado y lo escribe en el bus de eventos local y el registro de auditoría.
