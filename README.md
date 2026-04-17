# XM MT5 Trading Platform

Un bot de trading automatizado para MetaTrader 5 (MT5) con análisis de mercado impulsado por IA, dimensionamiento dinámico por convicción, memoria de configuraciones y control remoto basado en Telegram.

## Características

- **Trading en vivo con múltiples símbolos** — BTCUSD, EURUSD, XAUUSD y más mediante el puente MT5
- **Análisis impulsado por IA** — Consenso de agentes Codex con contexto de noticias, detección de régimen y filtrado de spread
- **Dimensionamiento dinámico por convicción** — Tamaños de posición escalados según la fuerza de la señal, historial de configuración y ratio de spread
- **Memoria de configuraciones** — Seguimiento de tasa de victorias por símbolo/configuración con bloqueo por pérdidas consecutivas
- **Límites diarios de P&L** — Objetivos de ganancia y límites de pérdida automatizados con kill-switch
- **Centro de control por Telegram** — Comandos remotos: estado, habilitar/deshabilitar trading, establecer límites, ver rankings
- **Rankeador de oportunidades** — Puntuación de múltiples símbolos con viabilidad de ejecución, calidad de sesión, tendencia/volatilidad
- **Motor de backtest** — Validación walk-forward con simulación realista de slippage/spread
- **Puerta de pre-trade** — Filtrado de entradas con conciencia de noticias y failover LLM
- **Gestor de trailing stop** — Avance adaptativo de stop-loss

## Requisitos

- Python 3.11+
- Terminal MetaTrader 5 (Windows)
- Cuenta de broker XM (demo o live)
- Token de bot de Telegram (para notificaciones y control remoto)

## Inicio Rápido

```bash
# 1. Clonar e instalar
git clone https://github.com/kali1129/xm-mt5-trading-platform.git
cd xm-mt5-trading-platform
pip install -r requirements.txt

# 2. Configurar el entorno
cp .env.example .env
# Editar .env con tus credenciales

# 3. Ejecutar en modo demo (seguro — no se ejecutan operaciones reales)
python -m src.main --config config/demo.yaml

# 4. Ejecutar pruebas
pytest tests/
```

## Configuración

Copia `.env.example` a `.env` y completa tus valores:

```env
# Broker MT5 (usa credenciales demo para comenzar)
XM_MT5_LOGIN=<your-demo-login>
XM_MT5_PASSWORD=<your-demo-password>
XM_MT5_SERVER=<your-broker-server>
XM_MT5_PATH=C:\Program Files\MetaTrader 5\terminal64.exe

# Telegram (crea un bot mediante @BotFather)
TELEGRAM_BOT_TOKEN=<your-bot-token>
TELEGRAM_CHAT_ID=<your-chat-id>

# Modo: demo | live | paper
BOT_ENV=demo
```

Consulta `config/base.yaml` para todos los parámetros de estrategia, riesgo y ejecución ajustables.

## Estructura del Proyecto

```
src/
├── analysis/       # Análisis de mercado, ranking de oportunidades, consenso de agentes
├── brokers/        # Integración de broker MT5 y puente
├── common/         # Modelos compartidos, enums, utilidades de reloj
├── control/        # Enrutamiento de comandos local y aplicación de políticas
├── decision/       # Coordinador de trading, puerta de pre-trade, trailing stops
├── integrations/   # Agentes IA Codex, notificador Telegram, OpenClaw
├── monitoring/     # Registro de auditoría, seguimiento de rendimiento, comprobaciones de salud
├── risk/           # Motor de riesgo, dimensionamiento por convicción, memoria de configuraciones
├── settings/       # Carga y validación de configuración
└── strategies/     # Generadores de señales y lógica de estrategia

config/             # Archivos de configuración YAML (base, live, demo, paper, backtest)
tests/              # Suite de pruebas unitarias (399 pruebas, 0 fallos)
docs/               # Documentación de arquitectura e integración
mql5/               # Script de puente Expert Advisor MQL5 para MT5
```

## Resumen de Arquitectura

```
Terminal MT5 ──── Puente MQL5 ──── Coordinador Python
                                        │
                  ┌─────────────────────┼──────────────────────┐
                  │                     │                       │
        Generador de Señales     Motor de Riesgo        Puerta de Noticias
           (EMA/RSI/MACD)    (dimensionamiento por    (contexto LLM,
                              convicción, memoria       filtro de régimen)
                              de setups, límites
                              diarios de P&L)
                  │                     │
                  └─────────────────────┘
                                │
                    Enrutador de Ejecución
                                │
                  Gestión de Órdenes MT5
                                │
                  Notificaciones Telegram
```

## Advertencia de Riesgo

**Este software es solo para fines educativos y de investigación.**
El trading de instrumentos financieros implica un riesgo sustancial de pérdida y no es adecuado para todos los inversores.
Prueba siempre exhaustivamente en modo demo antes de usar fondos reales.
El rendimiento pasado no garantiza resultados futuros.

## Contribuciones

Se aceptan pull requests. Por favor ejecuta la suite de pruebas antes de enviar:

```bash
pytest tests/ -q
```

## Licencia

MIT — ver [LICENSE](LICENSE)
