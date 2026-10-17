from copy import deepcopy

from backend.execution_payloads import compact_execute_segment_result, execution_result_for_model


REF = {"path": "events.jsonl", "event_type": "mcp_tool_result", "tool": "execution_status_summary", "call_event_id": 1}


def test_execution_summary_has_one_compact_inventory_and_keeps_coordinate_semantics():
    raw = {
        "ok": True,
        "system": {"loaded": True, "system": "boxmini", "host": "verbose"},
        "executor": {"execution_id": "e1", "is_executing": True, "current_frame": 4,
                     "last_applied_frame": {"index": 3, "plan_id": "p1"}, "debug": "x"},
        "plan": {"plan_id": "p1", "frame_count": 12, "planning_success": True,
                 "targets_reached": {"1": True}},
        "droplets": {"inventory_available": True, "active_droplet_ids": [1],
                     "position_semantics": "registered_plan_state_not_physical_observation",
                     "droplets": [{"id": 1, "name": "A", "description": "long", "current_position": [2, 3],
                                   "planned_target": [4, 5], "shape": [[0, 0], [0, 1]]}]},
        "state_views": {"executed": {"frame_index": 3, "inventory_available": True}},
    }
    saved = deepcopy(raw)
    result = execution_result_for_model("execution_status_summary", raw, detail_ref=REF)
    assert raw == saved
    assert result["executor"]["last_applied_frame"]["index"] == 3
    assert result["droplets"]["members"][0]["current_position"] == [2, 3]
    assert result["droplets"]["members"][0]["planned_target"] == [4, 5]
    assert result["droplets"]["members"][0]["shape"] == {"rectangle": [1, 2], "offset": [0, 0]}
    assert result["evidence_ref"] == REF


def test_thermal_projection_keeps_last_hold_warning_and_one_capture_path():
    raw = {"ok": True, "routine_id": "r1", "completed_capture_count": 3,
           "last_result": {"index": 2, "target_c": 40, "hold": {"target_c": 40,
               "final_temperature_c": 39.2, "settled": False, "warning": "outside tolerance"},
               "capture": {"path": "C:/capture/40.png", "metadata_path": "C:/capture/40.json"}},
           "last_capture": {"path": "C:/capture/40.png", "metadata_path": "C:/capture/40.json"}}
    result = execution_result_for_model("melting_curve_capture_status", raw, detail_ref=REF)
    assert result["last_step"]["hold"]["settled"] is False
    assert result["last_step"]["hold"]["warning"] == "outside tolerance"
    assert result["last_capture"]["path"] == "C:/capture/40.png"


def test_failure_and_unknown_payloads_are_not_compacted():
    for payload in ({"ok": False, "error": "failed"}, {"ok": True, "outcome_unknown": True, "error": "lost"}):
        assert execution_result_for_model("execution_status_summary", payload, detail_ref=REF) is payload


def test_aggregate_droplet_summary_is_unknown_details_not_an_empty_list():
    result = execution_result_for_model("update_droplet_target", {
        "ok": True, "updated": True, "target": [10, 15], "target_validation": {"ok": True},
        "droplets": {"active_droplet_ids": [1]}}, detail_ref=REF)
    assert result["droplets"]["members"] is None
    assert result["updated"] is True and result["target"] == [10, 15]


def test_planning_job_application_result_does_not_hide_sibling_fields():
    result = execution_result_for_model("planning_job_status", {
        "job_id": "j1", "running": False, "completed": True, "ok": True,
        "result": {"planning_success": True}}, detail_ref=REF)
    assert result["job_id"] == "j1" and result["completed"] is True


def test_execute_segment_projection_omits_repeated_snapshots_and_keeps_continuation_contract():
    raw = {
        "ok": True,
        "action": "start_plan",
        "background_wait_started": True,
        "breakpoint_frame": 42,
        "recommended_wait_seconds": 30,
        "recommended_status_call": {"tool": "execution_wait_status", "arguments": {"wait_seconds": 30}},
        "plan": {"plan_id": "p1", "frame_count": 100, "planning_success": True,
                 "trajectories": {"7": {"path": [[i, i] for i in range(1000)]}}},
        "initial_executor_status": {"current_frame": 0, "position": [1, 2]},
        "execution_status": {"execution_id": "e1", "current_frame": 3, "total_frames": 100,
                              "last_applied_frame": {"index": 2, "droplets": [{"id": 7, "position": [2, 3]}]}},
        "wait_status": {"wait_id": "w1", "running": True,
                        "executor_status": {"current_frame": 3, "position": [2, 3]}},
        "execution_view": {"stage": {"x": 1}},
        "droplets": {"droplets": [{"id": 7, "current_position": [2, 3]}]},
        "next": "Wait once, then continue.",
    }
    result = compact_execute_segment_result(raw, detail_ref=REF)
    encoded = __import__("json").dumps(result)
    assert result["breakpoint_frame"] == 42
    assert result["recommended_status_call"]["tool"] == "execution_wait_status"
    assert result["execution_status"]["current_frame"] == 3
    assert result["wait_status"] == {"wait_id": "w1", "running": True}
    assert result["plan"] == {"plan_id": "p1", "frame_count": 100, "planning_success": True}
    assert "initial_executor_status" not in result
    assert "execution_view" not in result
    assert "droplets" not in result
    assert "trajectories" not in encoded
    assert len(encoded) < 1_000
    assert result["result_detail"] == REF
