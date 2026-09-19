"""Who requested an operation, separate from where that tool is implemented."""

TOOL_EVENTS = {"mcp_tool_call", "mcp_tool_result", "dashboard_tool_call", "dashboard_tool_result"}


def tool_provenance(event):
    existing = event.get("provenance")
    if isinstance(existing, dict) and existing.get("actor") in {"operator", "agent", "dashboard"}:
        return existing
    source = str(event.get("tool_invocation_origin") or event.get("via") or "")
    if event.get("called_by_user") or source in {"dashboard_user", "dashboard_matrix", "calibration", "calibration_target"} or source.startswith("preset."):
        actor = "operator"
    elif source == "agent" or (not source and str(event.get("type", "")).startswith("dashboard_tool_")):
        actor = "agent"
    else:
        actor = "dashboard"
    return {"actor": actor, "source": source or "automatic"}
