# Model context budget

The dashboard owns context compaction. Gateways and model providers receive an
already bounded request and do not decide which dashboard history to retain.

## Common ceiling

`ai.max_context_tokens` / top-level `max_context_tokens` in `apis.local.json`
is one dashboard-wide estimated input-token ceiling. It applies to every
profile and wire format: OpenAI Responses, Anthropic Messages, and OpenAI Chat
Completions. The default is 100,000 tokens so the same dashboard request remains
comfortably below the DGX GPT-OSS 131,072-token model window after gateway-added
instructions and generation headroom.

A profile may declare a smaller `max_context_tokens`; the effective ceiling is
the smaller of the dashboard and profile values. Selecting a profile never
removes or enlarges the dashboard-wide ceiling.

## Authoritative preflight

Immediately before every model round, the dashboard measures the complete JSON
payload, including:

- dashboard and provider instructions;
- pinned context and selected guides;
- the authoritative current state and current user request;
- complete MCP tool schemas;
- retained assistant/tool-call history and tool results;
- provider-specific options and image attachments.

The initial conservative estimate is 2 serialized characters per token. When a
provider returns real input-token usage, the dashboard records the discrepancy
and may lower that ratio for later requests to avoid repeating an underestimate.
It never raises the ratio from telemetry, so calibration cannot make the guard
less conservative.

## Compaction priority

When the complete payload exceeds the effective ceiling, the dashboard retains,
in order:

1. system instructions and complete tool schemas;
2. `CURRENT_STATE`, the active goal, and `CURRENT_USER_REQUEST`;
3. recent tool calls/results needed for immediate causality;
4. compact run memory and recent historical events;
5. older conversation and historical detail only while space remains.

Old historical JSON is structurally summarized first. Older consumed tool pairs
are reduced to tool/argument/result summaries, then older transcript messages are
removed. The latest authoritative state and current request are protected. If
the fixed instructions and schemas alone cannot fit, the request fails closed
with an explicit budget error instead of silently dropping them.

The event-log/context-builder compactors may reduce their own sections earlier,
but this complete-payload preflight is the final authoritative guard.

## Telemetry

Every `agent_model_response` records both the estimate used for preflight and the
provider's measured input tokens when available, together with the estimator
ratio, error, effective limit, and the conservative ratio selected for the next
request.
