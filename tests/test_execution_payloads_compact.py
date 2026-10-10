from copy import deepcopy

from backend.execution_payloads import execution_result_for_model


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
    assert result["droplets"]["rows"][0]["current_position"] == [2, 3]
    assert result["droplets"]["rows"][0]["planned_target"] == [4, 5]
    assert result["droplets"]["rows"][0]["shape"] == {"rectangle": [1, 2], "offset": [0, 0]}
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
