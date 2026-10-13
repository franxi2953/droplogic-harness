"""Silent DropLogic reads own live state across every provider and context engine."""
import asyncio
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from backend.ai_provider import AiProvider, current_state_message
from backend.config import AiConfig
from backend.context_builder import build_authoritative_current_state, current_state_for_model
from backend.execution_payloads import execution_result_for_model
from backend.live_snapshot import LiveSnapshotMixin


class Dashboard(LiveSnapshotMixin):
    def __init__(self):
        self.mcp = SimpleNamespace(running=True)
        self.calls = []
        self.failed = set()
        self.position = [15, 15]
        self.target = [10, 15]
        self.frame = 19
        self.live = {"runtime": {"plan": {"frame_count": 999}},
                     "scene": {"plan": {"frame_count": 999}, "droplets": []}}

    async def safe_tool(self, tool, arguments=None, timeout_seconds=None, via=None):
        self.calls.append((tool, arguments, via))
        await asyncio.sleep(0)
        if tool in self.failed:
            return {"ok": False, "error": "unavailable"}
        registry = {"active_droplet_ids": [1], "droplets": [
            {"id": 1, "active": True, "current_position": [15, 15], "target_position": self.target,
             "shape": [[0, 0]], "name": "sample"}]}
        values = {
            "runtime_status": {"system": {"loaded": True, "system": "boxmini"},
                               "timeline_control": {"paused": True}},
            "state_summary": {"value": {"xy_stage": {"position": {"X": 123, "Y": 456}},
                              "temperature": {"current": 25, "target": 25},
                              "electrode_matrix": {"matrix": {"shape": [128, 128], "active_count": 1}}}},
            "matrix_voltage_status": {"ok": True, "values": [60, 56, 0]},
            "execution_status_summary": {"executor": {"last_applied_frame": {"index": self.frame}},
                "droplets": registry, "plan": {"frame_count": 999},
                "state_views": {"executed": {"inventory_available": True, "frame_index": self.frame,
                    "active_droplet_ids": [1], "droplets": [{"id": 1, "active": True,
                    "executed_position": self.position, "planned_target": [15, 15], "shape": [[0, 0]]}]}},
                "visualizers": {"streamer": {"is_running": True, "source": "camera"}},
                "planning_job": {"job_id": "j1", "running": False},
                "execution_wait": {"wait_id": "w1", "running": False}},
            "droplets_summary": registry,
            "plan_summary": {"available": True, "frame_count": 20, "event_count": 4, "events": [
                [0, "INIT", {"frame_span": [0, 0]}], [1, "CREATE", {"frame_span": [1, 1], "droplet_ids": [1]}],
                [2, "MOVE", {"frame_span": [2, 10], "droplet_ids": [1]}],
                [11, "MOVE", {"frame_span": [11, 19], "droplet_ids": [1]}]]},
            "temperature_routine_status": {"running": False, "completed": False},
        }
        return {"ok": True, "result": deepcopy(values[tool])}


async def compile_state(app, events=()):
    snapshot = await app.collect_current_state_snapshot()
    return current_state_for_model(build_authoritative_current_state(list(events), snapshot)), snapshot


def test_full_poll_is_silent_and_keeps_registered_target_separate_from_applied_plan():
    app = Dashboard()
    before = deepcopy(app.live)
    view, snapshot = asyncio.run(compile_state(app))
    assert app.live == before  # UI polling cannot overwrite this private snapshot.
    assert len(app.calls) == 7
    assert all(via == "dashboard_current_state" for _, _, via in app.calls)
    assert ("plan_summary", {"detail": "full"}, "dashboard_current_state") in app.calls
    assert ("droplets_summary", {"detail": "full", "active_only": False}, "dashboard_current_state") in app.calls
    timeline = view["CURRENT_STATE_ESSENTIAL"]["TIMELINE"]
    assert timeline["PLAN"]["total_frames"] == 20
    assert len(timeline["PLAN"]["tasks"]) == 4
    assert timeline["EXECUTOR"]["last_executed_frame"] == 19
    assert timeline["PLANNING_JOB"] == {"job_id": "j1", "running": False}
    assert timeline["EXECUTION_WAIT"] == {"wait_id": "w1", "running": False}
    member = timeline["DROPLETS"]["members"][0]
    assert member["registered_target"] == [10, 15]
    assert member["planned_target"] == [15, 15]
    assert member["executed_position"] == [15, 15]
    hardware = view["CURRENT_STATE_ESSENTIAL"]["HARDWARE"]
    assert hardware["matrix"]["voltage_values"] == [60, 56, 0]
    assert hardware["stage"]["position"] == {"X": 123, "Y": 456}
    assert "state_error" not in view
    assert "LATEST_TOOL_RESULT" not in view


def test_every_read_reflects_external_changes_without_any_agent_tool_results():
    app = Dashboard()
    first, _ = asyncio.run(compile_state(app))
    app.frame = 20
    app.position = [14, 15]
    app.target = [10, 10]
    second, _ = asyncio.run(compile_state(app))
    a = first["CURRENT_STATE_ESSENTIAL"]["TIMELINE"]
    b = second["CURRENT_STATE_ESSENTIAL"]["TIMELINE"]
    assert a["EXECUTOR"]["last_executed_frame"] == 19
    assert b["EXECUTOR"]["last_executed_frame"] == 20
    assert b["DROPLETS"]["members"][0]["registered_target"] == [10, 10]
    assert b["DROPLETS"]["members"][0]["executed_position"] == [14, 15]
    assert len(app.calls) == 14


def test_agent_result_and_attached_plan_cannot_override_silent_reads():
    app = Dashboard()
    contradictory = [{"type": "mcp_tool_result", "tool": "execution_status_summary", "ok": True,
        "ts": "2099-01-01T00:00:00Z", "result": {"system": {"loaded": False},
        "plan": {"frame_count": 0, "events": []}, "executor": {"last_executed_frame": 999}},
        "current_state_plan": {"frame_count": 123, "events": []}}]
    view, _ = asyncio.run(compile_state(app, contradictory))
    assert view["CURRENT_STATE_ESSENTIAL"]["HARDWARE"]["system"]["loaded"] is True
    assert view["CURRENT_STATE_ESSENTIAL"]["TIMELINE"]["PLAN"]["total_frames"] == 20
    assert view["CURRENT_STATE_ESSENTIAL"]["TIMELINE"]["EXECUTOR"]["last_executed_frame"] == 19
    unknown = current_state_for_model(build_authoritative_current_state(contradictory))
    assert unknown["CURRENT_STATE_ESSENTIAL"]["TIMELINE"] == {}
    assert "state_error" in unknown


@pytest.mark.parametrize("tool", ["state_summary", "execution_status_summary", "plan_summary", "matrix_voltage_status"])
def test_partial_failure_does_not_reuse_cached_or_agent_state(tool):
    app = Dashboard()
    app.failed.add(tool)
    view, snapshot = asyncio.run(compile_state(app))
    assert tool in view["state_error"]
    timeline = view["CURRENT_STATE_ESSENTIAL"]["TIMELINE"]
    if tool == "plan_summary":
        assert "PLAN" not in timeline
        assert timeline["EXECUTOR"]["last_executed_frame"] == 19
    if tool == "execution_status_summary":
        assert "EXECUTOR" not in timeline
        assert all("executed_position" not in member for member in timeline["DROPLETS"]["members"])
    if tool == "state_summary":
        assert "stage" not in view["CURRENT_STATE_ESSENTIAL"]["HARDWARE"]
    if tool == "matrix_voltage_status":
        matrix = view["CURRENT_STATE_ESSENTIAL"]["HARDWARE"]["matrix"]
        assert matrix["voltage_values"] is None and "voltage_error" in matrix


def test_poll_does_not_start_stopped_mcp_or_hardware():
    app = Dashboard()
    app.mcp.running = False
    view, _ = asyncio.run(compile_state(app))
    assert app.calls == []
    assert view["CURRENT_STATE_ESSENTIAL"]["HARDWARE"]["system"]["mcp_running"] is False
    assert view["CURRENT_STATE_ESSENTIAL"]["HARDWARE"]["system"]["loaded"] is False


@pytest.mark.parametrize("records,expected", [(None, None), ([], []), ([{"id": 1, "active": True}], [{"id": 1, "active": True}])])
def test_members_distinguishes_missing_details_from_empty_inventory(records, expected):
    droplets = {"active_droplet_ids": [1]} if records is None else {"droplets": records}
    result = execution_result_for_model("execution_status_summary", {"droplets": droplets}, detail_ref=None)
    assert result["droplets"]["members"] == expected
    assert "rows" not in result["droplets"]


@pytest.mark.parametrize("engine", ["heap", "legacy"])
@pytest.mark.parametrize("transport", ["responses", "chat_completions", "anthropic_messages"])
def test_each_inference_awaits_async_state_reader_after_tool_batch(engine, transport, monkeypatch):
    from backend import heap_provider
    provider = AiProvider(AiConfig(context_engine=engine, wire_api=transport, model="offline-test",
                                  provider_name="dgx", api_key="offline-test", base_url="https://example.invalid/v1"))
    generation, reads, requests = 0, 0, []

    async def state_reader():
        nonlocal reads
        await asyncio.sleep(0)
        reads += 1
        return build_authoritative_current_state([], {"updated_at": "2026-10-13T00:00:00Z",
            "runtime": {"system": {"loaded": True, "system": "boxmini"}},
            "state": {"value": {"temperature": {"current": reads, "target": generation}}}})

    def suffix(payload):
        texts = []
        for item in payload.get("input", payload.get("messages", [])):
            content = item.get("content")
            texts.extend([content] if isinstance(content, str) else [part.get("text", "") for part in content or []])
        return json.loads(next(text.split("\n", 1)[1] for text in reversed(texts) if text.startswith("CURRENT_STATE (")))

    async def post(payload, **kwargs):
        current = suffix(payload)
        assert current["CURRENT_STATE_ESSENTIAL"]["HARDWARE"]["temperature"] == {"current": reads, "target": generation}
        requests.append(deepcopy(payload))
        call = len(requests) == 1
        if transport == "responses":
            return {"output": [{"type": "function_call", "call_id": "c1", "name": "load_system", "arguments": "{}"}] if call else
                    [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "done"}]}]}
        if transport == "chat_completions":
            return {"choices": [{"message": {"role": "assistant", "content": "" if call else "done", **({"tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "load_system", "arguments": "{}"}}]} if call else {})}}]}
        return {"content": [{"type": "tool_use", "id": "c1", "name": "load_system", "input": {}}] if call else [{"type": "text", "text": "done"}]}

    async def streamed(_provider, payload, _on_retry):
        return await post(payload)

    async def tool(*args):
        nonlocal generation
        generation += 1
        return {"ok": True, "temperature": {"current": 999, "target": 999}}

    provider._post_response = provider._post_chat_completion = provider._post_anthropic_message = post
    monkeypatch.setattr(heap_provider, "post_chat_stream", streamed)
    monkeypatch.setattr(heap_provider, "post_claude_stream", streamed)
    asyncio.run(provider.ask_with_tools("Perform a simulated operation.", [],
        [{"name": "load_system", "inputSchema": {"type": "object", "properties": {}}}], tool,
        current_state_provider=state_reader))
    assert len(requests) == 2 and generation == 1
    assert reads >= 2
    assert suffix(requests[0])["CURRENT_STATE_ESSENTIAL"]["HARDWARE"]["temperature"]["target"] == 0
    assert suffix(requests[1])["CURRENT_STATE_ESSENTIAL"]["HARDWARE"]["temperature"]["target"] == 1


def test_failed_registry_stays_unknown_while_applied_footprints_remain_fresh():
    app = Dashboard()
    app.failed.add("droplets_summary")
    async def read_without_registry_details():
        snapshot = await app.collect_current_state_snapshot()
        snapshot["execution"]["droplets"].pop("droplets")
        return current_state_for_model(build_authoritative_current_state([], snapshot))
    view = asyncio.run(read_without_registry_details())
    assert "droplets_summary" in view["state_error"]
    member = view["CURRENT_STATE_ESSENTIAL"]["TIMELINE"]["DROPLETS"]["members"][0]
    assert member["executed_position"] == [15, 15]
    assert member["planned_target"] == [15, 15]
    assert "registered_target" not in member


def test_applied_member_can_have_an_inactive_registry_record():
    async def scenario():
        app = Dashboard()
        snapshot = await app.collect_current_state_snapshot()
        snapshot["registered"]["droplets"]["droplets"][0]["active"] = False
        snapshot["registered"]["droplets"]["active_droplet_ids"] = []
        return current_state_for_model(build_authoritative_current_state([], snapshot))
    view = asyncio.run(scenario())
    member = view["CURRENT_STATE_ESSENTIAL"]["TIMELINE"]["DROPLETS"]["members"][0]
    assert member["registered_target"] == [10, 15]
    assert member["executed_position"] == [15, 15]


@pytest.mark.parametrize("blocks", [False, True, "responses_mixed"])
def test_final_refresh_preserves_and_updates_active_goal_after_tool_round(blocks):
    from backend.ai_provider import (DASHBOARD_ACTIVE_GOAL_PREFIX, refresh_request_current_state,
                                     objective_context_messages)
    before = build_authoritative_current_state([], objective="Original goal", objective_source="active_goal")
    after = build_authoritative_current_state([], objective="Updated goal", objective_source="active_goal")
    goal, reference = objective_context_messages(before, "Continue")
    items = [*goal, current_state_message(before)]
    if blocks is True:
        items = [{"role": "user", "content": [{"type": "text", "text": item["content"]} for item in items]}]
        payload = {"system": "Instructions", "messages": items}
    else:
        payload = {"input": items}
        if blocks == "responses_mixed":
            items.insert(1, {"role": "assistant", "type": "message", "content": [
                {"type": "output_text", "text": "Native assistant message"}]})
    async def state_reader():
        return after
    current = asyncio.run(refresh_request_current_state(payload, state_reader, [], 1, reference, "Continue"))
    assert current["PENDING_OBJECTIVE"]["objective"] == "Updated goal"
    texts = []
    for item in items:
        content = item["content"]
        texts.extend([content] if isinstance(content, str) else [block["text"] for block in content])
    assert DASHBOARD_ACTIVE_GOAL_PREFIX + "Updated goal" in texts
    suffix = json.loads(next(text.split("\n", 1)[1] for text in texts if text.startswith("CURRENT_STATE (")))
    assert suffix["PENDING_OBJECTIVE"]["status"] == "active"
    assert suffix["PENDING_OBJECTIVE"]["objective_reference"] == "ACTIVE_GOAL"


def test_tool_replay_tracking_uses_identity_without_reading_or_compiling_state():
    from backend.ai_provider import TOOL_CALL_EVENT_ID_KEY, external_history_delta, tool_history_metadata
    session = SimpleNamespace(represented_call_ids=[])
    for identifier in [101, 102]:
        result = {"ok": True, TOOL_CALL_EVENT_ID_KEY: identifier,
                  "plan": {"frame_count": 999}, "temperature": {"current": 999}}
        metadata = tool_history_metadata(result, "update_droplet_target", session)
        assert set(metadata) == {"LATEST_TOOL_RESULT"}
        assert TOOL_CALL_EVENT_ID_KEY not in result
    events = [{"type": "mcp_tool_call", "t": 101},
              {"type": "mcp_tool_result", "t": 103, "call_event_id": 101},
              {"type": "dashboard_tool_call", "t": 102},
              {"type": "dashboard_tool_result", "t": 104, "call_event_id": 102},
              {"type": "mcp_tool_result", "t": 105, "call_event_id": 999}]
    assert external_history_delta(events, None, session.represented_call_ids) == [events[-1]]
    result = {"evidence_ref": {"call_event_id": 106}}
    tool_history_metadata(result, "example", session)
    assert session.represented_call_ids == ["101", "102", "106"]
