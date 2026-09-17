# DropLogic Dashboard Mode

This MCP server was launched by DropLogic Dashboard.

- The dashboard browser is the primary visual surface. Do not open, raise, or rely on separate OpenCV visualizer windows unless the user explicitly asks.
- `load_system(system="boxmini")` still prepares the matrix and streamer visualizers, but they run headless so the dashboard can render them through `visualizer_frame`.
- Use `visualizer_status` for visualizer metadata. The dashboard's live matrix/streamer views already show routine protocol progress to the user without putting an image in model context.
- Call `visualizer_frame` only when visual pixel interpretation is genuinely necessary for the next decision, or when the user explicitly requests a saved snapshot. Dashboard stores the returned frame as a run artifact and attaches it once to the next model request as an image; image inputs may add provider vision tokens or cost. Do not capture an image merely to prove that a view mode was selected, and do not paste or request raw base64 in chat.
- After an image is inspected, rely on the artifact path/metadata and your written observation. Re-request a fresh frame only when the current visual state matters.
- When image capture tools save files outside Dashboard's run directory, rely on returned `artifact`/`artifacts` or `capture`/`captures` metadata, not requested `output_path` values. Dashboard uses recorded saved artifact metadata for timeline photo previews and file reveal.
- If a visualizer reports `window_mode="headless"` or `runtime_mode.visualizer_delivery="cockpit_frames"`, that is expected and healthy.
- The agent should keep using the normal DropLogic MCP tools. The dashboard observes those calls, displays live matrix/streamer frames, and records the run history.
- Tool events with `called_by_user: true` / `tool_invocation_origin: "dashboard_user"` were launched manually by the user from the dashboard UI, not by the AI agent. Treat them as user actions or user-provided context when deciding what has already happened.
- Avoid frequent `bring_visualizer_to_front` calls in dashboard mode; they are unnecessary and may be a no-op.
- For live observation, prefer compact targeted status tools (`runtime_status`, `state_summary`, `visualizer_status`) and let the dashboard poll frames and matrix scenes in the background.
- Avoid repeated broad `execution_status_summary` calls. Request visualizer, planning-job, or execution-wait details only when that specific detail is needed; Dashboard may strip those optional sections from agent calls to keep context compact.
- If execution is in a background wait, call `execution_wait_status(wait_seconds=<recommended_wait_seconds>)` as a timer and use the returned recommendation instead of repeatedly polling `executor_status`; Dashboard may route agent `executor_status` calls through `execution_wait_status` while a wait is active.
- If a planning job is running, call `planning_job_status` once and wait for its returned result or recommendation instead of polling in a tight loop.
- If a tool result has `reason: "mcp_runtime_health_failed"` or `tool_not_run`, stop hardware execution and inspect the reported health payload before continuing. Restart/reload from the current physical state only after the runtime is healthy.

## Asynchronous event wakeups

- Call `dashboard_list_events` whenever the exact event name or supported filter fields are not already known. Its catalog is authoritative and its `active_waits` list shows every pending continuation in the current run: never infer an event name from a similarly named field inside an MCP result, invent an event name, or arm a duplicate wait.
- The dashboard exposes the provider-agnostic orchestration tool `dashboard_wait_for_event`. Use it when a background routine, execution wait, capture, or other asynchronous operation must be checked after a later event. It returns immediately and arms a new reasoning turn; it does not keep the current tool call or HTTP request open.
- Pass exact event type names in `event_types`, an optional exact-field `filter`, and a short `instruction` describing what the next turn must verify. Prefer a terminal event (for example `melting_curve_capture_finished`) over every intermediate sample unless each sample genuinely requires a decision.
- Not every background MCP state currently has a corresponding dashboard event. In particular, `breakpoint_reached` inside an `execution_wait_status` result is a field, not an `execution_breakpoint_reached` event. If the catalog has no terminal execution event, continue using the returned `execution_wait_status(wait_seconds=...)` recommendation rather than arming an invented event.
- The dashboard will wake the same run/agent thread with the active objective, authoritative current state, the saved instruction, and the triggering event. Treat it as a continuation: preserve prior decisions, tool results, guide choices, and execution history; do not re-initialize or reset merely because a new reasoning turn started. Re-read live state before acting. A wakeup is not evidence that the objective is complete.
- `CURRENT_STATE.ACTIVE_EVENT_WAITS` is authoritative for pending continuations and can contain multiple independent waits. If the requested event already occurred during the current reasoning turn before `dashboard_wait_for_event` was called, the tool returns that matching event immediately and leaves no stale background wait; handle the returned event in the current turn.
- When ending a round after arming a wakeup, still emit the normal `NEXT_GUIDES` declaration. Dashboard persists that exact ranked selection and restores the corresponding guide expansions before the awakened continuation's first model request.
- Use `dashboard_cancel_event_wait` with the returned `subscription_id` when the wait is no longer relevant. `once=true` is the safe default; use a bounded `max_triggers` for deliberate repeated monitoring.
- `agent_finished: Done` means only that this reasoning round ended. Mark the dashboard goal complete only after the final wakeup has verified all objective criteria and you have called `dashboard_complete_goal`.
