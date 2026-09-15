# Model Context Contract

The dashboard owns provider-agnostic context assembly. The same ordering and
compaction rules apply to Responses, Chat Completions, Anthropic Messages, and
the DGX gateway.

## Priority order

Each reasoning round receives these sections in priority order:

1. `CURRENT_STATE_ESSENTIAL`
   - Fresh MCP/runtime health and loaded-system facts.
   - A lifecycle invariant stating whether initialization already completed.
   - Compact executor, plan, droplet, visualizer, view, temperature, and routine
     state.
2. `COMPLETED_STEPS`
   - A bounded chronological ledger of successful, meaningful tool calls in the
     current dashboard run.
   - Each entry contains its timestamp, tool name, compact arguments, compact
     outcome, and optional reasoner title/summary.
   - Tool results are evidence. Reasoner text is orientation only.
3. `PENDING_OBJECTIVE`
   - The active dashboard goal, or the current user request when no goal exists.
   - The goal remains the completion criterion until the dashboard records it as
     complete or clears it.
4. `LATEST_TOOL_RESULT`
   - The latest causal result, including exact error/retry fields such as
     `required_next_tool` and `recommended_status_call`.
5. `HISTORICAL_TIMELINE`
   - Timestamped past events for causality and audit.
   - Historical state never overrides `CURRENT_STATE_ESSENTIAL`.

## DGX round summaries

The DGX gateway may return a descriptive title and one-sentence round summary.
The dashboard associates that text with the confirmed tool result for the same
round and stores it in `COMPLETED_STEPS.reasoner_orientation`. This preserves the
useful "what I was doing" cue without trusting narrative text as machine state.

There is no separate unbounded gateway memory in the dashboard. The full event
log remains in `events.jsonl`, while the ledger is rebuilt from that run's
events and therefore resets when a new dashboard run starts.

## Compaction rules

When the complete provider request approaches the configured context limit, the
dashboard removes information in this order:

1. Old verbose tool outputs and duplicate MCP envelopes.
2. Superseded read-only snapshots.
3. Old transcript turns and detailed historical events.
4. Lower-priority detailed guide expansions.

The active objective, essential current state, compact confirmed-step ledger,
latest causal tool result, system instructions, and tool schema have priority.
The append-only run log and context-capture artifacts are not modified by model
context compaction.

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
    "machine": {
      "executor": {"value": {"current_frame": 500, "total_frames": 500}},
      "plan": {"value": {"frame_count": 755}},
      "droplets": {"value": {"active_droplet_ids": [5, 6, 7, 9, 10]}}
    }
  },
  "COMPLETED_STEPS": {
    "steps": [
      {
        "tool": "load_system",
        "ok": true,
        "reasoner_orientation": {"title": "Initialize BoxMini"}
      }
    ]
  },
  "PENDING_OBJECTIVE": {
    "status": "active",
    "objective": "Continue the protocol ..."
  },
  "LATEST_TOOL_RESULT": {
    "tool": "execution_wait_status",
    "ok": true,
    "result": {"completed": true, "current_frame": 500}
  }
}
```
