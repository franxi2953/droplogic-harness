from __future__ import annotations

from typing import Any


DASHBOARD_INTERNAL_TOOLS = {"dashboard_scene", "select_guide_context"}
DASHBOARD_EVENT_WAKE_TOOL = "dashboard_wait_for_event"
DASHBOARD_CANCEL_EVENT_WAKE_TOOL = "dashboard_cancel_event_wait"


def dashboard_event_wakeup_tools() -> list[dict[str, Any]]:
    """Tools that let an agent explicitly arm/cancel a future continuation.

    These are dashboard orchestration tools, not hardware/MCP operations.  The
    dashboard records and dispatches matching events; the agent decides which
    event should wake its next reasoning turn.
    """
    return [
        {
            "name": DASHBOARD_EVENT_WAKE_TOOL,
            "description": (
                "Dashboard orchestration: arm a background continuation for a future recorded event. "
                "This returns immediately; when a matching event occurs the dashboard queues a new agent turn "
                "with the active goal, current state, and the event. Use this after starting a background routine "
                "or wait, and do not claim completion merely because the wakeup was armed."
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
