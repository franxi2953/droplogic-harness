# Provider conversation contract

The harness owns conversation state. Provider adapters must preserve the same
causal transcript even though OpenAI Responses and Anthropic Messages expose
different caching mechanisms.

## Shared semantics

- A harness invocation is one numbered `conversation_turn`.
- MCP calls within that invocation are numbered `mcp_round` in execution order.
- Assistant tool calls and their results are appended once and remain paired.
- Tool calls are evidence, not instructions to replay after a restart.
- `CURRENT_STATE` is rebuilt and authoritative for every model call.
- A later tool result in the same turn supersedes only facts it explicitly reports.
- Every model call replaces the old full state snapshot. Persisted transcripts
  never accumulate old `CURRENT_STATE` or turn-scoped guide snapshots.
- User requests, assistant output items, and paired tool results are retained until
  a real context-budget compaction boundary.

## OpenAI Responses

The harness manually replays its retained stateless transcript. Requests append
model output and paired function results, then replace the guide and current-state
suffix. Across harness turns, new external evidence and the new request are
appended without reinserting the complete timeline ahead of the saved transcript.
Accounting events and tool evidence already represented in that transcript are
not appended again. A legacy checkpoint can bootstrap an empty session; changing
that file never replaces an active transcript. Chat Completions uses the same
persisted history and external-evidence cursor, with its own `.chat.json` file.

For GPT-5.6 and GPT-6, `responses_explicit_cache_enabled` adds explicit cache
breakpoints at stable input boundaries before the variable suffix. Captures use
the same wire projection as the HTTP request. Provider usage is the authority
for actual cache reuse; a matching local prefix is only an offline estimate.
If a gateway explicitly rejects the breakpoint fields as unsupported, the adapter
retries with implicit caching and remembers that endpoint/model incompatibility.
It removes only cache options, preserving the conversation evidence.

A stable, hashed `prompt_cache_key` is sent for one run/profile/model identity. It
is a cache-routing and accounting identity, not conversation storage. The RK
endpoint currently rejects `previous_response_id` ownership lookup, so the
harness does not depend on it.

`reasoning.context = "all_turns"` preserves compatible reasoning items but does
not replace visible conversation history. The harness therefore retains prior
user requests as well as every replayable response output item.

OpenAI references:

- https://developers.openai.com/api/docs/guides/conversation-state
- https://developers.openai.com/api/docs/guides/reasoning#preserve-reasoning-across-calls
- https://developers.openai.com/api/docs/guides/prompt-caching

## Anthropic Messages

The harness persists the signed assistant blocks and paired tool results exactly
as returned. It appends one non-persisted suffix containing current state and
turn-scoped guides. Explicit cache markers may bound reusable transcript prefixes;
the provider's reported cache usage remains the authority for whether reuse
actually occurred.

Disabling `anthropic_prompt_cache_enabled` removes wire cache markers while
preserving this same conversation, suffix, persistence and compaction contract.

The default `static_prefix` mode caches stable system instructions and tool schemas.
`explicit` additionally marks transcript boundaries. Use explicit mode only after
the configured endpoint demonstrates reliable cache reads.

## Compaction

Compaction is provider-neutral and is triggered by the harness's full-request
budget. It may rebuild the cached prefix, but must retain, in order:

1. The active objective and authoritative current machine state.
2. Safety and lifecycle rules required to finish or wait correctly.
3. A compact ordered record of completed tools and steps.
4. The latest complete tool exchange and current request.
5. Older conversation exchanges while space remains. Current selected guides
   are part of the protected fixed suffix; if that suffix cannot fit, the request
   fails with a budget error.

Responses, Chat Completions and Anthropic (with caching enabled or disabled)
share one semantic compactor. They summarize the retired prefix before
publishing its replacement. New summaries contain one `Historical memory`
section; legacy six-section checkpoint files remain readable. This memory
preserves historical decisions and evidence, while the current objective and
state are supplied explicitly. No scheduler reads `Next actions` from a summary.
If summarization fails, the replacement is not published. The latest complete
unconsumed tool exchange remains intact. The server no longer refreshes a
separate checkpoint ahead of each turn: the memory is part of the persisted
conversation and changes at a full-request budget boundary or forced provider retry.
Summary requests pass their own full-payload preflight. Disabling automatic
summary generation fails on exhaustion while preserving the original evidence.

Compaction must never leave an orphaned tool call/result pair or turn an old state
snapshot into current truth.

## Validation

`tests/test_provider_conversation_contract.py` runs the same two-tool, two-turn
contract against simulated provider replies. For a billable live check without
MCP or hardware, run:

```bash
python scripts/probe_provider_conversation_contract.py \
  --config config.toml \
  --profiles YOUR_RESPONSES_PROFILE YOUR_ANTHROPIC_PROFILE \
  --output ../provider-contract-report.json \
  --reasoning-effort low
```

The command respects the configured Claude cache mode. Add
`--anthropic-cache-mode explicit` only when intentionally testing transcript
breakpoints against the configured endpoint.

The probe refuses to overwrite prior evidence and records provider usage, retries,
request-prefix structure, tool order, and second-turn continuity.
