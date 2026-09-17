# Dashboard event observers

Dashboard owns waiting and continuation scheduling. DropLogic MCP owns physical
operations and their observable status. The model decides which outcome matters,
arms a subscription, and ends its turn. An observation never invokes a model
unless it matches an armed subscription (or that subscription times out).

## Sources and operation identity

`backend/state_events.py:STATE_SOURCES` is the source registry. Execution,
execution waits, temperature routines, melting captures and planning jobs have
terminal events. Temperature, timeline, runtime, logical plan, droplets, matrix
hash, visualizers, health, and any summarized MCP state path support
`state_changed` events and field comparisons. This is extensible by
registering another read-only status source; arbitrary model-specified tools
cannot be executed by observers.

Start-tool results are decorated with `dashboard_operation` containing an
operation ID, exact terminal/error event names, and the filter to subscribe with.
The monitor stores the originating run and native `execution_id`, `wait_id`,
`routine_id` or `job_id`. A different native ID produces
`operation_monitor_failed`, never success for the previous operation. Each actual
executor start/resume gets an execution ID. Pending observers are independent of
the selected browser run and do not require an open WebSocket.

The backend probes sources once per second, sharing identical reads within a
tick. Probes do not become `mcp_tool_result` messages or model rounds. Three
failed reads, with increasing retry delays, produce a monitor failure. This
adapter can later consume native MCP notifications without changing the model
tool or event contract. It observes sampled changes, not every transient hardware
transition: a condition shorter than the sample interval can be missed. It is
not a hardware interlock. Persistent job terminal statuses remain observable.

## Model contract

After `start_temperature_routine`, for example:

```json
{
  "event_types": ["temperature_routine_finished", "operation_monitor_failed"],
  "filter": {"operation_id": "<ID returned by the start tool>"},
  "instruction": "Check the final temperature/hold outcome, then continue this goal.",
  "timeout_seconds": 1200
}
```

Pass this to `dashboard_wait_for_event`, emit `NEXT_GUIDES`, and end the turn.
Terminal means ended, paused, cancelled, or failed; inspect `ok`, `completed`,
`reason` and `state`. The model must still verify the objective and explicitly
call `dashboard_complete_goal`. Subscriptions bound to a goal are cancelled if
that goal is replaced or completed.

For a threshold, use an observed state field with its actual MCP name:

```json
{
  "event_types": ["state_changed"],
  "watch": {"source": "temperature"},
  "conditions": [{"path": "state.value.current", "op": "gte", "value": 30}],
  "instruction": "The measured threshold was observed; decide the next step.",
  "timeout_seconds": 900
}
```

All conditions must match. Supported operators are `eq`, `ne`, `gt`, `gte`,
`lt`, `lte`, and `changed`. A watched initial sample can satisfy a level
condition immediately; `changed` compares subsequent values. Threshold crossing
alone does not prove settling or a completed thermal hold. Prefer the routine's
terminal event for that. Multiple waits can coexist, up to the existing run
limit. One-shot is the default; repeating waits have a bounded trigger count.

## Races, failure and restart

Events recorded during the same agent turn before arming are returned immediately.
An independent timer wakes expired subscriptions even when no other events arrive.
Observer errors wake operation-bound subscriptions even when their success
condition is false. Timeout and observer loss consume repeating subscriptions.

`runs/.event-observers.json` is an atomically replaced checkpoint of active
monitors, subscriptions across runs, and pending continuations. `events.jsonl`
retains append-only lifecycle/transition evidence. The continuation outbox is
acknowledged when the next agent turn starts; after a restart, undelivered turns
are queued again. Delivery is at-least-once across a process crash; it does not
claim transactional exactly-once hardware execution. Native operation IDs detect
a replaced MCP runtime/operation and fail closed as an observation failure.

The existing same-run continuation restores the objective, current state,
history, and latest selected guides. A wakeup is not a new user protocol request.

## Context and MCP-only clients

Raw transitions remain in `events.jsonl`. Model history retains only the most
recent `state_changed` per operation, plus terminal/error events. `CURRENT_STATE`
contains the latest observed operations and pending conditions. This prevents
backend monitoring from recreating the old polling-token problem. Existing
read-only status compaction keeps only the latest tool observation; no raw log
or evidence is deleted, and no cache prefix is rewritten on each monitor tick.

MCP-only clients do not need Dashboard or these orchestration tools. They use
`execution_wait_status(wait_seconds=recommended_wait_seconds)` and status/timing
recommendations for planning and temperature. A stale completed wait is reported
as `previous_wait` when a newer executor is active; `running`/`completed` describe
the selected `wait_scope`. A bounded timer actually waits even when there is no
background wait thread. The dashboard guide gives event subscriptions priority
over the MCP-only polling instructions.

## Verification

`tests/test_state_events.py` exercises many progress samples with one wakeup,
fast completion before subscribe, failed temperature routines, operation/run
replacement, threshold and changed conditions, timeout without external events,
retry exhaustion, persisted subscriptions/outbox, and context projection.
DropLogic's `tests/test_execution_wait_observation.py` reproduces the original
stale-wait contradiction and checks bounded waiting, completion, pause and failure.

## Implementation checkout and deployment

The matching DropLogic changes are in the sibling `DropLogic-event-observers`
worktree, based on lab commit `e9aa6fb`. The older primary DropLogic checkout has
pre-existing uncommitted changes, so it was not reset or replaced. Dashboard's
lab-only Anthropic cache changes were preserved with a three-way merge. Original
deployed files were backed up on lab under
`C:/Users/example/event-wakeup-backup-1ac7b3` before activation.
