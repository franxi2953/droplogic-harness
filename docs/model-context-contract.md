# Model Context Contract

The harness owns context assembly and the same state-authority rules for all
providers. Claude Messages uses a cached conversation prefix plus a replaceable
state suffix; Responses and Chat Completions use the same replaceable current
state suffix after each tool round. See
[Claude caching](anthropic-prompt-caching.md) for ordering, compaction and billing.

## Priority order

Each reasoning round must interpret these sections in priority order. This is
semantic priority, not necessarily their physical position in the request.
For Claude, only the final `CURRENT_STATE` block is authoritative; selected guides
appear once in the same replaceable suffix, outside the cached conversation
prefix. Changing the selected guides does not invalidate that prefix.
The same replaceable suffix is refreshed after each MCP tool round, and the
current state block is kept at the end of the model input so changing droplet
positions and statuses supersede older snapshots.

1. `CURRENT_STATE_ESSENTIAL`
   - Fresh MCP/runtime health and loaded-system facts.
   - A lifecycle invariant stating whether initialization already completed.
   - `HARDWARE`: observed module state, matching the State panel: system,
     stage, matrix, microscope, camera, light, temperature, visualizers and queues
     when available.
   - `TIMELINE`: `PLAN`, `EXECUTOR`, `DROPLETS` and any observed routine/wait
     state. Each section retains `observed_at`, `source`, `value` and applicable
     `work_scope` provenance. `DROPLETS.value` includes a refreshed `active_droplets` inventory
     with IDs, origin/top-left positions, targets, compact geometry, status,
     names, descriptions, parent IDs, and `verified` state when MCP supplies
     them. `verified` is `true` when the latest visual check found the droplet,
     `false` when it did not, and `null` when unchecked or invalidated. Historical or
     omitted records remain available through `droplets_summary` or
     `droplet_info`.
2. `COMPLETED_STEPS`
   - A bounded chronological ledger of successful, meaningful tool calls in the
     current harness run.
   - Each entry contains its timestamp, tool name, compact arguments, compact
     outcome. Arguments and outcomes have small bounded projections, not nested
     runtime snapshots or copies of the model's reasoning.
   - Tool results are evidence; a successful planning call is not proof of execution.
3. `PENDING_OBJECTIVE`
   - The active harness goal, or the current user request when no goal exists.
   - The goal remains the completion criterion until the harness records it as
     complete or clears it.
   - The full active text is sent once in the `SYSTEM` `ACTIVE_GOAL` slot (or
     `CURRENT_USER_REQUEST` for a one-off request); `PENDING_OBJECTIVE` carries
     `objective_reference` instead of a second full copy. A `goal_updated` event
     replaces that SYSTEM slot on the next request and remains as historical
     evidence.
   - Goals are limited by `ai.goal_max_chars` (6,000 by default). At run start,
     the measured tokens of the initial goal are added to `ai.system_token_limit`
     and that SYSTEM budget remains fixed for the HEAP session.
4. `LATEST_TOOL_RESULT`
   - The latest causal result, including exact error/retry fields such as
     `required_next_tool` and `recommended_status_call`.
5. `HISTORICAL_TIMELINE`
   - Timestamped past events for causality and audit.
   - Historical state never overrides `CURRENT_STATE_ESSENTIAL`.

## Plan and execution boundaries

`CURRENT_STATE` schema 5 replaces `CURRENT_STATE_ESSENTIAL.machine` with
`HARDWARE` and `TIMELINE`. The underlying hardware state, MCP replies and
append-only event log keep their existing formats.

`TIMELINE.PLAN.value` contains a deterministic index read from existing plan
events/actions, including compact `recent_events` when that is all MCP provides.
It retains the last 15 complete task entries, without a separate character cap
that would reduce that count. Each task has `action`, an inclusive `[start,end]`
frame range and any droplet IDs. Geometry and trajectories are not copied.
`omitted_prefix` records the range and count of older omitted tasks; it removes
only descriptions from the snapshot, never actual plan frames. If an upstream
status tool omitted events without their ranges, `omitted_prefix.frames` is
`null`. `task_index_available=false` means the metadata was not supplied;
an empty list with that flag is not proof of an empty plan.

Frame indices start at zero. `total_frames` is a count and `planned_through` is
the last planned index (`null` for zero frames). `EXECUTOR.value.last_executed_frame`
and `PLAN.value.executed_through` identify the last applied frame. Applied-frame
metadata takes precedence over legacy `frames_executed` counts; `current_frame`,
`last_frame` and progress are never treated as proof of application. A null
cursor with `execution_cursor_known=true` means no frame has been applied;
with false it is unknown. Known mismatching plan IDs invalidate the cursor
for the current plan.

`pending_frames` is the inclusive pending range, `[]` when none remain, or
`null` when the cursor or total frame count is unknown. For example, a plan of
11 frames whose last applied frame is 9 has `planned_through=10`,
`executed_through=9`, and `pending_frames=[10,10]`. A 100% executor progress value
for an earlier segment does not prove that newly appended frames executed.
Likewise, `planning_success` and `targets_reached` describe intent, not physical
execution. The permanent Harness instructions explain these semantics to the model.

`_dashboard_conversation` is omitted from model snapshots. Turn identity remains
in sessions, tool-result temporal annotations, telemetry and response context;
state supersession remains part of the permanent instructions.

## Long-term memory

`LONG_TERM_MEMORY` is a small persistent block shared by all Harness runs.
It is reserved for durable, high-value facts such as confirmed calculations,
operator decisions, and stable constraints. The agent must keep notes to a few
factual lines and must not store live state, plans, routine observations,
transcripts, or debug logs. The block is part of the stable pinned context and
may be reused by provider prompt caching; live MCP state always wins when they
conflict. The `long_term_memory_*` tools are explicit and should be used
sparingly, with revision checks for updates and deletion.

## DGX round summaries

The DGX gateway may return a descriptive title and one-sentence round summary.
That text remains in the original reasoning events and transcript, not copied into
every `COMPLETED_STEPS` entry. The current-state ledger contains only timestamped,
confirmed calls with bounded arguments/outcomes. This avoids carrying pre-action
reasoning and obsolete machine descriptions into the authoritative state block.

There is no separate unbounded gateway memory in the harness. The full event
log remains in `events.jsonl`, while the ledger is rebuilt from that run's
events and therefore resets when a new harness run starts.

## Compaction rules

When the complete provider request approaches the configured context limit, the
harness removes information in this order:

1. Old verbose tool outputs and duplicate MCP envelopes.
2. Superseded read-only snapshots.
3. Old transcript turns and detailed historical events.
4. Lower-priority detailed guide expansions.

The active objective, essential current state, compact confirmed-step ledger,
latest causal tool result, system instructions, and tool schema have priority.
The append-only run log and context-capture artifacts are not modified by model
context compaction.

Compaction removes complete causal exchanges (including parallel tool batches),
not individual messages that could leave orphaned tool results. Signed thinking
and opaque reasoning are not shortened. The latest complete exchange is protected;
if the protected core cannot fit, the request fails before network submission.
Compaction targets about 70% of the full request ceiling to leave growth room.
Results are compacted before first submission; old results are not rewritten on
every round. Cache misses are logged, but do not trigger extra compaction.

## Guide-only response recovery

Guide correction accompanies normal work; it never asks for a metadata-only
answer. A required per-tool guide is added without erasing the agent's remaining
ranked selection; the existing priority budget can still omit lower-priority
entries and records which ones. For all transports, an empty or guide-only final
response with an active goal and no event continuation receives up to two
continuation requests. These never replay executed tools, do not force a specific
action, and never infer goal completion. Genuine user questions/blocker messages
and armed waits are not retried. Exhaustion is a visible error with the goal left
active. Model requests, captures, usage and retry attempts remain recorded.

## Example

```json
{
  "CURRENT_STATE_ESSENTIAL": {
    "facts": {
      "system_loaded": {"value": true, "observed_at": "..."}
    },
    "lifecycle": {
      "initialization_completed": true,
      "initialization_tool": "load_system",
      "matrix_reset_confirmed": true,
      "do_not_repeat_initialization": true
    },
    "HARDWARE": {
      "stage": {"value": {"position": {"X": 1200, "Y": 800}}},
      "matrix": {"value": {"voltage_status": {"display": "90 V"}}}
    },
    "TIMELINE": {
      "EXECUTOR": {"value": {"last_executed_frame": 499, "frames_executed": 500,
                              "execution_cursor_known": true}},
      "PLAN": {"value": {
        "frame_index_base": 0, "ranges_are_inclusive": true,
        "total_frames": 755, "planned_through": 754, "executed_through": 499,
        "execution_cursor_known": true, "pending_frames": [500, 754],
        "task_index_available": true,
        "tasks": [{"action": "move", "frames": [500, 754], "droplet_ids": [5]}],
        "omitted_prefix": {"frames": [0, 499], "task_count": 15}
      }},
      "DROPLETS": {"value": {
        "active_droplet_ids": [5, 6, 7, 9, 10],
        "active_droplets": [
          {"id": 5, "top_left_corner": [60, 60], "shape_dimensions": [2, 2],
           "shape_cell_count": 4, "name": "template", "parent_ids": []}
        ],
        "inventory_complete": true
      }}
    }
  },
  "COMPLETED_STEPS": {
    "steps": [
      {
        "tool": "load_system",
        "ok": true,
        "observed_at": "...",
        "arguments": {"system": "boxmini", "reset_matrix": true},
        "outcome": {"ok": true}
      }
    ]
  },
  "PENDING_OBJECTIVE": {
    "status": "active",
    "objective_reference": "ACTIVE_GOAL"
  },
  "LATEST_TOOL_RESULT": {
    "tool": "execution_wait_status",
    "ok": true,
    "result": {"completed": true, "current_frame": 500}
  }
}
```

`PENDING_OBJECTIVE.status` is `active` only for an explicit harness goal. A one-off chat prompt uses `request` and does not require `dashboard_complete_goal` or a goal handoff to finish the turn.
For a one-off prompt matching the current request, `objective_reference` is
`CURRENT_USER_REQUEST` instead.
