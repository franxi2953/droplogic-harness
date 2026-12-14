# Guide and tool selection

The agent loads detailed resources **when it needs them**. Guides explain **how to work**; tool schemas explain **what can be called and which arguments it accepts**. Both enter the growing HEAP.

<div class="dl-context-tabs dl-selection-tabs" markdown="1">

<div class="dl-context-tab-list" aria-label="Guide and tool selection" hidden>
<button type="button" id="selection-tab-guides" data-context-tab="guide-selection" aria-controls="selection-panel-guides">Guide selection</button>
<button type="button" id="selection-tab-tools" data-context-tab="tool-discovery" aria-controls="selection-panel-tools">Tool discovery</button>
</div>

<section id="selection-panel-guides" class="dl-context-tab-panel" markdown="1">

<p class="dl-selection-label">Operating procedure</p>

## Guide selection

Operating guides are **specific to each hardware system**. The current BoxMini setup provides **14 detailed guides**, covering startup, calibration, droplet handling, planning, imaging, temperature and recovery.

These guides live in DropLogic's [`mcp/context/boxmini/agent-guide/`](https://github.com/franxi2953/DropLogic/tree/main/droplogic/mcp/context/boxmini/agent-guide). The Harness combines them with its own BoxMini operating layer in [`context/boxmini/`](https://github.com/franxi2953/droplogic-harness/tree/main/context/boxmini).

1. **Choose** the relevant guide paths from the catalog.
2. **Declare** them with `NEXT_GUIDES` alongside the agent's response.
3. **Load** the complete guides into context before the operation.

```text
NEXT_GUIDES: ["agent-guide/06-planning-execution-rhythm.md"]
```

The Harness reads and appends the selected guides. If an operation needs a missing guide, it returns `harness_guides_required` without executing it. The agent can also read a guide with `read_context_file`.

</section>

<section id="selection-panel-tools" class="dl-context-tab-panel" markdown="1">

<p class="dl-selection-label">Callable interface</p>

## Tool discovery

The current DropLogic MCP catalog exposes **92 tools to the control agent**, covering state inspection, droplet operations, imaging, temperature and recovery. The Harness adds its own tools for goals, memory and reporting.

**The full catalog stays with the host; its schemas are not all loaded into model context.** Normal HEAP mode starts with five available base tools plus `search_tools` and `call_tool`. Discovery returns **up to three schemas per search by default**, capped at five. Further searches can add more as work proceeds.

1. **Search** with `search_tools`, using a task description or exact tool name.
2. **Read** the returned schemas: tool names, descriptions and arguments.
3. **Call** the selected tool through `call_tool(name, arguments)`.

For example, to inspect the current system state:

```text
search_tools(query="state_summary", limit=1)
          ↓ state_summary schema
call_tool(name="state_summary", arguments={})
```

The Harness checks that the matching schema is loaded and validates the supplied arguments before dispatching the call.

</section>

</div>

## What happens after loading?

1. **Keep one copy in the HEAP.** Loaded guides and discovered tool schemas remain in the part of the context called the **growing HEAP**, with at most one full copy of each loaded resource version.
2. **Reuse and add a utility vote.** Requesting an already loaded schema or re-selecting a loaded guide adds a vote to its reuse score instead of loading another full copy. Dispatching a tool also adds a vote to its schema. Tool calls and their results still append as new history.
3. **Select what survives compaction.** These votes help decide which optional guides and schemas to **retain or remove when the context is compacted**. Required definitions are protected first. A removed resource can be requested again if needed.

See [Context construction](context-construction.md#growing-heap) for where resources sit in the stack, and [Context compaction](context-compaction.md#how-do-votes-select-resources) for how votes and requirements determine retention.

**Implementation guidance.** We follow the on-demand discovery approach described in Anthropic's [*Introducing advanced tool use on the Claude Developer Platform*](https://www.anthropic.com/research/advanced-tool-use), under **Tool Search Tool**. The Harness implements its own catalog search and schema loading through `search_tools` and `call_tool`, adapting the approach across providers. See also Anthropic's [tool search documentation](https://platform.claude.com/docs/en/agents-and-tools/tool-use/tool-search-tool).

**DGX:** the full tool catalog and detailed guides are supplied at run start, so this provider does not use deferred discovery or `NEXT_GUIDES` selection.
