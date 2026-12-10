# Claude prompt caching

The `anthropic_messages` adapter supports provider prompt caching.

## Request layout and authority

The default marker policy is `static_prefix`: exactly two protocol markers when
tools are present (last tool and final static system block), both `ttl: 1h`.
No message/history marker or automatic top-level marker is sent. Requests still
include the complete retained transcript, signed thinking, tool results, current
state and guides. This does not disable reasoning or change response parsing.
With no tools, there is just the system marker. The implementation is native;
AutoCache is not a runtime dependency.

In legacy `explicit` mode, on event wakeup restore the preceding turn's user-message
cache boundary before appending the continuation. This works in memory and
after disk restoration, without persisting cache markers in the transcript.
Do not infer a boundary from an unfinished turn or a migrated/changed prefix.
Compaction clears the boundary because its old index no longer identifies the
same prefix. Explicit mode uses at most four slots; automatic mode keeps its
existing slot allocation. Metrics expose `restored_cache_boundary` and
`previous_boundary_message_index` for diagnosis. TTL remains `1h`.

Policy `stable_transcript_suffix_v4` moves selected guides out of `system` and
into the replaceable message suffix.
The transcript layout is unchanged by marker policy (TTL stays 1 hour):

1. Stable, deterministically ordered tools and static operating instructions.
2. Initial historical memory, user requests and append-only assistant/tool
   exchanges, including unchanged thinking signatures.
3. One replaceable suffix: currently selected detailed operating guides and
   guide-declaration feedback, followed by authoritative current state.

Only conversation evidence is retained across rounds. Harness-injected state
and guide copies are not part of the persisted transcript. Fresh state always
contains the active objective, pending event waits and the compact confirmed-step
ledger. This is a complete current snapshot, not a patch the model must reconstruct.

Detailed guides follow the retained conversation. Changing guide selection
does not invalidate the static prefix. Static-prefix mode does not explicitly
cache the conversation or the current state/guide suffix. Legacy explicit mode
also marks conversation boundaries for possible larger history reuse. Tool output is compacted
once before first submission. Thinking, signatures and tool-call IDs are preserved.

Legacy `explicit` mode uses up to four breakpoints: tools, base instructions, the previous conversation
boundary and the current boundary, before the volatile suffix. Anthropic's lookback limit still
applies; very large batches can miss conversation reuse without losing static reuse.

The optional `automatic` mode also no longer stores snapshots. It uses breakpoints
on tools, base instructions, conversation and the automatic tail (four slots).
Guides have no separate breakpoint in this mode. The volatile tail can incur a
cache write on each request; this mode does not promise that saving. All modes
bound state to one copy and apply the same full-request context ceiling.

## Compaction and continuations

The full serialized request remains subject to the common calibrated token
ceiling. At a boundary, old conversation is summarized as historical memory
before removal, while retaining the current request and as many complete recent
assistant/tool exchanges as fit the compaction target. It uses the same semantic
compactor as Responses and Chat Completions, including when caching is disabled. The latest exchange, fresh state, active objective,
guides, instructions and schemas must fit; otherwise the request fails before
network submission. Retained thinking blocks are not shortened or edited.

This rebuild starts a new conversation-cache epoch. Tools and system remain
identical and can still be reused. Retry-time compaction follows the same path;
the final retried payload is captured again so its metrics refer to what was sent.
The complete event log remains on disk.

Incremental history now survives top-level prompts and event wakeups in the same
run/profile. The adapter saves complete Claude transcripts atomically beside the
Responses artifacts, as `artifacts/model_context/responses/<profile>.anthropic.json`.
This is a client-side transcript, not an Anthropic cache ID. It includes final
assistant messages, original signed thinking and tool calls/results. A continuation
appends its request/event; one fresh authoritative state block is added only to the
wire request. V1 state/guide snapshots are removed from compatible restored
transcripts once; original run logs and context captures are never edited.

The identity includes run/session key, profile, model, endpoint and cache mode.
Another run or incompatible identity cannot reuse the transcript. Restarting the
harness reloads complete sessions; missing, corrupt or interrupted-tool records
fall back to the normal run/checkpoint context. Before hardware calls, the session
is marked incomplete; only completed call/result batches become reusable. Calls
are never replayed to reconstruct a session. Extra calls following successful goal
completion are recorded as not executed. Saving a transcript does not retain a
provider cache beyond its TTL or bypass the context budget/compaction policy.

Metrics include `anthropic_context` (reused, loaded_from_disk, prior_message_count,
removed_historical_state_copies, reset_reason, persistence_error) and `context_layout`
(current-state, selected-guide, feedback and transcript sizes). These measure
client continuity and construction, not cache hits.
Only the provider's usage fields establish cache reuse. Existing runs acquire a
transcript on their next Claude turn; earlier signed reasoning cannot be recovered.

If three consecutive eligible warm responses report less than 10% cache reads,
the harness records `cache_low_reuse_warning` and `cache_warning`, but does NOT
compact earlier. The v2 cost guard was causing repeated prefix invalidation.
Eligibility requires unchanged static instructions/cache epoch, reported usage,
and at least 4,096 input tokens. The normal full-request ceiling remains enforced.
`cache_prefix` includes a SHA-256 of static request content, its character size,
and the replaceable suffix size. This proves construction stability, not savings:
only returned provider usage establishes observed reuse.

## Configuration

In the private primary `config.toml`, use the `[ai]` table:

```toml
[ai]
anthropic_prompt_cache_enabled = true
anthropic_cache_mode = "static_prefix"
anthropic_cache_ttl = "1h"
```

Environment
overrides are `COCKPIT_AI_ANTHROPIC_PROMPT_CACHE_ENABLED`,
`COCKPIT_AI_ANTHROPIC_CACHE_MODE`, and `COCKPIT_AI_ANTHROPIC_CACHE_TTL`.
Modes are `static_prefix` (default), `automatic` or `explicit`; TTLs are `5m` or `1h`.
Existing explicit/automatic configuration overrides remain honored. The selected
mode is visible in status and per-request metrics. Start a fresh run when changing
mode: persisted sessions currently include marker mode in their identity.
Setting enabled to false removes all protocol cache markers. The conversation
layout, persistence, external-evidence cursor and semantic compaction stay the same.

The default is now 1 hour to cover event-driven hardware holds. It refreshes on
reuse, measured from request start (generation time counts). Writes cost more
(2x ordinary input rather than 1.25x for 5 minutes). Explicit `5m` overrides remain
supported. Changing TTL or model requires a fresh measurement;
neither client-side markers nor an accepted HTTP request guarantee a cache hit.

## Interpreting usage

For Anthropic, total input is the sum of three disjoint fields:

```text
total_input = input_tokens + cache_read_input_tokens + cache_creation_input_tokens
```

The harness preserves those fields, `raw_usage`, total input,
`cache_read_fraction`, and the provider's 5-minute/1-hour creation breakdown when
exposed. The TTL breakdown subdivides cache creation; it is not added again.
Missing fields remain unknown. Output tokens are not discounted by prompt caching.
The UI's input/context count includes cached portions and its request tooltip
shows reported cache reuse and any cost warning.

Checkpoint summaries also record usage under `agent_model_response` with
`usage_purpose=context_summary`, for all three transports. Their captured
requests carry the same purpose. They are counted as billable work without being
treated as agent planning or guide-selection turns. This does not retroactively
recover usage missing from old runs, and other auxiliary features such as
AI-generated run names have not been audited by this change.

## Verification

Run `python -m pytest -q tests/test_anthropic_cache.py tests/test_provider_conversation_contract.py` for synthetic evidence of request construction and transcript continuity. To evaluate cache reuse against a configured endpoint, compare the provider's reported read, creation and uncached input tokens across successive requests. Live requests may incur charges.

[Anthropic prompt caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching) · [Anthropic extended thinking](https://platform.claude.com/docs/en/build-with-claude/extended-thinking)
