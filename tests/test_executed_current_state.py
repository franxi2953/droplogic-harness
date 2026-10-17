"""Applied inventory survives CURRENT_STATE projection and the HEAP wire path."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from backend.ai_provider import AiProvider
from backend.config import AiConfig
from backend.context_builder import build_authoritative_current_state


def runtime_state():
    return {
        "system": {"loaded": True, "system": "boxmini"},
        "executor": {"current_frame": 180, "last_applied_frame": {"index": 179}},
        "droplets": {"active_droplet_ids": [7], "droplets": [
            {"id": 7, "active": True, "current_position": [60, 80],
             "target_position": [60, 80], "shape_size": 10, "verified": True}]},
        "state_views": {"executed": {
            "inventory_available": True, "frame_index": 179,
            "position_semantics": "applied_plan_prediction_not_camera_detection",
            "active_droplet_ids": [7, 8], "droplets": [
                {"id": 7, "active": True, "name": "C4", "executed_position": [60, 70],
                 "shape": [[0, 0]], "shape_size": 1, "planned_target": [60, 80],
                 "verified_at_executed_position": None,
                 "last_verification": {"result": True, "frame_index": 175, "position": [60, 66],
                                       "matches_executed_state": False, "simulated": False}},
                {"id": 8, "active": True, "name": "DNA", "executed_position": [55, 70],
                 "shape_size": 1, "planned_active": False, "verified_at_executed_position": None},
            ],
        }},
    }


def event(tool, result, timestamp="2026-10-09T07:00:00Z"):
    return {"type": "mcp_tool_result", "tool": tool, "result": result, "ok": True, "ts": timestamp}


def inventory(state):
    return state["CURRENT_STATE_ESSENTIAL"]["TIMELINE"]["DROPLETS"]["value"]


def test_live_snapshot_selects_applied_ingredients_over_future_registry():
    state = build_authoritative_current_state([], {
        "updated_at": "2026-10-09T07:00:00Z", "runtime": runtime_state(),
        # Scene and registry share a snapshot timestamp. Keep richer runtime
        # evidence rather than erasing it with the scene's sparse list.
        "scene": {"frame": {"index": 179, "source": "executor_last_applied_frame"},
                  "droplets": [{"id": 7, "position": [60, 70]}]},
    })
    view = inventory(state)
    assert view["active_droplet_ids"] == [7, 8]
    assert [d["id"] for d in view["active_droplets"]] == [7, 8]
    assert view["active_droplets"][0]["executed_position"] == [60, 70]
    assert view["active_droplets"][0]["shape_cell_count"] == 1
    assert view["active_droplets"][0]["last_verification"]["position"] == [60, 66]
    assert "verified" not in view["active_droplets"][0]


def test_newer_registry_planning_does_not_overwrite_applied_state():
    state = build_authoritative_current_state([
        event("execution_status_summary", runtime_state()),
        event("droplets_summary", runtime_state()["droplets"], "2026-10-09T07:00:01Z"),
    ], {"updated_at": "2026-10-09T07:00:02Z", "runtime": runtime_state()})
    assert inventory(state)["active_droplets"][0]["executed_position"] == [60, 70]


def test_newer_applied_snapshot_replaces_position_and_verification():
    new = runtime_state()
    new["state_views"]["executed"]["droplets"][0]["executed_position"] = [60, 71]
    new["state_views"]["executed"]["frame_index"] = 180
    state = build_authoritative_current_state([
        event("execution_status_summary", runtime_state()),
        event("execution_status_summary", new, "2026-10-09T07:00:01Z"),
    ], {"updated_at": "2026-10-09T07:00:02Z", "runtime": new})
    assert inventory(state)["frame_index"] == 180
    assert inventory(state)["active_droplets"][0]["executed_position"] == [60, 71]


def test_scene_list_is_an_applied_inventory_only_with_applied_frame_source():
    scene = {"frame": {"index": 2, "source": "executor_last_applied_frame"},
             "droplets": [{"id": 8, "active": True, "position": [10, 11], "target": [20, 21],
                           "shape": [[0, 0]], "shape_size": 1}]}
    state = build_authoritative_current_state([], {"updated_at": "2026-10-09T07:00:00Z", "scene": scene})
    assert inventory(state)["active_droplets"][0]["executed_position"] == [10, 11]
    scene["frame"]["source"] = "current_plan"
    state = build_authoritative_current_state([], {"updated_at": "2026-10-09T07:00:00Z", "scene": scene})
    assert "DROPLETS" not in state["CURRENT_STATE_ESSENTIAL"]["TIMELINE"]


def test_reset_discards_old_executed_inventory():
    state = build_authoritative_current_state([
        event("execution_status_summary", runtime_state()),
        event("clear_droplet_state", {"ok": True}, "2026-10-09T07:00:01Z"),
    ])
    assert "DROPLETS" not in state["CURRENT_STATE_ESSENTIAL"]["TIMELINE"]


class HeapAppliedStateTest(unittest.IsolatedAsyncioTestCase):
    async def test_real_heap_request_preserves_scoped_applied_state(self):
        state = build_authoritative_current_state([], {"updated_at": "2026-10-09T07:00:00Z", "runtime": runtime_state()})
        provider = AiProvider(AiConfig(context_engine="heap", wire_api="responses", model="offline-test",
                                      api_key="offline-test", base_url="https://example.invalid/v1"))
        requests = []

        async def post(payload, **kwargs):
            requests.append(deepcopy(payload))
            return {"output": [{"type": "message", "role": "assistant", "content": [
                {"type": "output_text", "text": "Inspect and verify the applied position before continuing."}]}], "usage": {}}

        async def no_tool(*args):
            raise AssertionError("This test must not execute tools")

        provider._post_response = post
        with tempfile.TemporaryDirectory() as directory:
            await provider.ask_with_tools("Continue preparation.", [], [], no_tool,
                response_session_path=Path(directory) / "session.json",
                current_state_provider=lambda: deepcopy(state))
        wire = json.dumps(requests[0]["input"][-1])
        assert "applied_plan_prediction_not_camera_detection" not in wire
        assert "inventory_available" not in wire
        assert "observed_at" not in wire
        assert "executed_position" in wire
        assert "planned_target" in wire
        assert "last_verification" in wire
        assert "planned_active" in wire
