# Context construction

Before every inference, the Harness assembles **constant context → growing HEAP → memory → current state**. The stack below reads **from the base upward** (like in the UI: constant context at the bottom, current state at the top).

**Click a block title** (Constant context, Growing HEAP, Memory or State) to open its explanation in the side panel. Click an individual entry for an example. The tabs below provide the full explanation of each block. Advance one round to see different entry types added to the top of the HEAP while state is refreshed.

<iframe class="dl-diagram dl-context-construction" src="../../context-visual/index.html" title="Interactive context stack with constant context, growing HEAP, memory and fresh state" loading="lazy" height="850"></iframe>

## Context parts

<div class="dl-context-tabs" markdown="1">

<div class="dl-context-tab-list" aria-label="Context blocks" hidden>
<button type="button" id="context-tab-constant-context" data-context-tab="constant-context" aria-controls="context-panel-constant-context">Constant context</button>
<button type="button" id="context-tab-growing-heap" data-context-tab="growing-heap" aria-controls="context-panel-growing-heap">Growing HEAP</button>
<button type="button" id="context-tab-memory" data-context-tab="memory" aria-controls="context-panel-memory">Memory</button>
<button type="button" id="context-tab-state" data-context-tab="state" aria-controls="context-panel-state">State</button>
</div>

<section id="context-panel-constant-context" class="dl-context-tab-panel" markdown="1">

<div id="constant-context" class="dl-context-panel-title" role="heading" aria-level="3">Constant context</div>

The beginning of the request holds the inputs that should remain stable while the agent works:

- **Tools:** the initial callable catalog. Normal HEAP mode starts with available base tools plus `search_tools` and `call_tool`; discovered schemas are added to the HEAP.
- **System instructions:** the Harness operating rules, permanent pinned inputs and stable configuration, including the main operating guidance.
- **Active goal:** the full objective and completion criteria occupy one system slot. Changing, pausing or completing the goal refreshes that slot, so “constant” does not mean the goal can never change.

An ordinary user prompt is appended to the conversation. It is different from the persistent active goal in the system instructions. Tools and system instructions are separate API fields or envelopes, even though the diagram groups them as the stable beginning.

</section>

<section id="context-panel-growing-heap" class="dl-context-tab-panel" markdown="1">

<div id="growing-heap" class="dl-context-panel-title" role="heading" aria-level="3">Growing HEAP</div>

The HEAP is the retained working history. It contains user messages and corrections, model output, paired tool calls and results, and relevant evidence imported from operator actions. A tool call records an attempted operation; its result records the reported outcome. The next live observation establishes current instrument state.

**Resources** are definitions the model needs to work: tool schemas explain arguments, and detailed operating guides explain procedures. They enter the HEAP through [guide selection and tool discovery](guide-and-tool-selection.md).

**Entries are stacked as they arrive, without grouping them by type.** A user prompt may be followed by a discovered schema, a tool exchange, a user correction, a guide, another schema and another tool exchange. This is one possible sequence, not a prescribed order; model messages and imported operator evidence can appear between these entries too. The viewer puts the newest entries at the top.

During ordinary rounds, earlier entries stay in place. Resource votes do not reorder them. Only [compaction](context-compaction.md) can rebuild the older prefix into a selected resource base and historical checkpoint; recent evidence keeps its chronological order.

</section>

<section id="context-panel-memory" class="dl-context-tab-panel" markdown="1">

<div id="memory" class="dl-context-panel-title" role="heading" aria-level="3">Memory</div>

A small **run-local scratchpad** carries durable facts between turns of the current experiment. It is limited to **1,000 estimated tokens**; a new run starts empty. Its latest text is read before every inference and placed after the HEAP, without caching this block.

For example, it can preserve a confirmed calculation or an operator preference. Live positions, temporary plans and transcripts belong in state or history. The agent replaces the block using `long_term_memory_edit(content, expected_revision)`; the revision prevents an older edit from overwriting a newer one. An empty replacement clears it.

The scratchpad is different from both permanent system instructions and the checkpoint summarizing a particular run. Current state and newer user instructions take precedence over remembered facts.

</section>

<section id="context-panel-state" class="dl-context-tab-panel" markdown="1">

<div id="state" class="dl-context-panel-title" role="heading" aria-level="3">State</div>

The final block is rebuilt before every inference from an independent read-only observation of the instrument. It includes selected hardware values, plan and execution information, droplets, and the pending objective and event-wait references.

It replaces the previous live snapshot instead of making the model reconstruct the present from old tool results. Failed observations remain unknown; a failed read is not replaced with a cached value or a synthetic empty inventory. Applied droplet footprints describe the digital twin, not camera-confirmed liquid positions.

</section>

</div>

## What changes from one round to the next?

| Part | Ordinary round | Boundary or explicit change |
| --- | --- | --- |
| Constant context | Reused in the same order | The active-goal slot can refresh after a goal change |
| Growing HEAP | Append messages, resources and complete tool exchanges | [Compaction](context-compaction.md) creates a new resource base and historical checkpoint |
| Memory | Read the latest saved block | An explicit memory edit replaces it |
| State | Obtain and send a fresh snapshot | Always refreshed independently of history |

This ordering keeps changing inputs at the end, giving the earlier prefix an opportunity for [cache reuse](prompt-caching.md).

??? note "DGX uses the same overall structure with eager resources"

    The DGX provider sends the full available tool catalog and detailed guides at run start. It does not use deferred `search_tools`/`call_tool` discovery or per-round guide declarations. The growing history, compaction epochs, memory and fresh-state tail still apply.

For event subscriptions and wakeups, see [Event observers](event-observers.md).
