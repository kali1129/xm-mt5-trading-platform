# Operations Guide

## Modes

- `demo`: deterministic synthetic data and paper execution
- `paper`: paper execution with the same decision pipeline
- `backtest`: historical replay
- `live`: real execution via MT5

## Standard run order

1. Bootstrap the environment.
2. Initialize the SQLite database.
3. Run demo mode.
4. Run paper mode.
5. Review audit output and logs.
6. Only then consider live mode.

## Audit trail

Every cycle records:

- market bar metadata
- feature snapshot
- strategy signal
- news gate state
- risk decision
- execution report

## Local Control and Codex

- Codex adapters create maintenance summaries and bounded operator prompts.
- The local command center and Telegram control panel expose bounded operator commands.
- Neither integration has authority to place trades.

## Incident handling

If any of the following occur, stop new entries and investigate:

- stale data
- stale news context
- SQLite write failures
- MT5 connection failures
- repeated execution rejections
