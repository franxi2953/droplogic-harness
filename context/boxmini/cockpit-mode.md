# DropLogic Dashboard Mode

This is the Dashboard-only supplement to the stable BoxMini guide. It is pinned separately so the base hardware contract stays reusable across MCP hosts.

## Visual Surface

- The browser/dashboard is the primary visual surface. Do not open or rely on separate OpenCV windows unless the user explicitly asks.
- Use `visualizer_status` for metadata and `visualizer_frame` only when you genuinely need to interpret visual pixels, confirm that a photo was captured correctly, or the user explicitly requests a saved snapshot. Use such confirmation captures cautiously because image attachments may add provider vision tokens or cost.
- After inspecting an image, rely on its artifact path, metadata, and written observation. Request a fresh frame only when the current visual state matters.
- Headless visualizers and `runtime_mode.visualizer_delivery="cockpit_frames"` are expected and healthy. The dashboard observes MCP calls and records saved artifacts.
- Tool events marked `called_by_user: true` or `tool_invocation_origin: "dashboard_user"` are user actions.

## Dashboard Operations

- Run notes are **exceptional**. Default to no note calls; use one only when the user explicitly asks or a material fact cannot be recovered from the recorded run. Do not delay the protocol or handoff over a note.
- Protocol progress notifications use the signed Dashboard webhook when configured. Send only at protocol start, after a major step, on an error/blocker, at a handoff, or at final completion. Use `dashboard_send_protocol_update` for a concise update; never send every low-level hardware action. For a useful Matrix or Streamer image, first save it with `visualizer_frame(..., include_base64=false, output_path=...)` and pass only that local path. The Dashboard encodes and sends the image outside model context.
- The `LONG_TERM_MEMORY` block is a persistent scratchpad shared by every Dashboard run and is limited to 6,000 bytes total. Keep durable facts there only; live state remains authoritative.
- Every droplet needs an indicative short one-word name and a representative description. The stable guide owns the full metadata rule; update missing metadata immediately. On wakeup, continue from `CURRENT_STATE` after rereading live state.
- Prefer compact targeted status tools and avoid repeated broad status calls. Stop hardware work when the runtime reports `mcp_runtime_health_failed` or `tool_not_run` until health is restored.
- When the operator explicitly requests autonomous or no-disturb operation, routine droplet loss, verification, routing, and planning failures must trigger recovery attempts instead of `dashboard_request_user_input`: inspect the last confirmed state, retry with safe changed parameters or shorter segments, reverify/replan, and re-extract a replacement if needed. Preserve handoffs explicitly required by the protocol, such as manual reagent injection; call the tool with `protocol_step=true` for those steps. The Dashboard accepts that flag only when the active protocol and the request both describe a human action. Use a user handoff otherwise only for immediate safety-critical physical intervention or irreversible hardware risk.

## Event Wakeups

- Use `dashboard_list_events` when the exact event name or filter fields are not already known. Its catalog and `active_waits` list are authoritative; never invent an event name or arm a duplicate wait.
- Use `dashboard_wait_for_event` for background execution, planning, imaging, temperature, and capture operations. Pass exact event types, an exact-field filter when needed, and a concise verification instruction. It returns immediately and queues the next reasoning turn.
- Prefer terminal events such as `execution_finished`, `execution_wait_finished`, `planning_job_finished`, `temperature_routine_finished`, or `melting_curve_capture_finished`. Include failure and cancellation outcomes; do not filter only on `ok=true`.
- For observed state changes, use `event_types=["state_changed"]` with a catalogued source and conditions. State sampling is not a hardware interlock.
- A wakeup restores the active goal, current state, event, and selected guide expansions. Treat it as a continuation: re-read live state and do not re-initialize merely because a new turn started.
- Emit the normal `NEXT_GUIDES` declaration alongside tool work before ending a turn. Guide selection is metadata and never replaces the event wait or task action.
- Cancel obsolete waits with `dashboard_cancel_event_wait`; `once=true` is the safe default.
