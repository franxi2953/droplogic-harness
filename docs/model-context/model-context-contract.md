# Model Context Contract

The harness owns context assembly and the same state-authority rules for all
providers. Claude Messages uses a cached conversation prefix plus a replaceable
state suffix; Responses and Chat Completions use the same replaceable current
state suffix after each tool round. See
[Claude caching](../providers-and-caching/anthropic-prompt-caching.md) for ordering, compaction and billing.

## Authoritative state refresh

Immediately before each model inference, the dashboard awaits an independent,
read-only [DropLogic](https://github.com/franxi2953/DropLogic/tree/main) polling pass. It works for every provider and both context
engines. These reads are silent: no agent tool event, result message or full
payload is appended to the conversation. Only the selected CURRENT_STATE fields
are sent. MCP is not started automatically by observation.

| Source | Selected state |
| --- | --- |
| `runtime_status()` | System load/name, timeline paused state, queue health |
| `state_summary()` | `system.state`: stage, matrix, imaging, lights, temperature |
| `matrix_voltage_status()` | Measured matrix voltage channels |
| `execution_status_summary(include_visualizers=True)` | Executor applied cursor/footprints, planning job, execution wait, visualizers |
| `droplets_summary(detail="full", active_only=False)` | Fresh registry identities, geometry, registered positions and requested targets |
| `plan_summary(detail="full")` | Current full plan events and inclusive frame spans; projected to 15 tasks / 800 chars |
| `temperature_routine_status()` | Current thermal routine |

`system.state` does not contain the logical plan, droplet registry or executor;
those belong to `system.advanced_drop`. Cached scenes, recording timelines, agent
tool results and attached `current_state_plan` event fields are not fallback
sources at inference boundaries. Partial read failures set `state_error` and
leave affected values absent/unknown; healthy independent surfaces remain usable.
No old cached plan or empty synthetic inventory replaces a failed read.

`DROPLETS.members` contains applied footprints when available, augmented with
fresh `registered_position` and `registered_target`. `planned_target` is the
endpoint of the existing plan, which can differ from a newly registered request.
`registered_members` exposes registered/planned droplets without applied
footprints. `members=null` means applied inventory unavailable; `members=[]`
means a confirmed empty inventory. Applied footprints are digital twin
predictions, not camera detections.

Run objectives, armed waits and historical work provenance still come from
Harness lifecycle events. They describe this run, not current physical state.
The refactor does not change conversation compaction, discovery or providers'
model/tool selection.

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
   - `HARDWARE` contains selected operational module values, directly, without
     `value` wrappers, repeated timestamps, sources or internal availability flags.
     System health/load state appears once in `HARDWARE.system`.
   - `TIMELINE` contains the plan index, executor cursor and active droplets.
     `work_scope` preserves the distinction between inherited state, a reset and
     actual actions in this run.
   - `current_time` is the single snapshot timestamp. A failed live observation
     adds `state_error`; healthy observation metadata is omitted.
2. `COMPLETED_STEPS`
   - Legacy transports keep a count and last tool name only. HEAP transports omit
     it because successful calls and results already live in the transcript.
3. `PENDING_OBJECTIVE`
   - The active goal or one-off request, with its status and a reference to the
     complete objective in `SYSTEM_ACTIVE_GOAL` or `CURRENT_USER_REQUEST`.
   - Goal text is not duplicated in the state. Goals are limited by
     `ai.goal_max_chars` (6,000 by default); initial goal tokens are added to the
     fixed SYSTEM budget at run start.
4. `ACTIVE_EVENT_WAITS`
   - A list of pending subscriptions with event types, nonempty filters/conditions,
     continuation instruction and expiry. Repeated waits include remaining triggers.
     `[]` means no automatic continuation is armed.
   - Interpretation belongs in permanent Harness instructions; count, listening
     timestamps and explanatory semantics are not repeated in every snapshot.
Tool outcomes and failure diagnostics stay in paired conversation/HEAP results.
They are not copied into CURRENT_STATE or used to reconstruct its live values.

## Selected model state and internal observations

The internal schema-6 state retains timestamps, sources, availability and cursor
flags to reconcile observations, reject older data and distinguish unknown from
empty. `current_state_for_model` explicitly selects the facts sent to the model.
It does not alter raw MCP state, event logs, tool results, compaction or UI state.
All provider wire formats use the same selection through `current_state_message`.

Matrix voltage keeps the measured `voltage_values` once, rather than duplicating
`voltage`, `state_voltage`, count, display and equality flags. A failed query is
represented by null values plus `voltage_error`; a configured-only fallback uses
`configured_voltage`, so configuration cannot masquerade as a measurement.
Dimensions use `shape` once. Imaging field aliases become one channel, exposure
and gain. Queues keep the total pending count and actual worker errors, without
repeating each healthy idle queue. Stage motion configuration and healthy runtime
flags remain available through targeted tools when needed.

BoxMini's cached `temperature.current=-1` and `target=-1` are unset defaults and
become null; an actual measured current value remains intact. This rule is scoped
to BoxMini, not every temperature controller.

## Plan and execution boundaries

`TIMELINE.PLAN.tasks` is a deterministic index from existing event/action metadata.
It retains up to 15 recent complete tasks within an 800-character index,
including any omitted-prefix metadata.
Each has `action`, inclusive zero-based `frames=[start,end]` and any droplet IDs.
`omitted_prefix` omits older descriptions, never actual plan frames. Unknown
upstream omitted ranges remain null. `tasks=null` means no index was supplied;
`tasks=[]` means a supplied index has no tasks. No `task_index_available` flag is
sent to the model.

`total_frames` is a count; `planned_through` is the last planned index.
`EXECUTOR.last_executed_frame` is the only execution cursor in the wire snapshot,
or null without a confirmed cursor. Internal applied-frame evidence takes priority
over legacy counts; progress, `current_frame` and last attempted frames never
prove application. Mismatching plan IDs invalidate the cursor.

For an 11-frame plan with last applied index 9, `planned_through=10` and
`EXECUTOR.last_executed_frame=9` show that frame 10 remains pending. There is no
second cursor or `execution_cursor_known` flag in PLAN, nor repeated pending range.
The permanent instructions explain this and warn that a null cursor does not prove
completion, planning success does not prove execution, and old progress can refer
to an earlier segment.

`DROPLETS.members=null` means unavailable; [] means known empty. Records
retain identity, meaningful geometry, applied/registered positions and planned
targets, without duplicate active ID lists, inventory counts or budgets. Missing
members are identified by `missing_ids`. Applied positions predict plan execution,
not camera detection. Compact last verification retains its position/frame and
whether it was simulated; the permanent guide explains its scope.

`_dashboard_conversation` is omitted from the model snapshot. Turn identity and
observation timestamps stay in sessions, telemetry, paired tool results and logs.

## Long-term memory

`LONG_TERM_MEMORY` is a small persistent block private to the current Harness run.
A new run starts empty. Its replaceable content is limited to 1,000 estimated tokens and is attached just
before `CURRENT_STATE`. `long_term_memory_edit` replaces the complete block
using the displayed revision (empty content clears it); it does not rewrite the
HEAP, system instructions, tool schemas, or live state.
It is for short, standalone durable phrases such as confirmed calculations,
operator preferences, decisions, and stable constraints. It is attached in the
replaceable suffix immediately before `CURRENT_STATE`, not embedded in the
stable prefix or append-only HEAP. The agent must not store live state, plans,
routine observations, transcripts, or debug logs. Current state, active goals,
and newer user instructions take priority over memory.

## DGX round summaries

The DGX gateway may return a descriptive title and one-sentence round summary.
That text remains in the original reasoning events and transcript, not copied into
the state. Confirmed calls and their outcomes remain in the HEAP and event log. This avoids carrying pre-action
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

## Synthetic example

```json
{
  "current_time": "2000-01-01T00:00:00Z",
  "CURRENT_STATE_ESSENTIAL": {
    "HARDWARE": {
      "system": {"mcp_running": true, "loaded": true, "name": "boxmini"},
      "stage": {"position": {"X": 1200, "Y": 800}},
      "matrix": {"shape": [128, 128], "active_count": 4, "voltage_values": [60, 56, 0]},
      "temperature": {"current": 29.54, "target": null}
    },
    "TIMELINE": {
      "paused": false,
      "EXECUTOR": {"is_executing": false, "last_executed_frame": 499, "work_scope": "current_run"},
      "PLAN": {
        "total_frames": 755, "planned_through": 754,
        "tasks": [{"action": "move", "frames": [500, 754], "droplet_ids": [5]}],
        "omitted_prefix": {"frames": [0, 499], "task_count": 15},
        "work_scope": "current_run"
      },
      "DROPLETS": {
        "members": [{"id": 5, "executed_position": [60, 60],
                             "registered_target": [60, 90], "planned_target": [60, 80], "shape_dimensions": [2, 2], "name": "template"}],
        "work_scope": "current_run"
      }
    }
  },
  "PENDING_OBJECTIVE": {"status": "active", "objective_reference": "SYSTEM_ACTIVE_GOAL"},
  "RUN_CONTEXT": {"execution_mode": "new_run_continuation", "completed_execution_in_current_run": true},
  "ACTIVE_EVENT_WAITS": []
}
```

`PENDING_OBJECTIVE.status` is `active` only for an explicit harness goal. A one-off chat prompt uses `request` and does not require `dashboard_complete_goal` or a goal handoff to finish the turn.
For a one-off prompt matching the current request, `objective_reference` is
`CURRENT_USER_REQUEST` instead.

## Retained HEAP resources and viewer labels

At each HEAP compaction boundary, retained tool schemas form one contiguous
block, followed by retained Harness guides. Scores choose the survivors within
the budgets. Surviving order within each family stays stable; recent native
exchanges keep their chronological order. No request is rearranged just for the
viewer. The stack draws that exact submission order from bottom to top.

Retained `TOOL_SCHEMA: <name>` and `HARNESS_GUIDE: <path>` messages retain their
semantic labels even when the transport uses `role=user`, including older
captures without HEAP hints. Responses cache fallback captures preserve the
HEAP metadata, resource scores and conversation identity.

The editable scratchpad is private to each run and limited to 1,000 estimated tokens.
Named shared notes have no store API or agent tools and legacy named notes are
never attached or promoted into the scratchpad. Researcher handoff notes use
`run_note_*` and stay inside the corresponding run's `notes/` directory.
