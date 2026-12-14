# Context compaction

The Harness makes **two decisions: when to compact and what to keep**. As an experiment proceeds, messages, tool calls and results, discovered tool schemas and operating guides accumulate in the **HEAP**.

## When does compaction start?

Before each inference, the Harness checks the estimated size of the **complete request**: instructions, HEAP, memory, state and images. Three values determine when compaction starts:

| Value | Meaning | Default |
| --- | --- | --- |
| **Input limit** | The maximum input size the Harness allows for the selected profile | **130,000 tokens** |
| **Reserved margin** | Space left free to avoid filling that limit | **16,000 tokens** |
| **Compaction threshold** | The point at which the Harness attempts compaction | **100,000 tokens** |

With these defaults, compaction starts at **100,000 tokens**. Leaving 16,000 tokens free under the 130,000-token limit would allow an input of 114,000 tokens, but the configured threshold of 100,000 is reached first.

If you configure a smaller input limit, the Harness can compact earlier. The reserved margin is one eighth of that limit, rounded down, with a minimum of 4,000 and a maximum of 16,000 tokens.

<div class="dl-context-config" markdown="1">

!!! info "Where to configure these values"

    Edit the existing `[ai]` section of your private `config.toml`:

    ```toml
    [ai]
    max_context_tokens = 130000
    heap_compact_tokens = 100000
    ```

    `max_context_tokens` sets the shared input limit; a model profile can lower it. `heap_compact_tokens` sets the compaction threshold. The margin is calculated automatically. Defaults are defined in `AiConfig` in `backend/config.py`.

</div>

## What happens during compaction?

**Only the HEAP is reorganized.** Constant context stays in place. The Harness:

1. **Sets aside recent activity to keep it complete.** It protects the latest five interaction groups, including their calls, results and interleaved messages and resources.
2. **Selects guides and tool schemas.** It first keeps the definitions needed by that recent activity and the currently selected guides. For the remaining resources, it uses utility votes and the available space.
3. **Summarizes older history.** A model generates a **checkpoint** combining the older interactions with any previous checkpoint. It preserves constraints, confirmed results, failures and unresolved work.
4. **Builds the new HEAP:** retained tool schemas → retained guides → checkpoint → recent activity.
5. **Checks the complete request again.** It reads the latest memory, refreshes current state and checks the rebuilt request's size. If it still does not fit, it stops with a diagnostic before another normal inference.

<iframe class="dl-diagram dl-context-compaction" src="../../context-visual/compaction.html" title="Before and after: compact only the HEAP into retained resources, a checkpoint and recent exchanges" loading="lazy" height="850"></iframe>

The result includes **recent activity without summarization**, as well as the checkpoint and retained resources. The complete history remains saved on disk. The checkpoint describes past events; current instrument state is observed separately.

## How do votes select resources?

Votes select **resource definitions**. Loading a guide or discovering a tool schema gives it a utility vote. Selecting it again adds another vote without appending another full copy into the HEAP. Calling a discovered tool also adds a vote to its schema.

Among optional resources, definitions with more votes take priority if they fit. The budgets are separate: **8,000 estimated tokens for tool schemas** and **12,000 for guides**. Required definitions are protected even if they have few votes or exceed those budgets.

After a successful compaction, votes reset and accumulate again until the next one. Omitted resources can be requested again. See [Guide and tool selection](guide-and-tool-selection.md) for how they enter the HEAP.

??? note "Exact rules and implementation"

    If $C$ is the input limit, $H$ is `heap_compact_tokens`, and $R$ is the reserved margin, the actual trigger is:

    $$
    T = \min(H,\; C-R)
    $$

    Equal resource scores prefer smaller definitions, then the resource key. A fitting previous optional base stays if the proposed score improvement is at most 10%.

    The checkpoint prompt requests at most 2,500 tokens; validation rejects more than 3,000. Compaction cannot commit with pending tool calls. Protected recent evidence is not truncated and hardware actions are not replayed.

    The implementation is in [`context_heap.py`](https://github.com/franxi2953/droplogic-harness/blob/main/backend/context_heap.py) and [`heap_provider.py`](https://github.com/franxi2953/droplogic-harness/blob/main/backend/heap_provider.py).

Continue with [Prompt caching](prompt-caching.md), or return to [Context construction](context-construction.md).
