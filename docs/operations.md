# Guía de Operaciones

## Modos

- `demo`: datos sintéticos deterministas y ejecución en paper
- `paper`: ejecución en paper con el mismo pipeline de decisiones
- `backtest`: reproducción histórica
- `live`: ejecución real mediante MT5

## Orden estándar de ejecución

1. Inicializa el entorno.
2. Inicializa la base de datos SQLite.
3. Ejecuta el modo demo.
4. Ejecuta el modo paper.
5. Revisa la salida de auditoría y los registros.
6. Solo entonces considera el modo live.

## Rastro de auditoría

Cada ciclo registra:

- metadatos de la barra de mercado
- instantánea de características
- señal de estrategia
- estado de la puerta de noticias
- decisión de riesgo
- informe de ejecución

## Control Local y Codex

- Los adaptadores de Codex crean resúmenes de mantenimiento y prompts de operador acotados.
- El centro de control local y el panel de control de Telegram exponen comandos de operador acotados.
- Ninguna integración tiene autoridad para colocar operaciones.

## Manejo de incidentes

Si ocurre cualquiera de los siguientes, detén nuevas entradas e investiga:

- datos obsoletos
- contexto de noticias obsoleto
- fallos de escritura en SQLite
- fallos de conexión MT5
- rechazos de ejecución repetidos
