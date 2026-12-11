# A visual guide to model context

The Harness assembles each model request from operating instructions, retained evidence, a small editable memory, and a fresh state snapshot. The **HEAP context engine is the current default** (`AiConfig.context_engine = "heap"`). Its history grows by appending entries within an epoch; compaction replaces an old prefix at an explicit boundary. The event log, provider input, and shared scratchpad serve different purposes.

This guide follows the implementation at revision `a4a8424383b8`. Every example below is synthetic. The interactive document runs locally in the browser with no packages, fonts, services, model requests, or hardware calls.

[Open the interactive context explorer](../context-visual/index.html). Inside it, use Tab and Enter for the numbered navigation links; buttons also support Space. Each view has a text explanation, and changes are announced to assistive technology. The full text remains available with JavaScript disabled.

<iframe class="dl-diagram" src="../../context-visual/index.html" title="Interactive explorer of HEAP context layers, resource curation, compaction, memory and model handoff" loading="lazy" style="width:100%;height:44rem;border:1px solid #111;background:#fff;"></iframe>

## 1. How the request is assembled

![Five logical context regions: constant tools, system instructions, growing HEAP, editable long-term memory, and the temporary current-state suffix. The HEAP receives appended evidence and becomes a new epoch after compaction.](../context-visual/context-map.svg)

The five viewer regions describe the actual saved provider input. They are logical regions: Responses, Chat Completions, and Anthropic Messages use different JSON envelopes and instruction fields. The tool catalog is a separate API field, rather than a conversational message.

| Region in the context viewer | What it contains | When it changes |
| --- | --- | --- |
| `TOOLS · Constant tools` | In normal HEAP mode, available base tools plus `search_tools` and `call_tool` | Initialized at run start; discovered schemas arrive in the HEAP |
| `SYSTEM · Fixed at run start` | Harness instructions and stable pinned operating inputs, including configuration and the active goal slot | Stable inputs are captured at run start; the active goal slot is refreshed after goal lifecycle changes |
| `MESSAGES · Growing HEAP` | Retained resource definitions, a checkpoint when present, user messages, native model output, paired calls/results, and imported external evidence | Appends during an epoch; selected resources and recent entries survive compaction |
| `LONG-TERM MEMORY · Editable scratchpad` | The latest `LONG_TERM_MEMORY` block, including its revision | Re-read for each model round; sent after HEAP and before live state |
| `MESSAGES · Temporary suffix` | Fresh `CURRENT_STATE`, observation freshness, and references to the pending objective | Rebuilt before each inference |

The normal base names are `load_system`, `emergency_stop`, `stop_plan`, `execution_status_summary`, and `read_context_file`, filtered to those present in the catalog. `search_tools` and `call_tool` are added by the host. Instructions are loaded from `context/harness-instructions.md`; `backend/harness_context.py` loads complete permanent operating inputs rather than the legacy character projection.

External evidence is imported once using the event cursor. Calibration events are excluded by explicit provenance or operation markers; the operator event log remains complete. Native agent tool results are not imported a second time.

`CURRENT_USER_REQUEST` is appended to history. A live active objective has one SYSTEM slot; historical objective text can be projected as historical evidence without rewriting the saved native history. `CURRENT_STATE` is refreshed independently of previous tool results. On the HEAP path, the suffix omits duplicated `LATEST_TOOL_RESULT` and `COMPLETED_STEPS` bodies: confirmed outcomes remain in paired history.

**DGX exception:** when `provider_name == "dgx"`, the API tools field contains the full available catalog, and detailed guides are captured into the fixed instruction prefix. Deferred `search_tools`/`call_tool` routing and per-round guide declarations are not used for this provider. The HEAP epoch and current-memory/live-state tail still apply. The diagram's normal discovery path should not be read as a DGX requirement.

## 2. Discovery and curation are separate operations

1. **Discover a definition.** `HeapSession.search()` ranks tools by exact name, name terms, and description terms. `search_tools` returns up to three complete schemas by default, capped at five. A repeated discovery returns an `already_loaded` reference when that version is active.
2. **Load operating guides.** In normal HEAP mode, selected known guide paths (including agent `NEXT_GUIDES` declarations) are read in full and appended as typed `harness_guide` resources. A call requiring an absent guide returns `harness_guides_required` without execution. The host validates a tool's loaded schema version and arguments before dispatch.
3. **Retain resources at compaction.** Resource identity includes category, name, and a hash of content. Registration and tool use increase host reuse scores. Scores influence curation at epoch boundaries; they do not reorder entries during ordinary rounds.

At a boundary, `compaction_candidate()` protects the latest five causal groups and the entire chronological suffix starting with the first protected group. Definitions required by that suffix or the selected guides are retained even if they exceed the optional selection budget. A call's reference alone is not a resource definition: the host promotes a required definition if its original discovery is retired.

Optional candidates use the latest version per category/name. Within each family, higher scores rank first, then smaller token cost, then the resource key. Defaults allocate **8,000 estimated tokens to tool schemas** and **12,000 to guides**. Existing optional base resources stay if they fit and the proposed score improvement is no more than 10%. The final base groups schemas before guides, preserving surviving order within a family. Scores reset after a successful compaction.

The explorer uses smaller synthetic costs to make this selection visible. It does not reproduce the runtime catalog, tokenizer, or all tie-break rules.

## 3. Budgets and compaction

The normal HEAP loop estimates the **complete outgoing request**, including the live suffix. It counts images using a 1,600-token estimate per image. Text uses `o200k_base` if available and a character estimate otherwise. These are scheduling estimates, not provider billing measurements.

| Budget | Current rule/default | Meaning |
| --- | --- | --- |
| Context capacity `C` | Configured effective limit, normally 130,000 tokens | Capacity used by the host; DGX clamps it to verified loaded-engine capacity |
| Reserve `R` | `min(16000, max(4000, C // 8))` | Headroom withheld from ordinary input |
| Trigger `T` | `min(heap_compact_tokens, C - R)`; configured default 100,000 | Compact when estimated request size is **greater than or equal to** `T` |
| SYSTEM allocation | Base default 8,000 plus initial active-goal token estimate | Captured at run start, with the goal occupying its stable slot |
| Checkpoint | Prompt asks for at most 2,500 tokens; validation rejects more than 3,000 | Bounded narrative historical evidence |
| Summary request | Output allowance 4,000; input allowance at most 80,000 and constrained by capacity | Old evidence is batched, including fragments for oversized entries |

For the default `C = 130000`, the reserve is `16000`, so `T = min(100000, 114000) = 100000`. A cache miss does not change this arithmetic or trigger compaction.

A successful boundary performs these steps:

1. Split off the protected chronological suffix; do not split its native call/result exchanges.
2. Select resource definitions independently of narrative evidence. Retired standalone guide/schema/memory resource entries are excluded from the summarizer's evidence list because resources have their own retained representation.
3. Merge the previous checkpoint with old causal evidence in chronological batches. Preserve user constraints, confirmed outcomes, failures, uncertainties, IDs and artifact locations. A requested operation or plan is not evidence of completion.
4. Validate every summary response, then commit the selected base, checkpoint, recent entries, and incremented epoch. Pending calls forbid a commit. Empty/oversized checkpoints are rejected; save failures restore the prior session state.
5. Rebuild the full request with fresh state and check it again. If the protected input still cannot fit, stop with a diagnostic before another normal inference. If there is no retireable prefix, stop rather than truncate protected tool evidence.

The old request and run artifacts remain evidence for inspection; a checkpoint is a lossy summary of what enters the next request. It is not live hardware state. DGX also has a specific recovery path for a provider context rejection: compact and require a smaller request before retrying. This is distinct from ordinary provider/stream retry behavior.

## 4. Memory, pinned context, and cache reuse

| Mechanism | Lifetime and authority | Editing or refresh |
| --- | --- | --- |
| Permanent/pinned operating context | Stable instructions/configuration captured in SYSTEM for a HEAP run | Loaded from configured context roots; separate from the scratchpad |
| HEAP checkpoint | Historical summary belonging to a run and epoch | Generated by the compactor, with protected recent evidence kept separately |
| Shared scratchpad | One bounded durable block shared by dashboard runs using the same runs directory | `long_term_memory_edit(content, expected_revision)` replaces the whole text; empty text clears it |
| `CURRENT_STATE` | Latest authoritative observation supplied by the host | Refreshed before every inference |
| Run-local handoff notes | Files belonging to an individual run | Separate from shared agent memory |

The scratchpad content limit is **1,000 characters**, not tokens; the rendered block also includes instructions and revision metadata. The backing file is `<runs_dir>/.agent-memory/memory.json`. Edits use the revision from the latest block to reject stale writes. Durable facts belong here; current observations, plans, secrets, or lengthy transcripts do not. Live state and newer user instructions take precedence.

Scratchpad edits do not rewrite the append-only HEAP. Its current text is read into the mutable tail. The normal event log redacts the edit's `content`; saved provider input still contains the block actually sent. Legacy named shared notes are disabled and are not promoted on migration; only the old active scratchpad can migrate.

`backend/context_stack.py` builds a manifest in saved provider order. `path` and optional character `span` point back to exact captured content. The frontend's `context-stack.js` resolves those values and can repair labels on old captures without changing their order or content. Token estimates, unchanged-prefix hashes, and provider-reported cached-token usage answer different questions. An unchanged prefix is an opportunity for reuse, not proof that a provider billed cached tokens. Cache markers stay before the editable memory tail; that block is not selected as a cache endpoint.

## 5. Transfer between models and profiles

For the same run, `artifacts/model_context/responses/run-memory.json` is authoritative. It contains retained native entries, resources, SYSTEM, checkpoint, event cursor, pending calls, and epoch. Profile `.heap.json` copies are secondary snapshots. A switch back to an earlier model consumes the latest shared snapshot, not that model's stale copy.

A deterministic adapter converts retained entries to the destination Responses, Chat Completions, or Anthropic Messages format. It preserves call/result IDs, messages and corrections, supported images, artifact references, and accessible reasoning text. Parallel calls remain grouped appropriately before results. Plain reasoning is labeled historical reasoning, not confirmed observations. Provider signatures, encrypted reasoning, and redacted thinking are not portable; original native history is archived under `responses/handoffs/`.

The transfer carries the checkpoint, resources, instructions, and epoch; it does not replay retired raw log history or execute recorded calls. On first upgrade to shared run memory, the latest eligible profile snapshot is adopted, including its compacted prefix. Wrong run IDs, unsupported blocks, and unresolved calls fail before replacement. An unresolved call must be reconciled from recorded evidence, never automatically retried. Shared state is written atomically before the profile copy. Provider cache continuity is not guaranteed by a successful transfer.

## Current implementation versus legacy

| Area | Current HEAP path | Legacy or compatibility path |
| --- | --- | --- |
| Routing | `backend/ai_provider.py: AiProvider.ask_with_tools()` delegates to `heap_provider.ask_heap()` when `context_engine == "heap"` | Non-HEAP provider loops remain in `ai_provider.py` |
| Assembly and epochs | `context_heap.HeapSession`, `heap_provider.ask_heap` | `backend/context_builder.py` aliases `backend/alt/context/context_builder.py` |
| Historical memory helpers | HEAP checkpoint produced from retired causal evidence | `backend/context_memory.py` aliases `backend/alt/context/context_memory.py` |
| Pinned processing | `harness_context.load_harness_context()` reads full permanent inputs on the HEAP path | `backend/pinned_context.py` aliases `backend/alt/context/pinned_context.py`; its per-turn projection is a legacy policy |
| Server preparation | HEAP bypasses legacy timeline/output/checkpoint compaction | `build_model_context()` and legacy checkpoint bootstrap remain for non-HEAP runs |

An alias module may still be imported by the server for compatibility. Its filename is not evidence that the legacy assembly algorithm runs on the HEAP path. Existing [context budget notes](model-context-budget.md) include non-HEAP policies; use the engine distinction above when interpreting them.

## Source and verification map

These symbols and local fixture tests substantiate the behavior described here. Tests were inspected against the same source revision; the guide itself does not run them in the browser.

| Claim | Source symbols | Offline regression coverage |
| --- | --- | --- |
| Request regions, memory order, cache endpoints | `heap_provider.ask_heap/make_payload`, `context_stack.build_context_stack`, `frontend/js/context-stack.js` | `tests/test_context_heap.py`: memory changes, prefix endpoints, exact value resolution |
| Discovery, versions, retention and causal suffix | `context_heap.HeapSession.search/compaction_candidate/commit_compaction` | `tests/test_context_heap.py`: repeated discovery, required guides, resource family order, pending calls and atomic failure |
| Shared memory size, revisions and migration | `long_term_memory.LongTermMemoryStore` | `tests/test_long_term_memory.py`: replacement, stale revision, named-note exclusion |
| Transfers and event import | `context_transfer.RunHeapSession/transcode_entries`, `context_events.py` | `tests/test_context_transfer.py`, `tests/test_external_context_events.py`: latest snapshot, parallel call pairs, blocked pending calls, calibration exclusion |
| Default configuration and server routing | `config.AiConfig`, `server.py` HEAP branch and `heap_resources()` | `tests/test_context_heap.py` and `tests/test_context_transfer.py` provider fixtures |

For the detailed contracts, continue with [model context](model-context-contract.md), [model handoff](context-import-and-model-handoff.md), and [provider conversation handling](../providers-and-caching/provider-conversation-contract.md).
