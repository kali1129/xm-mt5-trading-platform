# Codex Integration

## Purpose

Codex is integrated as a bounded analysis service. It may review context, anomalies, logs, and incidents. It does not place trades, it does not modify hard risk limits, and it has no OpenClaw runtime dependency.

## Allowed Use Cases

- headline and context review
- anomaly explanation
- log summarization
- bounded incident classification
- patch suggestion workflows outside the live execution path

## Explicit Boundaries

- no direct order placement
- no direct modification of live risk configuration
- no widening of stops, leverage, or exposure limits
- no bypass of MT5 or MQL5 execution authority
- no control over execution retries

The deterministic risk engine and execution router remain authoritative.

## Components

| Module | Responsibility |
| --- | --- |
| `src/integrations/codex_prompt_builder.py` | Builds structured prompts with stable sections and explicit schemas |
| `src/integrations/codex_response_parser.py` | Parses and validates structured responses |
| `src/integrations/codex_guardrails.py` | Applies schema bounds, safe defaults, and allowed-value checks |
| `src/integrations/codex_adapter.py` | Coordinates prompt generation, transport invocation, logging, and fallback behavior |

## Live Context Contract

When Codex is used in a live-context decision path, the response must resolve to one of these values only:

- `ALLOW`
- `BLOCK`
- `REDUCE_RISK`
- `REVIEW`

Additional fields are bounded to the live context schema:

- `correlation_id`
- `impact_level`
- `reasons`
- `source_count`
- `valid_for_minutes`
- `summary`
- `confidence_info`

Unsupported keys or malformed values are rejected.

The response `correlation_id` must exactly match the request `correlation_id`.

## Prompt Structure

Prompts are deterministic and structured. The adapter includes:

1. role and task type
2. global safety rules
3. task-specific instructions
4. explicit JSON schema
5. serialized request context
6. a return-only-JSON requirement

Example structure:

```text
ROLE=CODEX_BOUNDED_ANALYST
PROMPT_VERSION=2026-04-05
TASK_TYPE=live_context_review
SCHEMA_NAME=codex_live_context_v2
CORRELATION_ID=<stable-id>
GLOBAL_RULES:
1. Advisory only.
2. Never place trades.
3. Never override hard risk limits.
4. Return JSON only.
TASK_RULES:
- Use only supplied context.
- If uncertain, prefer REVIEW.
- If request_summary.context_complete is false, return REVIEW with reason CONTEXT_INCOMPLETE.
- Echo the exact correlation_id in the response.
RESPONSE_SCHEMA_JSON:
{ ... }
REQUEST_SUMMARY_JSON:
{ ... }
REQUEST_CONTEXT_JSON:
{ ... }
RETURN_JSON_ONLY=true
```

## Example Request Payload

```json
{
  "symbol": "BTCUSD",
  "headlines": [
    {
      "headline_id": "rss-001",
      "title": "ETF flows remain mixed ahead of weekend trading",
      "published_at": "2026-04-05T12:00:00+00:00"
    }
  ],
  "anomaly_signals": [],
  "recent_log_lines": [
    "spread_monitor state=normal spread_points=18"
  ],
  "market_context": {
    "symbol": "BTCUSD",
    "timeframe": "M5",
    "timestamp": "2026-04-05T12:05:00+00:00",
    "close": 84250.1,
    "spread_points": 18,
    "pretrade_gate": {
      "state": "ALLOW",
      "reason": "NO_RELEVANT_HEADLINES",
      "reduce_factor": 1.0
    },
    "headline_count": 1,
    "open_positions": 0
  },
  "input_summary": {
    "symbol": "BTCUSD",
    "headline_count": 1,
    "anomaly_signal_count": 0,
    "log_line_count": 1,
    "market_context_keys": [
      "close",
      "headline_count",
      "open_positions",
      "pretrade_gate",
      "spread_points",
      "symbol",
      "timeframe",
      "timestamp"
    ],
    "missing_market_fields": [],
    "has_signal_inputs": true,
    "context_complete": true
  }
}
```

## Example Live Response

```json
{
  "correlation_id": "codex-live-20260405T120500000000Z-abc123",
  "decision_gate": "REDUCE_RISK",
  "impact_level": "medium",
  "reasons": [
    "FRESH_HEADLINES_MIXED",
    "WEEKEND_LIQUIDITY_UNCERTAIN"
  ],
  "source_count": 2,
  "valid_for_minutes": 5,
  "summary": "Context is mixed and thin; conservative risk reduction is warranted.",
  "confidence_info": {
    "score": 0.42,
    "source": "codex",
    "notes": [
      "Structured sources were mixed.",
      "No execution authority granted."
    ]
  }
}
```

## Response Validation And Safe Degradation

The adapter validates:

- allowed top-level keys
- required fields
- enum values
- numeric bounds
- string and list types

Failure behavior:

- malformed response -> conservative fallback
- correlation mismatch -> conservative fallback
- unsupported values -> conservative fallback
- timeout -> retry if configured, then conservative fallback
- unavailable transport -> bounded fallback with audit
- incomplete live context -> immediate `REVIEW` fallback without calling the transport

Default conservative behavior for live context is `REVIEW`.

## Operational Flow

```mermaid
flowchart LR
    A["Structured Request Context"] --> B["codex_prompt_builder.py"]
    B --> C["Codex Transport"]
    C --> D["codex_response_parser.py"]
    D --> E["codex_guardrails.py"]
    E --> F["Bounded Result"]
    F --> G["News Gate / Monitoring / Incident Review"]
    C --> H["Failover Layer"]
    E --> I["Audit Log"]
```

## Logging And Correlation

Every interaction is logged with:

- timestamp
- correlation ID
- task type
- prompt version
- schema name
- attempt number
- duration
- prompt
- request summary
- raw response
- parsed response
- final bounded result
- result summary
- error or fallback metadata

Default log target:

- `logs/codex_interactions.jsonl`

The local control status views also expose the latest Codex interaction summary so supervised operators can confirm whether the most recent live review was `success`, `retry`, `fallback`, or `incomplete_context`.

## Operational Modes

| Mode | Typical Codex Role |
| --- | --- |
| `demo` | Validation of prompt, parser, and fallback behavior |
| `paper` | Non-executing context review and anomaly explanation |
| `backtest` | Optional offline summarization and artifact review |
| `live` | Bounded advisory review only |

## Runtime Integration

- The pretrade news gate runs first and remains deterministic.
- If live runtime context review is enabled, the coordinator passes bounded market context plus the current pretrade gate result into Codex.
- Codex output is merged back into the gate as a bounded advisory decision only.
- If Codex is unavailable or invalid, the failover layer determines whether to queue analysis, require review, block new entries, or pause service.

## Single Global Login Helpers

This workstation uses one global Codex login only. The convenience launchers live outside the repository in:

- `C:\Users\<your-username>\bugbounty\Codex Manual Login.cmd`
- `C:\Users\<your-username>\bugbounty\Codex Switch Account.cmd`
- `C:\Users\<your-username>\bugbounty\Codex Login Status.cmd`

They all target the same global Codex home:

- `C:\Users\<your-username>\.codex`

No extra slots, no parallel Codex accounts, and no additional authentication sessions are created by these launchers.

## Telegram Recovery Guidance

Telegram exposes two read-only operator actions for Codex:

- `Show Codex status`
- `Show Codex login help`

When Codex auth or limits degrade, Telegram emits a state-change-only alert for:

- `LOGGED_OUT`
- `AUTH_INVALID`
- `RATE_LIMITED`
- `USAGE_EXHAUSTED`
- `RECOVERED`

Each alert includes:

- `codex_auth_status`
- `codex_limit_status`
- the latest error summary
- the exact launcher names and absolute Windows paths
- the recommended next launcher to use manually

Recovery guidance stays manual and bounded:

- `LOGGED_OUT`
  - double-click `C:\Users\<your-username>\bugbounty\Codex Manual Login.cmd`
- `AUTH_INVALID`
  - double-click `C:\Users\<your-username>\bugbounty\Codex Switch Account.cmd`
- `RATE_LIMITED`
  - double-click `C:\Users\<your-username>\bugbounty\Codex Login Status.cmd`
  - confirm the active session, then wait for the limit to clear
- `USAGE_EXHAUSTED`
  - double-click `C:\Users\<your-username>\bugbounty\Codex Switch Account.cmd` only if another authorized account is available
- `RECOVERED`
  - double-click `C:\Users\<your-username>\bugbounty\Codex Login Status.cmd` if you want to confirm the restored state

Telegram never attempts browser authentication itself.

## Auth Visibility

The local control status view now surfaces:

- `codex_auth_status`
- `codex_auth_mode`
- `codex_limit_status`
- `codex_last_error`

The runtime monitors the global Codex session from WSL/Kali and writes the latest observation to:

- `logs/<mode>/codex_auth_state.json`

Telegram only emits Codex-auth notifications when the state materially changes:

- `LOGGED_OUT`
- `AUTH_INVALID`
- `RATE_LIMITED`
- `USAGE_EXHAUSTED`
- `RECOVERED`

Repeated identical auth states are kept local and do not generate Telegram spam.

## Incident Handling

When Codex returns unusable output:

1. reject the response at the parser or guardrail layer
2. record the failure with correlation metadata
3. invoke the configured failover policy
4. continue only under the bounded fallback mode

## Deployment Assumptions

- transport credentials are configured outside source control
- provider-specific transport is optional and can be disabled
- patch suggestions require human review and are outside live execution
- Codex availability is not required for deterministic strategy, risk, or broker safety rules
