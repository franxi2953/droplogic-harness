# External events in model context

The native HEAP stores the agent's messages, tool calls and results once.
`CURRENT_STATE` is rebuilt silently before every inference. The event log is a
complete audit trail; it is not automatically a second model transcript.

The Harness imports new external evidence using the run's persisted event
cursor. This happens at first initialization, at a new user request, and between
tool rounds. The current request is stored once as `CURRENT_USER_REQUEST`.
Native agent results are not imported again during normal operation. When no
saved HEAP exists, initial recovery may import this run's prior results. Model
switching transfers the shared HEAP and cursor rather than replaying the log.

## Audience

Dashboard WebSocket `mcp_tool` requests accept `context_audience`:

- `model` (default): normal operator interactions, actions, measurements,
  verification, failures and other evidence the agent should see.
- `audit`: supervisor polling and evaluation captures. Calls, results and
  errors stay in `events.jsonl` and the Dashboard UI, but do not enter the HEAP.

The audience is validated before dispatch and recorded on both the call and its
success/error result. Import can recover the audience from the paired call for
older or partial result envelopes. User messages and goal changes remain
model-visible; marking a supervisor tool read as audit does not suppress them.
No classification depends on generated prose or guesses about tool names.

```json
{"type":"mcp_tool","run_id":"selected-run","tool":"execution_status_summary","arguments":{},"context_audience":"audit"}
```

Supervisors must use `audit` for their own reads, checkpoints and captures.
Ordinary UI operations continue to use the default. Silent state polling was
already separate and does not need this field.

## Evidence projection

External results include the paired call's arguments, result/error, source,
one event timestamp, and an exact reference to `events.jsonl`. Tool results use
the same output reduction as native agent calls. Extra MCP observations and
artifact references are retained. Token accounting, UI timing, duplicate run
identifiers and duplicate timestamps are omitted from model input.

Projection is versioned on the internal HEAP entry, outside the API message.
It runs once; later requests do not recompact or rewrite that saved prefix.
Existing unprojected imports are migrated once. Native tool history is never
rewritten by this migration. Full original evidence remains in the event log.

The mechanism preserves causal events when they occur; it does not add a new
historical state snapshot merely because the user sent another message. Run
isolation is enforced by run identity and run-local memory ownership. Neither
imported evidence nor a historical checkpoint replaces live `CURRENT_STATE`.
