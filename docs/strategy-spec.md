# Especificación de Estrategia

## Propósito

La capa de estrategia convierte instantáneas de características en señales direccionales deterministas. No dimensiona posiciones, no establece límites de portafolio ni coloca operaciones.

## Contrato de Estrategia

Cada estrategia devuelve:

- `LONG`
- `SHORT`
- `FLAT`

Cada decisión también incluye:

- códigos de justificación
- `confidence_info` solo para registro

La salida de la estrategia se convierte en el contrato de señal existente antes de llegar al motor de riesgo.

## Reglas de Diseño Compartidas

- sin sesgo de anticipación
- misma lógica central en modos live, paper y backtest
- requisitos de características explícitos
- salida determinista de la misma instantánea de entrada
- devuelve `FLAT` cuando las características requeridas faltan o no son válidas

## Entradas de Características

Las estrategias de línea base usan el pipeline de características compartido. Las entradas comunes incluyen:

- `fast_ema`
- `slow_ema`
- `rsi`
- `atr`
- `atr_pct`
- `rolling_volatility`
- `breakout_range`
- `breakout_position`
- `spread_points`
- `spread_zscore`
- etiquetas de sesión
- características de estructura de vela
- características de momentum de horizonte corto

## Flujo de Estrategia

1. Construye un `FeatureSnapshot` a partir de barras normalizadas.
2. Valida la frescura de la instantánea y las características requeridas.
3. Aplica el bloqueo local de estrategia como reglas de sesión o spread.
4. Evalúa la lógica direccional determinista.
5. Emite una decisión de estrategia acotada.
6. Convierte la decisión al contrato de señal compartido para el motor de riesgo.

## Estrategias Implementadas

### `deterministic_momentum`

Esta es la estrategia inicial predeterminada actual del repositorio. Es intencionalmente simple y es principalmente útil para pruebas de humo, modo demo e integración de cableado.

Responsabilidades:

- proporcionar una ruta de señal de línea base estable
- mantener el comportamiento de integración predecible
- evitar la dependencia del contexto externo o la lógica de patrones complejos

### `ema_rsi_trend`

Fuente:

- `src/strategies/ema_rsi_trend.py`

Reglas:

- sesgo largo cuando la EMA rápida está por encima de la EMA lenta
- sesgo corto cuando la EMA rápida está por debajo de la EMA lenta
- el RSI debe confirmar la dirección
- el filtro ATR evita mercados muertos
- el spread debe permanecer por debajo del máximo configurado
- la etiqueta de sesión debe estar en el conjunto permitido

Códigos de justificación típicos:

- `EMA_BULLISH`
- `EMA_BEARISH`
- `RSI_LONG_CONFIRMED`
- `RSI_SHORT_CONFIRMED`
- `ATR_OK`
- `SPREAD_OK`
- `SESSION_BLOCKED`

Compensaciones:

- simple e interpretable
- menos adaptable que la lógica específica de régimen
- devuelve intencionalmente `FLAT` en condiciones ambiguas

### `breakout_volatility`

Fuente:

- `src/strategies/breakout_volatility.py`

Reglas:

- detecta consolidación reciente usando el rango de ruptura relativo al ATR
- requiere ubicación de ruptura cerca del borde del rango
- requiere confirmación de volatilidad continua
- rechaza condiciones anormales de spread
- requiere condiciones de sesión permitidas
- requiere estructura de cuerpo de vela de apoyo y características de momentum de horizonte corto

Códigos de justificación típicos:

- `CONSOLIDATION_READY`
- `BREAKOUT_LONG_CONFIRMED`
- `BREAKOUT_SHORT_CONFIRMED`
- `VOLATILITY_CONFIRMED`
- `SPREAD_ABNORMAL`
- `NO_CONSOLIDATION`

Compensaciones:

- útil para la detección de cambio de régimen
- más sensible a la calidad de la barra y las anomalías de spread
- bloquea intencionalmente condiciones ya expandidas o ruidosas

### `ensemble`

Fuente:

- `src/strategies/ensemble.py`

Comportamiento:

- combina estrategias hijo de forma determinista
- admite modo de consenso y votación ponderada
- devuelve `FLAT` en conflicto
- preserva los códigos de justificación hijo con prefijos de estrategia

Códigos de justificación típicos:

- `ALL_STRATEGIES_FLAT`
- `ENSEMBLE_CONFLICT`
- `CONSENSUS_NOT_REACHED`
- `ENSEMBLE_LONG`
- `ENSEMBLE_SHORT`

Compensaciones:

- útil para reducir falsos positivos cuando los hijos no están de acuerdo
- más conservador que cualquier estrategia hijo individual

## Resumen de Configuración

La selección de estrategia se configura en `config/base.yaml`:

```yaml
strategy:
  name: ema_rsi_trend
  fast_period: 8
  slow_period: 21
  min_signal_strength: 0.0
  allow_short: true
  params:
    rsi_long_min: 55
    rsi_short_max: 45
    min_atr_pct: 0.00015
    max_spread_points: 22
    allowed_sessions: [LONDON, NEW_YORK]
```

Para el ensemble:

```yaml
strategy:
  name: ensemble
  fast_period: 8
  slow_period: 21
  params:
    mode: consensus
    ema_rsi_trend:
      rsi_long_min: 55
    breakout_volatility:
      max_consolidation_atr_ratio: 3.0
```

## Modos Operativos

| Modo | Comportamiento de Estrategia |
| --- | --- |
| `demo` | Validación de humo determinista usando datos sintéticos |
| `paper` | Misma lógica de estrategia que live sin ejecución de broker |
| `backtest` | Misma lógica de estrategia en reproducción histórica |
| `live` | Misma lógica de estrategia en características derivadas del estado MT5 |

## Expectativas de Prueba

Las pruebas de estrategia deben confirmar:

- salida determinista para instantáneas idénticas
- manejo correcto de características faltantes
- sin dependencia de datos futuros
- bloqueo correcto de spread y sesión
- emisión de código de justificación esperado

Consulta:

- `tests/test_strategy.py`
- `tests/test_strategies_baselines.py`
- `tests/test_features.py`

## No-Objetivos

- sin aprendizaje automático en la ruta de línea base
- sin control directo de riesgo en estrategias
- sin afirmaciones de optimización de ganancias
- sin búsqueda de fuerza bruta de parámetros dentro de la lógica live
