# Claude prompt caching

Implemented 2026-09-16 for the `anthropic_messages` adapter. It is enabled by
default after restarting the harness. Responses and DGX retain their wire APIs;
all transports share causal compaction boundaries and bounded metadata-only
response recovery. Summary-call accounting applies to all transports.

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

This avoids relying solely on a compatible gateway's backward cache lookup.
It does not prove RKAPI honors the TTL or guarantee a cache hit: assess actual
usage on subsequent runs. Misses observed after 35–125 seconds with `1h` in
every request cannot be explained simply by a five-minute expiry.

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
dashboard reloads complete sessions; missing, corrupt or interrupted-tool records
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

## Consumption and paper methodology

For Anthropic, total input is the sum of three disjoint fields:

```text
total_input = input_tokens + cache_read_input_tokens + cache_creation_input_tokens
```

The dashboard preserves those fields, `raw_usage`, total input,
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

OpenRouter price normalization remains separate from measured gateway usage.
Keep old paper runs unchanged and label future runs with their cache policy and
TTL. Do not substitute hypothetical cache savings into measured historical runs.

## Verification and current limitation

Regression coverage includes 30-round loops with a 26k-character current state,
21k-character guide and 52k-character tool schema, in both cache modes. Each request
contains one state snapshot and one guide copy, complete tool pairs and unchanged
thinking signatures; only real exchanges grow the transcript. No snapshot-driven
compaction occurs. Changed guide selection replaces the guide block; declaration
alerts never alter the cached base instructions.

An offline reconstruction of the captured `20000101_000000_example_00000000` round-10
request reduced serialized size from 241,515 to 133,631 characters (~45%). The
13-step ledger went from 12,914 to 4,471 characters. Essential machine state,
objective, waits and actual tool exchanges were retained. This is a construction
measurement, not a new model request or a claim about token billing/cache hits.

Additional 120-round tests cover each transport, guide changes, event continuations,
multiple budget boundaries, parallel tool batches, retained goals/current state,
and metadata-only response repair without replaying tools. These are offline
transport tests, not claims of physical protocol completion or measured cache hits.

Unit/integration tests exercise immutable prefixes despite state/guide changes,
large tool batches, signed thinking, complete tool-result pairing, budget and
retry compaction, missing usage, TTL accounting, low-reuse protection, and summary
accounting across all transports.

A bounded synthetic diagnostic is provided. It makes billable requests to the
selected configured Claude endpoint, with no MCP or hardware calls:

```powershell
py -3.13 scripts/probe_anthropic_cache.py --profile claude-opus-4-8 --rounds 5 --output artifacts/cache-probe.json
```

Use `--mode identical` as an exact-request control or `--mode incremental` for
the explicit-only variant. It returns nonzero unless all post-first requests
report at least 50% cache reuse. A small nonzero cache-read count is not success.
Request hashes and raw usage are included in the report; keys are never included.

On 2026-09-16 the configured gateway reported intermittent hits, including
approximately 99.7% reuse in some automatic-mode requests, but also repeated
near-total cache writes. An Opus 4.8 control sent an identical request three
times (matching SHA-256) and received 13 cache-read versus 8,288 cache-creation
tokens each time. The final append-only diagnostic likewise failed the stable
reuse criterion for both Opus models. Consequently, a dependable cost reduction
has **not** been established on this gateway. Routing/cache support or usage
reporting may be responsible; these observations do not identify which one.

See [recorded diagnostic usage](anthropic-cache-probe-results-2026-09-16.json).
This is synthetic usage, not a new scientific primitive run or a direct audit of
an Anthropic invoice. Evaluate the next real run's measured cache reads/writes;
fixing prompt ordering alone cannot guarantee equal costs between models.

## Sources

- [Anthropic: prompt caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching)
  — automatic caching, tools/system/messages hierarchy, four-breakpoint limit,
  20-block lookback, token fields, thinking preservation and TTL pricing.
- [Anthropic: extended thinking](https://platform.claude.com/docs/en/build-with-claude/extended-thinking)
  — preserving returned thinking blocks during tool continuations.

The primary caching guidance was retrieved on 2026-09-16 and rechecked 2026-09-17.
The early-compaction cost guard was dashboard policy, not an Anthropic requirement,
and is removed in v3. `scripts/benchmark_context_cache.py` performs hardware-free
live replays of saved real-run prompts with raw usage and full request/response
artifacts. Each experiment uses its own static namespace to distinguish cold
starts; `--thinking` retains captured reasoning settings. Responses profiles can
serve as a measured text/schema baseline, with Claude signatures removed. Report
gateway usage as such, including misses and errors; do not claim equivalence to
the Codex application's private harness or a provider invoice.
