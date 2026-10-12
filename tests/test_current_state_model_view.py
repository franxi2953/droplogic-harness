"""The model gets operational facts, not the internal reconciliation metadata."""
from copy import deepcopy
import json

import pytest

from backend.ai_provider import current_state_message
from backend.context_builder import build_authoritative_current_state, current_state_for_model


def state(runtime=None, modules=None, events=None, **live_fields):
    live = {"updated_at": "2026-10-12T16:00:00Z", "runtime": runtime or {"system": {"loaded": True, "system": "boxmini"}},
            "state": {"value": modules or {}}, **live_fields}
    return build_authoritative_current_state(events or [], live)


def model_view(current):
    return json.loads(current_state_message(current)["content"].split("\n", 1)[1])


def test_voltage_keeps_measured_channel_values_without_duplicate_configured_voltage():
    current = state(modules={"electrode_matrix": {
        "rows": 128, "columns": 128, "shape": [128, 128], "voltage": 60,
        "voltage_status": {"ok": True, "values": [60, 56, 0], "state_voltage": 60,
                           "display": "60/56/0 V", "count": 3, "all_equal": False},
    }})
    matrix = model_view(current)["CURRENT_STATE_ESSENTIAL"]["HARDWARE"]["matrix"]
    assert matrix == {"shape": [128, 128], "voltage_values": [60, 56, 0]}


def test_failed_voltage_query_does_not_promote_configured_setting_to_measurement():
    current = state(modules={"electrode_matrix": {"voltage": 60, "voltage_status": {
        "ok": False, "values": [60], "error": "Controller disconnected"}}})
    matrix = model_view(current)["CURRENT_STATE_ESSENTIAL"]["HARDWARE"]["matrix"]
    assert matrix["voltage_values"] is None
    assert matrix["voltage_error"] == "Controller disconnected"


@pytest.mark.parametrize("name,current_temp,target,expected", [
    ("boxmini", -1, -1, {"current": None, "target": None}),
    ("boxmini", 29.54, -1, {"current": 29.54, "target": None}),
    ("other_system", -1, -1, {"current": -1, "target": -1}),
])
def test_boxmini_cached_unset_temperature_is_not_a_cooling_measurement(name, current_temp, target, expected):
    current = state(runtime={"system": {"loaded": True, "system": name}},
                    modules={"temperature": {"current": current_temp, "target": target}})
    assert model_view(current)["CURRENT_STATE_ESSENTIAL"]["HARDWARE"]["temperature"] == expected


def test_degraded_observation_is_visible_without_healthy_metadata_and_timestamps():
    current = state(live_poll_degraded=True, live_poll_error="MCP timed out")
    view = model_view(current)
    assert view["state_error"] == "MCP timed out"
    wire = json.dumps(view)
    assert "current_time" in view
    for key in ("observed_at", "live_observation", "source", "event_id", "observed_through"):
        assert key not in wire
    assert "state_error" not in model_view(state())


def test_current_plan_cursor_is_kept_only_in_executor_and_rejects_old_plan_evidence():
    current = state(runtime={"plan": {"frame_count": 11, "plan_id": "new"},
                             "executor": {"last_applied_frame": {"index": 10, "plan_id": "old"}}})
    timeline = model_view(current)["CURRENT_STATE_ESSENTIAL"]["TIMELINE"]
    assert timeline["EXECUTOR"]["last_executed_frame"] is None
    assert timeline["PLAN"]["planned_through"] == 10
    assert timeline["PLAN"]["tasks"] is None
    for key in ("execution_cursor_known", "executed_through", "pending_frames", "task_index_available"):
        assert key not in json.dumps(timeline)


def test_pending_tail_boundaries_survive_without_progress_or_duplicate_executor_counts():
    current = state(runtime={"plan": {"frame_count": 11, "events": []},
                             "executor": {"last_applied_frame": {"index": 9}, "frames_executed": 10,
                                          "current_frame": 10, "total_frames": 10, "progress": 100}})
    timeline = model_view(current)["CURRENT_STATE_ESSENTIAL"]["TIMELINE"]
    assert timeline["PLAN"]["tasks"] == []
    assert timeline["PLAN"]["planned_through"] == 10
    assert timeline["EXECUTOR"]["last_executed_frame"] == 9
    assert "progress" not in timeline["EXECUTOR"]
    assert "frames_executed" not in timeline["EXECUTOR"]


@pytest.mark.parametrize("available,expected", [(False, None), (True, [])])
def test_inventory_unavailable_cannot_be_mistaken_for_known_empty(available, expected):
    current = state(runtime={"state_views": {"executed": {"inventory_available": available,
                                                           "droplets": [], "active_droplet_ids": []}}})
    inventory = model_view(current)["CURRENT_STATE_ESSENTIAL"]["TIMELINE"]["DROPLETS"]
    assert inventory["active_droplets"] == expected
    assert "inventory_available" not in inventory
    assert "inventory_count" not in inventory


def test_plan_index_is_capped_at_fifteen_tasks_and_800_chars_on_the_wire():
    current = state(runtime={"plan": {"frame_count": 60, "events": [
        [i * 3, "MOVE", {"frame_span": [i * 3, i * 3 + 2], "droplet_ids": [1]}] for i in range(20)]}})
    view = model_view(current)
    plan = view["CURRENT_STATE_ESSENTIAL"]["TIMELINE"]["PLAN"]
    assert len(plan["tasks"]) <= 15
    assert len(json.dumps({"tasks": plan["tasks"], "omitted_prefix": plan.get("omitted_prefix")}, separators=(",", ":"))) <= 800
    assert plan["omitted_prefix"]["task_count"] == 7
    assert "observed_at" not in json.dumps(view)


def test_wait_keeps_event_filter_expiry_and_remaining_triggers_without_internal_listening_metadata():
    current = state(events=[{"type": "dashboard_event_wakeup_armed", "subscription_id": "sub-1",
        "event_types": ["execution_finished"], "filter": {"operation_id": "op-1"},
        "instruction": "Verify the final executed frame", "once": False, "max_triggers": 3,
        "expires_at": 9999999999, "created_at": 1791810299, "listen_since_t": 1791810000}])
    waits = model_view(current)["ACTIVE_EVENT_WAITS"]
    assert waits == [{"subscription_id": "sub-1", "event_types": ["execution_finished"],
        "filter": {"operation_id": "op-1"}, "instruction": "Verify the final executed frame",
        "expires_at": 9999999999, "remaining_triggers": 3}]


def test_projection_keeps_failed_call_diagnostics_and_does_not_mutate_internal_observations():
    current = state(events=[{"type": "mcp_tool_result", "tool": "move_stage", "ok": False,
        "error": "Stage unavailable", "result": {"required_next_tool": "health_check"},
        "ts": "2026-10-12T16:00:00Z"}])
    before = deepcopy(current)
    view = current_state_for_model(current)
    assert view["LATEST_TOOL_RESULT"]["error"] == "Stage unavailable"
    assert view["LATEST_TOOL_RESULT"]["result"]["required_next_tool"] == "health_check"
    assert current == before
