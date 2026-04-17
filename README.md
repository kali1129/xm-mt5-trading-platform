# XM MT5 Trading Platform

An automated trading bot for MetaTrader 5 (MT5) with AI-powered market analysis, dynamic conviction sizing, setup memory, and Telegram-based remote control.

## Features

- **Multi-symbol live trading** — BTCUSD, EURUSD, XAUUSD and more via MT5 bridge
- **AI-powered analysis** — Codex agent consensus with news context, regime detection, and spread filtering
- **Dynamic conviction sizing** — Position sizes scaled by signal strength, setup history, and spread ratio
- **Setup memory** — Per-symbol/setup win-rate tracking with consecutive-loss gating
- **Daily P&L limits** — Automated profit targets and loss limits with kill-switch
- **Telegram control center** — Remote commands: status, enable/disable trading, set limits, view rankings
- **Opportunity ranker** — Multi-symbol scoring with execution feasibility, session quality, trend/volatility
- **Backtest engine** — Walk-forward validation with realistic slippage/spread simulation
- **Pre-trade gate** — News-aware entry filtering with LLM failover
- **Trailing stop manager** — Adaptive stop-loss advancement

## Requirements

- Python 3.11+
- MetaTrader 5 terminal (Windows)
- XM broker account (demo or live)
- Telegram bot token (for notifications and remote control)

## Quick Start

```bash
# 1. Clone and install
git clone https://github.com/andersondlora/xm-mt5-trading-platform.git
cd xm-mt5-trading-platform
pip install -r requirements.txt

# 2. Configure environment
cp .env.example .env
# Edit .env with your credentials

# 3. Run in demo mode (safe — no real trades executed)
python -m src.main --config config/demo.yaml

# 4. Run tests
pytest tests/
```

## Configuration

Copy `.env.example` to `.env` and fill in your values:

```env
# MT5 broker (use demo credentials to start)
XM_MT5_LOGIN=<your-demo-login>
XM_MT5_PASSWORD=<your-demo-password>
XM_MT5_SERVER=<your-broker-server>
XM_MT5_PATH=C:\Program Files\MetaTrader 5\terminal64.exe

# Telegram (create a bot via @BotFather)
TELEGRAM_BOT_TOKEN=<your-bot-token>
TELEGRAM_CHAT_ID=<your-chat-id>

# Mode: demo | live | paper
BOT_ENV=demo
```

See `config/base.yaml` for all tunable strategy, risk, and execution parameters.

## Project Structure

```
src/
├── analysis/       # Market analysis, opportunity ranking, agent consensus
├── brokers/        # MT5 broker integration and bridge
├── common/         # Shared models, enums, clock utilities
├── control/        # Local command routing and policy enforcement
├── decision/       # Trading coordinator, pre-trade gate, trailing stops
├── integrations/   # Codex AI agents, Telegram notifier, OpenClaw
├── monitoring/     # Audit logging, performance tracking, health checks
├── risk/           # Risk engine, conviction sizing, setup memory
├── settings/       # Configuration loading and validation
└── strategies/     # Signal generators and strategy logic

config/             # YAML configuration files (base, live, demo, paper, backtest)
tests/              # Unit test suite (399 tests, 0 failures)
docs/               # Architecture and integration documentation
mql5/               # MQL5 Expert Advisor bridge script for MT5
```

## Architecture Overview

```
MT5 Terminal ──── MQL5 Bridge ──── Python Coordinator
                                        │
                  ┌─────────────────────┼──────────────────────┐
                  │                     │                       │
           Signal Generator      Risk Engine            News Gate
           (EMA/RSI/MACD)    (conviction sizing,    (LLM context,
                              setup memory,          regime filter)
                              daily P&L limits)
                  │                     │
                  └─────────────────────┘
                                │
                         Execution Router
                                │
                      MT5 Order Management
                                │
                    Telegram Notifications
```

## Risk Warning

**This software is for educational and research purposes only.**
Trading financial instruments involves substantial risk of loss and is not suitable for all investors.
Always test thoroughly in demo mode before using real funds.
Past performance does not guarantee future results.

## Contributing

Pull requests welcome. Please run the test suite before submitting:

```bash
pytest tests/ -q
```

## License

MIT — see [LICENSE](LICENSE)
