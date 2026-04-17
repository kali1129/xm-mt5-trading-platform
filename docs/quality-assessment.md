# Evaluación de Calidad

## Propósito

Esta tarjeta de puntuación evalúa la calidad de DEMO supervisada para el bot XM MT5 sin hacer ninguna afirmación de rentabilidad.

Mide:

- calidad del control de Telegram
- estabilidad del runtime
- calidad de seguridad y bloqueo
- calidad de análisis y respaldo
- calidad de la ruta de ejecución
- visibilidad del operador
- comportamiento de trading supervisado en DEMO

No mide:

- rentabilidad
- expectativa
- ventaja de la estrategia

## Comandos

PowerShell:

```powershell
.\scripts\run_quality_assessment.ps1 -Mode live
```

Python:

```powershell
.\.venv\Scripts\python.exe .\scripts\run_quality_assessment.py --mode live
```

Salida JSON:

```powershell
.\.venv\Scripts\python.exe .\scripts\run_quality_assessment.py --mode live --json
```

## Salidas

La evaluación imprime:

- puntuación de categoría de `0.0` a `10.0`
- fortalezas
- debilidades
- bloqueadores
- próximas acciones recomendadas
- calificación general
- preparación para operación desatendida

También escribe artefactos en:

- `logs/<mode>/quality_assessments/quality_assessment_<timestamp>.json`
- `logs/<mode>/quality_assessments/quality_assessment_<timestamp>.txt`

## Calificaciones

Calificación general:

- `NOT READY`
- `SUPERVISED DEMO READY`
- `DEMO STRONG`

Preparación para operación desatendida separada:

- `NOT READY FOR UNATTENDED`
- `SUPERVISED DEMO READY`

## Fuentes de evidencia

La tarjeta de puntuación reutiliza evidencia del repositorio en vivo en lugar de impresiones subjetivas:

- `run_self_check.py`
- `validate_demo_operation.py`
- vistas normalizadas del centro de control
- configuración del menú de Telegram
- estado de inicio automático del Programador de Tareas
- estado del proceso de runtime en vivo
- últimos artefactos de puente/runtime

## Interpretación

- Una puntuación alta significa que el bot está bien controlado operacionalmente para uso en DEMO supervisado.
- Una puntuación alta no implica trading rentable.
- Una postura de riesgo reducido todavía puede obtener buena puntuación si es coherente, consciente del símbolo y no bloquea falsamente de forma rígida.
