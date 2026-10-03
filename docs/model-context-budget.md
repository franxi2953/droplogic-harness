# Model context budget

The dashboard owns context compaction. Gateways and model providers receive an
already bounded request and do not decide which dashboard history to retain.

## Common ceiling

`ai.max_context_tokens` / top-level `max_context_tokens` in `apis.local.json`
is one dashboard-wide estimated input-token ceiling. It applies to every
profile and wire format: OpenAI Responses, Anthropic Messages, and OpenAI Chat
Completions. The default is 130,000 tokens, approximately 8,000 more than the
previous default, while staying just below the DGX GPT-OSS 131,072-token model
window. The complete request still passes through the final payload guard before
it is sent; deployments that need more generation headroom can set a smaller
profile limit.

A profile may declare a smaller `max_context_tokens`; the effective ceiling is
the smaller of the dashboard and profile values. Selecting a profile never
removes or enlarges the dashboard-wide ceiling.

## Authoritative preflight

Immediately before every model round, the dashboard measures the complete JSON
payload, including:

- dashboard and provider instructions;
- pinned context, the small `LONG_TERM_MEMORY` block, and selected guides;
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

Claude's incremental cache path compacts new tool outputs once, before their
first submission, and preserves subsequent transcript prefixes. At a budget
boundary it replaces old history with deterministic run memory while retaining
the request, fresh state, guides and complete recent assistant/tool exchanges.
The static tools/system cache can survive this history rebuild. Signed thinking
in retained exchanges is preserved verbatim. The target after compaction is at
most 70% of the hard ceiling where protected content permits it.

`LONG_TERM_MEMORY` is deliberately bounded and lives in the shared runs root.
It is placed in the stable pinned context so compatible providers can cache it;
individual memory notes are never copied into the event log unless the agent
explicitly reads or writes one.

After three eligible warm Claude rounds with less than 10% reported cache reuse,
the cost guard also limits transcript growth using `target_context_chars`
(default 40,000, minimum 16,000). This is a soft limit: the latest complete tool
exchange and current state remain protected by the hard ceiling. The event
records `reason=low_cache_reuse`; this condition is not mistaken for API latency
or task failure. A later eligible round with at least 10% reuse clears the guard.

## Telemetry

Every `agent_model_response` records both the estimate used for preflight and the
provider's measured input tokens when available, together with the estimator
ratio, error, effective limit, and the conservative ratio selected for the next
request.

Narrative checkpoint calls now also emit `agent_model_response`, with
`usage_purpose=context_summary`, raw usage and a reference to their exact request.
They count towards run consumption but do not update the agent's guide selection.

The persistent checkpoint summarizes selected historical evidence in chronological
blocks. Each request carries at most about 24,000 serialized characters, including
up to 8,000 characters of the prior six-section memory. The sections are objective
and success criteria, confirmed progress and decisions, blockers and unresolved
questions, next actions, artifacts and locations, and user preferences and
constraints. Repeated telemetry and status queries are omitted or counted;
failures and confirmed outcomes remain. Pinned instructions, selected temporary
guides, and current hardware state are supplied through their own context paths,
not recopied into narrative memory. The checkpoint advances only after every
block returns all six sections successfully. The chart shows these billable calls
as separate vertical compaction markers with links to their saved requests.

Semantic retries rebuild a historical timeline with a 30k-character target
from compact tool results. They no longer reattach raw MCP replies from the
preceding attempt.
Large executor, execution and plan replies are projected into named fields
before the model sees them. Dashboard state also keeps their latest short,
timestamped readouts in `RECENT_STATUS_READOUTS`; newer observations in
`CURRENT_STATE_ESSENTIAL.machine` take precedence. Large droplet registries
keep compact rows and explicitly list any IDs whose rows did not fit, so an
agent can request only those records. Reloading or clearing the system
invalidates the saved status readouts.
