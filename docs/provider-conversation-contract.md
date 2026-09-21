# Provider conversation contract

The dashboard owns conversation state. Provider adapters must preserve the same
causal transcript even though OpenAI Responses and Anthropic Messages expose
different caching mechanisms.

## Shared semantics

- A dashboard invocation is one numbered `conversation_turn`.
- MCP calls within that invocation are numbered `mcp_round` in execution order.
- Assistant tool calls and their results are appended once and remain paired.
- Tool calls are evidence, not instructions to replay after a restart.
- `CURRENT_STATE` is authoritative at the beginning of a dashboard turn.
- A later tool result in the same turn supersedes only facts it explicitly reports.
- A new dashboard turn replaces the old full state snapshot. Persisted transcripts
  never accumulate old `CURRENT_STATE` or turn-scoped guide snapshots.
- User requests, assistant output items, and paired tool results are retained until
  a real context-budget compaction boundary.

## OpenAI Responses

The dashboard manually replays the complete stateless transcript. Every request in
one turn extends the preceding request by appending model output and function
results. The initial state snapshot stays fixed during that turn. At the next
dashboard turn, the persisted user/model/tool transcript is followed by a new
request and one new authoritative state snapshot.

A stable, hashed `prompt_cache_key` is sent for one run/profile/model identity. It
is a cache-routing and accounting identity, not conversation storage. The RK
endpoint currently rejects `previous_response_id` ownership lookup, so the
dashboard does not depend on it.

`reasoning.context = "all_turns"` preserves compatible reasoning items but does
not replace visible conversation history. The dashboard therefore retains prior
user requests as well as every replayable response output item.

OpenAI references:

- https://developers.openai.com/api/docs/guides/conversation-state
- https://developers.openai.com/api/docs/guides/reasoning#preserve-reasoning-across-calls
- https://developers.openai.com/api/docs/guides/prompt-caching

## Anthropic Messages

The dashboard persists the signed assistant blocks and paired tool results exactly
as returned. It appends one non-persisted suffix containing current state and
turn-scoped guides. Explicit cache markers may bound reusable transcript prefixes;
the provider's reported cache usage remains the authority for whether reuse
actually occurred.

The default `static_prefix` mode caches stable system instructions and tool schemas.
`explicit` additionally marks transcript boundaries. Use explicit mode only after
the configured endpoint demonstrates reliable cache reads.

## Compaction

Compaction is provider-neutral and is triggered by the dashboard's full-request
budget. It may rebuild the cached prefix, but must retain, in order:

1. The active objective and authoritative current machine state.
2. Safety and lifecycle rules required to finish or wait correctly.
3. A compact ordered record of completed tools and steps.
4. The latest complete tool exchange and current request.
5. Detailed guides and older narrative history only while space remains.

Compaction must never leave an orphaned tool call/result pair or turn an old state
snapshot into current truth.

## Validation

`tests/test_provider_conversation_contract.py` runs the same two-tool, two-turn
contract against simulated provider replies. For a billable live check without
MCP or hardware, run:

```bash
python scripts/probe_provider_conversation_contract.py \
  --config config.toml \
  --profiles gpt-5-6-sol claude-opus-4-8 \
  --output provider-contract-report.json \
  --reasoning-effort low
```

The command respects the configured Claude cache mode. Add
`--anthropic-cache-mode explicit` only when intentionally testing transcript
breakpoints against the configured endpoint.

The probe refuses to overwrite prior evidence and records provider usage, retries,
request-prefix structure, tool order, and second-turn continuity.
