# Model context budget

The harness owns context compaction. Gateways and model providers receive an
already bounded request and do not decide which harness history to retain.

## Common ceiling

`max_context_tokens` under `[ai]` in the primary `config.toml`
is one harness-wide estimated input-token ceiling. It applies to every
profile and wire format: OpenAI Responses, Anthropic Messages, and OpenAI Chat
Completions. The default is 130,000 tokens, approximately 8,000 more than the
previous default, while staying just below the DGX GPT-OSS 131,072-token model
window. The complete request still passes through the final payload guard before
it is sent; deployments that need more generation headroom can set a smaller
profile limit.

A profile may declare a smaller `max_context_tokens`; the effective ceiling is
the smaller of the harness and profile values. Selecting a profile never
removes or enlarges the harness-wide ceiling.

## Authoritative preflight

Immediately before every model round, the harness measures the complete JSON
payload, including:

- harness and provider instructions;
- pinned context, the small `LONG_TERM_MEMORY` block, and selected guides;
- the authoritative current state and current user request;
- complete MCP tool schemas;
- retained assistant/tool-call history and tool results;
- provider-specific options and image attachments.

The initial conservative estimate is 2 serialized characters per token. When a
provider returns real input-token usage, the harness records the discrepancy
and may lower that ratio for later requests to avoid repeating an underestimate.
It never raises the ratio from telemetry, so calibration cannot make the guard
less conservative.

## Compaction priority

When the complete payload exceeds the effective ceiling, the harness retains,
in order:

1. system instructions and complete tool schemas;
2. `CURRENT_STATE`, the active goal, and `CURRENT_USER_REQUEST`;
3. recent tool calls/results needed for immediate causality;
4. compact run memory and recent historical events;
5. older conversation and historical detail only while space remains.

One shared semantic compactor retires a complete historical prefix. It combines
its previous memory with the retired messages/results before publishing a new
`Historical memory` block. The latest complete unconsumed tool exchange stays intact. The latest authoritative state and current request are protected. If
the fixed instructions and schemas alone cannot fit, the request fails closed
with an explicit budget error instead of silently dropping them.

New tool replies are projected once before their first model submission. Subsequent
rounds preserve that evidence instead of repeatedly rewriting older replies. The
server retains uncovered event history and no longer starts a separate checkpoint
refresh before each turn. Legacy checkpoints remain recovery inputs; current
conversation memory is saved inside the provider transcript. The complete-payload
preflight remains the final guard.

Claude's incremental cache path compacts new tool outputs once, before their
first submission, and preserves subsequent transcript prefixes. At a budget
boundary it summarizes the retired prefix as historical memory while retaining
the request, fresh state, guides and complete recent assistant/tool exchanges.
The static tools/system cache can survive this history rebuild. Signed thinking
in retained exchanges is preserved verbatim. The target after compaction is at
most 70% of the hard ceiling where protected content permits it.

`LONG_TERM_MEMORY` lives in the shared runs root and holds at most 1,000
characters of short durable phrases. In HEAP mode its current content is a
replaceable suffix immediately before `CURRENT_STATE`, so edits preserve the
stable tools/system/history prefix. Use `long_term_memory_edit` with the current
revision to replace it; empty content clears it. An unchanged block is eligible
for a cache boundary; edits keep the preceding HEAP reusable. Named persistent
notes use `persistent_note_list/read/write/delete` and are read only on demand,
not attached automatically. Memory text is redacted from
dashboard event logs; native tool exchanges remain in the model transcript.

After three eligible warm Claude rounds with less than 10% reported cache reuse,
the harness records a cache warning. Cache misses alone do not trigger
compaction or reduce the context budget. A later eligible round with at least
10% reuse clears the warning.

## Telemetry

Every `agent_model_response` records both the estimate used for preflight and the
provider's measured input tokens when available, together with the estimator
ratio, error, effective limit, and the conservative ratio selected for the next
request.

Narrative checkpoint calls now also emit `agent_model_response`, with
`usage_purpose=context_summary`, raw usage and a reference to their exact request.
They count towards run consumption but do not update the agent's guide selection.

Historical-memory generation summarizes selected evidence in chronological
blocks. Each request carries at most about 24,000 serialized characters, including
up to 8,000 characters of prior historical memory. New summaries use one
`Historical memory` section; existing six-section checkpoints remain readable.
Memory preserves decisions, operator constraints, confirmed outcomes, unresolved
questions, artifact references, IDs and required continuation steps from the
retired history. Repeated telemetry and status queries are omitted or counted;
failures and confirmed outcomes remain. Pinned instructions, selected temporary
guides, and current hardware state are supplied through their own context paths,
not recopied into narrative memory. The transcript prefix is replaced only after every
block returns valid bounded memory successfully. Summary uploads are sized for
the effective profile budget and their full payload is checked before network
submission. With `ai_context_summary_enabled=false`, exhaustion fails without
discarding evidence or spending on an automatic summary. Invalid or oversized output is
not silently truncated. The chart shows these billable calls
as separate vertical compaction markers with links to their saved requests.

Budget compaction and retry compaction use the same semantic memory logic.
They preserve evidence before removing its original prefix and do not reattach
raw MCP replies from preceding attempts.
Large executor, execution and plan replies are projected into named fields
before the model sees them. Harness state also keeps their latest short,
timestamped readouts in `RECENT_STATUS_READOUTS`; newer observations in
`CURRENT_STATE_ESSENTIAL.HARDWARE` and `.TIMELINE` take precedence. The plan index
retains up to 15 complete recent tasks without an additional character limit;
older task descriptions are represented by `omitted_prefix`. Large droplet registries
keep compact rows and explicitly list any IDs whose rows did not fit, so an
agent can request only those records. Reloading or clearing the system
invalidates the saved status readouts.

## Current-state wire selection

The model receives an explicit operational projection of the reconciled state,
not each internal field. One `current_time` replaces per-section `observed_at`
wrappers. Healthy observation metadata, duplicate voltage representations,
inventory flags/counts/budgets and the plan's duplicate executor cursor are omitted.
Interpretation of frame ranges, null inventories/cursors and event waits belongs
in permanent cached instructions. Actual failures remain visible. Raw observations,
logs, telemetry and compaction behavior are unchanged.
