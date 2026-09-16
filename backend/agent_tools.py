from __future__ import annotations

from typing import Any


DASHBOARD_INTERNAL_TOOLS = {"dashboard_scene", "select_guide_context"}
DASHBOARD_EVENT_WAKE_TOOL = "dashboard_wait_for_event"
DASHBOARD_CANCEL_EVENT_WAKE_TOOL = "dashboard_cancel_event_wait"
DASHBOARD_LIST_EVENTS_TOOL = "dashboard_list_events"


# Authoritative event names that the dashboard actually records and can route
# through ``dashboard_wait_for_event``.  Keep this catalog conservative: an
# event must not be advertised merely because a similarly named field exists
# inside an MCP result.
DASHBOARD_EVENT_CATALOG: dict[str, dict[str, Any]] = {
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
            "A concrete MCP tool call returned. This is emitted only for a call the dashboard made; "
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
        "description": "A waypoint plan requested from the dashboard UI completed.",
        "producer": "dashboard matrix planner",
        "filter_fields": ["ok", "mode"],
        "terminal": True,
        "subscribable": True,
    },
    "matrix_selection_plan_result": {
        "category": "planning",
        "description": "A matrix-selection plan requested from the dashboard UI completed.",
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
                "Dashboard orchestration: list the authoritative event names that can be used with "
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
                "Dashboard orchestration: arm a background continuation for a future recorded event. "
                "This returns immediately; when a matching event occurs the dashboard queues a new agent turn "
                "with the active goal, current state, and the event. Use this after starting a background routine "
                "or wait, and do not claim completion merely because the wakeup was armed. Event names must come "
                "from dashboard_list_events; unknown or invented event names are rejected. If the matching event "
                "already occurred during the current agent turn, it is returned immediately instead of leaving a "
                "stale wait armed."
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
                        "description": "Optional exact top-level event-field matches, such as routine_id or tool.",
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
                "Dashboard orchestration: cancel an event-wakeup subscription previously returned by "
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
