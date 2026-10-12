from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


DEFAULT_MAX_CONTEXT_CHARS = 800_000
DEFAULT_TARGET_CONTEXT_CHARS = 60_000
DEFAULT_LARGE_EVENT_CHARS = 8_000
DEFAULT_RECENT_EVENT_TARGET = 120
DEFAULT_TOOL_OUTPUT_CHARS = 6_000
FORCED_EVENT_SUMMARY_CHARS = 1_500
MAX_STRING_CHARS = 2_000
MAX_COLLECTION_ITEMS = 12
MAX_ACTIVE_DROPLETS_IN_STATE = 128
MAX_ACTIVE_DROPLET_STATE_CHARS = 40_000
MAX_PLAN_TASKS_IN_STATE = 15
MAX_PLAN_INDEX_CHARS_FOR_MODEL = 800
CURRENT_STATE_SECTION_NAMES = {
    "system": ("system",),
    "stage": ("xy_stage", "stage"),
    "matrix": ("electrode_matrix", "matrix"),
    "microscope": ("microscope_settings", "microscope"),
    "camera": ("camera_settings", "camera"),
    "light": ("light_settings", "light"),
    "temperature": ("temperature",),
    "visualizers": ("visualizers",),
    "queues": ("queue_summary",),
    "plan": ("plan",),
    "executor": ("executor", "executor_status", "execution_status"),
    "droplets": ("droplets",),
    "routine": ("routine",),
}
STATE_SNAPSHOT_TOOLS = {
    "runtime_status",
    "health_check",
    "capabilities",
    "state_summary",
    "read_state",
    "matrix_summary",
    "matrix_voltage_status",
    "execution_status_summary",
    "execution_scene",
    "visualizer_status",
    "executor_status",
    "plan_summary",
    "droplets_summary",
    "temperature_routine_status",
    "advanced_drop_job_status",
    "execution_wait_status",
    "module_busy_status",
    "timeline_status",
}
STATE_SNAPSHOT_KEEP_RECENT = 1
STATE_MUTATION_TOOLS = {
    "load_system",
    "restart_system",
    "close_system",
    "resume_timeline",
    "pause_timeline",
    "start_plan",
    "stop_plan",
    "emergency_stop",
}
RECENT_TOOL_EVENT_ALWAYS_KEEP = 4
RECENT_TOOL_RESULT_MAX_AGE_EVENTS = 80
RECENT_PENDING_TOOL_CALL_MAX_AGE_EVENTS = 20
MAX_COMPLETED_STEPS = 24
MAX_ACTIVE_EVENT_WAITS = 20
MAX_LEDGER_RESULT_CHARS = 700
NOISY_LIVE_EVENT_TYPES = {
    "live_poll_error",
    "live_scene_error",
    "live_stream_error",
}


@dataclass
class ModelContext:
    events: list[dict[str, Any]]
    compacted: bool
    details: dict[str, Any]


def build_historical_timeline(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Wrap curated events with unambiguous past-event semantics.

    The event log is evidence of what happened, not a live state snapshot.  This
    wrapper deliberately keeps that distinction in data rather than relying on
    prompt wording alone.
    """

    superseded = superseded_lifecycle_events(events)
    annotated: list[dict[str, Any]] = []
    timestamps = []
    for index, event in enumerate(events):
        copied = dict(event)
        copied["_temporal_semantics"] = "past_event"
        timestamp = event_timestamp(event)
        if timestamp:
            timestamps.append(timestamp)
            copied["_occurred_at"] = timestamp
        if index in superseded:
            copied["_state_relevance"] = "superseded_historical_state"
            copied["_superseded_by"] = superseded[index]
        annotated.append(copied)

    return {
        "schema_version": 2,
        "section": "HISTORICAL_TIMELINE",
        "authority": "historical_evidence_only",
        "events_are_past": True,
        "state_rule": (
            "No event in this section proves current state. When a historical state claim "
            "conflicts with CURRENT_STATE, CURRENT_STATE wins."
        ),
        "time_range": {
            "first_observed_at": timestamps[0] if timestamps else None,
            "last_observed_at": timestamps[-1] if timestamps else None,
        },
        "compaction": {
            "applied_for_model": any(
                event.get("type") in {"run_memory", "retry_payload_memory"}
                or bool(event.get("_compacted_for_model"))
                or str(event.get("type") or "").endswith("_omitted")
                for event in events
            ),
            "full_append_only_log_preserved": True,
            "full_log_location": "events.jsonl",
        },
        "events": annotated,
    }


def build_authoritative_current_state(
    events: list[dict[str, Any]],
    live_snapshot: dict[str, Any] | None = None,
    objective: str | None = None,
    objective_source: str = "current_user_request",
) -> dict[str, Any]:
    """Project the latest dashboard-known state from the complete run log.

    Facts are replaced as newer observations/actions arrive. Unknown is explicit;
    this function never fills missing live state from narrative memory.
    """

    calls = tool_call_arguments_by_event_id(events)
    facts: dict[str, dict[str, Any]] = {}
    latest_tool: dict[str, Any] | None = None
    latest_event_at: str | None = None
    state_sections: dict[str, dict[str, Any]] = {}
    initialization: dict[str, Any] | None = None
    executed_inventory: dict[str, Any] | None = None

    def set_fact(name: str, value: Any, event: dict[str, Any], source: str) -> None:
        if value is None:
            return
        facts[name] = {
            "value": value,
            "observed_at": event_timestamp(event),
            "source": source,
            "event_id": event.get("t"),
        }

    def clear_fact(name: str, event: dict[str, Any], source: str) -> None:
        facts[name] = {
            "value": None,
            "observed_at": event_timestamp(event),
            "source": source,
            "event_id": event.get("t"),
        }

    def set_section(name: str, value: Any, event: dict[str, Any], source: str) -> None:
        projected = project_current_state_section(name, value)
        if not projected:
            return
        candidate_at = event_timestamp(event)
        existing = state_sections.get(name)
        if existing and timestamp_order_value(candidate_at or "") < timestamp_order_value(
            str(existing.get("observed_at") or "")
        ):
            return
        # Sparse status refreshes can omit event metadata without changing the
        # plan. Preserve only an equally sized, compatible plan's task index;
        # mutations/reset and changed frame counts must supply new evidence.
        if name == "plan" and existing:
            previous = existing["value"]
            same_plan = (
                projected.get("total_frames") is not None
                and projected.get("total_frames") == previous.get("total_frames")
                and not (projected.get("plan_id") is not None and previous.get("plan_id") is not None
                         and projected["plan_id"] != previous["plan_id"])
                and not (projected.get("event_count") is not None and previous.get("event_count") is not None
                         and projected["event_count"] != previous["event_count"])
            )
            partial_matches = (
                bool(projected.get("tasks")) and value.get("events_omitted", 0) > 0
                and projected["tasks"] == previous.get("tasks", [])[-len(projected["tasks"]):]
            )
            observation_only = (event.get("tool") in STATE_SNAPSHOT_TOOLS
                                or source.startswith("dashboard_live_snapshot"))
            if previous.get("task_index_available") and not projected.get("task_index_available"):
                # Until new event metadata arrives, keep the last coherent
                # plan (counts and tasks together), rather than pairing new
                # counts with an old index or replacing it with null.
                if not same_plan or not observation_only:
                    retained = dict(previous)
                    retained["index_refresh_pending"] = {"total_frames": projected.get("total_frames"),
                                                         "planned_through": projected.get("planned_through")}
                    projected = retained
                else:
                    for key in ("tasks", "task_index_available", "omitted_prefix", "index_refresh_pending"):
                        if key in previous:
                            projected[key] = previous[key]
            elif same_plan and partial_matches and observation_only:
                for key in ("tasks", "task_index_available", "omitted_prefix"):
                    if key in previous:
                        projected[key] = previous[key]
        state_sections[name] = {
            "observed_at": candidate_at,
            "source": source,
            "value": projected,
        }

    def capture_sections(root: Any, event: dict[str, Any], source: str) -> None:
        for name, aliases in CURRENT_STATE_SECTION_NAMES.items():
            for alias in aliases:
                section = find_named_mapping(root, alias)
                if section is not None:
                    # A scene's sparse matrix rendering must not replace the
                    # actual module readout (especially voltage) from State.
                    if name == "matrix" and alias == "matrix" and source.startswith("dashboard_live_snapshot") and name in state_sections:
                        continue
                    observed_event = event
                    if name == "plan" and isinstance(root, dict) and source.startswith("dashboard_live_snapshot"):
                        # Frame broadcasts can bump the live wrapper timestamp
                        # without publishing a new plan. Use the producer's
                        # capture time, not the wrapper's last UI activity.
                        captured_at = root.get("dashboard_live_captured_at") or root.get("updated_at")
                        if captured_at is not None:
                            observed_event = {**event, "ts": str(captured_at)}
                    set_section(name, section, observed_event, source)
                    break

    def capture_executed_inventory(root: Any, event: dict[str, Any], source: str) -> None:
        nonlocal executed_inventory
        views = find_named_mapping(root, "state_views")
        executed = views.get("executed") if isinstance(views, dict) else None
        if not isinstance(executed, dict) or "inventory_available" not in executed:
            # Scene droplets are a list, not a registry mapping. Accept them
            # only when the scene explicitly identifies an applied frame.
            frame = root.get("frame") if isinstance(root, dict) else None
            if not isinstance(frame, dict) or frame.get("source") != "executor_last_applied_frame":
                return
            if not isinstance(root.get("droplets"), list):
                return
            if executed_inventory and not fact_observation_is_newer(executed_inventory, event_timestamp(event)):
                return
            if executed_inventory and executed_inventory.get("observed_at") == event_timestamp(event):
                return
            executed = {
                "source": "executor.last_applied_frame", "inventory_available": True,
                "position_semantics": "applied_plan_prediction_not_camera_detection",
                "frame_index": frame.get("index"),
                "active_droplet_ids": [item["id"] for item in root["droplets"] if isinstance(item, dict) and "id" in item],
                "droplets": [{**item, "executed_position": item.get("position"),
                              "planned_target": item.get("target"),
                              "verified_at_executed_position": None}
                             for item in root["droplets"] if isinstance(item, dict)],
            }
        candidate_at = event_timestamp(event)
        if executed_inventory and not fact_observation_is_newer(executed_inventory, candidate_at):
            return
        executed_inventory = {
            "observed_at": candidate_at, "source": source,
            "value": project_current_state_section("droplets", executed),
        }

    for event in events:
        timestamp = event_timestamp(event)
        if timestamp:
            latest_event_at = timestamp
        event_type = str(event.get("type") or "")

        if event.get("operation_id") and isinstance(event.get("state"), dict):
            source = str(event.get("source") or "")
            section = {"execution": "executor", "execution_wait": "execution_wait", "temperature_routine": "temperature_routine"}.get(source)
            if section:
                set_section(section, event["state"], event, "dashboard_state_observer")

        if event_type == "timeline_default_off":
            set_fact("timeline_paused", True, event, "dashboard_run_start")
            set_fact("system_loaded", event.get("system_loaded"), event, "dashboard_run_start")
            if event.get("reason") == "mcp_not_running":
                set_fact("mcp_running", False, event, "dashboard_run_start")
            continue
        if event_type == "mcp_started":
            set_fact("mcp_running", True, event, "dashboard_lifecycle")
            continue
        if event_type == "mcp_stopped":
            set_fact("mcp_running", False, event, "dashboard_lifecycle")
            set_fact("system_loaded", False, event, "dashboard_lifecycle")
            continue
        if event_type not in {"mcp_tool_result", "dashboard_tool_result"}:
            continue

        tool = str(event.get("tool") or "")
        ok = successful_tool_event(event)
        call_arguments = calls.get(str(event.get("call_event_id") or ""), {})
        if not call_arguments and isinstance(event.get("arguments"), dict):
            call_arguments = event["arguments"]
        latest_tool = {
            "tool": tool,
            "ok": ok,
            "observed_at": timestamp,
            "call_event_id": event.get("call_event_id"),
            "arguments": bounded_projection(call_arguments, 320),
            "result": project_tool_result(tool, event.get("result"), max_chars=900),
        }
        if event.get("error"):
            latest_tool["error"] = short_text(str(event.get("error")), 500)
        if event_type == "dashboard_tool_result":
            continue
        if not ok:
            continue
        if tool in {"load_system", "restart_system", "close_system", "clear_droplet_state"}:
            executed_inventory = None
            for name in ("droplets", "plan", "executor"):
                state_sections.pop(name, None)
        elif tool in {"clear_plan", "reset_plan"}:
            state_sections.pop("plan", None)
        # A successful MCP round-trip is direct evidence that the MCP process
        # was reachable at this timestamp, regardless of which tool ran.
        set_fact("mcp_running", True, event, f"successful_tool:{tool}")

        result = unwrap_tool_result(event.get("result"))
        if tool in {"load_system", "restart_system"}:
            set_fact("system_loaded", True, event, f"successful_tool:{tool}")
            set_fact("loaded_system", call_arguments.get("system"), event, f"successful_tool:{tool}")
            result_system = find_named_mapping(result, "system")
            system_name = call_arguments.get("system")
            if not system_name and isinstance(result_system, dict):
                system_name = result_system.get("system") or result_system.get("name")
            initialization = {
                "initialization_completed": True,
                "initialized_at": timestamp,
                "initialization_tool": tool,
                "system": system_name,
                "matrix_reset_confirmed": call_arguments.get("reset_matrix") is True,
                "do_not_repeat_initialization": True,
            }
        elif tool == "close_system":
            set_fact("system_loaded", False, event, "successful_tool:close_system")
            clear_fact("loaded_system", event, "successful_tool:close_system")
            initialization = None
        elif tool == "resume_timeline":
            set_fact("timeline_paused", False, event, "successful_tool:resume_timeline")
        elif tool == "pause_timeline":
            set_fact("timeline_paused", True, event, "successful_tool:pause_timeline")

        if tool in {"runtime_status", "timeline_status", "execution_status_summary", "execution_scene"}:
            set_fact("system_loaded", recursive_field(result, "system_loaded"), event, f"status_tool:{tool}")
        if tool in {"timeline_status", "execution_status_summary", "execution_scene"}:
            set_fact("timeline_paused", recursive_field(result, "paused"), event, f"status_tool:{tool}")

        capture_sections(result, event, f"successful_tool:{tool}")
        if tool in {"read_state", "state_summary"} and isinstance(result, dict):
            state_path = result.get("path") or call_arguments.get("path")
            if state_path:
                for name, aliases in CURRENT_STATE_SECTION_NAMES.items():
                    if state_path in aliases:
                        set_section(name, result.get("value"), event, f"successful_tool:{tool}")
                        break
        set_root_tool_section(tool, result, event, set_section)
        capture_executed_inventory(result, event, f"successful_tool:{tool}:executed")
        if isinstance(event.get("current_state_plan"), dict):
            set_section("plan", event["current_state_plan"], event, "authoritative_plan_observation")

    known = {name: value for name, value in facts.items()}
    if isinstance(live_snapshot, dict) and live_snapshot:
        live_at = str(live_snapshot.get("updated_at") or "") or None
        live_event = {"ts": live_at, "t": None}
        runtime = live_snapshot.get("runtime")
        scene = live_snapshot.get("scene")
        live_reliable = not live_snapshot.get("live_poll_degraded")
        if runtime is not None and live_reliable:
            if fact_observation_is_newer(known.get("mcp_running"), live_at):
                set_fact("mcp_running", True, live_event, "dashboard_live_snapshot:runtime")
        live_system = find_named_mapping(runtime, "system")
        live_system_loaded = recursive_field(runtime, "system_loaded")
        if live_system_loaded is None and isinstance(live_system, dict):
            live_system_loaded = live_system.get("loaded")
        live_timeline_paused = recursive_field(scene, "paused")
        if live_reliable and fact_observation_is_newer(known.get("system_loaded"), live_at):
            set_fact("system_loaded", live_system_loaded, live_event, "dashboard_live_snapshot:runtime")
            if live_system_loaded is False:
                clear_fact("loaded_system", live_event, "dashboard_live_snapshot:runtime")
            elif live_system_loaded is True and isinstance(live_system, dict):
                set_fact(
                    "loaded_system",
                    live_system.get("system") or live_system.get("name"),
                    live_event,
                    "dashboard_live_snapshot:runtime",
                )
        if live_reliable and fact_observation_is_newer(known.get("timeline_paused"), live_at):
            set_fact("timeline_paused", live_timeline_paused, live_event, "dashboard_live_snapshot:scene")
        known = {name: value for name, value in facts.items()}
        if live_reliable and fact_observation_is_newer({"observed_at": latest_event_at}, live_at):
            latest_event_at = live_at
        if live_reliable:
            for root_name, root in (
                ("runtime", runtime),
                ("state", live_snapshot.get("state")),
                ("scene", scene),
                ("visualizers", live_snapshot.get("visualizers")),
            ):
                capture_sections(root, live_event, f"dashboard_live_snapshot:{root_name}")
                if root_name == "visualizers":
                    set_section("visualizers", unwrap_tool_result(root), live_event, "dashboard_live_snapshot:visualizers")
                capture_executed_inventory(root, live_event, f"dashboard_live_snapshot:{root_name}:executed")
            # A plan_summary poll is separate from dashboard_scene: the latter
            # may have no timeline because recording was never started or because
            # its event tail is sparse. Consume the MCP observation only when the
            # poll succeeded; a degraded poll stays explicitly stale/unknown.
            live_plan = live_snapshot.get("plan")
            live_plan_observation = live_snapshot.get("plan_observation")
            if isinstance(live_plan, dict) and (
                not isinstance(live_plan_observation, dict)
                or live_plan_observation.get("status") == "fresh"
            ):
                plan_at = (
                    live_plan.get("dashboard_live_captured_at")
                    or live_plan_observation.get("observed_at")
                    if isinstance(live_plan_observation, dict)
                    else None
                ) or live_at
                plan_event = {"ts": plan_at, "t": None, "tool": "plan_summary"}
                capture_sections(live_plan, plan_event, "dashboard_live_snapshot:plan_summary")
    if executed_inventory is not None:
        state_sections["droplets"] = executed_inventory
    unknown = [name for name in ("mcp_running", "system_loaded", "loaded_system", "timeline_paused") if name not in known]
    system_loaded = known.get("system_loaded", {}).get("value")
    if initialization is not None and system_loaded is not True:
        initialization = {
            **initialization,
            "initialization_completed": False,
            "do_not_repeat_initialization": False,
            "current_system_loaded": system_loaded,
        }
    elif initialization is None:
        initialization = {
            "initialization_completed": system_loaded is True,
            "initialized_at": None,
            "initialization_tool": None,
            "matrix_reset_confirmed": None,
            "do_not_repeat_initialization": system_loaded is True,
        }

    completed_steps = build_completed_steps(events)
    # A newly created dashboard run may intentionally reuse the same physical
    # MCP process.  In that case the live plan/droplets are real, but they may
    # have been produced by a previous run (and often by a different model).
    # Make that boundary explicit so a repeated action objective is not
    # mistaken for a verification-only request.
    run_created = next(
        (event for event in events if event.get("type") == "cockpit_run_created"),
        None,
    )
    model_turn_count = sum(1 for event in events if event.get("type") == "agent_model_response")
    new_dashboard_run = run_created is not None
    initial_turn = bool(new_dashboard_run and model_turn_count == 0)
    run_start_event = next(
        (event for event in events if event.get("type") == "timeline_default_off"),
        None,
    )
    inherited_state = bool(
        new_dashboard_run
        and isinstance(run_start_event, dict)
        and (
            run_start_event.get("system_loaded") is True
            or isinstance(run_start_event.get("status"), dict)
            or isinstance(run_start_event.get("result"), dict)
        )
    )
    work = current_run_work_provenance(events)
    for name in ("plan", "executor", "droplets"):
        if name in state_sections:
            state_sections[name]["work_scope"] = work[name]
    initialization["initialized_in_current_run"] = initialization.get("initialization_tool") is not None
    objective_status = "not_provided"
    if objective:
        objective_status = "active" if objective_source == "active_goal" else "request"
    pending_objective = {
        "status": objective_status,
        "source": objective_source if objective else None,
        "objective": str(objective).strip() if objective else None,
    }
    generated_at = datetime.now(timezone.utc).isoformat()
    active_event_waits = build_active_event_waits(events)
    last_completed = completed_steps[-1] if completed_steps else None
    last_completed_step = selected_fields(
        last_completed,
        ("observed_at", "tool", "ok"),
    ) if isinstance(last_completed, dict) else None
    live_observation = (
        {
            "observed_at": str(live_snapshot.get("updated_at") or "") or None,
            "degraded": bool(live_snapshot.get("live_poll_degraded")),
            "error": short_text(str(live_snapshot.get("live_poll_error") or ""), 800) or None,
        }
        if isinstance(live_snapshot, dict) and live_snapshot
        else None
    )
    plan_observation = live_snapshot.get("plan_observation") if isinstance(live_snapshot, dict) else None
    if isinstance(plan_observation, dict):
        live_observation = live_observation or {}
        live_observation["plan"] = {
            key: plan_observation.get(key)
            for key in ("status", "source", "observed_at", "complete", "degraded", "error")
            if plan_observation.get(key) is not None
        }
    return {
        "schema_version": 5,
        "section": "CURRENT_STATE",
        "authority": "latest_dashboard_observations_and_confirmed_tool_results",
        "generated_at": generated_at,
        "observed_through": latest_event_at,
        "freshness": "current_as_of_observed_through",
        "CURRENT_STATE_ESSENTIAL": {
            "facts": known,
            "unknown_facts": unknown,
            "lifecycle": initialization,
            "HARDWARE": {name: section for name, section in state_sections.items()
                         if name not in {"plan", "executor", "droplets", "routine", "temperature_routine", "execution_wait"}},
            "TIMELINE": build_current_timeline(state_sections),
            "live_observation": live_observation,
        },
        "COMPLETED_STEPS": {
            "count": len(completed_steps),
            "last": last_completed_step,
            "semantics": "count and last confirmed action only; full evidence remains in the HEAP and event log",
        },
        "PENDING_OBJECTIVE": {key: value for key, value in pending_objective.items() if value is not None},
        "RUN_CONTEXT": {
            "run_id": next((event.get("run_id") for event in events if event.get("run_id")), None),
            "execution_mode": (
                "new_run_initial_turn" if initial_turn
                else "new_run_continuation" if new_dashboard_run
                else "continuation"
            ),
            "physical_state_may_be_inherited": inherited_state,
            "completed_execution_in_current_run": work["completed_execution"],
        },
        "ACTIVE_EVENT_WAITS": active_event_waits,
        "LATEST_TOOL_RESULT": latest_tool,
    }


def current_state_for_model(current: dict[str, Any]) -> dict[str, Any]:
    """Select operational facts for the wire; retain rich observations internally.

    Timestamps, provenance and availability flags are used while reconciling
    observations. They are not a useful second copy of each fact in the prompt.
    This is an explicit projection, not a recursive dump with a denylist.
    """
    def pick(value: dict[str, Any], *keys: str) -> dict[str, Any]:
        return {key: value[key] for key in keys if key in value}

    def alias(value: dict[str, Any], *keys: str) -> Any:
        return next((value[key] for key in keys if value.get(key) is not None), None)

    def section_value(section: Any) -> dict[str, Any]:
        if not isinstance(section, dict):
            return {}
        value = section.get("value", section)
        return value if isinstance(value, dict) else {}

    essential = current.get("CURRENT_STATE_ESSENTIAL") or {}
    facts = {key: value.get("value")
             for key, value in (essential.get("facts") or {}).items() if isinstance(value, dict)}
    lifecycle = essential.get("lifecycle") or {}
    hardware: dict[str, Any] = {}
    observed_hardware = essential.get("HARDWARE") or essential.get("machine") or {}
    system = section_value(observed_hardware.get("system"))
    system_name = facts.get("loaded_system") or system.get("system") or system.get("name")
    system_state = {"mcp_running": facts.get("mcp_running"),
                    "loaded": facts.get("system_loaded", system.get("loaded")),
                    "name": system_name}
    system_state.update(pick(lifecycle, "initialized_in_current_run", "matrix_reset_confirmed"))
    if system.get("last_error"):
        error = system["last_error"]
        system_state["error"] = pick(error, "type", "message") if isinstance(error, dict) else str(error)
    hardware["system"] = system_state

    for name, section in observed_hardware.items():
        value = section_value(section)
        if name == "stage":
            row = pick(value, "position", "homed", "connected", "error")
            moving = alias(value, "is_moving", "moving")
            if moving is not None:
                row["moving"] = moving
        elif name == "matrix":
            row = pick(value, "active_count")
            shape = value.get("shape")
            if shape is None and isinstance(value.get("rows"), int) and isinstance(value.get("columns"), int):
                shape = [value["rows"], value["columns"]]
            if shape is not None:
                row["shape"] = shape
            voltage = value.get("voltage_status") or {}
            if voltage:
                row["voltage_values"] = (alias(voltage, "values", "voltage")
                                         if voltage.get("ok") is not False else None)
                if voltage.get("error") or voltage.get("ok") is False:
                    row["voltage_error"] = voltage.get("error") or "Voltage query failed"
            elif "voltage" in value:
                row["configured_voltage"] = value["voltage"]
        elif name in {"microscope", "camera"}:
            row = pick(value, "auto_exposure", "connected", "error")
            for target, aliases in (("channel", ("current_channel", "channel")),
                                    ("exposure_time", ("exposure_time", "ExposureTime", "exposure")),
                                    ("gain", ("gain", "analog_gain", "AnalogGain"))):
                found = alias(value, *aliases)
                if found is not None:
                    row[target] = found
        elif name == "light":
            row = pick(value, "error")
            for target, aliases in (("on", ("light_on", "enabled", "on")),
                                    ("coaxial_intensity", ("coaxial_intensity", "coaxial", "coaxial_light")),
                                    ("ring_intensity", ("ring_intensity", "ring", "ring_light"))):
                found = alias(value, *aliases)
                if found is not None:
                    row[target] = found
        elif name == "temperature":
            row = pick(value, "status", "running", "error")
            for target, aliases in (("current", ("current", "current_temperature")),
                                    ("target", ("target", "target_temperature"))):
                found = alias(value, *aliases)
                # BoxMini's cached -1 is the uninitialized/unset sentinel,
                # not a sensor observation or a requested cooling setpoint.
                if str(system_name).lower() == "boxmini" and found == -1:
                    found = None
                row[target] = found
        elif name == "visualizers":
            row = {}
            for visualizer, status in value.items():
                if not isinstance(status, dict):
                    continue
                item = pick(status, "source")
                item["running"] = status.get("is_running")
                error = alias(status, "last_display_error", "last_exit_reason")
                if error:
                    item["error"] = error
                row[visualizer] = item
        elif name == "queues":
            row = pick(value, "error")
            pending = alias(value, "pending_commands", "pending_count")
            if pending is not None:
                row["pending_commands"] = pending
            problems = {}
            for queue, status in (value.get("queues") or {}).items():
                if not isinstance(status, dict):
                    continue
                issue = {}
                if status.get("worker_alive") is False:
                    issue["worker_alive"] = False
                if status.get("last_error"):
                    issue["error"] = status["last_error"]
                if issue:
                    problems[queue] = issue
            if problems:
                row["errors"] = problems
        else:
            continue
        if row:
            hardware[name] = row

    timeline: dict[str, Any] = {}
    observed_timeline = essential.get("TIMELINE") or {}
    if "timeline_paused" in facts:
        timeline["paused"] = facts["timeline_paused"]
    plan = section_value(observed_timeline.get("PLAN"))
    for name, section in observed_timeline.items():
        value = section_value(section)
        if name == "PLAN":
            row = pick(value, "total_frames", "planned_through", "index_refresh_pending")
            row.update(plan_index_for_model(value))
            if value.get("planning_success") is False:
                row["planning_error"] = "Planning failed; inspect the tool result"
            unreached = (value.get("targets_reached") or {}).get("unreached_ids")
            if unreached:
                row["unreached_ids"] = unreached
        elif name == "EXECUTOR":
            row = pick(value, "is_executing", "frame_delay", "stage_tracking_mode", "verify_positions")
            row["last_executed_frame"] = (value.get("last_executed_frame")
                                          if plan.get("execution_cursor_matches_plan") is not False else None)
            if value.get("breakpoint_reached"):
                row["breakpoint_reached"] = True
            last = value.get("last_frame") or {}
            if last.get("error"):
                row["error"] = last["error"]
                row["failed_frame"] = last.get("index", last.get("frame_index"))
        elif name == "DROPLETS":
            rows = []
            for droplet in value.get("active_droplets") or []:
                item = pick(droplet, "id", "name", "executed_position", "registered_position", "planned_target",
                            "shape_dimensions", "shape", "vital_space", "verified_at_executed_position")
                if droplet.get("planned_active") is False:
                    item["planned_active"] = False
                if droplet.get("parent_ids"):
                    item["parent_ids"] = droplet["parent_ids"]
                if "shape" not in item and "shape_dimensions" not in item and "shape_cell_count" in droplet:
                    item["shape_cell_count"] = droplet["shape_cell_count"]
                verification = droplet.get("last_verification")
                if isinstance(verification, dict):
                    item["last_verification"] = pick(verification, "result", "position", "frame_index", "simulated")
                rows.append(item)
            row = {"active_droplets": None if value.get("inventory_available") is False else rows}
            missing = value.get("inventory_omitted_ids")
            if missing:
                row["missing_ids"] = missing
        elif name in {"ROUTINE", "TEMPERATURE_ROUTINE", "EXECUTION_WAIT"}:
            row = pick(value, "job_id", "operation_id", "status", "running", "completed", "ok",
                       "current_step", "total_steps", "target", "current_temperature", "error",
                       "recommended_wait_seconds", "recommended_status_call")
        else:
            continue
        if section.get("work_scope"):
            row["work_scope"] = section["work_scope"]
        timeline[name] = row

    snapshot: dict[str, Any] = {"current_time": current.get("generated_at"),
                              "CURRENT_STATE_ESSENTIAL": {"HARDWARE": hardware, "TIMELINE": timeline}}
    # Healthy observation metadata is redundant. A degraded readout is a
    # necessary exception: older values must not look freshly confirmed.
    live = essential.get("live_observation") or {}
    if live.get("degraded"):
        snapshot["state_error"] = live.get("error") or "Live observation unavailable; confirm required state"
    if plan.get("index_refresh_pending"):
        expected = plan["index_refresh_pending"].get("total_frames")
        warning = f"Plan index refresh pending (latest frame count: {expected}); PLAN shows the last indexed plan."
        snapshot["state_error"] = "; ".join(filter(None, (snapshot.get("state_error"), warning)))
    steps = current.get("COMPLETED_STEPS") or {}
    if steps:
        snapshot["COMPLETED_STEPS"] = {"count": steps.get("count", 0)}
        last = steps.get("last") or {}
        if last.get("tool"):
            snapshot["COMPLETED_STEPS"]["last_tool"] = last["tool"]
    pending = current.get("PENDING_OBJECTIVE")
    if isinstance(pending, dict):
        snapshot["PENDING_OBJECTIVE"] = pick(pending, "status", "objective", "objective_reference")
    run = current.get("RUN_CONTEXT") or {}
    if run:
        snapshot["RUN_CONTEXT"] = pick(run, "execution_mode", "completed_execution_in_current_run")
    waits = []
    for wait in (current.get("ACTIVE_EVENT_WAITS") or {}).get("waits") or []:
        item = pick(wait, "subscription_id", "event_types", "instruction", "expires_at")
        for key in ("filter", "conditions"):
            if wait.get(key):
                item[key] = wait[key]
        if wait.get("once") is False:
            item["remaining_triggers"] = max(0, int(wait.get("max_triggers") or 1) - int(wait.get("trigger_count") or 0))
        waits.append(item)
    snapshot["ACTIVE_EVENT_WAITS"] = waits
    latest = current.get("LATEST_TOOL_RESULT") or {}
    if latest:
        snapshot["LATEST_TOOL_RESULT"] = pick(latest, "tool", "ok", "error")
        # Full successful output already lives in the paired HEAP exchange.
        # Preserve failure details so required recovery is still explicit.
        if latest.get("ok") is False:
            snapshot["LATEST_TOOL_RESULT"].update(pick(latest, "arguments", "result"))
    return snapshot


def current_run_work_provenance(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Attribute work to actions in this run, never to refreshed status reads."""
    scope = {name: "inherited_or_unattributed" for name in ("plan", "executor", "droplets")}
    scope["completed_execution"] = False
    calls = tool_call_arguments_by_event_id(events)
    execution_started = False
    for event in events:
        if event.get("type") == "execution_wait_finished" and execution_started:
            state = event.get("state") or {}
            executor = state.get("executor_status") or {}
            if state.get("ok") is True and state.get("completed") is True and executor.get("frames_executed", 0) > 0:
                scope["completed_execution"] = True
            continue
        if event.get("type") != "mcp_tool_result" or not successful_tool_event(event):
            continue
        tool = event.get("tool")
        result = unwrap_tool_result(event.get("result"))
        if not isinstance(result, dict):
            continue
        arguments = calls.get(str(event.get("call_event_id") or ""), event.get("arguments") or {})
        if tool in {"load_system", "restart_system"} and arguments.get("reset_matrix") is True:
            scope.update({name: "current_run_reset" for name in ("plan", "executor", "droplets")})
            scope["completed_execution"] = False
            execution_started = False
        elif tool in {"add_droplets", "create_droplet", "clear_plan", "reset_plan"} or (
            str(tool).startswith("plan_") and tool not in STATE_SNAPSHOT_TOOLS
        ):
            if result.get("running") is not True and result.get("planning_success") is not False:
                scope["plan"] = "current_run"
        elif tool in {"start_plan", "resume_plan", "execute_segment_to_breakpoint"}:
            # An already-complete/status-only response does not perform work.
            executor = result.get("execution_status") or result.get("executor_status") or {}
            action = result.get("action")
            if action in {"start_plan", "resume_plan"} or (
                tool in {"start_plan", "resume_plan"} and executor.get("is_executing") is True
            ):
                execution_started = True
                scope["executor"] = scope["droplets"] = "current_run"
                scope["completed_execution"] = False
                wait = result.get("wait_status") or {}
                if (result.get("completed") is True or wait.get("ok") is True and wait.get("completed") is True) and executor.get("frames_executed", 0) > 0:
                    scope["completed_execution"] = True
    return scope


def build_active_event_waits(
    events: list[dict[str, Any]],
    now: float | None = None,
) -> dict[str, Any]:
    """Reconstruct pending event continuations from append-only lifecycle events."""

    active: dict[str, dict[str, Any]] = {}
    for event in events:
        event_type = str(event.get("type") or "")
        subscription_id = str(event.get("subscription_id") or "").strip()
        if not subscription_id:
            continue
        if event_type == "dashboard_event_wakeup_armed":
            active[subscription_id] = {
                "subscription_id": subscription_id,
                "event_types": [str(item) for item in event.get("event_types") or [] if str(item).strip()],
                "filter": bounded_projection(dict(event.get("filter") or {}), 400),
                "conditions": bounded_projection(event.get("conditions") or [], 400),
                "instruction": short_text(str(event.get("instruction") or ""), 320),
                "once": bool(event.get("once", True)),
                "max_triggers": max(1, int(event.get("max_triggers") or 1)),
                "trigger_count": 0,
                "armed_at": event.get("created_at") or event_timestamp(event),
                "listen_since_t": event.get("listen_since_t"),
                "expires_at": event.get("expires_at"),
            }
            continue
        if event_type == "dashboard_event_wakeup_triggered":
            subscription = active.get(subscription_id)
            if subscription is None:
                continue
            trigger_count = int(event.get("trigger_count") or subscription.get("trigger_count") or 0)
            subscription["trigger_count"] = trigger_count
            terminal_failure = (event.get("event") or {}).get("type") in {"dashboard_event_wait_timeout", "operation_monitor_failed"}
            if subscription.get("once", True) or trigger_count >= int(subscription.get("max_triggers") or 1) or terminal_failure:
                active.pop(subscription_id, None)
            continue
        if event_type in {"dashboard_event_wakeup_cancelled", "dashboard_event_wakeup_expired"}:
            active.pop(subscription_id, None)

    current_time = datetime.now(timezone.utc).timestamp() if now is None else float(now)
    waits = []
    for subscription in active.values():
        expires_at = subscription.get("expires_at")
        try:
            expired = expires_at is not None and float(expires_at) <= current_time
        except (TypeError, ValueError):
            expired = False
        if not expired:
            waits.append(subscription)
    waits = waits[-MAX_ACTIVE_EVENT_WAITS:]
    return {
        "count": len(waits),
        "waits": waits,
        "semantics": (
            "Pending event-driven continuations in this run. Each matching future event resumes the saved request "
            "and agent context, with or without an active goal; an empty list means no automatic continuation is currently armed."
        ),
    }


def fact_observation_is_newer(existing: dict[str, Any] | None, candidate: str | None) -> bool:
    if not candidate:
        return False
    if not isinstance(existing, dict) or not existing.get("observed_at"):
        return True
    return timestamp_order_value(candidate) >= timestamp_order_value(str(existing["observed_at"]))


def timestamp_order_value(value: str) -> float:
    text = str(value or "").strip()
    try:
        return float(text)
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def event_timestamp(event: dict[str, Any]) -> str | None:
    value = event.get("ts")
    if value not in (None, ""):
        return str(value)
    value = event.get("t")
    if isinstance(value, (int, float)) and value > 1_000_000_000:
        return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat()
    return str(value) if value not in (None, "") else None


def successful_tool_event(event: dict[str, Any]) -> bool:
    return not (
        event.get("ok") is False
        or event.get("level") == "error"
        or bool(event.get("error"))
    )


def unwrap_tool_result(value: Any) -> Any:
    """Expose common MCP result envelopes for state-field lookup."""

    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith(("{", "[")):
            try:
                return unwrap_tool_result(json.loads(stripped))
            except json.JSONDecodeError:
                return value
        return value
    if not isinstance(value, dict):
        return value
    structured = value.get("structuredContent")
    if isinstance(structured, dict):
        return unwrap_tool_result(structured.get("result", structured))
    content = value.get("content")
    if isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                parsed = unwrap_tool_result(part["text"])
                if not isinstance(parsed, str):
                    return parsed
    return value.get("result", value)


def recursive_field(value: Any, field: str) -> Any:
    if isinstance(value, dict):
        if field in value and value[field] is not None:
            return value[field]
        for nested in value.values():
            found = recursive_field(nested, field)
            if found is not None:
                return found
    elif isinstance(value, list):
        for nested in value:
            found = recursive_field(nested, field)
            if found is not None:
                return found
    return None


def find_named_mapping(value: Any, name: str) -> dict[str, Any] | None:
    """Find the first named object in an already-unwrapped state payload."""

    if isinstance(value, dict):
        direct = value.get(name)
        if isinstance(direct, dict):
            return direct
        for nested in value.values():
            found = find_named_mapping(nested, name)
            if found is not None:
                return found
    elif isinstance(value, list):
        for nested in value:
            found = find_named_mapping(nested, name)
            if found is not None:
                return found
    return None


def selected_fields(value: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    return {
        field: compact_value(value[field], path=f"current_state.{field}")
        for field in fields
        if field in value and value[field] is not None
    }


def droplet_shape_state_projection(shape: Any) -> tuple[list[list[int]] | None, list[int] | None, int | None]:
    """Keep useful droplet geometry without copying large rectangular cell lists."""
    if not isinstance(shape, list):
        return None, None, None
    cells: list[list[int]] = []
    for item in shape:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            return None, None, None
        try:
            cell = [int(item[0]), int(item[1])]
        except (TypeError, ValueError):
            return None, None, None
        cells.append(cell)
    if not cells:
        return [], [0, 0], 0
    height = max(cell[0] for cell in cells) + 1
    width = max(cell[1] for cell in cells) + 1
    dimensions = [height, width]
    rectangular = len(cells) == height * width and len({tuple(cell) for cell in cells}) == len(cells)
    if rectangular or len(cells) > 64:
        return None, dimensions, len(cells)
    return cells, dimensions, len(cells)


def compact_active_droplet_inventory(value: dict[str, Any]) -> dict[str, Any]:
    """Project scoped droplet records without promoting planned state to physical facts."""
    raw_ids = value.get("active_droplet_ids")
    active_ids: list[int] = []
    if isinstance(raw_ids, list):
        for raw_id in raw_ids:
            try:
                droplet_id = int(raw_id)
            except (TypeError, ValueError):
                continue
            if droplet_id not in active_ids:
                active_ids.append(droplet_id)
    active_id_set = set(active_ids)
    raw_droplets = value.get("droplets")
    candidates = raw_droplets if isinstance(raw_droplets, list) else []
    records: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    for item in candidates:
        if not isinstance(item, dict):
            continue
        raw_id = item.get("id", item.get("droplet_id"))
        try:
            droplet_id = int(raw_id)
        except (TypeError, ValueError):
            continue
        if active_id_set:
            if droplet_id not in active_id_set:
                continue
        elif item.get("active") is not True:
            continue
        if droplet_id in seen_ids:
            continue
        seen_ids.add(droplet_id)
        record = selected_fields(
            item,
            (
                "id",
                "droplet_id",
                "active",
                "current_position",
                "registered_position",
                "top_left_corner",
                "target_position",
                "at_target",
                "shape_size",
                "width",
                "height",
                "vital_space",
                "name",
                "parent_ids",
                "verified",
                "executed_position",
                "planned_target",
                "planned_active",
                "verified_at_executed_position",
                "last_verification",
            ),
        )
        record["id"] = droplet_id
        if "droplet_id" in record:
            record["droplet_id"] = droplet_id
        if "top_left_corner" not in record and "current_position" in record:
            # DropLogic's current_position is the registered origin corner.
            record["top_left_corner"] = record["current_position"]
        if "executed_position" not in record:
            record["registered_position"] = record.get("registered_position", record.get("top_left_corner"))
            record["planned_target"] = record.get("target_position")
        for key in ("current_position", "top_left_corner", "target_position", "at_target", "verified"):
            record.pop(key, None)
        shape, dimensions, cell_count = droplet_shape_state_projection(item.get("shape"))
        if shape is not None and shape:
            record["shape"] = shape
        if dimensions is not None:
            record["shape_dimensions"] = dimensions
        if cell_count is not None:
            record["shape_cell_count"] = cell_count
        elif record.get("height") is not None and record.get("width") is not None:
            try:
                record["shape_dimensions"] = [int(record["height"]), int(record["width"])]
            except (TypeError, ValueError):
                pass
        if "shape_cell_count" not in record and record.get("shape_size") is not None:
            record["shape_cell_count"] = record["shape_size"]
        records.append(record)

    records.sort(key=lambda item: int(item.get("id", item.get("droplet_id", 0))))
    omitted_ids = [droplet_id for droplet_id in active_ids if droplet_id not in seen_ids]
    selected: list[dict[str, Any]] = []
    used_chars = 0
    for record in records:
        record_chars = encoded_json_length(record) + 1
        if len(selected) >= MAX_ACTIVE_DROPLETS_IN_STATE or used_chars + record_chars > MAX_ACTIVE_DROPLET_STATE_CHARS:
            record_id = record.get("id", record.get("droplet_id"))
            if isinstance(record_id, int) and record_id not in omitted_ids:
                omitted_ids.append(record_id)
            continue
        selected.append(record)
        used_chars += record_chars

    return {
        "active_droplets": selected,
        "inventory_complete": not omitted_ids and value.get("inventory_available") is not False,
        "inventory_count": len(selected),
        "inventory_omitted_ids": omitted_ids,
        "inventory_budget_chars": MAX_ACTIVE_DROPLET_STATE_CHARS,
    }


def compact_queue_wait_state(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    projected = selected_fields(
        value,
        (
            "pending_count",
            "pending_commands",
            "failed_queue",
            "error",
            "retry_count",
            "successful_attempt",
            "success",
            "ok",
        ),
    )
    attempts = value.get("attempts")
    if isinstance(attempts, list):
        projected.setdefault("attempt_count", len(attempts))
        errors = [
            attempt.get("error")
            for attempt in attempts
            if isinstance(attempt, dict) and attempt.get("error")
        ]
        if errors and "error" not in projected:
            projected["error"] = compact_value(errors[-1], path="current_state.executor.queue_error")
        if "successful_attempt" not in projected:
            for index, attempt in enumerate(attempts, start=1):
                if isinstance(attempt, dict) and (attempt.get("success") is True or attempt.get("ok") is True):
                    projected["successful_attempt"] = index
                    break
    queue_wait = value.get("queue_wait")
    if isinstance(queue_wait, dict):
        for field in ("pending_count", "pending_commands", "failed_queue", "error", "success", "ok"):
            if field not in projected and queue_wait.get(field) is not None:
                projected[field] = compact_value(
                    queue_wait[field], path=f"current_state.executor.queue_wait.{field}"
                )
    return projected or None


def compact_executor_frame(value: Any, *, applied: bool = False) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    fields = (
        "index",
        "frame_index",
        "started_at",
        "start_time",
        "finished_at",
        "finish_time",
        "applied_at",
        "duration",
        "duration_seconds",
        "elapsed_seconds",
        "error",
        "ok",
        "success",
        "retry_count",
        "successful_attempt",
    )
    if applied:
        fields += ("plan_id", "plan_frame_count", "active_droplet_ids")
    projected = selected_fields(value, fields)
    queue = compact_queue_wait_state(value.get("matrix_queue_wait"))
    if queue:
        projected["matrix_queue_wait"] = queue
    return projected or None


def nonnegative_frame_number(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value < 0 or not float(value).is_integer():
        return None
    return int(value)


def last_executed_frame(value: dict[str, Any]) -> int | None:
    """Use applied-frame evidence; current_frame may be the next/failed frame."""
    applied = value.get("last_applied_frame")
    if isinstance(applied, dict) and "index" in applied:
        return nonnegative_frame_number(applied["index"])
    for key in ("last_applied_frame_index", "last_executed_frame"):
        if key in value:
            return nonnegative_frame_number(value[key])
    # Older status replies lack applied-frame metadata, but count only
    # completed frames. Never infer success from last_frame or progress.
    count = nonnegative_frame_number(value.get("frames_executed"))
    return count - 1 if count else None


def compact_plan_tasks(value: dict[str, Any], total_frames: int | None) -> dict[str, Any]:
    """Index existing plan metadata, without scanning geometry or summarizing with an LLM."""
    source = next((key for key in ("events", "actions", "recent_events", "event_index", "tasks")
                   if isinstance(value.get(key), (list, tuple))), None)
    if source is None:
        return {"tasks": [], "task_index_available": False}
    tasks = []
    for item in value[source]:
        fallback_frame = None
        if source in {"events", "recent_events"} and isinstance(item, (list, tuple)) and len(item) >= 3 and isinstance(item[2], dict):
            fallback_frame, action, metadata = item[0], item[1], item[2]
        elif source == "event_index" and isinstance(item, (list, tuple)) and len(item) >= 4:
            action, metadata = item[1], {"frame_span": item[2], "droplet_ids": item[3]}
        elif isinstance(item, dict):
            action, metadata = item.get("action") or item.get("type"), item
        else:
            continue
        span = metadata.get("frame_span") or metadata.get("frames")
        if not isinstance(span, (list, tuple)) or len(span) != 2:
            span = [fallback_frame, fallback_frame]
        start, end = (nonnegative_frame_number(frame) for frame in span)
        if not action or start is None or end is None or start > end:
            continue
        if total_frames is not None:
            if start >= total_frames:
                continue
            end = min(end, total_frames - 1)
        task = {"action": short_text(str(action).lower(), 60), "frames": [start, end]}
        ids = []
        for key in ("droplet_ids", "droplet_id", "new_droplet_ids", "new_droplet_id", "merged_droplet_id"):
            raw_ids = metadata.get(key)
            for droplet_id in raw_ids if isinstance(raw_ids, (list, tuple)) else [raw_ids]:
                if isinstance(droplet_id, (str, int)) and not isinstance(droplet_id, bool) and droplet_id not in ids:
                    ids.append(droplet_id)
        if ids:
            task["droplet_ids"] = ids[:8]
            if len(ids) > 8:
                task["omitted_droplet_id_count"] = len(ids) - 8
        tasks.append(task)
    tasks.sort(key=lambda task: (task["frames"][0], task["frames"][1]))
    kept = tasks[-MAX_PLAN_TASKS_IN_STATE:]
    result = {"tasks": kept, "task_index_available": True}
    omitted = tasks[:len(tasks) - len(kept)]
    if omitted:
        result["omitted_prefix"] = {
            "frames": [min(task["frames"][0] for task in omitted), max(task["frames"][1] for task in omitted)],
            "task_count": len(omitted),
        }
    elif isinstance(value.get("omitted_prefix"), dict):
        result["omitted_prefix"] = selected_fields(value["omitted_prefix"], ("frames", "task_count"))
    prior_omitted = nonnegative_frame_number(value.get("events_omitted")) or 0
    if prior_omitted:
        # Status tools may already omit events without describing their
        # spans. Do not invent the omitted frame coverage in that case.
        result["omitted_prefix"] = {"frames": None, "task_count": prior_omitted + len(omitted)}
    return result


def plan_index_for_model(plan: dict[str, Any]) -> dict[str, Any]:
    """Fit complete recent tasks plus their omission range within 800 wire chars."""
    if plan.get("task_index_available") is False or not isinstance(plan.get("tasks"), list):
        return {"tasks": None}
    tasks = plan["tasks"]
    prior = plan.get("omitted_prefix")
    keep = min(len(tasks), MAX_PLAN_TASKS_IN_STATE)
    while True:
        omitted = tasks[:len(tasks) - keep]
        index: dict[str, Any] = {"tasks": tasks[len(tasks) - keep:]}
        if omitted or isinstance(prior, dict):
            spans = [task["frames"] for task in omitted]
            unknown_range = isinstance(prior, dict) and prior.get("frames") is None
            if isinstance(prior, dict) and isinstance(prior.get("frames"), list):
                spans.append(prior["frames"])
            index["omitted_prefix"] = {
                "frames": ([min(span[0] for span in spans), max(span[1] for span in spans)]
                           if spans and not unknown_range else None),
                "task_count": len(omitted) + (prior.get("task_count", 0) if isinstance(prior, dict) else 0),
            }
        if len(json.dumps(index, ensure_ascii=True, separators=(",", ":"))) <= MAX_PLAN_INDEX_CHARS_FOR_MODEL or keep == 0:
            return index
        keep -= 1


def build_current_timeline(sections: dict[str, dict[str, Any]]) -> dict[str, Any]:
    timeline = {name.upper(): section for name, section in sections.items()
                if name in {"plan", "executor", "droplets", "routine", "temperature_routine", "execution_wait"}}
    plan_section = timeline.get("PLAN")
    if plan_section:
        plan = plan_section["value"]
        executor = timeline.get("EXECUTOR", {}).get("value", {})
        applied = executor.get("last_applied_frame") or {}
        cursor_known = executor.get("execution_cursor_known", False)
        plan_id, executed_plan_id = plan.get("plan_id"), applied.get("plan_id")
        cursor_matches = not (plan_id is not None and executed_plan_id is not None and plan_id != executed_plan_id)
        executed = executor.get("last_executed_frame") if cursor_known and cursor_matches else None
        plan["executed_through"] = executed
        plan["execution_cursor_known"] = cursor_known and cursor_matches
        if not cursor_matches:
            plan["execution_cursor_matches_plan"] = False
        planned = plan.get("planned_through")
        next_frame = executed + 1 if executed is not None else 0
        if plan.get("total_frames") == 0:
            plan["pending_frames"] = []
        elif not cursor_known or not cursor_matches or plan.get("total_frames") is None:
            plan["pending_frames"] = None
        else:
            plan["pending_frames"] = [next_frame, planned] if planned is not None and next_frame <= planned else []
    return timeline


def project_current_state_section(name: str, value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    if name == "system":
        projected = selected_fields(
            value,
            ("loaded", "system", "loaded_at", "name", "session_id", "runtime_mode", "last_error"),
        )
        return projected or None
    if name == "executor":
        projected = selected_fields(
            value,
            (
                "is_executing",
                "current_frame",
                "total_frames",
                "frames_executed",
                "frame_delay",
                "progress",
                "breakpoint_reached",
                "stage_tracking_mode",
                "fixed_stage_position",
                "verify_positions",
                "last_stage_target_position",
            ),
        )
        if not projected and not any(key in value for key in
                                    ("is_executing", "current_frame", "frames_executed", "last_frame",
                                     "last_applied_frame", "last_applied_frame_index", "last_executed_frame")):
            return None
        projected["last_executed_frame"] = last_executed_frame(value)
        applied = value.get("last_applied_frame")
        projected["execution_cursor_known"] = (
            isinstance(applied, dict) and "index" in applied
            or any(key in value for key in ("last_applied_frame_index", "last_executed_frame"))
            or nonnegative_frame_number(value.get("frames_executed")) is not None
        )
        last_frame = compact_executor_frame(value.get("last_frame"))
        if last_frame:
            projected["last_frame"] = last_frame
        last_applied_frame = compact_executor_frame(value.get("last_applied_frame"), applied=True)
        if last_applied_frame:
            projected["last_applied_frame"] = last_applied_frame
        return projected or None
    if name == "plan":
        projected = selected_fields(
            value,
            (
                "available",
                "plan_id",
                "frame_count",
                "planning_success",
                "active_droplet_ids",
                "targets_reached",
                "event_count",
            ),
        )
        total = nonnegative_frame_number(value.get("frame_count", value.get("total_frames")))
        projected.pop("frame_count", None)
        projected.update({"frame_index_base": 0, "ranges_are_inclusive": True,
                          "total_frames": total, "planned_through": total - 1 if total else None})
        projected.update(compact_plan_tasks(value, total))
        targets = value.get("targets_reached")
        if isinstance(targets, dict):
            reached = [key for key, state in targets.items() if state is True]
            unreached = [key for key, state in targets.items() if state is False]
            projected["targets_reached"] = {
                "reached_count": len(reached),
                "unreached_ids": unreached[:32],
                "omitted_unreached_count": max(0, len(unreached) - 32),
            }
        return projected or None
    if name == "droplets":
        projected = selected_fields(value, ("total_droplets", "active_droplet_ids", "has_plan", "frame_index", "inventory_available"))
        projected["position_semantics"] = value.get("position_semantics", "registered_plan_state_not_physical_observation")
        # Keep the complete active registry available in the replaceable state
        # suffix. Historical/inactive droplets remain available on demand via
        # droplet_info and droplets_summary.
        projected.update(compact_active_droplet_inventory(value))
        return projected or None
    if name == "matrix":
        matrix_summary = value.get("matrix")
        if isinstance(matrix_summary, dict):
            value = {**matrix_summary, **value}
        projected = selected_fields(
            value,
            (
                "rows",
                "columns",
                "shape",
                "active_count",
                "zero_count",
                "voltage",
                "version",
            ),
        )
        voltage_status = value.get("voltage_status")
        if not isinstance(voltage_status, dict) and any(
            key in value for key in ("values", "display", "count", "all_equal", "state_voltage")
        ):
            voltage_status = value
        if isinstance(voltage_status, dict):
            projected["voltage_status"] = selected_fields(
                voltage_status,
                (
                    "ok",
                    "source",
                    "values",
                    "voltage",
                    "state_voltage",
                    "count",
                    "all_equal",
                    "display",
                    "read_at",
                    "observed_at",
                    "error",
                ),
            )
        return projected or None
    if name == "visualizers":
        projected: dict[str, Any] = {}
        for visualizer, status in value.items():
            if not isinstance(status, dict):
                continue
            projected[str(visualizer)] = selected_fields(
                status,
                (
                    "available",
                    "is_running",
                    "source",
                    "window_mode",
                    "headless_active",
                    "display_active",
                    "last_exit_reason",
                    "last_display_error",
                ),
            )
        return projected or None
    if name == "temperature":
        return selected_fields(
            value,
            ("target", "target_temperature", "current", "current_temperature", "status", "running", "error"),
        ) or None
    if name == "stage":
        return selected_fields(value, ("position", "motion_params", "is_moving", "moving", "homed",
                                       "connected", "status", "error")) or None
    if name in {"microscope", "camera"}:
        return selected_fields(value, ("current_channel", "channel", "auto_exposure", "exposure_time",
                                       "ExposureTime", "exposure", "gain", "analog_gain", "AnalogGain",
                                       "connected", "is_running", "status", "error")) or None
    if name == "light":
        return selected_fields(value, ("coaxial_intensity", "coaxial", "coaxial_light", "ring_intensity",
                                       "ring", "ring_light", "light_on", "enabled", "on", "error")) or None
    if name == "queues":
        projected = selected_fields(value, ("pending_commands", "pending_count", "busy", "all_idle", "error"))
        queues = value.get("queues")
        if isinstance(queues, dict):
            projected["queues"] = {
                str(key): selected_fields(queue, ("pending_commands", "pending_count", "pending", "busy",
                                                  "worker_alive", "in_flight", "active", "last_error"))
                for key, queue in queues.items() if isinstance(queue, dict)
            }
        return projected or None
    if name == "routine":
        return selected_fields(
            value,
            (
                "job_id",
                "running",
                "completed",
                "ok",
                "current_step",
                "total_steps",
                "target",
                "progress",
                "error",
                "recommended_wait_seconds",
                "recommended_status_call",
            ),
        ) or None
    return bounded_projection(value, 2_000)


def set_root_tool_section(
    tool: str,
    result: Any,
    event: dict[str, Any],
    setter: Any,
) -> None:
    root_sections = {
        "executor_status": "executor",
        "execution_status_summary": "executor",
        "plan_summary": "plan",
        "droplets_summary": "droplets",
        "matrix_summary": "matrix",
        "matrix_voltage_status": "matrix",
        "visualizer_status": "visualizers",
        "temperature_routine_status": "routine",
    }
    section = root_sections.get(tool)
    if section and isinstance(result, dict):
        if any(find_named_mapping(result, alias) is not None for alias in CURRENT_STATE_SECTION_NAMES.get(section, (section,))):
            return
        setter(section, result, event, f"successful_tool:{tool}")


def bounded_projection(value: Any, max_chars: int) -> Any:
    projected = compact_value(value, path="current_state.bounded")
    if encoded_json_length(projected) <= max_chars:
        return projected
    return {
        "type": "bounded_summary",
        "preview": short_text(json.dumps(projected, ensure_ascii=True, default=str), max(120, max_chars - 80)),
    }


STATUS_RESULT_TOOLS = {
    "execution_status_summary", "executor_status", "plan_summary",
}


def compact_status_tool_result(result: Any, max_chars: int, tool: str) -> dict[str, Any] | None:
    """Project MCP status envelopes before the generic JSON truncator sees them."""
    if tool not in STATUS_RESULT_TOOLS:
        return None
    if isinstance(result, dict) and (result.get("isError") or result.get("ok") is False):
        return None
    payload = unwrap_tool_result(result)
    if not isinstance(payload, dict) or payload.get("isError") or payload.get("ok") is False:
        return None

    def pick(source: Any, fields: tuple[str, ...]) -> dict[str, Any]:
        return {key: source[key] for key in fields if isinstance(source, dict) and source.get(key) is not None}

    compact: dict[str, Any] = {"_compacted_for_model": True, "tool": tool}
    compact.update(pick(payload, ("ok", "error", "reason", "message", "surface", "updated_at", "last_error",
                                  "required_next_tool", "recommended_status_call", "recommended_wait_seconds")))
    system = find_named_mapping(payload, "system")
    if system:
        compact["system"] = pick(system, ("loaded", "system", "name", "last_error"))
    executor = payload if tool == "executor_status" else find_named_mapping(payload, "executor")
    if isinstance(executor, dict):
        selected = pick(executor, ("execution_id", "is_executing", "current_frame", "total_frames",
                                   "frames_executed", "progress", "breakpoint_reached", "stage_tracking_mode",
                                   "last_stage_target_position"))
        selected["last_frame"] = pick(executor.get("last_frame"), ("index", "error", "duration_seconds"))
        selected["last_applied_frame"] = pick(executor.get("last_applied_frame"),
                                              ("index", "plan_frame_count", "active_droplet_ids"))
        compact["executor"] = {key: value for key, value in selected.items() if value not in ({}, None)}
    plan = payload if tool == "plan_summary" else find_named_mapping(payload, "plan")
    if isinstance(plan, dict):
        compact["plan"] = pick(plan, ("available", "frame_count", "planning_success", "active_droplet_ids",
                                         "targets_reached", "event_count", "conflicts_resolved"))
        events = plan.get("events")
        if isinstance(events, list):
            index = []
            for event in events:
                if not isinstance(event, list) or len(event) < 3 or not isinstance(event[2], dict):
                    continue
                meta = event[2]
                ids = (meta.get("droplet_ids") or meta.get("droplet_id") or meta.get("new_droplet_ids")
                       or meta.get("new_droplet_id") or meta.get("merged_droplet_id"))
                index.append([meta.get("event_id"), event[1], meta.get("frame_span"), ids])
            compact["plan"]["event_index"] = index
    droplets = find_named_mapping(payload, "droplets")
    if isinstance(droplets, dict):
        compact["droplets"] = pick(droplets, ("total_droplets", "active_droplet_ids", "planned_frame_index"))
    matrix = find_named_mapping(payload, "matrix")
    if isinstance(matrix, dict):
        compact["matrix"] = pick(matrix, ("available", "reason", "source", "shape", "active_count", "active_bbox"))

    for key in ("matrix", "droplets"):
        if encoded_json_length(compact) <= max_chars:
            break
        compact.pop(key, None)
    if encoded_json_length(compact) > max_chars and isinstance(compact.get("plan"), dict):
        index = compact["plan"].get("event_index")
        if isinstance(index, list):
            original_count = len(index)
            while len(index) > 8 and encoded_json_length(compact) > max_chars:
                index = index[-max(8, len(index) // 2):]
                compact["plan"]["event_index"] = index
                compact["plan"]["earlier_event_count_omitted"] = original_count - len(index)
            if encoded_json_length(compact) > max_chars:
                compact["plan"].pop("event_index", None)
                compact["plan"].pop("earlier_event_count_omitted", None)
    if encoded_json_length(compact) > max_chars and isinstance(compact.get("plan"), dict):
        reached = compact["plan"].get("targets_reached")
        if isinstance(reached, dict):
            compact["plan"]["targets_reached"] = {
                "reached_count": sum(value is True for value in reached.values()),
                "unreached_ids": [key for key, value in reached.items() if value is False],
            }
    if encoded_json_length(compact) > max_chars:
        for section in ("plan", "executor"):
            value = compact.get(section)
            if isinstance(value, dict):
                value.pop("active_droplet_ids", None)
                value.pop("last_applied_frame", None)
            if encoded_json_length(compact) <= max_chars:
                break
    return compact if encoded_json_length(compact) <= max_chars else None


def project_tool_result(
    tool: str,
    value: Any,
    max_chars: int = MAX_LEDGER_RESULT_CHARS,
    detail_ref: dict[str, Any] | None = None,
) -> Any:
    if tool in {"execute_segment_to_breakpoint", "start_execute_until_breakpoint"}:
        # Execution replies often contain the same plan, executor snapshots and
        # droplet coordinates already present in CURRENT_STATE. Keep the raw
        # event for audit/recovery, but expose only the continuation contract.
        from backend.execution_payloads import compact_execute_segment_result

        compact = compact_execute_segment_result(value, detail_ref=detail_ref)
        if encoded_json_length(compact) <= max_chars:
            return compact
        return bounded_projection(compact, max_chars)
    status_readout = compact_status_tool_result(value, max_chars, tool)
    if status_readout is not None:
        return status_readout
    result = unwrap_tool_result(value)
    if not isinstance(result, dict):
        return bounded_projection(result, max_chars)

    common_fields = (
        "ok",
        "isError",
        "reason",
        "error",
        "message",
        "next",
        "next_step",
        "required_next_tool",
        "recommended_status_call",
        "recommended_wait_seconds",
        "next_check_after_seconds",
        "job_id",
        "routine_id",
        "operation_id",
        "execution_id",
        "output_dir",
        "metadata_path",
        "method",
        "primitive",
        "running",
        "completed",
        "cancel_requested",
        "timed_out",
        "current_frame",
        "total_frames",
        "frames_executed",
        "progress",
        "breakpoint_reached",
        "frame_count",
        "planning_success",
        "active_droplet_ids",
        "created_droplet_ids",
        "deleted_droplet_ids",
    )
    projected = selected_fields(result, common_fields)
    for validation in ("primitive_validation", "move_validation", "target_validation"):
        if isinstance(result.get(validation), dict):
            projected[validation] = bounded_projection(result[validation], 500)
    for section in ("executor", "plan", "droplets", "temperature", "routine"):
        section_value = result if tool == "droplets_summary" and section == "droplets" else find_named_mapping(result, section)
        if section_value is not None:
            projected[section] = project_current_state_section(section, section_value)
            if (
                section == "droplets"
                and isinstance(section_value, dict)
                and section_value.get("detail_scope") == "requested_droplets"
                and isinstance(projected.get(section), dict)
            ):
                detailed_entries = []
                # The replaceable state keeps the active registry under
                # ``active_droplets``.  A targeted droplets_summary response
                # may still expose the requested records as ``droplets`` so
                # callers can inspect descriptions and other detail fields.
                compact_entries = projected[section].get("active_droplets") or projected[section].get("droplets") or []
                for item in compact_entries:
                    if not isinstance(item, dict):
                        continue
                    source = next(
                        (
                            candidate
                            for candidate in section_value.get("droplets") or []
                            if isinstance(candidate, dict)
                            and candidate.get("id") == item.get("id")
                        ),
                        None,
                    )
                    detailed = dict(item)
                    if isinstance(source, dict) and source.get("description") is not None:
                        detailed["description"] = source["description"]
                    detailed_entries.append(detailed)
                projected[section] = {
                    **projected[section],
                    "detail_scope": "requested_droplets",
                    "requested_droplet_ids": section_value.get("requested_droplet_ids") or [],
                    "missing_droplet_ids": section_value.get("missing_droplet_ids") or [],
                    "droplets": detailed_entries,
                }
                # Requested records already have their own list. Keeping the
                # same bodies again can push a small detail reply over budget.
                projected[section].pop("active_droplets", None)
    if not projected:
        projected = bounded_projection(result, max_chars)
    if encoded_json_length(projected) <= max_chars:
        return projected
    essential = selected_fields(
        result,
        (
            "ok",
            "reason",
            "error",
            "message",
            "required_next_tool",
            "recommended_status_call",
            "recommended_wait_seconds",
            "job_id",
            "routine_id",
            "operation_id",
            "execution_id",
            "output_dir",
            "metadata_path",
            "method",
            "running",
            "completed",
            "cancel_requested",
            "current_frame",
            "total_frames",
            "progress",
        ),
    )
    essential["summary"] = bounded_projection(projected, max(240, max_chars - encoded_json_length(essential) - 40))
    return essential


def reasoning_orientation(text: str) -> dict[str, str] | None:
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    lines = [line for line in lines if not line.startswith("NEXT_GUIDES:")]
    if not lines:
        return None
    title = lines[0].strip("*# ")
    summary = " ".join(lines[1:])
    orientation = {"title": short_text(title, 120)}
    if summary:
        orientation["summary"] = short_text(summary, 280)
    return orientation


def confirmed_progress_event(event: dict[str, Any]) -> bool:
    if not successful_tool_event(event):
        return False
    result = unwrap_tool_result(event.get("result"))
    if not isinstance(result, dict):
        return True
    if result.get("ok") is False or result.get("isError") is True:
        return False
    for key in ("primitive_validation", "move_validation", "target_validation"):
        validation = result.get(key)
        if isinstance(validation, dict) and validation.get("ok") is False:
            return False
    plan = find_named_mapping(result, "plan")
    if isinstance(plan, dict) and plan.get("planning_success") is False:
        return False
    return True


def build_completed_steps(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build a bounded progress ledger from confirmed tool results in this run."""

    calls = tool_call_arguments_by_event_id(events)
    steps: list[dict[str, Any]] = []
    for event in events:
        if event.get("type") != "mcp_tool_result" or not confirmed_progress_event(event):
            continue
        tool = str(event.get("tool") or "")
        if not tool:
            continue
        result = unwrap_tool_result(event.get("result"))
        if tool in STATE_SNAPSHOT_TOOLS and tool not in {
            "planning_job_status",
            "execution_wait_status",
            "temperature_routine_status",
            "advanced_drop_job_status",
        }:
            continue
        arguments = calls.get(str(event.get("call_event_id") or ""), {})
        if not arguments and isinstance(event.get("arguments"), dict):
            arguments = event["arguments"]
        step = {
            "observed_at": event_timestamp(event),
            "tool": tool,
            "ok": True,
            "arguments": bounded_projection(arguments, 160),
            "outcome": bounded_projection(project_tool_result(tool, event.get("result")), 200),
        }
        steps.append(step)

    if len(steps) <= MAX_COMPLETED_STEPS:
        return steps
    lifecycle_indices = [
        index for index, step in enumerate(steps)
        if step.get("tool") in {"load_system", "restart_system"}
    ]
    retained = steps[-MAX_COMPLETED_STEPS:]
    if lifecycle_indices:
        lifecycle = steps[lifecycle_indices[-1]]
        if lifecycle not in retained:
            retained = [lifecycle, *retained[-(MAX_COMPLETED_STEPS - 1):]]
    return retained


def superseded_lifecycle_events(events: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """Identify lifecycle state claims replaced by a later authoritative event."""

    superseded: dict[int, dict[str, Any]] = {}
    for index, event in enumerate(events):
        if event.get("type") != "timeline_default_off":
            continue
        for later in events[index + 1 :]:
            event_type = str(later.get("type") or "")
            tool = str(later.get("tool") or "")
            replaces = event_type in {"mcp_started", "mcp_stopped"}
            is_successful_tool_evidence = event_type == "mcp_tool_result" or event_type.endswith("_mcp_tool_result_omitted")
            replaces = replaces or (
                is_successful_tool_evidence
                and successful_tool_event(later)
                and tool in {
                    "load_system",
                    "restart_system",
                    "close_system",
                    "runtime_status",
                    "timeline_status",
                    "execution_status_summary",
                    "execution_scene",
                    "resume_timeline",
                    "pause_timeline",
                }
            )
            if replaces:
                superseded[index] = {
                    "event_type": event_type,
                    "tool": tool or None,
                    "observed_at": event_timestamp(later),
                    "event_id": later.get("t"),
                }
                break
    return superseded


def build_model_context(
    events: list[dict[str, Any]],
    run_dir: Path | None = None,
    max_chars: int = DEFAULT_MAX_CONTEXT_CHARS,
    target_chars: int | None = None,
    recent_event_target: int = DEFAULT_RECENT_EVENT_TARGET,
    large_event_chars: int = DEFAULT_LARGE_EVENT_CHARS,
    ai_summary: str | None = None,
    protect_latest_tool_result: bool = True,
    retain_uncovered_history: bool = False,
) -> ModelContext:
    events = compact_repeated_noisy_live_events(events)
    checkpoint_event = next((event for event in events if event.get("type") == "run_context_checkpoint"), None)
    before_chars = encoded_json_length(events)
    target_chars = normalize_target_chars(target_chars, max_chars)
    stale_state_indices = stale_state_snapshot_indices(events)
    old_tool_indices = old_tool_event_indices(events)
    artifact_count = 0
    large_events = 0
    stale_state_events = 0
    protected_tool_output_chars = 0
    compacted_events: list[dict[str, Any]] = []
    latest_tool_result_index = latest_tool_result_event_index(events) if protect_latest_tool_result else None

    for index, event in enumerate(events):
        if event.get("type") in {"agent_prompt", "agent_steer", "goal_set", "goal_updated"}:
            # A late operator correction must not disappear behind a preview.
            # If these messages need space, historical memory receives them in
            # full before their source prefix is retired.
            compacted_events.append(dict(event))
            continue
        if index in old_tool_indices:
            compacted_events.append(compact_old_tool_event(event))
            large_events += 1
            continue
        if index in stale_state_indices:
            stale_state_events += 1
            compacted_events.append(compact_stale_state_event(event))
            continue
        if latest_tool_result_index is not None and index == latest_tool_result_index:
            event_chars = encoded_json_length(event)
            if event_chars <= large_event_chars:
                copied = dict(event)
                copied["_protected_latest_tool_output"] = True
                copied["_protection_note"] = (
                    "Latest tool result is intentionally kept untrimmed for the next model turn."
                )
                protected_tool_output_chars = event_chars
                compacted_events.append(copied)
                continue
            compacted_event, stats = compact_event(
                event,
                event_index=index,
                run_dir=run_dir,
                large_event_chars=large_event_chars,
            )
            compacted_event["_latest_tool_output_compacted_for_model"] = True
            compacted_event["_protection_note"] = (
                "Latest tool result was large, so it was structurally summarized for the model. "
                "The complete output remains in events.jsonl/artifacts."
            )
            artifact_count += stats["artifact_count"]
            large_events += 1 if stats["was_large"] else 0
            compacted_events.append(compacted_event)
            continue
        compacted_event, stats = compact_event(
            event,
            event_index=index,
            run_dir=run_dir,
            large_event_chars=large_event_chars,
        )
        artifact_count += stats["artifact_count"]
        large_events += 1 if stats["was_large"] else 0
        compacted_events.append(compacted_event)

    after_compact_chars = encoded_json_length(compacted_events)
    selected_events = compacted_events
    omitted_events = 0
    memory: dict[str, Any] | None = None

    if not retain_uncovered_history and should_summarize_event_history(after_compact_chars, len(compacted_events), target_chars, recent_event_target):
        # Keep the pre-compaction summary only as a sizing aid. If a persistent
        # checkpoint exists, the final memory block below is rebuilt from the
        # omitted post-checkpoint tail so it does not repeat that checkpoint.
        sizing_memory = build_run_memory(events)
        memory = sizing_memory
        selected_reversed: list[dict[str, Any]] = []
        checkpoint_chars = encoded_json_length(checkpoint_event) + 2 if checkpoint_event is not None else 0
        budget = max(0, target_chars - checkpoint_chars)
        current_chars = encoded_json_length([sizing_memory])

        for event in reversed(compacted_events):
            if event.get("type") == "run_context_checkpoint":
                continue
            event_chars = encoded_json_length(event) + 2
            if event.get("_stale_state_snapshot"):
                continue
            if selected_reversed and current_chars + event_chars > budget:
                break
            if len(selected_reversed) >= recent_event_target - (checkpoint_event is not None):
                break
            selected_reversed.append(event)
            current_chars += event_chars

        selected_events = list(reversed(selected_reversed))
        selected_events = carry_protected_latest_tool_result(
            compacted_events,
            selected_events,
            latest_tool_result_index,
            sizing_memory,
            budget,
            recent_event_target,
        )
        selected_ids = {id(event) for event in selected_events}
        # The checkpoint covers the old prefix; run_memory covers only events
        # omitted from its newer tail, without repeating the retained evidence.
        omitted_source = [
            event for event, compacted_event in zip(events, compacted_events)
            if id(compacted_event) not in selected_ids
            and event.get("type") != "run_context_checkpoint"
        ]
        omitted_events = len(omitted_source)
        memory = build_run_memory(omitted_source) if omitted_source else None

    model_events = selected_events
    if memory is not None:
        memory["omitted_event_count"] = omitted_events
        memory["retained_recent_event_count"] = len(selected_events)
        model_events = [memory, *selected_events]
    if checkpoint_event is not None and not any(event.get("type") == "run_context_checkpoint" for event in model_events):
        model_events.insert(1 if memory is not None else 0, checkpoint_event)
    if ai_summary:
        model_events = [build_ai_memory_event(ai_summary), *model_events]

    after_chars = encoded_json_length(model_events)
    compacted = large_events > 0 or omitted_events > 0 or before_chars > target_chars
    details = {
        "scope": "run_context",
        "message": "Model context compacted; full events.jsonl is unchanged.",
        "original_event_count": len(events),
        "model_event_count": len(model_events),
        "omitted_event_count": omitted_events,
        "large_event_count": large_events,
        "stale_state_event_count": stale_state_events,
        "artifact_count": artifact_count,
        "protected_latest_tool_output": protected_tool_output_chars > 0,
        "protected_latest_tool_output_chars": protected_tool_output_chars,
        "estimated_chars_before": before_chars,
        "estimated_chars_after": after_chars,
        "target_context_chars": target_chars,
        "max_context_chars": max_chars,
    }
    return ModelContext(events=model_events, compacted=compacted, details=details)


def compact_repeated_noisy_live_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Keep only the latest observation of each operation in model context.
    # Full transitions remain in the append-only log, and terminal events stay.
    latest_observations = {str(e.get("operation_id")): i for i, e in enumerate(events) if e.get("type") == "state_changed"}
    events = [e for i, e in enumerate(events) if e.get("type") != "state_changed" or latest_observations.get(str(e.get("operation_id"))) == i]
    compacted: list[dict[str, Any]] = []
    counts: dict[tuple[str, str], int] = {}
    first_event: dict[tuple[str, str], dict[str, Any]] = {}
    last_event: dict[tuple[str, str], dict[str, Any]] = {}
    for event in events:
        event_type = str(event.get("type") or "")
        if event_type not in NOISY_LIVE_EVENT_TYPES:
            compacted.append(event)
            continue
        message = str(event.get("message") or event.get("error") or "")
        key = (event_type, message)
        counts[key] = counts.get(key, 0) + 1
        first_event.setdefault(key, event)
        last_event[key] = event
    if not counts:
        return events
    for key, count in sorted(counts.items()):
        event_type, message = key
        first = first_event[key]
        last = last_event[key]
        compacted.append(
            {
                "type": "compacted_live_error",
                "source_event_type": event_type,
                "level": "warning",
                "message": message,
                "count": count,
                "t": last.get("t") or first.get("t"),
                "ts": last.get("ts") or first.get("ts"),
                "first_t": first.get("t"),
                "first_ts": first.get("ts"),
                "last_t": last.get("t"),
                "last_ts": last.get("ts"),
                "note": "Repeated live-dashboard errors were compacted for model context only; full events remain in events.jsonl.",
            }
        )
    return sorted(compacted, key=event_sort_time)


def event_sort_time(event: dict[str, Any]) -> float:
    try:
        return float(event.get("t") or event.get("last_t") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def normalize_target_chars(target_chars: int | None, max_chars: int) -> int:
    requested = int(target_chars or DEFAULT_TARGET_CONTEXT_CHARS)
    hard_max = max(20_000, int(max_chars or DEFAULT_MAX_CONTEXT_CHARS))
    return max(20_000, min(requested, hard_max))


def should_summarize_event_history(
    after_compact_chars: int,
    event_count: int,
    target_chars: int,
    recent_event_target: int,
) -> bool:
    if after_compact_chars > target_chars:
        return True
    return event_count > recent_event_target * 2


def carry_protected_latest_tool_result(
    compacted_events: list[dict[str, Any]],
    selected_events: list[dict[str, Any]],
    latest_tool_result_index: int | None,
    memory: dict[str, Any],
    budget: int,
    recent_event_target: int,
) -> list[dict[str, Any]]:
    if latest_tool_result_index is None:
        return selected_events
    if latest_tool_result_index < 0 or latest_tool_result_index >= len(compacted_events):
        return selected_events

    protected_event = compacted_events[latest_tool_result_index]
    if any(event is protected_event for event in selected_events):
        return selected_events

    event_indices = {id(event): index for index, event in enumerate(compacted_events)}
    selected = list(selected_events)
    insert_index = len(selected)
    for index, event in enumerate(selected):
        if event_indices.get(id(event), len(compacted_events)) > latest_tool_result_index:
            insert_index = index
            break
    selected.insert(insert_index, protected_event)

    def removable_index() -> int | None:
        for index, event in enumerate(selected):
            if event is not protected_event:
                return index
        return None

    while len(selected) > max(1, recent_event_target):
        index = removable_index()
        if index is None:
            break
        del selected[index]

    while len(selected) > 1 and encoded_json_length([memory, *selected]) > budget:
        index = removable_index()
        if index is None:
            break
        del selected[index]

    return selected


def compact_tool_output_for_model(
    tool: str,
    result: Any,
    max_chars: int = DEFAULT_TOOL_OUTPUT_CHARS,
) -> tuple[Any, dict[str, Any] | None]:
    before_chars = encoded_json_length(result)
    if before_chars <= max_chars:
        return result, None

    compacted = compact_value(result, path=f"tool_output.{tool}")
    after_chars = encoded_json_length(compacted)
    wrapped = {
        "_compacted_for_model": True,
        "_compaction_note": (
            "This tool output was summarized before sending it back to the model. "
            "The complete output remains in the harness event log."
        ),
        "tool": tool,
        "summary": compacted,
    }
    details = {
        "scope": "tool_output",
        "message": f"Tool output compacted for model context: {tool}.",
        "tool": tool,
        "estimated_chars_before": before_chars,
        "estimated_chars_after": encoded_json_length(wrapped),
        "max_context_chars": max_chars,
    }
    if after_chars >= before_chars:
        wrapped["summary"] = summarize_string(json.dumps(result, ensure_ascii=True, default=str))
        details["estimated_chars_after"] = encoded_json_length(wrapped)
    return wrapped, details


def stale_state_snapshot_indices(events: list[dict[str, Any]]) -> set[int]:
    """Find old state-observation events superseded by newer observations.

    This only prunes read-only observability tools. Action tools are not treated
    as state snapshots because their order is meaningful protocol history.
    """
    call_arguments_by_id = tool_call_arguments_by_event_id(events)
    by_key: dict[tuple[str, str], list[int]] = {}
    for index, event in enumerate(events):
        if event.get("type") != "mcp_tool_result":
            continue
        if event.get("level") == "error" or event.get("ok") is False or event.get("error"):
            continue
        tool = str(event.get("tool") or "")
        if tool not in STATE_SNAPSHOT_TOOLS:
            continue
        key = state_snapshot_key(event, call_arguments_by_id)
        if key is None:
            continue
        by_key.setdefault(key, []).append(index)

    stale: set[int] = set()
    for indices in by_key.values():
        if len(indices) <= STATE_SNAPSHOT_KEEP_RECENT:
            continue
        stale.update(indices[:-STATE_SNAPSHOT_KEEP_RECENT])
    return stale


def tool_call_arguments_by_event_id(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    calls: dict[str, dict[str, Any]] = {}
    for event in events:
        if event.get("type") not in {"mcp_tool_call", "dashboard_tool_call"}:
            continue
        event_id = event.get("t")
        if event_id is None:
            continue
        args = event.get("arguments")
        calls[str(event_id)] = args if isinstance(args, dict) else {}
    return calls


def state_snapshot_key(
    event: dict[str, Any],
    call_arguments_by_id: dict[str, dict[str, Any]],
) -> tuple[str, str] | None:
    tool = str(event.get("tool") or "")
    if not tool:
        return None
    arguments = call_arguments_by_id.get(str(event.get("call_event_id") or ""), {})
    if tool in {"state_summary", "read_state"}:
        path = arguments.get("path")
        if path is None:
            path = extract_result_path(event)
        return (tool, str(path or "<root>"))
    if tool == "matrix_summary":
        source = arguments.get("source", "state")
        return (tool, str(source or "state"))
    if tool == "module_busy_status":
        return (tool, str(arguments.get("module") or "<all>"))
    if tool in {"temperature_routine_status", "advanced_drop_job_status", "execution_wait_status"}:
        return (tool, "<job>")
    return (tool, "<latest>")


def extract_result_path(event: dict[str, Any]) -> str | None:
    result = event.get("result")
    if isinstance(result, dict):
        structured = result.get("structuredContent")
        if isinstance(structured, dict):
            inner = structured.get("result")
            if isinstance(inner, dict) and "path" in inner:
                return str(inner.get("path"))
        content = result.get("content")
        if isinstance(content, list) and content:
            text = content[0].get("text") if isinstance(content[0], dict) else None
            if isinstance(text, str) and text.strip().startswith("{"):
                try:
                    parsed = json.loads(text)
                except json.JSONDecodeError:
                    parsed = None
                if isinstance(parsed, dict) and "path" in parsed:
                    return str(parsed.get("path"))
    return None


def compact_stale_state_event(event: dict[str, Any]) -> dict[str, Any]:
    compacted = {
        "type": "stale_state_snapshot_omitted",
        "tool": event.get("tool"),
        "ts": event.get("ts"),
        "t": event.get("t"),
        "via": event.get("via"),
        "message": (
            "Older read-only state snapshot omitted from model context because a newer snapshot "
            "for the same tool/path is available. Full event remains in events.jsonl."
        ),
    }
    compacted.update(tool_origin_fields(event))
    return {key: value for key, value in compacted.items() if value not in (None, "", {})}


def old_tool_event_indices(events: list[dict[str, Any]]) -> set[int]:
    """Select tool chatter that should become a compact timeline marker.

    Tool calls/results dominate long dashboard histories. The complete event log
    stays on disk; model context gets at most one recent result per tool, plus
    the matching call and any recent pending call. Old failed results are
    summarized instead of being kept verbatim forever.
    """
    tool_indices = [
        index
        for index, event in enumerate(events)
        if event.get("type") in {"mcp_tool_call", "mcp_tool_result"}
    ]
    if len(tool_indices) <= RECENT_TOOL_EVENT_ALWAYS_KEEP:
        return set()

    call_index_by_event_id = {
        str(event.get("t")): index
        for index, event in enumerate(events)
        if event.get("type") == "mcp_tool_call" and event.get("t") is not None
    }
    keep_indices: set[int] = set()
    kept_result_tools: set[str] = set()
    kept_pending_call_tools: set[str] = set()
    result_call_ids: set[str] = set()
    latest_result_index = latest_tool_result_event_index(events)
    if latest_result_index is not None:
        keep_indices.add(latest_result_index)

    for index in range(len(events) - 1, -1, -1):
        event = events[index]
        event_type = event.get("type")
        if event_type not in {"mcp_tool_call", "mcp_tool_result"}:
            continue
        tool = str(event.get("tool") or "")
        if not tool:
            continue
        age = len(events) - 1 - index
        if event_type == "mcp_tool_result":
            call_id = str(event.get("call_event_id") or "")
            if call_id:
                result_call_ids.add(call_id)
            if tool not in kept_result_tools and age <= RECENT_TOOL_RESULT_MAX_AGE_EVENTS:
                keep_indices.add(index)
                kept_result_tools.add(tool)
                if call_id and call_id in call_index_by_event_id:
                    keep_indices.add(call_index_by_event_id[call_id])
            continue
        call_id = str(event.get("t") or "")
        if call_id and call_id in result_call_ids:
            continue
        if tool not in kept_pending_call_tools and age <= RECENT_PENDING_TOOL_CALL_MAX_AGE_EVENTS:
            keep_indices.add(index)
            kept_pending_call_tools.add(tool)

    return {index for index in tool_indices if index not in keep_indices}


def compact_old_tool_event(event: dict[str, Any]) -> dict[str, Any]:
    event_type = str(event.get("type") or "")
    compacted = {
        "type": f"old_{event_type}_omitted",
        "tool": event.get("tool"),
        "ts": event.get("ts"),
        "t": event.get("t"),
        "via": event.get("via"),
        "message": (
            "Older tool call/result omitted from model context to keep the active context "
            "focused. Full details remain in events.jsonl/artifacts."
        ),
    }
    compacted.update(tool_origin_fields(event))
    if event_type == "mcp_tool_result":
        compacted["ok"] = event.get("ok")
        if event.get("ok") is False or event.get("error") or event.get("level") == "error":
            compacted["error"] = event.get("error")
            compacted["level"] = event.get("level")
        compacted["artifact"] = extract_artifact_ref(event)
        compacted["result_summary"] = summarize_tool_result_event(event)
    elif event_type == "mcp_tool_call":
        compacted["arguments_summary"] = compact_value(event.get("arguments") or {}, path="old_tool_call.arguments")
    return {key: value for key, value in compacted.items() if value not in (None, "", {})}


def extract_artifact_ref(event: dict[str, Any]) -> Any:
    result = event.get("result")
    payloads = []
    if isinstance(result, dict):
        payloads.append(result)
        structured = result.get("structuredContent")
        if isinstance(structured, dict):
            payloads.append(structured)
        content = result.get("content")
        if isinstance(content, list):
            for item in content:
                text = item.get("text") if isinstance(item, dict) else None
                if isinstance(text, str) and text.strip().startswith("{"):
                    try:
                        parsed = json.loads(text)
                    except json.JSONDecodeError:
                        parsed = None
                    if isinstance(parsed, dict):
                        payloads.append(parsed)
    for payload in payloads:
        artifact = payload.get("artifact") if isinstance(payload, dict) else None
        if artifact:
            return compact_value(artifact, path="old_tool_result.artifact")
    return None


def summarize_tool_result_event(event: dict[str, Any], max_chars: int = 600) -> Any:
    result = event.get("result")
    payload = compact_value(result, path="old_tool_result.result")
    if encoded_json_length(payload) <= max_chars:
        return payload
    text = json.dumps(payload, ensure_ascii=True, default=str)
    return {
        "type": "tool_result_summary",
        "chars": len(text),
        "preview": text[: max(120, max_chars - 120)],
    }


def compact_event(
    event: dict[str, Any],
    event_index: int,
    run_dir: Path | None,
    large_event_chars: int,
) -> tuple[dict[str, Any], dict[str, int | bool]]:
    original_chars = encoded_json_length(event)
    if event.get("type") == "run_context_checkpoint":
        return dict(event), {"was_large": False, "artifact_count": 0}
    compacted = {key: compact_value(value, path=f"{event.get('type', 'event')}.{key}") for key, value in event.items()}
    was_large = original_chars > large_event_chars
    artifact_count = 0

    if was_large:
        compacted["_compacted_for_model"] = True
        compacted["_original_chars"] = original_chars
        artifact_ref = write_event_artifact(event, event_index, run_dir)
        if artifact_ref:
            compacted["_artifact_ref"] = artifact_ref
            artifact_count = 1
        if encoded_json_length(compacted) > large_event_chars:
            compacted = force_compact_large_event(
                event,
                compacted,
                max_chars=large_event_chars,
            )

    return compacted, {"was_large": was_large, "artifact_count": artifact_count}


def force_compact_large_event(
    event: dict[str, Any],
    compacted: dict[str, Any],
    max_chars: int,
) -> dict[str, Any]:
    """Apply a hard cap after structural compaction.

    Some valid tool outputs are broad rather than deeply nested, for example
    method docstring dictionaries. Recursive compaction alone can leave those
    too large for model context, so large events fall back to a small timeline
    marker plus artifact reference.
    """
    event_type = str(event.get("type") or "event")
    summary: dict[str, Any] = {
        "type": event_type,
        "ts": event.get("ts"),
        "t": event.get("t"),
        "level": event.get("level"),
        "tool": event.get("tool"),
        "ok": event.get("ok"),
        "via": event.get("via"),
        "_compacted_for_model": True,
        "_forced_event_summary": True,
        "_original_chars": encoded_json_length(event),
        "_compaction_note": (
            "This large event was reduced to a compact timeline marker for model context. "
            "The complete event remains in events.jsonl/artifacts."
        ),
    }
    summary.update(tool_origin_fields(event))
    if compacted.get("_artifact_ref"):
        summary["_artifact_ref"] = compacted["_artifact_ref"]
    if event.get("error"):
        summary["error"] = short_text(str(event.get("error")), 700)
    elif event_type == "mcp_tool_result":
        summary["result_summary"] = summarize_tool_result_event(event, max_chars=min(900, max_chars // 3))
    elif event_type == "mcp_tool_call":
        summary["arguments_summary"] = compact_value(event.get("arguments") or {}, path="large_tool_call.arguments")
    elif event.get("text"):
        summary["text"] = short_text(str(event.get("text")), min(900, max_chars // 2))
    elif event.get("message"):
        summary["message"] = short_text(str(event.get("message")), min(900, max_chars // 2))
    else:
        summary["event_summary"] = summarize_plain_json(event, min(FORCED_EVENT_SUMMARY_CHARS, max_chars // 2))

    summary = {key: value for key, value in summary.items() if value not in (None, "", {})}
    if encoded_json_length(summary) <= max_chars:
        return summary
    summary["event_summary"] = summarize_plain_json(event, 500)
    for key in ("result_summary", "arguments_summary", "text", "message"):
        if key in summary and encoded_json_length(summary) > max_chars:
            summary[key] = short_text(json.dumps(compact_value(summary[key]), ensure_ascii=True, default=str), 500)
    return summary


def tool_origin_fields(event: dict[str, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    if isinstance(event.get("provenance"), dict):
        fields["provenance"] = event["provenance"]
    if event.get("via"):
        fields["via"] = event.get("via")
    if event.get("called_by_user") is True:
        fields["called_by_user"] = True
    if event.get("tool_invocation_origin"):
        fields["tool_invocation_origin"] = event.get("tool_invocation_origin")
    return fields


def compact_value(value: Any, path: str = "") -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value

    if isinstance(value, str):
        return compact_string(value, path)

    if isinstance(value, list):
        matrix = summarize_matrix(value)
        if matrix is not None:
            return matrix
        if encoded_json_length(value) <= MAX_STRING_CHARS and len(value) <= MAX_COLLECTION_ITEMS:
            return [compact_value(item, path=f"{path}[]") for item in value]
        return {
            "type": "list_summary",
            "length": len(value),
            "sample_start": [compact_value(item, path=f"{path}[]") for item in value[:4]],
            "sample_end": [compact_value(item, path=f"{path}[]") for item in value[-2:]] if len(value) > 6 else [],
        }

    if isinstance(value, dict):
        parsed = compact_mcp_text_payload(value, path)
        if parsed is not None:
            return parsed
        if encoded_json_length(value) <= MAX_STRING_CHARS:
            return {key: compact_value(item, path=f"{path}.{key}") for key, item in value.items()}

        compacted: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key)
            if key_text.lower() in {"base64", "image_base64", "data_url"}:
                compacted[key_text] = summarize_string(str(item), label="base64")
            else:
                compacted[key_text] = compact_value(item, path=f"{path}.{key_text}")
        return compacted

    return summarize_string(str(value))


def compact_string(value: str, path: str = "") -> Any:
    text = value
    stripped = text.strip()
    if len(stripped) > 80 and stripped[0] in "[{":
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            parsed = None
        if parsed is not None:
            return {
                "type": "json_string_summary",
                "summary": compact_value(parsed, path=f"{path}.parsed_json"),
                "original_chars": len(text),
            }
    if len(text) <= MAX_STRING_CHARS:
        return text
    return summarize_string(text)


def compact_mcp_text_payload(value: dict[str, Any], path: str) -> Any | None:
    content = value.get("content")
    if not isinstance(content, list) or len(content) != 1:
        return None
    first = content[0]
    if not isinstance(first, dict):
        return None
    text = first.get("text")
    if not isinstance(text, str) or len(text) <= MAX_STRING_CHARS:
        return None
    compacted_text = compact_string(text, path=f"{path}.content.text")
    copy = {key: compact_value(item, path=f"{path}.{key}") for key, item in value.items() if key != "content"}
    copy["content"] = [{"type": first.get("type", "text"), "text": compacted_text}]
    return copy


def summarize_string(value: str, label: str = "string") -> dict[str, Any]:
    return {
        "type": f"{label}_summary",
        "chars": len(value),
        "start": value[:700],
        "end": value[-500:] if len(value) > 1_200 else "",
    }


def summarize_matrix(value: list[Any]) -> dict[str, Any] | None:
    if len(value) < 16 or not all(isinstance(row, list) for row in value):
        return None
    row_lengths = [len(row) for row in value if isinstance(row, list)]
    if not row_lengths or max(row_lengths) < 16:
        return None
    if len(set(row_lengths[: min(len(row_lengths), 20)])) > 1:
        return None

    active: list[tuple[int, int]] = []
    total_cells = 0
    for row_index, row in enumerate(value):
        if not isinstance(row, list):
            return None
        total_cells += len(row)
        for col_index, cell in enumerate(row):
            if is_active_cell(cell):
                active.append((row_index, col_index))

    if total_cells < 256:
        return None

    if not active:
        return {
            "type": "matrix_summary",
            "shape": [len(value), max(row_lengths)],
            "active_count": 0,
        }

    rows = [row for row, _ in active]
    cols = [col for _, col in active]
    return {
        "type": "matrix_summary",
        "shape": [len(value), max(row_lengths)],
        "active_count": len(active),
        "active_bbox": {
            "row_min": min(rows),
            "row_max": max(rows),
            "col_min": min(cols),
            "col_max": max(cols),
        },
        "active_row_ranges": ranges(rows, limit=16),
        "active_col_ranges": ranges(cols, limit=16),
        "sample_active_cells": [[row, col] for row, col in active[:32]],
    }


def is_active_cell(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return False


def ranges(values: list[int], limit: int = 16) -> list[list[int]]:
    result: list[list[int]] = []
    unique = sorted(set(values))
    if not unique:
        return result
    start = previous = unique[0]
    for value in unique[1:]:
        if value == previous + 1:
            previous = value
            continue
        result.append([start, previous])
        start = previous = value
        if len(result) >= limit:
            break
    if len(result) < limit:
        result.append([start, previous])
    return result


def build_run_memory(events: list[dict[str, Any]]) -> dict[str, Any]:
    type_counts: dict[str, int] = {}
    tool_counts: dict[str, int] = {}
    prompts: list[str] = []
    responses: list[str] = []
    errors: list[str] = []
    latest_tools: list[dict[str, Any]] = []
    latest_state_snapshots: dict[str, dict[str, Any]] = {}
    call_arguments_by_id = tool_call_arguments_by_event_id(events)

    for index, event in enumerate(events):
        event_type = str(event.get("type") or "event")
        type_counts[event_type] = type_counts.get(event_type, 0) + 1
        if event_type in {"agent_prompt", "agent_steer", "ai_eval_prompt"} and event.get("prompt"):
            prompts.append(str(event.get("prompt")))
        if event_type == "agent_response" and (event.get("text") or event.get("error")):
            responses.append(str(event.get("text") or event.get("error")))
        if event.get("level") == "error" or event_type.endswith("_error") or event.get("error"):
            errors.append(summarize_event_line(event))
        if event_type in {"mcp_tool_call", "mcp_tool_result"}:
            tool = str(event.get("tool") or "")
            if tool:
                tool_counts[tool] = tool_counts.get(tool, 0) + 1
            if event_type == "mcp_tool_result" and tool in STATE_SNAPSHOT_TOOLS and not event.get("error"):
                key = state_snapshot_key(event, call_arguments_by_id)
                if key is not None:
                    latest_state_snapshots[f"{key[0]}:{key[1]}"] = {
                        "event_index": index,
                        "tool": tool,
                        "ok": event.get("ok"),
                        "summary": summarize_event_line(event),
                    }
            latest_tools.append(
                {
                    "type": event_type,
                    "tool": tool,
                    "ok": event.get("ok"),
                    "message": summarize_event_line(event),
                }
            )

    working_state = {
        "recent_user_goal": short_text(prompts[-1], 900) if prompts else "",
        "last_agent_response": short_text(responses[-1], 700) if responses else "",
        "last_error": errors[-1] if errors else "",
        "latest_state_snapshots": list(latest_state_snapshots.values())[-20:],
        "latest_tool_results_by_tool": latest_tool_results_by_tool(events)[-30:],
        "note": (
            "This working state is compact memory, not proof of live hardware state. "
            "Refresh physical state before hardware actions."
        ),
    }
    return {
        "type": "run_memory",
        "message": (
            "Earlier run history was compacted for the model context. "
            "The complete event log remains available in events.jsonl."
        ),
        "event_count": len(events),
        "event_type_counts": type_counts,
        "tool_counts": dict(sorted(tool_counts.items(), key=lambda item: item[1], reverse=True)[:20]),
        "recent_user_requests": [short_text(item, 700) for item in prompts[-6:]],
        "recent_agent_responses": [short_text(item, 700) for item in responses[-4:]],
        "recent_errors": errors[-8:],
        "latest_tool_events": latest_tools[-16:],
        "working_state": {key: value for key, value in working_state.items() if value not in ("", [], {})},
    }


def latest_tool_results_by_tool(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    latest: dict[str, dict[str, Any]] = {}
    for index, event in enumerate(events):
        if event.get("type") != "mcp_tool_result" or event.get("error"):
            continue
        tool = str(event.get("tool") or "")
        if not tool:
            continue
        latest[tool] = {
            "event_index": index,
            "tool": tool,
            "ok": event.get("ok"),
            "summary": summarize_event_line(event),
        }
    return sorted(latest.values(), key=lambda item: item["event_index"])


def build_ai_memory_event(ai_summary: str) -> dict[str, Any]:
    return {
        "type": "run_ai_memory",
        "message": (
            "AI-generated narrative memory for orientation only. "
            "Do not treat this as proof of current hardware state."
        ),
        "text": ai_summary.strip(),
        "safety_note": (
            "Before hardware actions, refresh physical state with MCP tools such as "
            "execution_status_summary, execution_scene, or targeted module calls."
        ),
    }


def latest_tool_result_event_index(events: list[dict[str, Any]]) -> int | None:
    for index in range(len(events) - 1, -1, -1):
        event = events[index]
        if event.get("type") == "mcp_tool_result":
            return index
    return None


def summarize_event_line(event: dict[str, Any]) -> str:
    event_type = str(event.get("type") or "event")
    if event_type in {"mcp_tool_call", "mcp_tool_result"}:
        actor = (event.get("provenance") or {}).get("actor")
        tool = f"[{actor}] {event.get('tool') or 'tool'}" if actor else event.get("tool") or "tool"
        if event.get("error"):
            return short_text(f"{tool}: {event.get('error')}", 500)
        return short_text(f"{tool}: ok={event.get('ok')} {event.get('message') or ''}", 500)
    for key in ("message", "prompt", "text", "error"):
        if event.get(key):
            return short_text(str(event[key]), 500)
    return short_text(json.dumps(compact_value(event), ensure_ascii=True, default=str), 500)


def summarize_plain_json(value: Any, max_chars: int) -> str:
    return short_text(json.dumps(compact_value(value), ensure_ascii=True, default=str), max_chars)


def short_text(value: str, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return f"{text[: limit - 20]} ... {text[-16:]}"


def write_event_artifact(event: dict[str, Any], event_index: int, run_dir: Path | None) -> str | None:
    if run_dir is None:
        return None
    try:
        run_dir.mkdir(parents=True, exist_ok=True)
        artifacts_dir = run_dir / "artifacts" / "model_context"
        artifacts_dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(event, ensure_ascii=True, default=str, sort_keys=True)
        digest = hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]
        event_type = safe_name(str(event.get("type") or "event"))
        path = artifacts_dir / f"event_{event_index:06d}_{event_type}_{digest}.json"
        if not path.exists():
            path.write_text(payload, encoding="utf-8")
        return str(path.relative_to(run_dir)).replace("\\", "/")
    except Exception:
        return None


def safe_name(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in value)[:60]


def encoded_json_length(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=True, default=str))
