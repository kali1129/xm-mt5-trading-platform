# MT5/XM Trading Bot Architecture

## Scope

This repository implements a Windows-first trading system for XM through MetaTrader 5. The design is intentionally conservative:

- deterministic signal generation
- bounded pre-trade context review
- hard risk controls
- MT5 and MQL5 as the execution authority
- append-only audit records for all material decisions

This project is for engineering and validation purposes. It is not financial advice.

## System Overview

```mermaid
flowchart LR
    A["MT5 Terminal + XM"] --> B["XMBridgeEA.mq5"]
    B --> C["JSON State Files"]
    C --> D["Market Data + Quality Checks"]
    D --> E["Feature Pipeline"]
    E --> F["Deterministic Strategies"]
    F --> G["Session Filter"]
    G --> H["News / Context Gate"]
    H --> I["Risk Engine"]
    I --> J["Execution Router"]
    J --> K["MT5 Execution Bridge"]
    K --> B
    B --> L["Execution Result Files"]
    L --> M["Reconciliation"]
    M --> N["Monitoring + Audit"]

    O["Codex"] --> H
    O --> N
    P["Local Command Center"] --> N
    P --> Q["Operational Commands"]
    R["LLM Failover"] --> H
    R --> N

    O -. "No trade placement" .-> J
    P -. "No risk bypass" .-> J
```

## Primary Runtime Flow

1. Load `config/base.yaml`, then apply the mode override file such as `config/live.yaml` or `config/paper.yaml`.
2. Load `.env` values and validate linked policy files such as `config/news.yaml` and `config/failover.yaml`.
3. Run startup self-checks before the main loop begins.
4. In live mode, the MQL5 EA publishes market, account, and terminal state to the bridge output directory.
5. The Python coordinator runs as a persistent polling service, consumes only fresh bridge state messages, and advances a persisted per-symbol and per-timeframe bar watermark so repeated snapshots do not re-trigger the same bar after restart.
6. The Python engine normalizes state, computes features, evaluates strategy signals, and applies session, news, and bounded live-context gates.
7. The risk engine decides `ALLOW`, `BLOCK`, or `REDUCE_RISK` and calculates size plus protective levels.
8. The execution router validates the approved decision, checks state freshness and terminal health, and sends a bounded order intent to the bridge while preserving the same `decision_id` end to end.
9. The EA validates the decision again against terminal and contract rules, submits the order if allowed, and writes an execution result.
10. Reconciliation, monitoring, and audit modules record the full path for later review.

## Module Responsibilities

| Module | Responsibility | Notes |
| --- | --- | --- |
| `src/common` | Shared enums, IDs, models, timeframes, and clocks | Common contracts used across live, paper, and backtest |
| `src/settings` | YAML and environment loading, validation, startup self-checks | Blocks unsafe startup early |
| `src/logger` | Application log configuration | Human-readable operator logs |
| `src/brokers` | Broker adapters and MT5 bridge connector | Live path is bridge-based, contract-size aware, and conservative |
| `src/market_data` | Bar and tick retrieval, quality checks, caching | Pure infrastructure layer |
| `src/features` | Deterministic indicators and feature assembly | No look-ahead by design |
| `src/strategies` | Signal generation only | No risk sizing or execution authority |
| `src/filters` | Session and spread gating inputs | First-layer trade hygiene |
| `src/news` | Headline collection, event windows, relevance ranking, bounded gate decision | Pre-trade filter only |
| `src/decision` | Coordinator, contracts, pre-trade orchestration | Wires the system together |
| `src/risk` | Hard risk rules, sizing, stops, drawdown and kill-switch enforcement | Final approval before execution |
| `src/execution` | Contract validation, order routing, SL/TP validation, trailing logic, reconciliation | No execution without approved risk decision |
| `src/paper` | Paper-trading simulator and broker-compatible interface | Mirrors live decision flow |
| `src/backtest` | Historical replay, slippage, metrics, reports, walk-forward evaluation | Reuses live strategy and risk logic where possible |
| `src/monitoring` | Health checks, alerts, dashboards, audit logging, news audit summaries | Read-only operational visibility |
| `src/integrations` | Bounded Codex and failover adapters | Outside execution authority; live context degradation is enforced through policy-backed failover |
| `src/control` | Local command-center models, policy, routing, and control-plane probing | Local operator interface only; no trade-placement authority |
| `src/persistence` | SQLite persistence helpers | Primary local store for audit and reconciliation |
| `mql5/Experts` | MT5 EA source | Collects state and executes bounded decisions |
| `mql5/Include` | Shared MQL5 bridge types and helpers | Contract support code |
| `mql5/Files` | Local bridge directories | File-based IPC between MT5 and Python |

## Decision Hierarchy

The system resolves trade intent in this order:

1. Startup validation and self-checks must pass.
2. Runtime health must be acceptable: directories, persistence, failover policy, and in live mode terminal availability.
3. Market data must be fresh enough to build a valid feature snapshot.
4. Strategy logic produces a deterministic directional signal or a flat state.
5. Session filters and the news/context gate constrain when new entries are allowed.
6. The risk engine enforces kill switch, exposure, drawdown, cooldown, spread, stop, and sizing rules.
7. The execution router validates timestamp, duplicate protection, quote freshness, terminal health, and SL/TP geometry.
8. The EA performs a final MT5-side validation before broker submission.
9. Reconciliation confirms or flags drift between internal expectations and broker-visible state.

Any failed step defaults to a safer state. The system blocks or reduces new entries rather than inferring intent.

## Operational Modes

| Mode | Market Data Source | Execution Path | Typical Use |
| --- | --- | --- | --- |
| `demo` | Synthetic deterministic feed | Paper-style simulation | Safe bootstrap and CI smoke runs |
| `paper` | Live or replayed data | Paper simulator only | Validate operational behavior without broker orders |
| `backtest` | Historical replay | Backtest engine only | Strategy and risk evaluation over prior data |
| `live` | MT5 EA state snapshots in a persistent service loop | MT5 EA executes bounded decisions | Controlled live operation with state-message dedupe and persisted bar watermarks |

## Audit Trail

The audit design is layered:

- SQLite stores durable reconciliation and decision-flow records.
- JSONL logs provide append-only operational traces for signals, risk decisions, execution attempts, outcomes, failover events, and configuration loads.
- File bridge messages are immutable artifacts and are not edited in place.

Key identifiers:

- `trace_id`: one decision-flow correlation ID through strategy, risk, and execution
- `decision_id`: approved execution decision identity
- `message_id`: bridge message identity for state, decision, and execution payloads
- `correlation_id`: integration and incident tracking across systems

Primary artifacts:

- `data/xm_bot.sqlite3`
- `logs/<mode>/audit_events.jsonl`
- `logs/<mode>/news_gate_audit.jsonl`
- `logs/<mode>/alerts.jsonl`
- `logs/<mode>/daily_summaries/`

## Configuration Overview

Configuration is split by responsibility:

- `config/base.yaml`: shared defaults
- `config/demo.yaml`, `config/paper.yaml`, `config/backtest.yaml`, `config/live.yaml`: mode-specific overrides
- `config/news.yaml`: news collection, relevance, staleness, and event windows
- `config/failover.yaml`: Codex failover and backoff policy
- `.env`: local secrets and environment-specific values

Main configuration sections:

- `app`
- `broker`
- `strategy`
- `filters`
- `risk`
- `news`
- `execution`
- `monitoring`
- `integrations`

## Failure Handling Summary

| Condition | Expected Behavior |
| --- | --- |
| Missing or invalid config | Startup fails before loop entry |
| Stale market state | No new execution |
| Invalid feature snapshot | Strategy returns flat or risk blocks |
| News conflict or event window | Gate returns `REVIEW`, `REDUCE_RISK`, or `BLOCK` |
| Daily loss or drawdown breach | Risk engine blocks |
| Duplicate `decision_id` | Execution router rejects |
| MT5 terminal disconnected | Live execution rejects and alerts |
| LLM unavailable or rate-limited | Configured failover mode applies |
| Reconciliation drift | Alert, audit, and operator review required |

## Related Documents

- [Strategy Specification](strategy-spec.md)
- [Risk Policy](risk-policy.md)
- [Execution Rules](execution-rules.md)
- [News Gate](news-gate.md)
- [Codex Integration](codex-integration.md)
- [Local Command Center](local-command-center.md)
- [Failover Policy](failover-policy.md)
- [Deployment](deployment.md)
- [Runbook](runbook.md)
