from __future__ import annotations

from typing import Any
from .state_events import STATE_SOURCES


DASHBOARD_INTERNAL_TOOLS = {"dashboard_scene", "select_guide_context", "configure_run_output"}
DASHBOARD_EVENT_WAKE_TOOL = "dashboard_wait_for_event"
DASHBOARD_CANCEL_EVENT_WAKE_TOOL = "dashboard_cancel_event_wait"
DASHBOARD_LIST_EVENTS_TOOL = "dashboard_list_events"
GOAL_USER_INPUT_TOOL = "dashboard_request_user_input"
REPORT_GENERATE_TOOL = "report_generate_run_report"
PROTOCOL_NOTIFY_TOOL = "dashboard_send_protocol_update"
VISUALIZER_CAPTURE_TOOL = "dashboard_capture_visualizer_snapshot"
SEND_IMAGE_TOOL = "dashboard_send_image"
LIST_IMAGES_TOOL = "dashboard_list_images"


def chat_image_tools() -> list[dict[str, Any]]:
    """Schemas for the run-image handlers implemented by CockpitApp."""
    return [
        {
            "name": LIST_IMAGES_TOOL,
            "description": "List saved PNG/JPEG images belonging to the current run, with artifact paths.",
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": SEND_IMAGE_TOOL,
            "description": "Show a current matrix/streamer image or a saved image from this run's image catalog in the operator chat and configured Telegram chat.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "source": {"type": "string", "enum": ["matrix", "streamer", "artifact"]},
                    "artifact_path": {"type": "string", "description": "Catalog path required when source is artifact."},
                    "caption": {"type": "string", "maxLength": 700},
                },
                "required": ["source"],
                "additionalProperties": False,
            },
        },
    ]

# MCP exposes a few operations for the Dashboard/UI and for diagnostics.  They
# remain callable by internal UI code, but are deliberately outside the model's
# harness catalog.  Keep this metadata in one place so tool-search can reuse it
# later without inferring intent from descriptions.
UI_TOOLS: frozenset[str] = frozenset({
    "bring_visualizer_to_front",
    "start_visualizer",
    "stop_visualizer",
    "prepare_visualizers",
    "visualizer_status",
    "calibration_stage_jog",
    "calibration_stage_move_to_target",
    "calibration_stage_set_speed",
    "calibration_stage_position",
}) | frozenset(DASHBOARD_INTERNAL_TOOLS)
DEBUG_TOOLS: frozenset[str] = frozenset({
    "capabilities",
    "system_call",
    "set_system_state",
    "list_advanced_drop_methods",
    "advanced_drop_call",
    "start_advanced_drop_call",
    "advanced_drop_job_status",
    "cancel_advanced_drop_job",
    "read_large_state",
})
NON_HARNESS_TOOLS = UI_TOOLS | DEBUG_TOOLS


def annotate_tool_catalog(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attach stable exposure metadata without changing MCP schemas."""
    annotated: list[dict[str, Any]] = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        item = dict(tool)
        name = str(item.get("name") or "")
        meta = item.get("_meta") or {}
        exposure = meta.get("droplogic/exposure") if isinstance(meta, dict) else None
        exposure = exposure if isinstance(exposure, dict) else {
            "harness": name not in NON_HARNESS_TOOLS,
            "kind": "ui" if name in UI_TOOLS else "debug" if name in DEBUG_TOOLS else "harness",
        }
        item["_meta"] = {**(meta if isinstance(meta, dict) else {}), "droplogic/exposure": exposure}
        annotated.append(item)
    return annotated


def goal_user_input_tool() -> dict[str, Any]:
    return {
        "name": GOAL_USER_INPUT_TOOL,
        "description": (
            "Harness orchestration: explicitly hand an active goal to the user when a specific "
            "missing decision or external action prevents safe progress. State the question in the "
            "user's language; the harness recognizes the tool result, not keywords in the text. "
            "The goal remains active and the next user message resumes it. Do not call this merely "
            "because a long operation is running; arm dashboard_wait_for_event for that case. "
            "If the active goal explicitly requests autonomous operation or says not to disturb the "
            "operator, do not use this for routine extraction, verification, routing, or recoverable "
            "failures: try the documented recovery ladder and continue. Reserve handoff for an "
            "explicit operator action required by the active protocol (for example manual reagent "
            "injection), an immediate safety-critical physical intervention, or irreversible hardware "
            "risk. Set protocol_step=true only when the protocol explicitly requires that operator step."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "minLength": 1, "maxLength": 1000},
                "reason": {"type": "string", "minLength": 1, "maxLength": 500},
                "options": {
                    "type": "array", "items": {"type": "string", "minLength": 1, "maxLength": 120},
                    "maxItems": 8,
                },
                "protocol_step": {
                    "type": "boolean",
                    "description": "True only when the active protocol explicitly requires the operator to perform or confirm this step (for example reagent injection).",
                },
            },
            "required": ["question", "reason"],
            "additionalProperties": False,
        },
    }


def protocol_notify_tool() -> dict[str, Any]:
    return {
        "name": PROTOCOL_NOTIFY_TOOL,
        "description": (
            "Send one concise protocol-progress notification through the configured Telegram chat "
            "and/or signed Harness webhook. Use only at protocol start, after a major step, on an error/blocker, or at final "
            "completion; never for each low-level hardware action. Automatic event forwarding is off by "
            "default, so this explicit tool is the normal way to notify an operator. The image stays outside model context: "
            "pass a saved local snapshot_path only, never base64. Capture with visualizer_frame using "
            "include_base64=false first when a Matrix or Streamer image is genuinely useful."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["running", "success", "error", "blocked", "paused", "cancelled"]},
                "step": {"type": ["integer", "string"]},
                "total_steps": {"type": ["integer", "string"]},
                "detail": {"type": "string", "minLength": 1, "maxLength": 500},
                "snapshot_path": {"type": "string", "maxLength": 1000},
            },
            "required": ["status", "step", "total_steps", "detail"],
            "additionalProperties": False,
        },
    }


def visualizer_capture_tool() -> dict[str, Any]:
    return {
        "name": VISUALIZER_CAPTURE_TOOL,
        "description": (
            "Capture a Matrix or Streamer visualizer image for a protocol webhook. The result contains "
            "only a local path and metadata; image bytes are deliberately not returned to the model. "
            "Use this only when a progress, error, handoff, or completion notification genuinely benefits "
            "from a snapshot."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "visualizer": {"type": "string", "enum": ["matrix", "streamer"]},
                "frame_source": {"type": "string", "enum": ["snapshot", "processed", "raw"]},
                "image_format": {"type": "string", "enum": ["jpg", "jpeg", "png"]},
            },
            "required": ["visualizer"],
            "additionalProperties": False,
        },
    }


def chat_image_tools() -> list[dict[str, Any]]:
    return [
        {
            "name": LIST_IMAGES_TOOL,
            "description": "List recent image artifacts recorded for this run. Returns managed paths; no filesystem browsing is available.",
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": SEND_IMAGE_TOOL,
            "description": (
                "Send one image to the dashboard conversation and configured Telegram chat. "
                "Use source=matrix or streamer for a fresh visualizer image, or source=artifact "
                "with a path returned by dashboard_list_images or another run tool. "
                "Only images belonging to this run or recorded capture artifacts can be sent."
                " Write captions in English."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "source": {"type": "string", "enum": ["matrix", "streamer", "artifact"]},
                    "artifact_path": {"type": "string", "maxLength": 1500},
                    "caption": {"type": "string", "maxLength": 700},
                },
                "required": ["source"],
                "additionalProperties": False,
            },
        },
    ]


# Authoritative event names that the harness actually records and can route
# through ``dashboard_wait_for_event``.  Keep this catalog conservative: an
# event must not be advertised merely because a similarly named field exists
# inside an MCP result.
DASHBOARD_EVENT_CATALOG: dict[str, dict[str, Any]] = {
    "researcher_task_finished": {
        "category": "analysis", "description": "The scientific Docker agent finished, failed, was cancelled or interrupted. Inspect status and summary before notifying the user.",
        "producer": "researcher observer", "filter_fields": ["task_id", "session_id", "status", "ok"],
        "terminal": True, "subscribable": True,
    },
    "state_changed": {
        "category": "state", "description": "A registered read-only observer saw a changed state, or took its initial sample. Use watch and conditions for field/threshold triggers.",
        "producer": "dashboard state observer", "filter_fields": ["source", "operation_id", "initial"],
        "terminal": False, "subscribable": True,
    },
    "operation_monitor_failed": {
        "category": "state", "description": "An observer lost its operation, or could not read status after three attempts. Wake and inspect; this is not protocol success.",
        "producer": "dashboard state observer", "filter_fields": ["source", "operation_id", "reason"],
        "terminal": True, "subscribable": True,
    },
    "melting_curve_capture_photo": {
        "category": "background_capture",
        "description": "A new image from a monitored melting-curve capture was saved.",
        "producer": "dashboard melting-curve monitor",
        "filter_fields": ["routine_id", "step_index", "target_c", "tool", "via"],
        "terminal": False,
        "subscribable": True,
    },
    "melting_curve_capture_finished": {
        "category": "background_capture",
        "description": "A monitored melting-curve capture routine reached its terminal state.",
        "producer": "dashboard melting-curve monitor",
        "filter_fields": ["routine_id", "ok", "completed", "tool", "via"],
        "terminal": True,
        "subscribable": True,
    },
    "melting_curve_capture_monitor_error": {
        "category": "background_capture",
        "description": "The dashboard monitor for a melting-curve capture encountered an error.",
        "producer": "dashboard melting-curve monitor",
        "filter_fields": ["routine_id", "level", "via"],
        "terminal": False,
        "subscribable": True,
    },
    "mcp_tool_result": {
        "category": "tool",
        "description": (
            "A concrete MCP tool call returned. This is emitted only for a call the harness made; "
            "it does not independently monitor a background operation after the agent round ends."
        ),
        "producer": "dashboard MCP tool wrapper",
        "filter_fields": ["tool", "ok", "via", "call_event_id"],
        "terminal": False,
        "subscribable": True,
    },
    "dashboard_tool_result": {
        "category": "tool",
        "description": "A dashboard-native orchestration tool call returned.",
        "producer": "dashboard agent tool wrapper",
        "filter_fields": ["tool", "ok", "via", "call_event_id"],
        "terminal": False,
        "subscribable": True,
    },
    "matrix_waypoint_plan_result": {
        "category": "planning",
        "description": "A waypoint plan requested from the harness UI completed.",
        "producer": "dashboard matrix planner",
        "filter_fields": ["ok", "mode"],
        "terminal": True,
        "subscribable": True,
    },
    "matrix_selection_plan_result": {
        "category": "planning",
        "description": "A matrix-selection plan requested from the harness UI completed.",
        "producer": "dashboard matrix planner",
        "filter_fields": ["ok", "mode"],
        "terminal": True,
        "subscribable": True,
    },
    "visualizer_frame_downloaded": {
        "category": "artifact",
        "description": "A requested visualizer frame was saved as a run artifact.",
        "producer": "dashboard visualizer frame handler",
        "filter_fields": ["visualizer", "source", "via"],
        "terminal": True,
        "subscribable": True,
    },
    "mcp_started": {
        "category": "runtime",
        "description": "The dashboard started the MCP runtime.",
        "producer": "dashboard runtime manager",
        "filter_fields": ["via", "tool"],
        "terminal": False,
        "subscribable": True,
    },
    "mcp_stopped": {
        "category": "runtime",
        "description": "The dashboard stopped the MCP runtime.",
        "producer": "dashboard runtime manager",
        "filter_fields": [],
        "terminal": True,
        "subscribable": True,
    },
    "goal_set": {
        "category": "goal",
        "description": "A dashboard goal was set.",
        "producer": "dashboard goal controller",
        "filter_fields": ["objective"],
        "terminal": False,
        "subscribable": True,
    },
    "goal_paused": {
        "category": "goal",
        "description": "The active dashboard goal was paused.",
        "producer": "dashboard goal controller",
        "filter_fields": ["objective"],
        "terminal": False,
        "subscribable": True,
    },
    "goal_resumed": {
        "category": "goal",
        "description": "A paused dashboard goal was resumed.",
        "producer": "dashboard goal controller",
        "filter_fields": ["objective"],
        "terminal": False,
        "subscribable": True,
    },
    "goal_completed": {
        "category": "goal",
        "description": "The active dashboard goal was explicitly marked complete.",
        "producer": "dashboard goal controller",
        "filter_fields": ["objective", "summary", "via"],
        "terminal": True,
        "subscribable": True,
    },
    "goal_cleared": {
        "category": "goal",
        "description": "The active dashboard goal was cleared.",
        "producer": "dashboard goal controller",
        "filter_fields": ["objective"],
        "terminal": True,
        "subscribable": True,
    },
}

for _source, _spec in STATE_SOURCES.items():
    if _spec.get("terminal_event"):
        DASHBOARD_EVENT_CATALOG[_spec["terminal_event"]] = {
            "category": "operation", "description": f"The {_source} operation ended or paused. Inspect ok, completed, reason and state; terminal does not imply success.",
            "producer": "dashboard state observer", "filter_fields": ["operation_id", _spec["identity"], "ok", "completed", "reason"],
            "terminal": True, "subscribable": True,
        }


def dashboard_event_wakeup_tools() -> list[dict[str, Any]]:
    """Tools that let an agent explicitly arm/cancel a future continuation.

    These are dashboard orchestration tools, not hardware/MCP operations.  The
    dashboard records and dispatches matching events; the agent decides which
    event should wake its next reasoning turn.
    """
    return [
        {
            "name": DASHBOARD_LIST_EVENTS_TOOL,
            "description": (
                "Harness orchestration: list the authoritative event names that can be used with "
                "dashboard_wait_for_event, including descriptions and supported exact-match filter fields. "
                "The result also lists every active wait in the current run. Call this before arming a wait when "
                "the exact event name is not already known, and never invent names or duplicate an active wait."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "category": {
                        "type": "string",
                        "description": "Optional category filter returned by the catalog.",
                    },
                    "include_observed": {
                        "type": "boolean",
                        "description": "Also return event types already observed in the current run. Default: true.",
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": DASHBOARD_EVENT_WAKE_TOOL,
            "description": (
                "Harness orchestration: arm a background continuation for a future recorded event. "
                "This returns immediately; when a matching event occurs the harness queues a new agent turn "
                "with the current state and the event. It works with an active goal, a completed goal, or no goal "
                "for one-off requests. A completed goal does not cancel an explicitly armed wait. Use this after starting a background routine "
                "or wait, and do not claim completion merely because the wakeup was armed. Event names must come "
                "from dashboard_list_events; unknown or invented event names are rejected. If the matching event "
                "already occurred during the current agent turn, it is returned immediately instead of leaving a "
                "stale wait armed. An explicit filter.operation_id must exist in this run: an unknown ID returns "
                "an immediate error with the latest known operation ID and arms no wait. A matching terminal "
                "result for that exact operation is returned immediately even if it occurred in an earlier turn. "
                "Two exclusive modes: named events omit watch and conditions; state observation uses exactly "
                "event_types=['state_changed'] with optional conditions. Use watch to start an observer, "
                "or an existing operation_id filter to follow its state events. Mixing modes is rejected without arming a wait."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "event_types": {
                        "type": "array",
                        "items": {"type": "string", "minLength": 1},
                        "minItems": 1,
                        "maxItems": 8,
                        "description": "Exact dashboard event types that should trigger the next turn.",
                    },
                    "filter": {
                        "type": "object",
                        "additionalProperties": {"type": ["string", "number", "boolean", "null"]},
                        "description": "Optional exact event-field matches. Copy operation_id exactly from the operation result; unknown IDs return an error and the latest known operation ID, without arming a wait.",
                    },
                    "watch": {
                        "type": "object",
                        "properties": {
                            "source": {"type": "string", "enum": list(STATE_SOURCES)},
                            "path": {"type": "string", "description": "For source=state only: dotted MCP state path, e.g. temperature.current."},
                        },
                        "required": ["source"], "additionalProperties": False,
                        "description": "Start/join a read-only state observer. Use event_types=[state_changed] and optional conditions. Harness polls hardware without model inference, binds the operation_id automatically and also wakes on observer failure or timeout.",
                    },
                    "conditions": {
                        "type": "array", "maxItems": 10,
                        "items": {"type": "object", "properties": {
                            "path": {"type": "string", "description": "Dotted event field, e.g. state.current_frame or state.value.current."},
                            "op": {"type": "string", "enum": ["eq", "ne", "gt", "gte", "lt", "lte", "changed"]},
                            "value": {"type": ["string", "number", "boolean", "null"]},
                        }, "required": ["path", "op"], "additionalProperties": False},
                        "description": "Only for event_types=[state_changed] with watch. All comparisons must match. changed uses state.<field> and the previous observed sample. Omit for named completion events. A temperature threshold alone is not thermal settling.",
                    },
                    "instruction": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 4000,
                        "description": "Instruction for the next reasoning turn after the event fires.",
                    },
                    "timeout_seconds": {
                        "type": "number",
                        "minimum": 1,
                        "maximum": 86400,
                        "description": "How long the subscription remains armed. Default: 3600 seconds.",
                    },
                    "once": {
                        "type": "boolean",
                        "description": "Remove the subscription after the first matching event. Default: true.",
                    },
                    "max_triggers": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 20,
                        "description": "Maximum matching events for a repeating subscription. Default: 1.",
                    },
                },
                "required": ["event_types", "instruction"],
                "additionalProperties": False,
            },
        },
        {
            "name": DASHBOARD_CANCEL_EVENT_WAKE_TOOL,
            "description": (
                "Harness orchestration: cancel an event-wakeup subscription previously returned by "
                "dashboard_wait_for_event. This does not affect hardware or an already running agent turn."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "subscription_id": {
                        "type": "string",
                        "minLength": 1,
                        "description": "Subscription identifier returned by dashboard_wait_for_event.",
                    }
                },
                "required": ["subscription_id"],
                "additionalProperties": False,
            },
        },
    ]


def report_tools() -> list[dict[str, Any]]:
    """Harness-local, non-hardware report operation.

    This deterministic operation creates report artifacts without exposing a
    general-purpose shell to the hardware agent.
    """
    return [
        {
            "name": REPORT_GENERATE_TOOL,
            "description": (
                "Report sandbox: generate a deterministic JSON summary, SVG event chart, and PDF "
                "for the selected run. It reads only that run's event log and writes only under "
                "runs/<run_id>/artifacts/report/. It does not initialize hardware or call BoxMini."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "run_id": {
                        "type": "string",
                        "description": "Optional run id. Defaults to the current agent run.",
                    },
                },
                "additionalProperties": False,
            },
        }
    ]


def filter_agent_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    visible = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        name = str(tool.get("name") or "")
        description = str(tool.get("description") or "")
        if name in DASHBOARD_INTERNAL_TOOLS:
            continue
        if description.lower().startswith("dashboard internal:"):
            continue
        exposure = tool.get("_cockpit_exposure")
        if not isinstance(exposure, dict):
            meta = tool.get("_meta") or {}
            exposure = meta.get("droplogic/exposure") if isinstance(meta, dict) else None
        if isinstance(exposure, dict) and exposure.get("harness") is False:
            continue
        if name in NON_HARNESS_TOOLS:
            continue
        visible.append(tool)
    return visible


def parse_optional_float(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if parsed != parsed or parsed in {float("inf"), float("-inf")}:
        return None
    return parsed
