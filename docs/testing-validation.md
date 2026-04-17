# Pruebas y Validación

Este repositorio usa validación por capas para que las ejecuciones en modo demo, paper, backtest y live fallen de forma ruidosa cuando la configuración o los requisitos previos operativos no son seguros.

## Capas de validación

- Validación de `config`:
  valida la configuración cargada, el `news.yaml` vinculado y el `failover.yaml`
- Autoverificación de arranque:
  valida la configuración, crea los directorios de runtime necesarios, comprueba el acceso de escritura de SQLite y verifica la preparación de la cola de failover
- Pruebas unitarias e de integración:
  cubren características, estrategias, riesgo, ejecución, puerta de noticias, análisis de respuestas de Codex, comportamiento de failover, monitoreo, paper trading, backtesting e integración del flujo de decisiones
- Lint y tipado:
  `ruff` y `mypy` están configurados en [pyproject.toml](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/pyproject.toml)
- Marcador de posición de CI:
  flujo de trabajo centrado en Windows en [ci.yml](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/.github/workflows/ci.yml)

## Comandos

```powershell
.\scripts\run_self_check.ps1 --mode demo
.\scripts\run_checks.ps1
.\scripts\run_checks.ps1 --include-lint --include-types
python -m pytest -q
python -m ruff check .
python -m mypy src tests
```

## Comportamiento de la autoverificación de arranque

La autoverificación está disponible directamente a través de [run_self_check.py](C:/Users/<username>/bugbounty/xm-mt5-trading-platform/scripts/run_self_check.py) y también es aplicada por los puntos de entrada principales del runtime antes de la ejecución.

Valida:

- configuración del bucle de runtime y suposiciones del broker específicas del modo
- límites de parámetros de estrategia y riesgo
- seguridad del directorio del puente
- capacidad de escritura del almacén de auditoría SQLite
- capacidad de análisis de `news.yaml`
- capacidad de análisis de `failover.yaml` y preparación del directorio de cola
- sondeo del terminal MT5 en modo live

Si se produce algún hallazgo de nivel de error, el arranque sale de forma conservadora antes de que comience el bucle de trading.

## Enfoque de cobertura de pruebas

Las pruebas específicas ahora incluyen:

- esquema de características y comportamiento sin anticipación
- decisiones de estrategia deterministas
- invariantes de riesgo y comportamiento de riesgo reducido
- validación del esquema de ejecución, protección de decisiones duplicadas y rechazo de estado obsoleto
- salidas acotadas de la puerta de noticias
- respaldo ante respuestas malformadas de Codex
- cola de failover y modos degradados sin nuevas operaciones
- integración del flujo de decisiones en modo demo
- sanidad de backtest y comportamiento de reinicio de estado

## Diagnósticos operativos

Las comprobaciones de validación y runtime escriben datos de auditoría en los directorios de registro específicos del modo:

- `logs/<mode>/audit_events.jsonl`
- `logs/<mode>/daily_summaries/`
- `logs/<mode>/dashboards/`

Los registros JSONL finales malformados se omiten durante la generación de resúmenes para que una escritura interrumpida no rompa las ejecuciones demo o paper posteriores.
