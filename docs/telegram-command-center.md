# Telegram Command Center

## Purpose

This panel exposes the bounded local command center through a persistent Telegram bottom keyboard plus inline confirmations for sensitive actions.

It is intended for supervised operation only.

It does not:

- place trades directly
- submit free-text buy or sell requests
- bypass the MT5 execution path
- bypass the Python risk engine

## Persistent Main Menu

The bot keeps a mobile-friendly bottom keyboard available like a commercial operator bot.

Main menu layout:

- `Operacion`
- `Estado y cuenta`
- `Riesgo y objetivos`
- `Mercado y activos`
- `Codex y sistema`
- `Menu principal`
- `Back`

Section submenus:

- `Operacion`
  - `Iniciar bot`
  - `Pausar`
  - `Reanudar`
  - `Detener`
  - `Modo actual`
  - `Modo PAPER`
  - `Modo DEMO`
  - `REAL`
  - `Habilitar hoy`
  - `Deshabilitar hoy`
  - `Back`
  - `Menu principal`
- `Estado y cuenta`
  - `Estado`
  - `Cuenta`
  - `Rendimiento`
  - `Ultimas operaciones`
  - `Back`
  - `Menu principal`
- `Riesgo y objetivos`
  - `Riesgo hoy`
  - `PnL hoy`
  - `Meta actual`
  - `Loss actual`
  - `Set meta USD`
  - `Set loss USD`
  - `Stop diario`
  - `Back`
  - `Menu principal`
- `Mercado y activos`
  - `Activos`
  - `Universo de mercados`
  - `Mercado elegido ahora`
  - `Ranking actual`
  - `Por que cambio`
  - `Estado contexto`
  - `Symbols hoy`
  - `Set symbols`
  - `Ventana recomendada`
  - `Ver detalle tecnico`
  - `Back`
  - `Menu principal`
- `Codex y sistema`
  - `Codex status`
  - `Tokens Codex`
  - `Codex ayuda`
  - `Estado autostart`
  - `Estado tareas`
  - `Ver detalle tecnico`
  - `Modo simple`
  - `Modo normal`
  - `Modo verbose`
  - `Back`
  - `Menu principal`

The main keyboard is restored automatically on:

- `/start`
- `/menu`
- `/help`
- `hola`, `hello`, `hi`
- action responses
- invalid input
- `cancel`
- `Back`

Main-menu buttons are globally reserved even while the bot is waiting for text input.
If the operator is inside `Set symbols`, `Set meta USD`, or `Set loss USD` and presses a menu button such as `Estado`, `Symbols hoy`, or `Cuenta`, the menu action takes precedence and the pending text capture is interrupted safely.

If the operator hides the keyboard manually, it can be restored with:

- `/menu`
- `/help`
- `Menu principal`

## Buttons and Actions

Read-only:

- `Estado`
- `Cuenta`
- `Rendimiento`
- `Riesgo hoy`
- `Activos`
- `Universo de mercados`
- `Mercado elegido ahora`
- `Ranking actual`
- `Por que cambio`
- `Estado contexto`
- `Ultimas operaciones`
- `PnL hoy`
- `Stop diario`
- `Meta actual`
- `Loss actual`
- `Symbols hoy`
- `Ventana recomendada`
- `Modo actual`
- `REAL`
- `Codex status`
- `Tokens Codex`
- `Codex ayuda`
- `Estado autostart`
- `Estado tareas`
- `Ver detalle tecnico`
- `Modo simple`
- `Modo normal`
- `Modo verbose`

Navigation:

- `Menu principal`
- `Back`

Sensitive with explicit confirmation:

- `Iniciar bot`
- `Pausar`
- `Reanudar`
- `Detener`
- `Set meta USD`
- `Set loss USD`
- `Set symbols`
- `Modo PAPER`
- `Modo DEMO`

Additional bounded controls remain available as slash commands or legacy inline actions:

- `/health`
- `/validate-demo`
- `/show-news-gate`
- `/show-recent-decisions`
- `/show-reconciliation`
- `/show-failover-state`
- `/show-watermarks`
- `/enable-trading-today`
- `/disable-trading-today`
- `/set-mode-real`
- `/export-audit`

## Safety model

- Telegram only acts as an operator interface.
- Every button press becomes a structured local command request.
- Navigation stays on the persistent reply keyboard; only sensitive confirmations use inline buttons.
- Every request carries:
  - `correlation_id`
  - `requested_by`
  - `source_channel=telegram-bot`
  - local control token
- Sensitive actions require a second confirmation tap before execution.
- Allowed operator access is restricted by `chat_id`.
- Daily PnL limit changes are USD-only, require confirmation, and persist across restarts.
- Trading for the current day can be enabled or disabled manually without weakening hard risk controls.
- Allowed symbols for the current day must stay inside the configured symbol allowlist.
- When the daily target or daily loss limit is hit, the runtime stops opening new trades for the current trading day.
- If `daily_stop_close_only_mode=true`, the bot may continue bounded management of already-open positions.
- The opportunity layer now scans only the configured allowed symbol universe and the current day allowlist.
- The AI chooses one bounded `primary_focus_symbol`, keeps a small secondary watchlist, and may rotate only when score advantage and cooldown rules allow it.
- `Mercado elegido ahora`, `Ranking actual`, `Por que cambio`, and `Estado contexto` expose symbol selection without bypassing the pretrade/news gate, risk engine, execution authority, or reconciliation checks.
- Runtime account mode selection is bounded to `PAPER`, `DEMO`, and `REAL`.
- `PAPER` and `DEMO` can be selected directly from Telegram with the normal confirmation flow.
- `REAL` is visible but locked by default, and Telegram alone cannot unlock it.
- `REAL` requires both:
  - the normal Telegram confirmation flow
  - a local manual unlock condition via the configured file or env gate
- Main-menu restoration is idempotent during normal operation: action responses reuse the same persistent keyboard instead of reposting a fragile panel.
- `Estado` always returns a compact status card instead of a generic command dump.
- `Back` and `Menu principal` cancel any pending text-entry flow and restore the last safe menu state.

## Environment

Configure locally in `.env`:

```env
TELEGRAM_CONTROL_ENABLED=true
TELEGRAM_BOT_TOKEN=<telegram-bot-token>
TELEGRAM_OPERATOR_CHAT_IDS=<comma-separated-chat-ids>
TELEGRAM_OPERATOR_NAME=telegram-operator
TELEGRAM_CONTROL_POLL_INTERVAL_SECONDS=3
LOCAL_CONTROL_TOKEN=<raw-local-control-token-for-local-gateways>
```

Notes:

- `LOCAL_CONTROL_TOKEN_SHA256` can be set explicitly.
- If only `LOCAL_CONTROL_TOKEN` is present, the command-center loader derives the SHA-256 hash locally.
- `TELEGRAM_CHAT_ID` is used as a fallback operator allowlist entry if `TELEGRAM_OPERATOR_CHAT_IDS` is not set.
- `TELEGRAM_PANEL_REFRESH_COOLDOWN_SECONDS` is optional. If unset, the panel refresh cooldown comes from `config/base.yaml`.
- `config/control-center.yaml` defines the runtime-mode defaults and the `REAL` unlock gates:
  - `local_control.runtime_modes.default_mode`
  - `local_control.real_mode_unlock.unlock_file`
  - `local_control.real_mode_unlock.unlock_env`

## Commands

Telegram command suggestions are refreshed with:

- `/start`
- `/menu`
- `/help`
- `/status`
- `/estado`
- `/cuenta`
- `/riesgo`
- `/activos`
- `/ultimas_operaciones`
- `/codex`
- `/mercado`
- `/ranking`
- `/contexto`
- `/detalle`
- `/debug`
- `/show_market_universe`
- `/show_market_focus`
- `/show_opportunity_ranking`
- `/show_market_rotation`
- `/show_context_state`
- `/show_current_mode`
- `/show_codex_status`
- `/show_codex_budget`
- `/show_codex_login_help`
- `/modo_simple`
- `/modo_normal`
- `/modo_verbose`

Telegram only accepts bot-command names with lowercase letters, digits, and underscores.
The runtime still accepts the older hyphenated aliases such as `/show-current-mode`, but command suggestions use underscore forms to avoid `setMyCommands` failures.

## Operator Messaging

Telegram now uses a two-layer operator messaging model.

Default operator view:

- `SIMPLE`
- short
- emoji-based
- plain Spanish
- focused on:
  - whether the bot traded or not
  - whether it won or lost
  - whether it is blocked or allowed
  - what the operator should do now

Available presentation modes:

- `Modo simple`
  - shortest operator-facing messages
- `Modo normal`
  - short operator-facing messages with one extra context line
- `Modo verbose`
  - technical cards and detailed notification output

The current operator chat defaults to `SIMPLE`.

Technical drill-down:

- button: `Ver detalle tecnico`
- commands: `/detalle` and `/debug`

`/detalle` and `/debug` show the last stored technical detail for the current chat, including:

- reason codes
- gate state
- contextual and operational blockers
- trace / correlation ids
- reconciliation status when available
- Codex auth / limit detail
- launcher paths when relevant

Default simplified cards:

- `Estado`
  - overall status emoji
  - mode
  - whether new entries are allowed
  - whether daily stop has triggered
  - main symbol
  - main limitation in plain Spanish
  - operator action now
- `Cuenta`
  - broker balance / equity / free margin
  - optional strategy capital
  - main symbol
  - open positions
  - floating PnL
  - whether new entries are allowed
  - main limitation
  - operator action now
- `Riesgo hoy`
  - realized PnL
  - target / loss
  - whether daily stop has triggered
  - whether new entries are allowed
  - main limitation
  - operator action now
- `Rendimiento`
  - closed trades
  - wins / losses
  - win rate
  - realized PnL
  - best trade
  - last closed trade
- `Activos`
  - allowed symbols today
  - monitored symbols
  - current chart
  - symbols with open positions
  - eligibility today
- `Universo de mercados`
  - configured allowed universe
  - symbols enabled today
  - active watchlist
- `Mercado elegido ahora`
  - primary focus symbol
  - top alternatives
  - one-line reason
  - what is currently limiting entry
- `Ranking actual`
  - ranked symbols
  - opportunity score
  - confidence band
  - current selection action
- `Por que cambio`
  - latest focus rotation
  - previous symbol
  - current symbol
  - why the bot changed its opinion
- `Estado contexto`
  - news/context quality
  - execution health
  - reconciliation health
  - whether the bot should allow, reduce risk, hold off, or review
- `Ultimas operaciones`
  - short recent-trade lines only
- `Codex status` / `Tokens Codex`
  - connected or not
  - limit ok or not
  - action needed or not
  - launcher path only when needed

Live notifications also default to simplified operator text in normal operation.
Technical notification detail remains available through the same drill-down path.

## Operator Dashboard

Read-only dashboard cards now available from Telegram and local control:

- `Cuenta`
  - broker balance
  - broker equity
  - broker free margin
  - optional strategy capital
  - current mode
  - active symbols
  - open positions count
  - trading enabled today
  - whether new entries are allowed now
  - whether close-only is active now
  - monitoring-only state
  - operational blocker
  - contextual blocker
- `Rendimiento`
  - trades closed today
  - wins
  - losses
  - win rate
  - realized PnL today
  - floating PnL if available
  - best trade today
  - worst trade today
  - last closed trade summary
- `Riesgo hoy`
  - daily target in USD
  - daily loss limit in USD
  - realized PnL today
  - daily stop policy enabled
  - daily stop state
  - daily stop triggered
  - target reached
  - loss limit reached
  - remaining distance to target
  - remaining distance to loss limit
  - whether new entries are allowed now
  - whether close-only is active now
- `Activos`
  - allowed symbols today
  - currently monitored symbol(s)
  - current chart symbol and timeframe
  - open-position symbols
  - current symbol eligibility
- `Ultimas operaciones`
  - latest five closed trades where available
  - timestamp
  - symbol
  - side
  - entry and exit when available
  - PnL
  - close reason
  - execution mode
- `Codex status` and `Tokens Codex`
  - auth status
  - auth mode
  - limit status
  - last error
  - model if known
  - token budget as `EXACT`, `ESTIMATED`, or `UNKNOWN`
  - last auth or limit transition
  - launcher names and absolute Windows paths

If Codex token budget is not exposed by the installed `codex login status` output, the bot shows `UNKNOWN` explicitly instead of inventing a number.

## Notification governor

Runtime Telegram output is now governed centrally so the bot behaves like an operator console, not a per-bar log stream.

Default mode: `NORMAL`

Modes:

- `QUIET`: only critical runtime changes plus trade open/close
- `NORMAL`: startup once, critical failover changes, trade open/close, blocker changes, periodic digest
- `VERBOSE`: same bounded path with fewer suppressions, still subject to dedupe and message caps

The governor dedupes by operational fingerprint and only sends again when:

- the effective blocker changes
- severity changes
- failover mode changes
- the configured cooldown expires

Cooldown classes are configured in `config/base.yaml`:

- `failover`
- `blocked_trade`
- `live_summary`
- `demo_summary`
- `paper_summary`
- `panel_refresh`
- `reconciliation`

Additional protections:

- a single shared runtime publisher lease, so only one coordinator/runtime can notify Telegram at a time by default
- `NORMAL` mode only emits periodic summaries from `live`; `demo` and `paper` summaries stay suppressed unless `VERBOSE` is enabled
- per-chat hourly message cap
- suppressed-event counters
- digest summaries instead of repeated identical alerts
- local analysis agents are coordinator-only for Telegram output
- the main keyboard is restored without extra panel reposts during normal command handling

Runtime governor state is written to:

- `logs/telegram_notification_state.json`

Shared runtime publisher lease is written to:

- `data/telegram_notification_publisher.json`

## Launch

Windows:

```powershell
cd C:\Users\<your-username>\bugbounty\xm-mt5-trading-platform
powershell -ExecutionPolicy Bypass -File .\scripts\run_telegram_control_bot.ps1
```

Python directly:

```powershell
cd C:\Users\<your-username>\bugbounty\xm-mt5-trading-platform
.\.venv\Scripts\python.exe .\scripts\run_telegram_control_bot.py --mode live
```

Force a one-time main-menu restore to the configured operator chat:

```powershell
cd C:\Users\<your-username>\bugbounty\xm-mt5-trading-platform
powershell -ExecutionPolicy Bypass -File .\scripts\run_telegram_control_bot.ps1 -Mode live -ForceMainMenu
```

## Recommended operator flow

1. Open Telegram and press `/start`.
2. Use the bot in a private chat. Reply keyboards are intended for private chats, not channels.
3. If the keyboard is hidden, use `/menu`, `/help`, or `Menu principal`.
4. If the runtime is not responding, run `powershell -ExecutionPolicy Bypass -File .\scripts\run_telegram_control_bot.ps1 -Mode live -ForceMainMenu` locally to push a fresh persistent keyboard to the configured operator chat.
5. Use `Estado` first. It already summarizes failover, blockers, Codex state, analysis chain, and daily controls.
6. Use `Cuenta`, `Rendimiento`, `Riesgo hoy`, `Activos`, and `Ultimas operaciones` for the operator dashboard cards.
7. Use `PnL hoy`, `Meta actual`, `Loss actual`, and `Stop diario` to confirm the trading-day stop thresholds before supervised trading.
8. Use `Symbols hoy` to confirm which configured symbols are eligible today.
9. Use `Modo actual` to verify which runtime mode is selected before starting the bot.
10. Use `Modo PAPER` or `Modo DEMO` to change the selected runtime mode, then confirm.
11. Use `REAL` to inspect the current lock state. Use `/set-mode-real` only after a local/manual unlock is present.
12. Use `Codex status`, `Tokens Codex`, and `Codex ayuda` to diagnose bounded Codex availability and recovery.
13. Use `Set meta USD`, `Set loss USD`, or `Set symbols` for bounded operator changes, then confirm the follow-up prompt.
14. If you change your mind while an input prompt is active, press any menu button, `Back`, or `Menu principal`; the menu action wins over the pending input.
15. Use `Iniciar bot` only after the MT5 bridge is active and the EA is emitting state.
16. Use `Pausar` or `Detener` instead of editing flags manually.
17. Use the extra slash commands only when you need deeper inspection beyond the main menu.

## Daily PnL Controls

Telegram exposes these operator-facing daily trading controls:

- `PnL hoy`: show realized PnL for the current trading day in USD
- `Meta actual`: show the active daily profit target in USD
- `Loss actual`: show the active daily loss limit in USD
- `Stop diario`: show whether new entries are stopped for the current trading day
- `Stop diario` also shows:
  - whether the stop policy is enabled
  - whether the stop is already triggered
  - whether close-only is configured after stop
  - whether close-only is active now
  - whether the runtime is in monitoring-only mode
- `Symbols hoy`: show which configured symbols remain eligible for the current trading day

Limit changes:

- `Set meta USD`: prompt for today's daily profit target in USD, then require explicit confirmation
- `Set loss USD`: prompt for today's daily loss limit in USD, then require explicit confirmation
- `Set symbols`: prompt for today's allowed symbols, then require explicit confirmation
- `Modo actual`: show `current_mode`, `requested_mode`, and whether `REAL` is locked
- `REAL`: show whether `REAL` is `REAL_LOCKED` or available for supervised activation
- `Modo PAPER`: select `PAPER` for the next supervised start, then require explicit confirmation
- `Modo DEMO`: select `DEMO` for the next supervised start, then require explicit confirmation
- `/set-mode-real`: request `REAL`, then require explicit confirmation and a local unlock gate

## State wording

The Telegram cards now use the same state vocabulary everywhere:

- `Politica stop diaria`: whether the daily stop rules are armed for the day
- `Estado stop diario`: `DISABLED`, `ARMED`, or `TRIGGERED`
- `Stop diario disparado`: whether a target or loss stop already fired today
- `Trading habilitado hoy`: operator policy toggle for the day
- `Nuevas entradas`: whether the runtime may open new positions right now
- `Close-only tras stop`: whether the runtime is configured to manage open positions after a daily stop
- `Close-only activo`: whether the runtime is currently restricted to bounded open-position management
- `Monitoreo seguro`: whether the runtime is observation-only because active blockers still prevent new entries

Rules:

- only positive USD amounts are accepted
- only configured symbols are accepted in `Set symbols`
- values persist across runtime restart in the local daily PnL state file
- target/loss changes are auditable local-control actions
- day-level trading enable/disable and symbol-list changes are auditable local-control actions
- the stop state resets automatically on the next trading day
- the next trading day also restores `daily_trading_enabled=true` and today's symbols back to the configured default list
- the daily profit target is a stop condition, not a return objective
- only one runtime mode is active at a time
- a running mode must be stopped before switching to a different mode
- if `REAL` is locked, Telegram shows:
  - `REAL_LOCKED`
  - the unlock reason
  - the current active mode
- the selected mode persists across runtime restart in the control-center state directory

## Audit outputs

- `logs/control_center/command_center_audit.jsonl`
- `logs/<mode>/audit_events.jsonl`
- `logs/<mode>/telegram_control_audit.jsonl`
- `logs/telegram_notification_state.json`
- `data/telegram_notification_publisher.json`

## Important limitation

The Telegram panel does not include a direct `close all positions` button.

That omission is intentional. Direct broker mutation outside the bounded execution path is not exposed through Telegram.
