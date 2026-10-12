"""CURRENT_STATE distinguishes plan intent, applied frames and module readouts."""
from copy import deepcopy
import json

import pytest

from backend.ai_provider import AiProvider, current_state_message
from backend.config import AiConfig
from backend.context_builder import build_authoritative_current_state


def result(tool, value, seconds=0):
    return {"type": "mcp_tool_result", "tool": tool, "ok": True,
            "ts": f"2026-10-12T14:00:{seconds:02d}Z", "result": value}


def timeline(events=(), live=None):
    return build_authoritative_current_state(list(events), live)["CURRENT_STATE_ESSENTIAL"]["TIMELINE"]


def test_state_panel_modules_are_separate_from_plan_and_executor():
    live = {
        "updated_at": "2026-10-12T14:00:10Z",
        "runtime": {"system": {"loaded": True, "queue_summary": {
            "pending_commands": 2, "queues": {"HIGH": {"pending_commands": 2, "worker_alive": True}}}},
            "executor": {"last_applied_frame": {"index": 9}}, "plan": {"frame_count": 11}},
        "state": {"value": {
            "xy_stage": {"position": {"X": 123, "Y": 456}, "motion_params": {"velocity": 5000}},
            "electrode_matrix": {"matrix": {"shape": [128, 128], "active_count": 1},
                                 "voltage_status": {"display": "90 V"}},
            "microscope_settings": {"current_channel": "DNA", "exposure_time": 72000, "gain": 0},
            "camera_settings": {"auto_exposure": False, "exposure_time": 1000, "gain": 1},
            "light_settings": {"coaxial_intensity": 10, "light_on": True},
            "temperature": {"current": 25.1, "target": 25},
        }},
        "visualizers": {"streamer": {"is_running": True, "source": "camera"}},
        "scene": {"plan": {"frame_count": 11}, "matrix": {"shape": [128, 128], "active_count": 1}},
    }
    state = build_authoritative_current_state([], live)
    essential = state["CURRENT_STATE_ESSENTIAL"]
    assert "machine" not in essential
    hardware = essential["HARDWARE"]
    assert set(hardware) == {"system", "stage", "matrix", "microscope", "camera", "light", "temperature", "visualizers", "queues"}
    assert hardware["stage"]["value"]["position"] == {"X": 123, "Y": 456}
    assert hardware["matrix"]["value"]["voltage_status"]["display"] == "90 V"
    assert hardware["matrix"]["value"]["shape"] == [128, 128]
    assert hardware["queues"]["value"]["pending_commands"] == 2
    assert "queue_summary" not in hardware["system"]["value"]
    assert set(essential["TIMELINE"]) == {"PLAN", "EXECUTOR"}


def test_pending_tail_is_visible_even_when_previous_segment_reached_100_percent():
    state = timeline([result("execution_status_summary", {
        "plan": {"frame_count": 11, "events": [[0, "INIT", {"frame_span": [0, 0]}],
            [1, "create_droplet", {"frame_span": [1, 1], "new_droplet_id": 2}],
            [2, "MOVE", {"frame_span": [2, 10], "droplet_ids": [2]}]]},
        "executor": {"is_executing": False, "current_frame": 10, "frames_executed": 10,
                     "total_frames": 10, "progress": 100, "last_applied_frame": {"index": 9}},
    })])
    plan = state["PLAN"]["value"]
    assert plan["frame_index_base"] == 0 and plan["ranges_are_inclusive"] is True
    assert plan["total_frames"] == 11 and plan["planned_through"] == 10
    assert plan["executed_through"] == 9 and plan["pending_frames"] == [10, 10]
    assert plan["tasks"][-1] == {"action": "move", "frames": [2, 10], "droplet_ids": [2]}
    assert state["EXECUTOR"]["value"]["last_executed_frame"] == 9


@pytest.mark.parametrize("executor,executed,pending,known", [
    ({"frames_executed": 0, "last_applied_frame": {"index": None}}, None, [0, 10], True),
    ({"frames_executed": 11, "last_applied_frame": {"index": 10}}, 10, [], True),
    ({"frames_executed": 4}, 3, [4, 10], True),
    ({"current_frame": 10, "progress": 100, "last_frame": {"index": 10, "error": "failed"}}, None, None, False),
    ({"frames_executed": None}, None, None, False),
    ({"frames_executed": 11, "last_applied_frame": {"index": None}}, None, [0, 10], True),
])
def test_cursor_distinguishes_none_unknown_pending_and_complete(executor, executed, pending, known):
    state = timeline([result("execution_status_summary", {"plan": {"frame_count": 11}, "executor": executor})])
    assert state["EXECUTOR"]["value"]["last_executed_frame"] == executed
    assert state["PLAN"]["value"]["executed_through"] == executed
    assert state["PLAN"]["value"]["execution_cursor_known"] is known
    assert state["PLAN"]["value"]["pending_frames"] == pending


def test_cursor_from_different_plan_is_not_proof_of_execution():
    state = timeline([result("execution_status_summary", {
        "plan": {"frame_count": 11, "plan_id": "new"},
        "executor": {"frames_executed": 11, "last_applied_frame": {"index": 10, "plan_id": "old"}},
    })])
    plan = state["PLAN"]["value"]
    assert plan["executed_through"] is None and plan["pending_frames"] is None
    assert plan["execution_cursor_matches_plan"] is False


def plan_with_tasks(count=20):
    return {"frame_count": count * 3, "event_count": count, "events": [
        [i * 3, "MOVE", {"frame_span": [i * 3, i * 3 + 2], "droplet_ids": [i]}] for i in range(count)]}


def test_fifteen_complete_tasks_are_retained_even_when_over_old_char_budget():
    plan = timeline([result("plan_summary", plan_with_tasks())])["PLAN"]["value"]
    assert len(plan["tasks"]) == 15
    assert len(json.dumps(plan["tasks"])) > 800
    assert plan["tasks"][0]["frames"] == [15, 17]
    assert plan["tasks"][-1]["frames"] == [57, 59]
    assert plan["omitted_prefix"] == {"frames": [0, 14], "task_count": 5}
    assert plan["total_frames"] == 60


@pytest.mark.parametrize("refresh", [
    {"frame_count": 60, "event_count": 20},
    {"frame_count": 60, "event_count": 20, "events_omitted": 14,
     "recent_events": plan_with_tasks()["events"][-6:]},
])
def test_sparse_status_refresh_preserves_matching_complete_task_index(refresh):
    state = timeline([result("plan_summary", plan_with_tasks()),
                      result("execution_status_summary", {"plan": refresh}, 1)])
    assert len(state["PLAN"]["value"]["tasks"]) == 15
    assert state["PLAN"]["value"]["omitted_prefix"]["task_count"] == 5


@pytest.mark.parametrize("tool,refresh", [
    ("clear_plan", {"plan": {"frame_count": 60}}),
    ("plan_move", {"plan": {"frame_count": 60}}),
    ("execution_status_summary", {"plan": {"frame_count": 10}}),
    ("load_system", {"plan": {"frame_count": 60}}),
])
def test_reset_mutation_or_changed_plan_does_not_reuse_old_tasks(tool, refresh):
    plan = timeline([result("plan_summary", plan_with_tasks()), result(tool, refresh, 1)])["PLAN"]["value"]
    if tool in {"clear_plan", "load_system"}:
        assert plan["tasks"] == [] and plan["task_index_available"] is False
        return
    assert plan["tasks"] and plan["task_index_available"] is True
    assert plan["index_refresh_pending"]["total_frames"] == refresh["plan"]["frame_count"]


def test_sparse_mutation_result_uses_authoritative_plan_index_when_attached():
    event = result("create_droplet", {"plan": {"frame_count": 2, "event_count": 2}}, 1)
    event["current_state_plan"] = {
        "frame_count": 2,
        "event_count": 2,
        "events": [[0, "init", {"frame_span": [0, 0]}],
                   [1, "create_droplet", {"frame_span": [1, 1], "new_droplet_id": 1}]],
    }
    plan = timeline([event])["PLAN"]["value"]
    assert plan["tasks"] == [
        {"action": "init", "frames": [0, 0]},
        {"action": "create_droplet", "frames": [1, 1], "droplet_ids": [1]},
    ]


def test_module_status_can_come_from_targeted_state_tool():
    current = build_authoritative_current_state([result("state_summary", {
        "path": "microscope_settings", "value": {"current_channel": "DNA", "exposure_time": 1000}})])
    assert current["CURRENT_STATE_ESSENTIAL"]["HARDWARE"]["microscope"]["value"]["current_channel"] == "DNA"


def test_snapshot_drops_dashboard_conversation_without_mutating_internal_state():
    current = build_authoritative_current_state([])
    current["_dashboard_conversation"] = {"conversation_turn": 5}
    original = deepcopy(current)
    message = current_state_message(current, conversation_turn=6)
    assert "_dashboard_conversation" not in json.loads(message["content"].split("\n", 1)[1])
    assert current == original


@pytest.mark.parametrize("metadata", [
    {"actions": [{"type": "MOVE", "frame_span": [2, 10], "droplet_ids": [2]}]},
    {"event_index": [[1, "MOVE", [2, 10], 2]]},
    {"recent_events": [[2, "MOVE", {"frame_span": [2, 10], "droplet_id": 2}]]},
])
def test_existing_scene_and_status_metadata_use_the_same_task_format(metadata):
    plan = timeline([result("plan_summary", {"frame_count": 11, **metadata})])["PLAN"]["value"]
    assert plan["tasks"] == [{"action": "move", "frames": [2, 10], "droplet_ids": [2]}]


def test_upstream_omitted_event_ranges_are_left_unknown():
    plan = timeline([result("plan_summary", {
        "frame_count": 60, "events_omitted": 14, "recent_events": plan_with_tasks()["events"][-6:]
    })])["PLAN"]["value"]
    assert plan["omitted_prefix"] == {"frames": None, "task_count": 14}


@pytest.mark.parametrize("transport", ["responses", "chat_completions", "anthropic_messages"])
def test_heap_wire_preserves_new_state_and_internal_turn_identity(transport, monkeypatch):
    import asyncio
    from backend import heap_provider
    provider = AiProvider(AiConfig(context_engine="heap", wire_api=transport, model="offline-test",
                                  api_key="offline-test", base_url="https://example.invalid/v1"))
    requests = []
    current = build_authoritative_current_state([result("execution_status_summary", {
        "plan": {"frame_count": 11, **plan_with_tasks(3)},
        "executor": {"last_applied_frame": {"index": 7}},
        "system": {"loaded": True},
    })])

    async def post(payload, **kwargs):
        requests.append(deepcopy(payload))
        if transport == "responses":
            return {"output": [{"type": "message", "role": "assistant", "content": [
                {"type": "output_text", "text": "Continue with the pending frame."}]}]}
        if transport == "chat_completions":
            return {"choices": [{"message": {"role": "assistant", "content": "Continue with the pending frame."}}]}
        return {"content": [{"type": "text", "text": "Continue with the pending frame."}]}

    async def no_tool(*args):
        raise AssertionError("This verification must not execute tools")

    async def streamed_post(_provider, payload, _on_retry):
        return await post(payload)

    provider._post_response = post
    provider._post_chat_completion = post
    provider._post_anthropic_message = post
    monkeypatch.setattr(heap_provider, "post_chat_stream", streamed_post)
    monkeypatch.setattr(heap_provider, "post_claude_stream", streamed_post)
    answer = asyncio.run(provider.ask_with_tools("Inspect pending work.", [], [], no_tool,
                       current_state_provider=lambda: deepcopy(current)))
    wire = json.dumps(requests[0])
    assert "HARDWARE" in wire and "TIMELINE" in wire and "last_executed_frame" in wire
    assert "_dashboard_conversation" not in wire
    assert answer["response_context"]["conversation_turn"] == 1
