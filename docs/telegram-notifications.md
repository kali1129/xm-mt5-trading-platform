# Telegram Notifications

## Purpose

This project can emit live operational updates to Telegram without changing execution authority.

Telegram notifications are informational only. They do not place trades, approve trades, or bypass risk controls.

## Events sent

- approved trade execution attempts and fills
- execution rejections or broker-side failures
- blocked trades with reason codes
- closed-trade updates with net PnL and win-rate summary
- failover activation events
- periodic runtime heartbeat summaries

## Environment variables

Configure locally in `.env`:

```env
TELEGRAM_NOTIFICATIONS_ENABLED=true
TELEGRAM_BOT_TOKEN=<telegram-bot-token>
TELEGRAM_CHAT_ID=<telegram-chat-id>
```

## Notes

- Keep the bot token only in local `.env`.
- Do not commit bot tokens or chat IDs.
- If a token was pasted into chat or another unsafe location, revoke and rotate it before use.
- The startup self-check warns when Telegram notifications are enabled but not fully configured.

## Message content

Execution messages include:

- symbol and timeframe
- UTC timestamp
- session label
- execution status
- entry, stop loss, and take profit
- applied risk, lots, and units
- strategy rationale and risk reason codes
- gate state and reconciliation result when available
- decision ID

Closed-trade messages include:

- symbol and timeframe
- close timestamp
- outcome label
- close price
- net PnL
- close reason
- cumulative closed-trade count
- wins and win rate
- realized PnL

Heartbeat summaries include:

- runtime mode
- active symbol and timeframe
- latest close and spread
- gate and execution status
- cumulative closed trades
- wins and win rate
- realized PnL
- blocked-trade and failover counters
