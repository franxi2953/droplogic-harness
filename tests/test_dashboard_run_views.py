"""Two browser views must not change the one hardware run."""
import asyncio
import contextvars
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_dashboard_guards import CockpitApp, RunRecorder


class Client:
    def __init__(self):
        self.messages = []

    async def send(self, raw):
        self.messages.append(json.loads(raw))


def app_for_runs(tmp_path):
    old = RunRecorder(tmp_path, name="Historical protocol")
    old.append("agent_message", text="Old conversation")
    active = RunRecorder(tmp_path, name="Active transport")
    app = object.__new__(CockpitApp)
    app._run_recorder_context = contextvars.ContextVar("test_view_recorder", default=None)
    app.recorder = active
    app.clients = set()
    app._dashboard_view_recorders = {}
    app._dashboard_history_ids = {}
    app._client_send_locks = {}
    app._dashboard_tasks = set()
    app._agent_task = None
    app._agent_run_id = None
    app._event_wakeups = {}
    app._agent_queue = []
    app.live = {}
    app.config = SimpleNamespace(unified_output=False)
    app.now = "Idle"

    def status(recorder=None, **kwargs):
        recorder = recorder or app._selected_recorder
        return {"run_id": recorder.run_id, "active_run_id": app._selected_recorder.run_id,
                "active_run_busy": app.run_switch_blocker() is not None,
                "read_only": recorder.run_id != app._selected_recorder.run_id}

    app.status = status
    app.historical_scene_for_run = lambda _: None
    return app, old, active


async def drain(app):
    while app._dashboard_tasks:
        await asyncio.gather(*list(app._dashboard_tasks))
        await asyncio.sleep(0)


def test_two_clients_keep_views_when_another_starts_a_run(tmp_path):
    async def exercise():
        app, old, active = app_for_runs(tmp_path)
        reader, operator = Client(), Client()
        app.clients.update((reader, operator))
        app._dashboard_view_recorders.update({reader: active, operator: active})
        await app.handle_message(reader, {"type": "select_run", "run_id": old.run_id})
        await drain(app)
        assert app.recorder is active
        assert (tmp_path / ".last_run").read_text() == active.run_id
        assert not operator.messages
        assert reader.messages[-1]["type"] == "run_history_supplement"
        reader.messages.clear()
        new = RunRecorder(tmp_path, name="New hardware test")
        app._switch_run(new)
        app._dashboard_view_recorders[operator] = new
        await app.broadcast_run_loaded()
        await drain(app)
        assert not any(m["type"] == "run_loaded" for m in reader.messages)
        assert reader.messages[0]["status"]["run_id"] == old.run_id
        assert reader.messages[0]["status"]["active_run_id"] == new.run_id
        assert any(m["type"] == "run_loaded" for m in operator.messages)
        dispatched = []
        async def dispatch(event):
            dispatched.append(event)
        app._dispatch_event_wakeups = dispatch
        await app.record("agent_message", text="New test advancing")
        assert not any(m["type"] == "event" for m in reader.messages)
        assert operator.messages[-1]["event"]["run_id"] == new.run_id
        assert dispatched[-1]["text"] == "New test advancing"
    asyncio.run(exercise())


@pytest.mark.parametrize("command", [
    {"type": "ask_agent", "prompt": "move"},
    {"type": "mcp_tool", "tool": "move_stage"},
    {"type": "matrix_plan_selection_move"},
    {"type": "paint_matrix_rect"},
    {"type": "preset_apply"},
    {"type": "stop_mcp"},
    {"type": "cancel_agent"},
    {"type": "goal_set", "objective": "move"},
])
def test_historical_commands_rejected_before_hardware(tmp_path, command):
    async def exercise():
        app, old, active = app_for_runs(tmp_path)
        reader = Client()
        app._dashboard_view_recorders[reader] = old
        with pytest.raises(RuntimeError, match="read-only"):
            await app.handle_message(reader, command)
        assert app.recorder is active
    asyncio.run(exercise())


def test_hardware_tool_requires_active_run_binding(tmp_path):
    async def exercise():
        app, _old, _active = app_for_runs(tmp_path)
        stage_client = Client()
        # A stage socket is not a dashboard view and therefore has no recorder
        # entry. It still must not be able to issue an unbound hardware call.
        app._dashboard_view_recorders.pop(stage_client, None)
        for run_id in ("", "historical-run"):
            with pytest.raises(RuntimeError, match="active run"):
                await app.handle_message(
                    stage_client,
                    {"type": "mcp_tool", "tool": "move_stage", "run_id": run_id},
                )
    asyncio.run(exercise())


def test_armed_event_keeps_ownership_but_does_not_block_history(tmp_path):
    async def exercise():
        app, old, active = app_for_runs(tmp_path)
        reader = Client()
        app._dashboard_view_recorders[reader] = active
        app._event_wakeups["wake"] = {"run_id": active.run_id}
        for command in ({"type": "new_run"}, {"type": "start_ai_eval"}, {"type": "activate_run", "run_id": old.run_id}):
            with pytest.raises(RuntimeError, match="continuation is armed"):
                await app.handle_message(reader, command)
        await app.handle_message(reader, {"type": "select_run", "run_id": old.run_id})
        await drain(app)
        assert app.recorder is active
        assert reader.messages[-1]["type"] == "run_history_supplement"
    asyncio.run(exercise())


def test_stale_history_cannot_replace_the_latest_view(tmp_path):
    async def exercise():
        app, old, active = app_for_runs(tmp_path)
        reader = Client()
        app._dashboard_view_recorders[reader] = old
        began = threading.Event()
        release = threading.Event()
        original = app.run_loaded_payload
        def payload(*, recorder, recent_only=False):
            if recorder.run_id == old.run_id and recent_only:
                began.set()
                release.wait(3)
            return original(recorder=recorder, recent_only=recent_only)
        app.run_loaded_payload = payload
        task = asyncio.create_task(app.send_initial_dashboard_payload(reader))
        await asyncio.to_thread(began.wait, 3)
        app._dashboard_view_recorders[reader] = active
        await app.send_initial_dashboard_payload(reader)
        release.set()
        await task
        assert all(m.get("status", {}).get("run_id", active.run_id) == active.run_id for m in reader.messages)
    asyncio.run(exercise())
