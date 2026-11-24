from __future__ import annotations

import asyncio
import contextvars
import json
import tempfile
import unittest
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

sys.modules.setdefault("websockets", SimpleNamespace(serve=None))
sys.modules.setdefault(
    "httpx",
    SimpleNamespace(
        AsyncClient=object,
        HTTPStatusError=RuntimeError,
        RequestError=RuntimeError,
    ),
)
sys.modules.setdefault(
    "mcp",
    SimpleNamespace(
        ClientSession=object,
        StdioServerParameters=object,
        types=SimpleNamespace(
            CallToolResult=object,
            TextContent=object,
            Tool=object,
        ),
    ),
)
sys.modules.setdefault("mcp.client", SimpleNamespace())
sys.modules.setdefault("mcp.client.stdio", SimpleNamespace(stdio_client=None))
sys.modules.setdefault("mcp.server", SimpleNamespace(Server=object))
sys.modules.setdefault("mcp.server.stdio", SimpleNamespace(stdio_server=None))

from backend.agent_tools import (
    DASHBOARD_CANCEL_EVENT_WAKE_TOOL,
    DASHBOARD_EVENT_WAKE_TOOL,
    DASHBOARD_LIST_EVENTS_TOOL,
    dashboard_event_wakeup_tools,
    filter_agent_tools,
)
from backend.mcp_client import McpStdioClient
from backend.goals import GOAL_MAX_CHARS, goal_status_from_events
from backend.recorder import RunRecorder
from backend.runtime_utils import websocket_closed_ok
from backend.ai_provider import MODEL_ATTACHMENTS_KEY
from backend.next_guides import strip_next_guides_metadata
from backend.server import CockpitApp, exception_diagnostic, parse_next_guide_declaration


class AgentFailureDiagnosticTests(unittest.TestCase):
    def test_stage_queue_timing_uses_the_enqueued_command(self) -> None:
        app = object.__new__(CockpitApp)
        result = {"update_result": {
            "success": True, "key": "xy_stage.position", "priority": "CRITICAL",
            "enqueued_at": 100.025,
        }, "queue_wait": {"queues": {"HIGH": {"last_command": {
            "path": "xy_stage.position", "queued_at": 99.0,
        }}}}}
        timing = app.stage_queue_timing_from_result(result, {"t": 100.0})
        self.assertEqual(timing["stage_queue_enqueued_at"], 100.025)
        self.assertEqual(timing["stage_queue_priority"], "CRITICAL")
        self.assertEqual(timing["stage_call_to_queue_seconds"], 0.025)

    def test_empty_exception_keeps_type_and_repr(self) -> None:
        self.assertEqual(
            exception_diagnostic(AssertionError()),
            "AssertionError: AssertionError()",
        )

    def test_dashboard_watchdog_close_codes_are_expected_disconnects(self) -> None:
        self.assertTrue(
            websocket_closed_ok(
                RuntimeError(
                    "received 4000 (private use) dashboard main websocket stale; "
                    "then sent 4000 (private use) dashboard main websocket stale"
                )
            )
        )
        self.assertTrue(
            websocket_closed_ok(
                RuntimeError(
                    "received 4001 (private use) dashboard live websocket stale; "
                    "then sent 4001 (private use) dashboard live websocket stale"
                )
            )
        )
        self.assertFalse(websocket_closed_ok(RuntimeError("received 4002 unexpected failure")))


class AgentContinuityGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = object.__new__(CockpitApp)

    def test_temperature_correction_prompt_detection(self) -> None:
        self.assertTrue(CockpitApp.prompt_is_temperature_correction("perdona pon la incubacion a 35"))
        self.assertTrue(CockpitApp.prompt_is_temperature_correction("change the incubation setpoint to 35 C"))
        self.assertFalse(CockpitApp.prompt_is_temperature_correction("what happened to the temperature?"))
        self.assertFalse(CockpitApp.prompt_is_temperature_correction("move droplet 35"))

    def test_goal_keeps_latest_temperature_correction(self) -> None:
        status = goal_status_from_events(
            [
                {"type": "goal_set", "t": 1.0, "objective": "Incubate the droplets at 30 C."},
                {
                    "type": "goal_updated",
                    "t": 2.0,
                    "objective": "Incubate the droplets at 30 C.",
                    "user_instruction": "Set the incubation to 35 C.",
                },
            ]
        )
        self.assertEqual(status["objective"], "Incubate the droplets at 30 C.")
        self.assertEqual(status["latest_user_instruction"], "Set the incubation to 35 C.")

    def test_old_wakeup_is_invalidated_by_goal_correction(self) -> None:
        app = object.__new__(CockpitApp)
        events = [
            {"type": "goal_set", "t": 1.0, "objective": "Incubate at 30 C."},
            {
                "type": "goal_updated",
                "t": 2.0,
                "objective": "Incubate at 30 C.",
                "user_instruction": "Set incubation to 35 C.",
            },
        ]
        app.recorder = SimpleNamespace(events_for_run=lambda _run_id: events)
        self.assertFalse(app.wakeup_goal_is_current("run-1", 1.0))
        self.assertTrue(app.wakeup_goal_is_current("run-1", 2.0))

    def test_temperature_correction_cancels_routine_and_wakeup(self) -> None:
        app = object.__new__(CockpitApp)
        app.recorder = SimpleNamespace(run_id="run-1")
        app.mcp = SimpleNamespace(running=True)
        app._event_wakeups = {
            "wake-old": {
                "subscription_id": "wake-old",
                "run_id": "run-1",
                "event_types": ["melting_curve_capture_finished"],
                "filter": {"operation_id": "op-old"},
            }
        }
        app._agent_queue = [
            {"run_id": "run-1", "event_type": "agent_event_wakeup", "prompt": "old"},
            {"run_id": "run-1", "event_type": "agent_prompt", "prompt": "keep"},
        ]
        app._wakeup_outbox = {"delivery": {"run_id": "run-1", "prompt": "old"}}
        app.persist_event_observers = MagicMock()
        app.goal_status = lambda: {"status": "active", "objective": "Incubate at 30 C."}
        app.record = AsyncMock()
        app._record_event_wakeup_lifecycle = AsyncMock()
        app.guarded_safe_tool = AsyncMock(
            side_effect=[
                {"ok": True, "result": {"running": True, "routine_id": "routine-old", "active_step": {"target_c": 30}}},
                {"ok": True, "result": {"running": False, "cancel_requested": True}},
                {"ok": True, "result": {"running": False}},
            ]
        )

        result = asyncio.run(app.cancel_superseded_thermal_work("pon la incubacion a 35"))

        self.assertTrue(result["cancelled"])
        self.assertEqual(result["previous_routine_id"], "routine-old")
        self.assertEqual([item["event_type"] for item in app._agent_queue], ["agent_prompt"])
        self.assertEqual(app._wakeup_outbox, {})
        self.assertEqual(app._event_wakeups, {})
        app._record_event_wakeup_lifecycle.assert_awaited_once()
        self.assertTrue(any(call.args and call.args[0] == "goal_updated" for call in app.record.await_args_list))

    def test_successful_reset_blocks_destructive_repeat_and_requires_droplet(self) -> None:
        state: dict[str, object] = {}
        self.app.update_agent_continuity_state(
            state,
            "load_system",
            {"system": "boxmini", "reset_matrix": True},
            {"ok": True},
        )

        repeated = self.app.agent_continuity_guard_result(
            state,
            "load_system",
            {"system": "boxmini", "reset_matrix": True},
        )
        premature_plan = self.app.agent_continuity_guard_result(state, "plan_move", {})

        self.assertEqual(repeated["reason"], "agent_state_continuity_guard")
        self.assertEqual(premature_plan["required_next_tool"], "create_droplet")

    def test_created_droplet_allows_planning_but_not_a_later_reset(self) -> None:
        state: dict[str, object] = {}
        self.app.update_agent_continuity_state(
            state,
            "load_system",
            {"system": "boxmini", "reset_matrix": True},
            {"ok": True},
        )
        self.app.update_agent_continuity_state(
            state,
            "create_droplet",
            {"droplet_id": 1},
            {"ok": True},
        )

        self.assertIsNone(self.app.agent_continuity_guard_result(state, "plan_move", {}))
        self.assertIsNotNone(
            self.app.agent_continuity_guard_result(
                state,
                "restart_system",
                {"system": "boxmini", "reset_matrix": True},
            )
        )

    def test_clear_repeat_is_blocked_after_restart_within_same_agent_request(self) -> None:
        state: dict[str, object] = {}
        self.app.update_agent_continuity_state(
            state,
            "clear_droplet_state",
            {"reset_executor": True},
            {"ok": True},
        )
        self.app.update_agent_continuity_state(
            state,
            "restart_system",
            {"system": "boxmini", "reset_matrix": True},
            {"ok": True},
        )

        repeated = self.app.agent_continuity_guard_result(
            state,
            "clear_droplet_state",
            {"reset_executor": True},
        )

        self.assertIsNotNone(repeated)
        self.assertEqual(repeated["reason"], "agent_state_continuity_guard")


class LiveWebSocketDisconnectTests(unittest.IsolatedAsyncioTestCase):
    async def test_stage_move_starts_before_call_event_disk_write_finishes(self) -> None:
        app = object.__new__(CockpitApp)
        call_write_started = asyncio.Event()
        release_call_write = asyncio.Event()
        tool_started = asyncio.Event()
        sent = []
        call_ids = []

        class Socket:
            async def send(self, raw):
                sent.append(json.loads(raw))

        async def record_stage_call(call_event_id, **fields):
            call_ids.append(call_event_id)
            call_write_started.set()
            await release_call_write.wait()
            return {"type": "mcp_tool_call", "t": call_event_id, **fields}

        async def record(event_type, **fields):
            return {"type": event_type, "t": 2.0, **fields}

        async def no_result(*_args, **_kwargs):
            return None

        async def tool_result(*_args, **_kwargs):
            tool_started.set()
            return {"ok": True, "queued_only": True}, {}

        app.record_stage_tool_call = record_stage_call
        app.record = record
        app.ensure_mcp_started_for_tool = no_result
        app.mcp_health_guard_result = no_result
        app.broadcast_stage_motion_start = no_result
        app.broadcast_stage_motion_end = no_result
        app._call_mcp_timed_with_initialization_progress = tool_result
        app.track_mcp_operation = lambda _tool, result, **_kwargs: asyncio.sleep(0, result)
        app.prepare_visual_tool_result_for_model = lambda _tool, _args, result, **_kwargs: (result, None, None)
        app.dashboard_user_tool_timeout_seconds = lambda *_args: 20.0
        app.dashboard_tool_timing = lambda **_kwargs: {}
        app.maybe_start_melting_curve_monitor = lambda *_args, **_kwargs: None
        task = asyncio.create_task(app.handle_message(Socket(), {
            "type": "mcp_tool", "tool": "move_stage", "arguments": {
                "position": {"X": 1}, "wait_for_queue": False, "wait_for_completion": False,
            },
        }))
        await asyncio.wait_for(call_write_started.wait(), 1)
        await asyncio.wait_for(tool_started.wait(), 1)
        self.assertFalse(task.done())
        release_call_write.set()
        await asyncio.wait_for(task, 1)
        self.assertEqual(sent[0]["event"]["call_event_id"], call_ids[0])
        self.assertEqual(sent[0]["type"], "tool_result")

    async def test_stage_move_does_not_build_full_status_after_result(self) -> None:
        app = object.__new__(CockpitApp)
        sent = []

        class Socket:
            async def send(self, raw):
                sent.append(json.loads(raw))

        async def record(event_type, **fields):
            return {"type": event_type, "t": 1.0, **fields}

        async def no_result(*_args, **_kwargs):
            return None

        async def tool_result(*_args, **_kwargs):
            return {"ok": True, "queued_only": True}, {"mcp_total_seconds": 0.01}

        app.record = record
        app.ensure_mcp_started_for_tool = no_result
        app.mcp_health_guard_result = no_result
        app.broadcast_stage_motion_start = no_result
        app.broadcast_stage_motion_end = no_result
        app._call_mcp_timed_with_initialization_progress = tool_result
        app.track_mcp_operation = lambda _tool, result, **_kwargs: asyncio.sleep(0, result)
        app.prepare_visual_tool_result_for_model = lambda _tool, _args, result, **_kwargs: (result, None, None)
        app.dashboard_user_tool_timeout_seconds = lambda *_args: 20.0
        app.dashboard_tool_timing = lambda **_kwargs: {}
        app.maybe_start_melting_curve_monitor = lambda *_args, **_kwargs: None
        app.status = lambda: self.fail("full status ran after stage move")

        await app.handle_message(Socket(), {"type": "mcp_tool", "tool": "move_stage",
                                           "arguments": {"position": {"X": 1},
                                                         "wait_for_queue": False,
                                                         "wait_for_completion": False}})
        self.assertEqual([item["type"] for item in sent], ["tool_result"])

    async def test_stage_socket_dispatches_only_stage_moves(self) -> None:
        class StageSocket:
            def __init__(self):
                self.sent = []
                self.messages = iter([
                    json.dumps({"type": "mcp_tool", "tool": "health_check"}),
                    json.dumps({"type": "mcp_tool", "tool": "move_stage", "arguments": {"position": {"X": 1}}}),
                ])

            async def send(self, raw):
                self.sent.append(json.loads(raw))

            def __aiter__(self):
                return self

            async def __anext__(self):
                try:
                    return next(self.messages)
                except StopIteration:
                    await called.wait()
                    raise StopAsyncIteration

        called = asyncio.Event()
        calls = []
        app = object.__new__(CockpitApp)
        app.stage_clients = set()
        app._client_send_locks = {}

        async def handle_message(_socket, message):
            calls.append(message)
            called.set()

        app.send_current_stage_readback = lambda _socket: asyncio.sleep(0)
        app.handle_message = handle_message
        socket = StageSocket()
        await asyncio.wait_for(app.handle_stage_ws(socket), 1)
        self.assertEqual([message["tool"] for message in calls], ["move_stage"])
        self.assertEqual(socket.sent, [{"type": "stage_capabilities", "move_stage": True}])

    async def test_expected_stale_disconnect_is_not_recorded_as_an_error(self) -> None:
        class StaleSocket:
            def __aiter__(self) -> "StaleSocket":
                return self

            async def __anext__(self) -> object:
                raise RuntimeError(
                    "received 4001 (private use) dashboard live websocket stale; "
                    "then sent 4001 (private use) dashboard live websocket stale"
                )

        recorded: list[tuple[str, dict[str, object]]] = []
        app = object.__new__(CockpitApp)
        app.live_clients = set()
        app._client_send_locks = {}
        app.live = {}

        async def record(event_type: str, **fields: object) -> dict[str, object]:
            recorded.append((event_type, fields))
            return {}

        app.record = record
        socket = StaleSocket()
        await app.handle_live_ws(socket)

        self.assertEqual(recorded, [])
        self.assertNotIn(socket, app.live_clients)


class LiveBroadcastTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_clients_skips_scene_serialization(self) -> None:
        app = object.__new__(CockpitApp)
        with patch("backend.server.json.dumps", side_effect=AssertionError("serialized without clients")):
            await app.broadcast_to_clients(set(), {"type": "live_scene", "scene": {"available": True}})

    async def test_scene_serialization_yields_to_stage_messages(self) -> None:
        app = object.__new__(CockpitApp)
        app._client_send_locks = {}
        sent = []

        async def send_text(client, message, **_kwargs):
            sent.append((client, json.loads(message)))

        app.send_text = send_text
        scene_client = object()
        stage_client = object()
        payload = {"type": "live_scene", "scene": {"available": True, "cells": list(range(50000))}}
        scene_task = asyncio.create_task(app.broadcast_to_clients({scene_client}, payload))
        stage_task = asyncio.create_task(app.broadcast_to_clients(
            {stage_client}, {"type": "stage_readback", "readback": {"position": {"X": 1, "Y": 2, "Z": 3}}}
        ))
        await asyncio.gather(scene_task, stage_task)

        self.assertEqual(sent[0][0], stage_client)
        self.assertEqual(sent[1], (scene_client, payload))


class GoalStatusPublicationTests(unittest.IsolatedAsyncioTestCase):
    async def test_goal_limit_accepts_10000_and_rejects_10001_characters(self) -> None:
        class Socket:
            async def send(self, payload: str) -> None:
                json.loads(payload)

        recorded: list[str] = []
        app = object.__new__(CockpitApp)
        app.recorder = SimpleNamespace(run_id="run-1")
        app.goal_status = lambda: {"objective": "", "status": "none"}
        app.status = lambda: {"goal": goal_status_from_events([])}

        async def record(_event_type: str, **fields: object) -> None:
            recorded.append(str(fields["objective"]))

        async def broadcast(_payload: dict[str, object]) -> None:
            return None

        app.record = record
        app.broadcast_json = broadcast

        self.assertEqual(GOAL_MAX_CHARS, 10000)
        self.assertEqual(app.status()["goal"]["max_chars"], 10000)
        await app.handle_message(
            Socket(), {"type": "goal_set", "run_id": "run-1", "objective": "x" * 10000}
        )
        self.assertEqual(recorded, ["x" * 10000])

        with self.assertRaisesRegex(ValueError, r"10001 > 10000"):
            await app.handle_message(
                Socket(), {"type": "goal_set", "run_id": "run-1", "objective": "x" * 10001}
            )
        self.assertEqual(len(recorded), 1)

    async def test_goal_status_is_published_before_agent_start(self) -> None:
        class Socket:
            async def send(self, payload: str) -> None:
                messages.append(json.loads(payload))

        messages: list[dict[str, object]] = []
        order: list[str] = []
        app = object.__new__(CockpitApp)
        app.recorder = SimpleNamespace(run_id="run-1")
        app.goal_status = lambda: {
            "objective": "move the droplet",
            "status": "active",
        }
        app.status = lambda: {"goal": app.goal_status()}

        async def record(event_type: str, **fields: object) -> dict[str, object]:
            order.append("record")
            return {"type": event_type, **fields}

        async def broadcast(payload: dict[str, object]) -> None:
            order.append("broadcast")
            messages.append(payload)

        async def start_agent(*args: object, **kwargs: object) -> None:
            order.append("start_agent")

        app.record = record
        app.broadcast_json = broadcast
        app.start_agent_task = start_agent
        app.now = "Idle"

        await app.handle_message(
            Socket(),
            {
                "type": "goal_set",
                "run_id": "run-1",
                "objective": "move the droplet",
                "start_agent": True,
            },
        )

        self.assertEqual(order, ["record", "broadcast", "start_agent"])
        self.assertEqual(messages[0]["type"], "status")
        self.assertEqual(messages[0]["status"]["goal"]["status"], "active")

    async def test_setting_temperature_protocol_goal_does_not_probe_or_cancel_capture(self) -> None:
        class Socket:
            async def send(self, payload: str) -> None:
                json.loads(payload)

        app = object.__new__(CockpitApp)
        app.recorder = SimpleNamespace(run_id="run-1")
        app.goal_status = lambda: {"objective": "", "status": "none"}
        app.status = lambda: {"goal": goal_status_from_events([])}
        app.record = AsyncMock()
        app.broadcast_json = AsyncMock()
        app.cancel_superseded_thermal_work = AsyncMock()

        await app.handle_message(
            Socket(),
            {
                "type": "goal_set",
                "run_id": "run-1",
                "objective": "Run a 6-hour incubation at 35 C with image captures.",
            },
        )

        app.cancel_superseded_thermal_work.assert_not_awaited()


class McpToolCatalogRetryTests(unittest.IsolatedAsyncioTestCase):
    def test_large_mcp_stderr_is_rotated_before_restart(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            path = Path(temp_name) / "mcp.stderr.log"
            path.write_bytes(b"x" * 32)
            McpStdioClient._rotate_log(path, max_bytes=16, backups=2)
            self.assertFalse(path.exists())
            self.assertEqual((Path(temp_name) / "mcp.stderr.log.1").read_bytes(), b"x" * 32)

    def test_mcp_lifecycle_is_written_to_jsonl(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            client = McpStdioClient("py", [], errlog_path=str(Path(temp_name) / "mcp.stderr.log"))
            client._record_lifecycle("session_ended", reason="failed", error_type="Example")
            record = json.loads((Path(temp_name) / "mcp.lifecycle.jsonl").read_text().strip())
            self.assertEqual(record["event"], "session_ended")
            self.assertEqual(record["reason"], "failed")
            self.assertEqual(client.lifecycle_status["error_type"], "Example")

    async def test_mcp_calls_are_serialized_to_protect_stdio_and_hardware(self) -> None:
        class FakeSession:
            active = 0
            max_active = 0

            async def call_tool(self, *_args: object, **_kwargs: object) -> dict[str, object]:
                self.active += 1
                self.max_active = max(self.max_active, self.active)
                await asyncio.sleep(0)
                self.active -= 1
                return {"ok": True}

        client = McpStdioClient("py", [])
        session = FakeSession()
        client._session = session
        await asyncio.gather(
            client.call_tool("runtime_status"),
            client.call_tool("visualizer_frame"),
            client.call_tool("executor_status"),
        )
        self.assertEqual(session.max_active, 1)

    async def test_stale_transport_requires_explicit_restart(self) -> None:
        client = McpStdioClient("py", [])
        client._restart_requires_explicit = True

        with self.assertRaisesRegex(RuntimeError, "Automatic restart is blocked"):
            await client.start()

        self.assertTrue(client.restart_requires_explicit)

    async def test_explicit_restart_clears_stale_transport_latch(self) -> None:
        client = McpStdioClient("py", [])
        client._restart_requires_explicit = True

        async def fake_session(ready: asyncio.Future) -> None:
            client._session = object()
            ready.set_result(None)
            await client._stop_requested.wait()
            client._session = None

        with patch.object(client, "_run_session", new=fake_session):
            await client.start(explicit=True)
            self.assertTrue(client.running)
            self.assertFalse(client.restart_requires_explicit)
            await client.stop()

    async def test_start_uses_persistent_stderr_file_instead_of_process_stream(self) -> None:
        captured: dict[str, object] = {}

        @asynccontextmanager
        async def fake_stdio(_params: object, errlog: object):
            captured["errlog_name"] = getattr(errlog, "name", None)
            captured["errlog_closed_during_session"] = getattr(errlog, "closed", None)
            yield object(), object()

        class FakeClientSession:
            def __init__(self, *_args: object, **_kwargs: object) -> None:
                pass

            async def __aenter__(self) -> "FakeClientSession":
                return self

            async def __aexit__(self, *_args: object) -> None:
                return None

            async def initialize(self) -> None:
                return None

        with tempfile.TemporaryDirectory() as temp_name:
            log_path = Path(temp_name) / "mcp.stderr.log"
            client = McpStdioClient("py", [], errlog_path=str(log_path))
            with (
                patch("backend.mcp_client.stdio_client", new=fake_stdio),
                patch("backend.mcp_client.ClientSession", new=FakeClientSession),
                patch(
                    "backend.mcp_client.StdioServerParameters",
                    new=lambda **kwargs: SimpleNamespace(**kwargs),
                ),
            ):
                await client.start()
                self.assertEqual(captured["errlog_name"], str(log_path))
                self.assertFalse(captured["errlog_closed_during_session"])
                await client.stop()

            self.assertTrue(log_path.exists())

    async def test_list_tools_retries_without_restarting_mcp(self) -> None:
        class FakeSession:
            def __init__(self) -> None:
                self.calls = 0

            async def list_tools(self) -> dict[str, object]:
                self.calls += 1
                if self.calls == 1:
                    raise AssertionError()
                return {"tools": []}

        client = McpStdioClient("py", [], errlog_path="runs/mcp.stderr.log")
        session = FakeSession()
        client._session = session

        self.assertEqual(client.errlog_path, "runs/mcp.stderr.log")

        with patch("backend.mcp_client.asyncio.sleep", new=fake_sleep):
            result = await client.list_tools()

        self.assertEqual(result, {"tools": []})
        self.assertEqual(session.calls, 2)

    async def test_list_tools_does_not_replace_closed_stdio_session(self) -> None:
        class ClosedResourceError(Exception):
            pass

        class DeadSession:
            async def list_tools(self) -> dict[str, object]:
                raise ClosedResourceError("send stream is closed")

        client = McpStdioClient("py", [])
        client._session = DeadSession()
        started = []

        async def fake_stop() -> None:
            client._session = None

        async def fake_start() -> None:
            started.append(True)

        with patch.object(client, "stop", new=fake_stop), patch.object(client, "start", new=fake_start):
            with self.assertRaisesRegex(RuntimeError, "No replacement MCP process was started"):
                await client.list_tools()

        self.assertEqual(started, [])
        self.assertEqual(client.stale_transport_count, 1)
        event = client.consume_connection_event()
        self.assertEqual(event["reason"], "closed_resource")
        self.assertFalse(event["replacement_started"])


class AgentExecutionWaitRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_dashboard_planning_message_is_dispatched_in_background(self) -> None:
        received: list[dict[str, object]] = []

        async def run_background(_websocket: object, message: dict[str, object]) -> None:
            received.append(message)

        app = object.__new__(CockpitApp)
        app._dashboard_tasks = set()
        app.run_background_dashboard_message = run_background
        message = {"type": "matrix_plan_waypoint_paths", "droplet_id": 1, "waypoints": [[2, 3]]}

        await app.handle_message(object(), message)
        task = next(iter(app._dashboard_tasks))
        await task

        self.assertEqual(received, [message])

    async def test_background_dashboard_planning_messages_are_serialized(self) -> None:
        entered: list[int] = []
        release_first = asyncio.Event()

        async def handle_message(
            _websocket: object,
            message: dict[str, object],
            *,
            background: bool = False,
        ) -> None:
            self.assertTrue(background)
            entered.append(int(message["droplet_id"]))
            if message["droplet_id"] == 1:
                await release_first.wait()

        app = object.__new__(CockpitApp)
        app._dashboard_planning_lock = asyncio.Lock()
        app.handle_message = handle_message
        first = asyncio.create_task(
            app.run_background_dashboard_message(object(), {"droplet_id": 1})
        )
        await asyncio.sleep(0)
        second = asyncio.create_task(
            app.run_background_dashboard_message(object(), {"droplet_id": 2})
        )
        await asyncio.sleep(0)

        self.assertEqual(entered, [1])
        release_first.set()
        await asyncio.gather(first, second)
        self.assertEqual(entered, [1, 2])

    async def test_dashboard_plan_waits_for_background_job_completion(self) -> None:
        calls: list[tuple[str, dict[str, object]]] = []

        async def safe_tool(
            tool: str,
            arguments: dict[str, object] | None = None,
            timeout_seconds: float | None = None,
        ) -> dict[str, object]:
            calls.append((tool, arguments or {}))
            if tool == "plan_move":
                return {
                    "ok": True,
                    "result": {
                        "structuredContent": {
                            "ok": True,
                            "running": True,
                            "completed": False,
                            "recommended_wait_seconds": 0.05,
                        }
                    },
                }
            return {
                "ok": True,
                "result": {
                    "structuredContent": {
                        "ok": True,
                        "running": False,
                        "completed": True,
                    }
                },
            }

        app = object.__new__(CockpitApp)
        app.safe_tool = safe_tool

        with patch("backend.server.asyncio.sleep", new=fake_sleep):
            result = await app.plan_dashboard_move("sipp")

        self.assertEqual(calls, [
            (
                "plan_move",
                {
                    "mode": "sipp",
                    "remove_duplicate_frames": False,
                    "planning_timeout": 120.0,
                    "background": True,
                },
            ),
            ("planning_job_status", {}),
        ])
        self.assertTrue(result["result"]["structuredContent"]["completed"])

    async def test_dashboard_plan_rejects_terminal_incomplete_job(self) -> None:
        responses = [
            {"ok": True, "running": True, "completed": False, "recommended_wait_seconds": 0.05},
            {"ok": True, "running": False, "completed": False},
        ]

        async def safe_tool(
            _tool: str,
            _arguments: dict[str, object] | None = None,
            timeout_seconds: float | None = None,
        ) -> dict[str, object]:
            return {"ok": True, "result": {"structuredContent": responses.pop(0)}}

        app = object.__new__(CockpitApp)
        app.safe_tool = safe_tool

        with patch("backend.server.asyncio.sleep", new=fake_sleep):
            result = await app.plan_dashboard_move("sipp")

        self.assertFalse(result["ok"])
        self.assertTrue(result["isError"])
        self.assertIn("before completion", result["error"])

    async def test_dashboard_plan_rejects_completed_job_with_error(self) -> None:
        async def safe_tool(
            _tool: str,
            _arguments: dict[str, object] | None = None,
            timeout_seconds: float | None = None,
        ) -> dict[str, object]:
            return {
                "ok": True,
                "result": {
                    "structuredContent": {
                        "ok": True,
                        "running": False,
                        "completed": True,
                        "error": "planner failed",
                    }
                },
            }

        app = object.__new__(CockpitApp)
        app.safe_tool = safe_tool

        result = await app.plan_dashboard_move("sipp")

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "planner failed")

    async def test_resume_plan_is_not_rewritten_to_breakpoint_execution(self) -> None:
        class FakeMcp:
            def __init__(self) -> None:
                self.calls: list[tuple[str, dict[str, object]]] = []

            async def call_tool(self, tool: str, arguments: dict[str, object], **_kwargs: object) -> dict[str, object]:
                self.calls.append((tool, arguments))
                return {"structuredContent": {"ok": True, "resumed": True}}

        app = object.__new__(CockpitApp)
        app.mcp = FakeMcp()
        app.ensure_mcp_started_for_tool = fake_no_restart

        result = await app.call_agent_mcp_tool(
            "resume_plan",
            {
                "execution_view_mode": "whole_chip_camera",
                "verify_positions": False,
                "frame_delay": 1.0,
                "restart_from_beginning": True,
            },
        )
        payload = result["structuredContent"]

        self.assertEqual(app.mcp.calls, [
            (
                "resume_plan",
                {
                    "execution_view_mode": "whole_chip_camera",
                    "verify_positions": False,
                    "frame_delay": 1.0,
                    "restart_from_beginning": True,
                },
            )
        ])
        self.assertEqual(payload["resumed"], True)
        self.assertNotIn("dashboard_routed_from_tool", payload)

    async def test_executor_status_routes_to_timed_wait_when_background_wait_running(self) -> None:
        class FakeMcp:
            def __init__(self) -> None:
                self.running = False
                self.calls: list[tuple[str, dict[str, object]]] = []

            async def call_tool(self, tool: str, arguments: dict[str, object], **_kwargs: object) -> dict[str, object]:
                self.calls.append((tool, arguments))
                if len(self.calls) == 1:
                    return {"structuredContent": {"running": True, "recommended_wait_seconds": 12.0}}
                if len(self.calls) == 2:
                    return {"structuredContent": {"running": True, "recommended_wait_seconds": 12.0}}
                return {"structuredContent": {"running": False, "completed": True, "ok": True}}

        app = object.__new__(CockpitApp)
        app.mcp = FakeMcp()
        app.ensure_mcp_started_for_tool = fake_no_restart

        with patch("backend.server.asyncio.sleep", new=fake_sleep):
            result = await app.call_agent_mcp_tool("executor_status", {})
        payload = result["structuredContent"]

        self.assertEqual(app.mcp.calls, [
            ("execution_wait_status", {"wait_seconds": 0.0}),
            ("execution_wait_status", {"wait_seconds": 0.0}),
            ("execution_wait_status", {"wait_seconds": 0.0}),
        ])
        self.assertEqual(payload["dashboard_routed_from_tool"], "executor_status")
        self.assertEqual(payload["dashboard_actual_tool"], "execution_wait_status")
        self.assertEqual(payload["status_wait"]["requested_seconds"], 12.0)
        self.assertEqual(payload["status_wait"]["effective_seconds"], 12.0)
        self.assertEqual(payload["status_wait"]["return_reason"], "wait_completed")

    async def test_executor_status_routed_wait_uses_execution_wait_health_guard(self) -> None:
        class FakeMcp:
            def __init__(self) -> None:
                self.running = True
                self.calls: list[tuple[str, dict[str, object]]] = []

            async def call_tool(self, tool: str, arguments: dict[str, object], **_kwargs: object) -> dict[str, object]:
                self.calls.append((tool, arguments))
                return {"structuredContent": {"running": True}}

        app = object.__new__(CockpitApp)
        app.mcp = FakeMcp()
        app.ensure_mcp_started_for_tool = fake_no_restart
        app.safe_tool = fake_unhealthy_tool

        result = await app.call_agent_mcp_tool("executor_status", {})

        self.assertEqual(app.mcp.calls, [])
        self.assertEqual(result["reason"], "mcp_runtime_health_failed")
        self.assertEqual(result["tool_not_run"], "execution_wait_status")
        self.assertEqual(result["dashboard_routed_from_tool"], "executor_status")
        self.assertEqual(result["dashboard_actual_tool"], "execution_wait_status")

    async def test_motion_health_guard_requests_lightweight_status(self) -> None:
        app = object.__new__(CockpitApp)
        app.mcp = SimpleNamespace(running=True)
        calls = []

        async def healthy_tool(tool, arguments=None, **kwargs):
            calls.append((tool, arguments, kwargs))
            return {"ok": True}

        app.safe_tool = healthy_tool
        result = await app.mcp_health_guard_result("move_stage", via="dashboard_user")

        self.assertIsNone(result)
        self.assertEqual(calls[0][0:2], ("health_check", {"detail": "guard"}))

    async def test_recent_idle_live_snapshot_skips_health_rpc_for_motion(self) -> None:
        app = object.__new__(CockpitApp)
        app.mcp = SimpleNamespace(running=True)
        app.live = {
            "updated_at": "2099-01-01T00:00:00+00:00",
            "runtime": {"system": {"loaded": True, "queue_summary": {"pending_commands": 0}}},
        }

        async def unexpected_health(*_args: object, **_kwargs: object):
            raise AssertionError("health RPC should be skipped")

        app.safe_tool = unexpected_health
        result = await app.mcp_health_guard_result("move_stage", via="dashboard_user")

        self.assertIsNone(result)

    async def test_live_critical_worker_skips_health_rpc_with_lower_priority_work(self) -> None:
        app = object.__new__(CockpitApp)
        app.mcp = SimpleNamespace(running=True)
        app.live = {
            "updated_at": "2099-01-01T00:00:00+00:00",
            "runtime": {"system": {"loaded": True, "queue_summary": {
                "pending_commands": 3,
                "queues": {
                    "CRITICAL": {"pending_commands": 0, "worker_alive": True},
                    "LOW": {"pending_commands": 3, "worker_alive": True},
                },
            }}},
        }

        async def unexpected_health(*_args: object, **_kwargs: object):
            raise AssertionError("lower-priority work must not delay a stage command")

        app.safe_tool = unexpected_health
        self.assertIsNone(await app.mcp_health_guard_result("move_stage", via="dashboard_user"))

    async def test_stopped_critical_worker_still_requires_health_rpc(self) -> None:
        app = object.__new__(CockpitApp)
        app.mcp = SimpleNamespace(running=True)
        app.live = {
            "updated_at": "2099-01-01T00:00:00+00:00",
            "runtime": {"system": {"loaded": True, "queue_summary": {
                "pending_commands": 0,
                "queues": {"CRITICAL": {"pending_commands": 0, "worker_alive": False}},
            }}},
        }
        calls = []

        async def healthy_tool(tool, arguments=None, **kwargs):
            calls.append((tool, arguments))
            return {"ok": True}

        app.safe_tool = healthy_tool
        self.assertIsNone(await app.mcp_health_guard_result("move_stage", via="dashboard_user"))
        self.assertEqual(calls[0], ("health_check", {"detail": "guard"}))

    async def test_planning_job_status_waits_when_background_planning_running(self) -> None:
        class FakeMcp:
            def __init__(self) -> None:
                self.calls: list[tuple[str, dict[str, object]]] = []

            async def call_tool(self, tool: str, arguments: dict[str, object], **_kwargs: object) -> dict[str, object]:
                self.calls.append((tool, arguments))
                if len(self.calls) == 1:
                    return {"structuredContent": {"running": True, "recommended_wait_seconds": 9.0}}
                return {"structuredContent": {"running": False, "completed": True, "ok": True}}

        app = object.__new__(CockpitApp)
        app.mcp = FakeMcp()
        app.ensure_mcp_started_for_tool = fake_no_restart

        with patch("backend.server.asyncio.sleep", new=fake_sleep):
            result = await app.call_agent_mcp_tool("planning_job_status", {})
        payload = result["structuredContent"]

        self.assertEqual(app.mcp.calls, [
            ("planning_job_status", {}),
            ("planning_job_status", {}),
        ])
        self.assertEqual(payload["status_wait"]["requested_seconds"], 9.0)
        self.assertEqual(payload["status_wait"]["effective_seconds"], 9.0)
        self.assertEqual(payload["status_wait"]["return_reason"], "planning_completed")


async def fake_no_restart(*_args: object, **_kwargs: object) -> bool:
    return False


async def fake_sleep(_seconds: float) -> None:
    return None


async def fake_unhealthy_tool(*_args: object, **_kwargs: object) -> dict[str, object]:
    return {"ok": False, "error": "queue workers stopped"}


class HealthGuardTests(unittest.TestCase):
    def test_melting_curve_capture_requires_health(self) -> None:
        self.assertTrue(CockpitApp.mcp_tool_requires_health("start_melting_curve_capture", {}))

    def test_droplet_image_capture_requires_health(self) -> None:
        self.assertTrue(CockpitApp.mcp_tool_requires_health("capture_droplet_images", {}))


class ProxyStartupTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_websocket_startup_failure_closes_started_servers(self) -> None:
        try:
            from backend import mcp_proxy
        except ModuleNotFoundError as exc:
            if exc.name == "mcp":
                self.skipTest("mcp package is not installed")
            raise

        config = SimpleNamespace(host="127.0.0.1", port=8787)

        class FakeMcp:
            def __init__(self) -> None:
                self.stopped = False

            async def stop(self) -> None:
                self.stopped = True

        class FakeApp:
            def __init__(self) -> None:
                self.recorder = SimpleNamespace(runs_dir=Path("."))
                self.researcher = SimpleNamespace(start=lambda app: None, task=None)
                self.mcp = FakeMcp()
                self.live_polling_stopped = False

            async def record(self, *args: object, **kwargs: object) -> dict[str, object]:
                return {}

            async def stop_live_polling(self) -> None:
                self.live_polling_stopped = True

            async def handle_ws(self, *args: object, **kwargs: object) -> None:
                return None

            async def handle_live_ws(self, *args: object, **kwargs: object) -> None:
                return None

        class FakeHttpServer:
            def __init__(self) -> None:
                self.shutdown_called = False
                self.server_close_called = False

            def shutdown(self) -> None:
                self.shutdown_called = True

            def server_close(self) -> None:
                self.server_close_called = True

        class FakeWebSocketServer:
            def __init__(self) -> None:
                self.close_called = False
                self.wait_closed_called = False

            def close(self) -> None:
                self.close_called = True

            async def wait_closed(self) -> None:
                self.wait_closed_called = True

        class FakeServer:
            def __init__(self, *args: object, **kwargs: object) -> None:
                pass

            def list_tools(self) -> object:
                def decorator(func: object) -> object:
                    return func

                return decorator

            def call_tool(self, *args: object, **kwargs: object) -> object:
                def decorator(func: object) -> object:
                    return func

                return decorator

        fake_app = FakeApp()
        fake_httpd = FakeHttpServer()
        main_ws_server = FakeWebSocketServer()

        async def fake_serve(handler: object, host: str, port: int, max_size: object = None) -> FakeWebSocketServer:
            if port == config.port + 2:
                raise RuntimeError("live bind failed")
            return main_ws_server

        with (
            patch.object(mcp_proxy, "load_config", return_value=config),
            patch.object(mcp_proxy, "CockpitApp", return_value=fake_app),
            patch.object(mcp_proxy, "Server", FakeServer),
            patch.object(mcp_proxy, "start_http_server", return_value=fake_httpd),
            patch.object(mcp_proxy.websockets, "serve", new=fake_serve),
        ):
            with self.assertRaisesRegex(RuntimeError, "live bind failed"):
                await mcp_proxy.run_proxy(None)

        self.assertTrue(main_ws_server.close_called)
        self.assertTrue(main_ws_server.wait_closed_called)
        self.assertTrue(fake_httpd.shutdown_called)
        self.assertTrue(fake_httpd.server_close_called)
        self.assertTrue(fake_app.live_polling_stopped)
        self.assertTrue(fake_app.mcp.stopped)


class MainWebSocketHeartbeatTests(unittest.IsolatedAsyncioTestCase):
    async def test_status_heartbeat_is_not_blocked_by_slow_ui_command(self) -> None:
        slow_command_started = asyncio.Event()
        release_slow_command = asyncio.Event()
        sent_payloads: list[dict[str, object]] = []

        class FakeWebSocket:
            async def send(self, raw: str) -> None:
                sent_payloads.append(json.loads(raw))

            async def __aiter__(self):
                yield json.dumps({"type": "slow_ui_command"})
                await slow_command_started.wait()
                yield json.dumps({"type": "get_status"})

        app = object.__new__(CockpitApp)
        app.clients = set()
        app.live = None
        app._client_send_locks = {}
        app._selected_recorder = SimpleNamespace(run_id="test")
        app.status = lambda: {"ok": True}
        app.run_loaded_payload = lambda: {"type": "run_loaded"}

        async def fake_safe_send(_websocket: object, payload: dict[str, object]) -> None:
            sent_payloads.append(payload)

        async def fake_handle_message(_websocket: object, message: dict[str, object]) -> None:
            self.assertEqual(message["type"], "slow_ui_command")
            slow_command_started.set()
            await release_slow_command.wait()

        app.safe_send = fake_safe_send
        app.handle_message = fake_handle_message

        await app.handle_ws(FakeWebSocket())

        status_payloads = [
            payload
            for payload in sent_payloads
            if payload == {"type": "status", "status": {"ok": True}}
        ]
        self.assertEqual(len(status_payloads), 1)
        self.assertTrue(any(payload.get("status", {}).get("loading_dashboard_history") for payload in sent_payloads))


class GuideContextGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = object.__new__(CockpitApp)

    def test_temperature_operation_requires_temperature_guide(self) -> None:
        result = self.app.guide_context_guard_result(
            "temperature_hold",
            {"target_celsius": 42.0},
            {"paths": ["agent-guide/08-reservoir-extraction.md"]},
        )

        self.assertIsNotNone(result)
        self.assertEqual(result["missing_guide_paths"], ["agent-guide/11-temperature.md"])
        self.assertTrue(result["isError"])

    def test_melting_capture_needs_imaging_and_temperature_guides(self) -> None:
        blocked = self.app.guide_context_guard_result(
            "start_melting_curve_capture",
            {},
            {"paths": ["agent-guide/11-temperature.md"]},
        )
        allowed = self.app.guide_context_guard_result(
            "start_melting_curve_capture",
            {},
            {
                "paths": [
                    "agent-guide/10-imaging-light-vision.md",
                    "agent-guide/11-temperature.md",
                ]
            },
        )

        self.assertEqual(blocked["missing_guide_paths"], ["agent-guide/10-imaging-light-vision.md"])
        self.assertIsNone(allowed)


class RequiredGuideContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_melting_capture_loads_required_guides_before_execution(self) -> None:
        app = object.__new__(CockpitApp)
        recorded: list[tuple[str, dict[str, object]]] = []
        calls: list[tuple[str, dict[str, object]]] = []

        async def fake_call(tool: str, arguments: dict[str, object]) -> dict[str, object]:
            calls.append((tool, arguments))
            return {
                "ok": True,
                "selected_paths": [
                    "agent-guide/10-imaging-light-vision.md",
                    "agent-guide/11-temperature.md",
                    "agent-guide/06-planning-execution-rhythm.md",
                ],
                "reason": "Required guide context for start_melting_curve_capture.",
                "revision": 4,
            }

        async def fake_record(event_type: str, **fields: object) -> dict[str, object]:
            recorded.append((event_type, fields))
            return {}

        app.call_agent_mcp_tool = fake_call
        app.load_turn_guide_expansions = lambda paths: (
            "guide text",
            {"files": [{"path": path} for path in paths]},
        )
        app.record = fake_record
        state = {
            "paths": ["agent-guide/06-planning-execution-rhythm.md"],
            "reason": "Previous planning context.",
            "revision": 3,
        }

        result = await app.ensure_required_guide_context(
            state,
            "start_melting_curve_capture",
            {"start_c": 25, "end_c": 55},
            trigger_round=7,
        )

        self.assertIsNone(result)
        self.assertEqual(calls[0][0], "select_guide_context")
        self.assertEqual(
            calls[0][1]["paths"],
            ["agent-guide/10-imaging-light-vision.md", "agent-guide/11-temperature.md",
             "agent-guide/06-planning-execution-rhythm.md"],
        )
        self.assertEqual(state["paths"], calls[0][1]["paths"])
        self.assertEqual(recorded[0][0], "guide_context_changed")
        self.assertEqual(recorded[0][1]["source"], "tool_requirement")
        self.assertTrue(recorded[0][1]["internal"])

    async def test_required_guides_fail_closed_when_one_does_not_fit(self) -> None:
        app = object.__new__(CockpitApp)

        async def fake_call(_tool: str, _arguments: dict[str, object]) -> dict[str, object]:
            return {
                "ok": True,
                "selected_paths": [
                    "agent-guide/10-imaging-light-vision.md",
                    "agent-guide/11-temperature.md",
                ],
                "revision": 1,
            }

        async def fake_record(_event_type: str, **_fields: object) -> dict[str, object]:
            return {}

        app.call_agent_mcp_tool = fake_call
        app.load_turn_guide_expansions = lambda _paths: (
            "guide text",
            {
                "files": [
                    {"path": "agent-guide/10-imaging-light-vision.md"},
                    {
                        "path": "agent-guide/11-temperature.md",
                        "omitted": True,
                        "reason": "guide_priority_budget_exhausted",
                    },
                ]
            },
        )
        app.record = fake_record
        state = {"paths": [], "reason": "", "revision": 0}

        result = await app.ensure_required_guide_context(
            state,
            "start_melting_curve_capture",
            {},
            trigger_round=2,
        )

        self.assertIsNotNone(result)
        self.assertTrue(result["isError"])
        self.assertEqual(result["missing_guide_paths"], ["agent-guide/11-temperature.md"])
        self.assertEqual(state["paths"], [])

    def test_melting_capture_arguments_are_not_rewritten_by_dashboard(self) -> None:
        app = object.__new__(CockpitApp)
        app.goal_status = lambda: {
            "objective": "Run a melting curve with Brightfield and FAM images at every step.",
        }

        arguments, overrides = app.agent_tool_arguments(
            "start_melting_curve_capture",
            {"start_c": 25, "end_c": 55, "capture_mode": "whole_chip_camera"},
        )

        self.assertEqual(arguments["capture_mode"], "whole_chip_camera")
        self.assertNotIn("channels", arguments)
        self.assertNotIn("capture_source", arguments)
        self.assertEqual(overrides, {})

    def test_persisted_droplet_capture_uses_direct_microscope_source(self) -> None:
        app = object.__new__(CockpitApp)

        arguments, overrides = app.agent_tool_arguments(
            "capture_droplet_images",
            {"droplet_ids": [1], "channels": ["FAM"], "capture_source": "streamer"},
        )

        self.assertEqual(arguments["capture_source"], "pause_streamer")
        self.assertIn("capture_source", overrides)

    def test_agent_streamer_frame_uses_managed_compact_image_transport(self) -> None:
        app = object.__new__(CockpitApp)

        arguments, overrides = app.agent_tool_arguments(
            "visualizer_frame",
            {
                "visualizer": "streamer",
                "image_format": "png",
                "include_base64": True,
                "output_path": "inspection/frame.png",
            },
        )

        self.assertFalse(arguments["include_base64"])
        self.assertEqual(arguments["image_format"], "jpg")
        self.assertEqual(arguments["image_quality"], 82)
        self.assertEqual(arguments["max_width"], 1280)
        self.assertEqual(arguments["max_height"], 1280)
        self.assertEqual(arguments["output_path"], "inspection/frame.jpg")
        self.assertIn("include_base64", overrides)

    def test_visualizer_capture_path_becomes_one_shot_model_image(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            root = Path(temp_name)
            captures = root / "captures"
            captures.mkdir()
            source = captures / "frame.jpg"
            source.write_bytes(b"jpeg-bytes")
            app = object.__new__(CockpitApp)
            app.recorder = RunRecorder(root / "runs")
            app.config = SimpleNamespace(captures_dir=str(captures))
            result = {
                "content": [{"type": "text", "text": json.dumps({
                    "ok": True,
                    "frame_available": True,
                    "visualizer": "streamer",
                    "frame_source": "snapshot",
                    "format": "jpg",
                    "mime_type": "image/jpeg",
                    "shape": [100, 120, 3],
                    "path": str(source),
                })}],
            }

            event_result, model_result, attachments = app.prepare_visual_tool_result_for_model(
                "visualizer_frame", {}, result
            )

            self.assertNotIn("base64", json.dumps(event_result))
            self.assertEqual(len(attachments), 1)
            self.assertEqual(attachments[0]["bytes"], len(b"jpeg-bytes"))
            self.assertIn(MODEL_ATTACHMENTS_KEY, model_result)
            self.assertTrue((app.recorder.run_dir / attachments[0]["artifact"]["path"]).is_file())

    def test_unavailable_visualizer_frame_is_not_treated_as_attachment_failure(self) -> None:
        app = object.__new__(CockpitApp)
        result = {
            "ok": False,
            "frame_available": False,
            "reason": "No current streamer frame.",
        }

        event_result, model_result, attachments = app.prepare_visual_tool_result_for_model(
            "visualizer_frame", {}, result
        )

        self.assertIs(event_result, result)
        self.assertIs(model_result, result)
        self.assertEqual(attachments, [])

    def test_melting_goal_rejects_temperature_only_substitute(self) -> None:
        app = object.__new__(CockpitApp)
        app.goal_status = lambda: {
            "objective": "Run a melting curve with Brightfield and FAM images at every step.",
        }

        result = app.melting_capture_workflow_guard_result(
            "temperature_hold",
            {"target_c": 25, "hold_seconds": 120},
        )

        self.assertIsNotNone(result)
        self.assertEqual(result["required_tool"], "start_melting_curve_capture")
        self.assertTrue(result["isError"])


class DashboardGoalCompletionTests(unittest.IsolatedAsyncioTestCase):
    async def test_fresh_execution_contract_rejects_inherited_completed_frames(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            recorder = RunRecorder(Path(directory), metadata={"completion_requirements": {"execution_in_current_run": True}})
            recorder.append("mcp_tool_result", tool="execution_status_summary", ok=True,
                            result={"executor": {"frames_executed": 117, "total_frames": 117, "is_executing": False}})
            app = object.__new__(CockpitApp)
            app.recorder = recorder
            app.goal_status = lambda: {"status": "active", "objective": "Repeat the dry playback."}
            result = await app.complete_goal_from_agent({"summary": "All 117 inherited frames executed."})
            self.assertFalse(result["ok"])
            self.assertIn("fresh execution", result["error"])
            self.assertFalse(any(e["type"] == "goal_completed" for e in recorder.events_for_run(recorder.run_id)))

            recorder.append("mcp_tool_result", tool="execute_segment_to_breakpoint", ok=True,
                            result={"ok": True, "action": "start_plan", "execution_status": {"is_executing": True}})
            recorder.append("execution_wait_finished", state={"ok": True, "completed": True,
                            "executor_status": {"frames_executed": 117}})
            app.record = AsyncMock()
            app.broadcast_json = AsyncMock()
            app.status = lambda: {}
            completed = await app.complete_goal_from_agent({"summary": "New playback completed."})
            self.assertTrue(completed["ok"])
            app.record.assert_awaited_once()

    async def test_dashboard_records_agent_completion_without_objective_heuristics(self) -> None:
        app = object.__new__(CockpitApp)
        recorded: list[tuple[str, dict[str, object]]] = []

        async def fake_record(event_type: str, **fields: object) -> dict[str, object]:
            recorded.append((event_type, fields))
            return {}

        async def fake_broadcast(_message: dict[str, object]) -> None:
            return None

        app.goal_status = lambda: {
            "status": "active",
            "objective": "Run a melting curve with images at every temperature step.",
        }
        app.record = fake_record
        app.status = lambda: {"ok": True}
        app.broadcast_json = fake_broadcast

        result = await app.complete_goal_from_agent(
            {"summary": "Melting completed.", "evidence": "All checkpoints documented."}
        )

        self.assertEqual(result["status"], "complete")
        self.assertTrue(result["ok"])
        self.assertEqual(recorded[0][0], "goal_completed")


class AgentRunIsolationTests(unittest.IsolatedAsyncioTestCase):
    async def test_queued_wakeup_is_recorded_in_its_source_run(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runs_dir = Path(directory)
            old_run = RunRecorder(runs_dir)
            new_run = RunRecorder(runs_dir)
            app = object.__new__(CockpitApp)
            app.recorder = new_run
            app._agent_task = asyncio.current_task()
            app._agent_queue = []
            app._event_wakeups = {}
            recorded: list[tuple[str, str]] = []

            async def record_for_run(run_id: str, event_type: str, **fields: object) -> dict[str, object]:
                recorded.append((run_id, event_type))
                return old_run.append(event_type, **fields)

            app.record_for_run = record_for_run
            app.broadcast_json = AsyncMock()
            app.status = lambda: {"run_id": new_run.run_id}
            await app.queue_agent_prompt(
                None,
                "continue old run",
                requested_run_id=old_run.run_id,
                event_type="agent_event_wakeup",
            )

            self.assertEqual(recorded, [(old_run.run_id, "agent_queued")])
            self.assertEqual(new_run.events_for_run(new_run.run_id), [])

    async def test_status_does_not_show_agent_from_another_selected_run(self) -> None:
        app = object.__new__(CockpitApp)
        selected = SimpleNamespace(run_id="selected", list_runs=lambda: [], events_for_run=lambda _run_id: [])
        app._selected_recorder = selected
        app._agent_task = asyncio.current_task()
        app._agent_run_id = "old-run"
        app._agent_queue = [{"run_id": "old-run"}]
        app.mcp = SimpleNamespace(connection_generation=0, stale_transport_count=0, restart_requires_explicit=False, lifecycle_status=None, running=False, command_line=lambda: "")
        app.now = "Thinking"
        app.config = SimpleNamespace(speech=MagicMock(enabled=False))
        app.ai = SimpleNamespace(status=lambda: {})
        app.calibration = None
        app.live = {}
        app.streamer_frame_options = {}
        app.context_capture_enabled = True
        app.dashboard_timeline_control = lambda: None
        app.active_event_wakeup_summaries = lambda run_id=None: []
        app.goal_status = lambda run_id=None, recorder=None: {"status": "idle"}
        app.audio_model_state = lambda: {}
        self.assertFalse(app.status()["agent_busy"])
        self.assertEqual(app.status()["agent_queue_length"], 0)

    async def test_goal_submission_without_run_id_is_rejected_as_stale_client(self) -> None:
        app = object.__new__(CockpitApp)
        app.recorder = SimpleNamespace(run_id="new-run")

        with self.assertRaisesRegex(RuntimeError, "Reload the page"):
            await app.handle_message(
                None,
                {"type": "goal_set", "objective": "stale browser objective"},
            )

    async def test_selected_run_change_cannot_move_agent_events_or_goal_completion(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runs_dir = Path(directory)
            run_a = RunRecorder(runs_dir)
            run_a.append("goal_set", objective="Finish run A")
            run_b = RunRecorder(runs_dir)

            app = object.__new__(CockpitApp)
            app._run_recorder_context = contextvars.ContextVar("test_agent_recorder", default=None)
            app.recorder = run_b
            app._agent_task = asyncio.current_task()
            app._agent_run_id = run_a.run_id
            app._event_wakeups = {}
            app.now = "Thinking"
            broadcast_events: list[dict[str, object]] = []

            async def broadcast_event(event: dict[str, object]) -> None:
                broadcast_events.append(event)

            async def no_dispatch(_event: dict[str, object]) -> None:
                return None

            async def no_broadcast(_payload: dict[str, object]) -> None:
                return None

            app.broadcast_event = broadcast_event
            app._dispatch_event_wakeups = no_dispatch
            app.broadcast_json = no_broadcast
            app.status = lambda: {"run_id": app._selected_recorder.run_id}

            token = app._run_recorder_context.set(run_a)
            try:
                await app.record("agent_thinking", text="Still working on A")
                result = await app.complete_goal_from_agent(
                    {"summary": "Run A complete", "evidence": "Verified in A"}
                )
            finally:
                app._run_recorder_context.reset(token)

            events_a = run_a.events_for_run(run_a.run_id)
            events_b = run_b.events_for_run(run_b.run_id)
            self.assertTrue(result["ok"])
            self.assertIn("agent_thinking", [event["type"] for event in events_a])
            self.assertIn("goal_completed", [event["type"] for event in events_a])
            self.assertEqual(events_b, [])
            self.assertEqual(broadcast_events, [])

    async def test_stale_goal_submission_is_rejected_instead_of_crossing_runs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runs_dir = Path(directory)
            old_run = RunRecorder(runs_dir)
            new_run = RunRecorder(runs_dir)
            app = object.__new__(CockpitApp)
            app._run_recorder_context = contextvars.ContextVar("test_selected_recorder", default=None)
            app.recorder = new_run

            with self.assertRaisesRegex(RuntimeError, "no longer selected"):
                await app.handle_message(
                    None,
                    {
                        "type": "goal_set",
                        "run_id": old_run.run_id,
                        "objective": "This belongs to the old run",
                    },
                )

            self.assertEqual(new_run.events_for_run(new_run.run_id), [])


class GuideContextBudgetTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.app = object.__new__(CockpitApp)

    def test_omitted_shards_are_not_reported_as_effective_context(self) -> None:
        metadata = {
            "files": [
                {"path": "agent-guide/06-planning-execution-rhythm.md"},
                {
                    "path": "agent-guide/11-temperature.md",
                    "omitted": True,
                    "reason": "guide_expansion_char_limit",
                },
            ]
        }

        self.assertEqual(
            CockpitApp.effective_guide_paths(metadata),
            ["agent-guide/06-planning-execution-rhythm.md"],
        )

    def test_empty_replacement_keeps_previous_context(self) -> None:
        metadata = {
            "files": [
                {
                    "path": "agent-guide/11-temperature.md",
                    "omitted": True,
                    "reason": "guide_priority_budget_exhausted",
                },
            ]
        }

        self.assertEqual(
            CockpitApp.effective_guide_paths_or_previous(
                metadata,
                ["agent-guide/08-reservoir-extraction.md"],
            ),
            ["agent-guide/08-reservoir-extraction.md"],
        )

    def test_partial_replacement_keeps_only_loaded_prefix(self) -> None:
        metadata = {
            "files": [
                {"path": "agent-guide/08-reservoir-extraction.md"},
                {
                    "path": "agent-guide/06-planning-execution-rhythm.md",
                    "omitted": True,
                    "reason": "guide_priority_budget_exhausted",
                },
            ]
        }

        self.assertEqual(
            CockpitApp.effective_guide_paths_or_previous(
                metadata,
                ["agent-guide/10-imaging-light-vision.md"],
            ),
            ["agent-guide/08-reservoir-extraction.md"],
        )

    def test_guide_loading_status_warns_about_omitted_and_missing_paths(self) -> None:
        status = CockpitApp.guide_loading_status_context(
            {
                "files": [
                    {"path": "agent-guide/08-reservoir-extraction.md"},
                    {
                        "path": "agent-guide/06-planning-execution-rhythm.md",
                        "omitted": True,
                    },
                ],
                "missing": ["agent-guide/14-routing-collisions-recovery.md"],
            }
        )

        self.assertIn("WARNING: not every requested detailed guide was loaded", status)
        self.assertIn("agent-guide/06-planning-execution-rhythm.md", status)
        self.assertIn("agent-guide/14-routing-collisions-recovery.md", status)
        self.assertIn("do not assume omitted rules are available", status)

    def test_agent_tool_catalog_hides_internal_guide_selector(self) -> None:
        tools = filter_agent_tools(
            [
                {"name": "select_guide_context", "description": "Select detailed guides."},
                {"name": "plan_move", "description": "Plan movement."},
            ]
        )

        self.assertEqual([tool["name"] for tool in tools], ["plan_move"])

    def test_ranked_guides_load_as_an_ordered_prefix_within_budget(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shard_dir = root / "agent-guide"
            shard_dir.mkdir()
            paths = ["agent-guide/a.md", "agent-guide/b.md", "agent-guide/c.md"]
            for path in paths:
                (root / path).write_text("x" * 70, encoding="utf-8")
            self.app.pinned_context_roots = lambda: [("default", root)]

            with patch("backend.server.GUIDE_EXPANSION_CHAR_LIMIT", 350):
                _context, metadata = self.app.load_turn_guide_expansions(paths)

        self.assertEqual(self.app.effective_guide_paths(metadata), paths[:2])
        self.assertEqual(
            [item["path"] for item in metadata["files"] if item.get("omitted")],
            paths[2:],
        )


class AgentGuideDeclarationTests(unittest.IsolatedAsyncioTestCase):
    def test_parses_exact_ranked_next_guides_line(self) -> None:
        allowed = ["agent-guide/a.md", "agent-guide/b.md"]

        result = parse_next_guide_declaration(
            'Reasoning summary.\nNEXT_GUIDES: ["agent-guide/b.md", "agent-guide/a.md"]',
            allowed,
        )

        self.assertEqual(result["status"], "valid")
        self.assertEqual(result["paths"], ["agent-guide/b.md", "agent-guide/a.md"])

    def test_parses_multiline_and_fenced_next_guides_without_exposing_metadata(self) -> None:
        text = (
            "Work completed.\n```json\n"
            'NEXT_GUIDES: ["agent-guide/b.md",\n "agent-guide/a.md"]\n'
            "```\nContinue with the plan."
        )
        result = parse_next_guide_declaration(
            text,
            ["agent-guide/a.md", "agent-guide/b.md"],
        )
        self.assertEqual(result["status"], "valid")
        self.assertEqual(result["paths"], ["agent-guide/b.md", "agent-guide/a.md"])

    def test_parses_inline_suffix_and_strips_only_metadata(self) -> None:
        text = 'Completed the step. NEXT_GUIDES: ["agent-guide/a.md"]'
        result = parse_next_guide_declaration(text, ["agent-guide/a.md"])
        self.assertEqual(result["status"], "valid")
        self.assertEqual(strip_next_guides_metadata(text), "Completed the step.")

    def test_rejects_duplicate_next_guides_declarations(self) -> None:
        result = parse_next_guide_declaration(
            'NEXT_GUIDES: ["agent-guide/a.md"]\nNEXT_GUIDES: ["agent-guide/b.md"]',
            ["agent-guide/a.md", "agent-guide/b.md"],
        )
        self.assertEqual(result["status"], "invalid")

    def test_rejects_invented_guide_names(self) -> None:
        result = parse_next_guide_declaration(
            'NEXT_GUIDES: ["agent-guide/not-real.md"]',
            ["agent-guide/a.md"],
        )

        self.assertEqual(result["status"], "invalid")
        self.assertEqual(result["invalid_paths"], ["agent-guide/not-real.md"])

    async def test_agent_declaration_applies_ranked_prefix_and_records_omissions(self) -> None:
        app = object.__new__(CockpitApp)
        recorded: list[tuple[str, dict[str, object]]] = []
        ranked = ["agent-guide/a.md", "agent-guide/b.md", "agent-guide/c.md"]

        app.available_guide_shards = lambda: [
            {"path": path, "title": path, "chars": 100} for path in ranked
        ]
        app.load_turn_guide_expansions = lambda _paths: (
            "guide context",
            {
                "files": [
                    {"path": ranked[0]},
                    {"path": ranked[1]},
                    {"path": ranked[2], "omitted": True, "reason": "guide_priority_budget_exhausted"},
                ]
            },
        )

        async def fake_record(event_type: str, **fields: object) -> dict[str, object]:
            recorded.append((event_type, fields))
            return {}

        app.record = fake_record
        guide_state = {"paths": [], "reason": "", "revision": 0}
        declaration_state = {"round": 0, "status": "missing", "alert": "MISSING"}

        applied = await app.apply_agent_guide_declaration(
            guide_state,
            declaration_state,
            f'NEXT_GUIDES: {json.dumps(ranked)}',
            round_index=0,
            source="reasoning",
        )

        self.assertTrue(applied)
        self.assertEqual(guide_state["paths"], ranked[:2])
        self.assertEqual(declaration_state["alert"], "")
        self.assertEqual(recorded[0][1]["ranked_paths"], ranked)
        self.assertEqual(recorded[0][1]["omitted_guide_paths"], ranked[2:])

    async def test_invalid_declaration_creates_uppercase_retry_alert(self) -> None:
        app = object.__new__(CockpitApp)
        app.available_guide_shards = lambda: [
            {"path": "agent-guide/a.md", "title": "A", "chars": 100}
        ]

        async def fake_record(_event_type: str, **_fields: object) -> dict[str, object]:
            return {}

        app.record = fake_record
        guide_state = {"paths": [], "reason": "", "revision": 0}
        declaration_state = {"round": 0, "status": "missing", "alert": ""}

        applied = await app.apply_agent_guide_declaration(
            guide_state,
            declaration_state,
            'NEXT_GUIDES: ["agent-guide/invented.md"]',
            round_index=0,
            source="reasoning",
        )

        self.assertFalse(applied)
        self.assertIn("THE PREVIOUS NEXT_GUIDES LINE WAS INVALID", declaration_state["alert"])
        self.assertIn("agent-guide/a.md", declaration_state["alert"])
        self.assertIn("alongside your normal task response and tool calls", declaration_state["alert"])
        self.assertIn("Do not reply with only metadata", declaration_state["alert"])
        self.assertNotIn("EMIT EXACTLY ONE CORRECTED STANDALONE LINE", declaration_state["alert"])

class EventWakeupToolTests(unittest.TestCase):
    def test_dashboard_tools_are_explicit_and_not_mcp_tools(self) -> None:
        tools = dashboard_event_wakeup_tools()
        self.assertEqual(
            [tool["name"] for tool in tools],
            [DASHBOARD_LIST_EVENTS_TOOL, DASHBOARD_EVENT_WAKE_TOOL, DASHBOARD_CANCEL_EVENT_WAKE_TOOL],
        )
        self.assertEqual(tools[1]["inputSchema"]["required"], ["event_types", "instruction"])
        self.assertEqual(tools[2]["inputSchema"]["required"], ["subscription_id"])

    def test_event_filter_requires_exact_type_and_fields(self) -> None:
        app = object.__new__(CockpitApp)
        subscription = {
            "run_id": "run-1",
            "event_types": ["capture_finished"],
            "filter": {"routine.id": "r-7", "ok": True},
        }
        self.assertTrue(
            app._event_wakeup_matches(
                subscription,
                {"run_id": "run-1", "type": "capture_finished", "routine": {"id": "r-7"}, "ok": True},
            )
        )
        self.assertFalse(
            app._event_wakeup_matches(
                subscription,
                {"run_id": "run-1", "type": "capture_finished", "routine": {"id": "r-8"}, "ok": True},
            )
        )
        self.assertFalse(
            app._event_wakeup_matches(
                subscription,
                {"run_id": "run-2", "type": "capture_finished", "routine": {"id": "r-7"}, "ok": True},
            )
        )

class EventWakeupDispatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_researcher_wait_requires_goal_completion_after_handoff(self) -> None:
        app = object.__new__(CockpitApp)
        app.goal_status = lambda: {"status": "active", "objective": "Run the experiment and analyze it."}
        app.recorder = SimpleNamespace(run_id="run-1")
        app._event_wakeups = {}
        result = await app.arm_event_wakeup(
            {
                "event_types": ["researcher_task_finished"],
                "instruction": "Inspect the finished analysis.",
            },
            websocket=None,
        )
        self.assertFalse(result["ok"])
        self.assertIn("dashboard_complete_goal", result["error"])
        self.assertEqual(app._event_wakeups, {})

    async def test_one_shot_event_queues_fresh_agent_turn(self) -> None:
        app = object.__new__(CockpitApp)
        app._event_wakeups = {
            "wake_1": {
                "subscription_id": "wake_1",
                "run_id": "run-1",
                "event_types": ["capture_finished"],
                "filter": {"routine_id": "r-7"},
                "instruction": "Verify the final capture and continue.",
                "once": True,
                "max_triggers": 1,
                "trigger_count": 0,
                "expires_at": 9999999999,
                "websocket": None,
            }
        }
        lifecycle: list[tuple[str, dict[str, object]]] = []
        queued: list[tuple[object, str, str, str]] = []

        async def record_lifecycle(event_type: str, subscription: dict[str, object], **fields: object) -> None:
            lifecycle.append((event_type, {"subscription_id": subscription["subscription_id"], **fields}))

        async def queue(websocket: object, prompt: str, requested_run_id: str = "", event_type: str = "agent_prompt") -> None:
            queued.append((websocket, prompt, requested_run_id, event_type))

        app._record_event_wakeup_lifecycle = record_lifecycle
        app.queue_agent_prompt = queue
        await app._dispatch_event_wakeups(
            {"t": 20, "run_id": "run-1", "type": "capture_finished", "routine_id": "r-7"}
        )

        self.assertNotIn("wake_1", app._event_wakeups)
        self.assertEqual(len(queued), 1)
        self.assertEqual(queued[0][2:], ("run-1", "agent_event_wakeup"))
        self.assertIn("continuation of the same dashboard run and agent thread", queued[0][1])
        self.assertIn("Verify the final capture", queued[0][1])
        self.assertEqual(lifecycle[0][0], "dashboard_event_wakeup_triggered")

    async def test_arm_records_without_self_triggering(self) -> None:
        app = object.__new__(CockpitApp)
        app._event_wakeups = {}
        app.recorder = SimpleNamespace(run_id="run-1")
        recorded: list[tuple[str, dict[str, object]]] = []

        def append(event_type: str, **fields: object) -> dict[str, object]:
            recorded.append((event_type, fields))
            return {"type": event_type, **fields}

        app.recorder.append = append
        app.broadcast_event = lambda _event: asyncio.sleep(0)
        result = await app.arm_event_wakeup(
            {
                "event_types": ["melting_curve_capture_finished"],
                "instruction": "Verify the final capture.",
            },
            websocket=None,
        )
        self.assertTrue(result["ok"])
        self.assertEqual(len(recorded), 1)
        self.assertEqual(recorded[0][0], "dashboard_event_wakeup_armed")
        self.assertEqual(len(app._event_wakeups), 1)

    async def test_arm_returns_same_turn_event_immediately_without_stale_wait(self) -> None:
        class Recorder:
            run_id = "run-1"

            def __init__(self) -> None:
                self.events = [
                    {"type": "agent_started", "t": 100.0, "run_id": self.run_id},
                    {
                        "type": "melting_curve_capture_finished",
                        "t": 105.0,
                        "run_id": self.run_id,
                        "routine_id": "r-7",
                        "ok": True,
                    },
                ]

            def events_for_run(self, _run_id: str) -> list[dict[str, object]]:
                return list(self.events)

            def append(self, event_type: str, **fields: object) -> dict[str, object]:
                event = {"type": event_type, "t": 110.0 + len(self.events), **fields}
                self.events.append(event)
                return event

        app = object.__new__(CockpitApp)
        app._event_wakeups = {}
        app.recorder = Recorder()
        app.broadcast_event = lambda _event: asyncio.sleep(0)
        queued: list[str] = []

        async def queue(_websocket: object, prompt: str, **_kwargs: object) -> None:
            queued.append(prompt)

        app.queue_agent_prompt = queue
        result = await app.arm_event_wakeup(
            {
                "event_types": ["melting_curve_capture_finished"],
                "filter": {"routine_id": "r-7"},
                "instruction": "Verify the final capture and complete the goal.",
            },
            websocket=None,
        )

        self.assertTrue(result["ok"])
        self.assertTrue(result["triggered_immediately"])
        self.assertFalse(result["armed"])
        self.assertEqual(result["matched_event"]["routine_id"], "r-7")
        self.assertEqual(app._event_wakeups, {})
        self.assertEqual(queued, [])
        self.assertIn("dashboard_event_wakeup_triggered", [event["type"] for event in app.recorder.events])

    async def test_unknown_event_is_rejected_with_catalog_hint(self) -> None:
        app = object.__new__(CockpitApp)
        app._event_wakeups = {}
        app.recorder = SimpleNamespace(run_id="run-1")
        result = await app.arm_event_wakeup(
            {"event_types": ["execution_breakpoint_reached"], "instruction": "Continue."},
            websocket=None,
        )
        self.assertFalse(result["ok"])
        self.assertIn(DASHBOARD_LIST_EVENTS_TOOL, result["error"])
        self.assertIn("execution_breakpoint_reached", result["unsupported_event_types"])

    async def test_background_event_is_written_to_originating_run(self) -> None:
        appended: dict[str, list[dict[str, object]]] = {"old-run": [], "new-run": []}

        class Recorder:
            def __init__(self, run_id: str) -> None:
                self.run_id = run_id

            def open_run(self, run_id: str, remember_active: bool = True) -> "Recorder":
                return Recorder(run_id)

            def append(self, event_type: str, **fields: object) -> dict[str, object]:
                event = {"type": event_type, **fields}
                appended[self.run_id].append(event)
                return event

        app = object.__new__(CockpitApp)
        app.recorder = Recorder("new-run")
        app._event_wakeups = {}
        broadcasts: list[dict[str, object]] = []

        async def broadcast(event: dict[str, object]) -> None:
            broadcasts.append(event)

        app.broadcast_event = broadcast
        await app.record_for_run("old-run", "melting_curve_capture_finished", routine_id="r-1")

        self.assertEqual(appended["new-run"], [])
        self.assertEqual(appended["old-run"][0]["run_id"], "old-run")
        self.assertEqual(broadcasts, [])

    async def test_background_event_does_not_change_remembered_active_run(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runs_dir = Path(directory)
            old_run = RunRecorder(runs_dir)
            active_run = RunRecorder(runs_dir)
            app = object.__new__(CockpitApp)
            app.recorder = active_run
            app._event_wakeups = {}

            async def broadcast(_event: dict[str, object]) -> None:
                return None

            app.broadcast_event = broadcast
            await app.record_for_run(old_run.run_id, "researcher_task_finished", status="completed")

            self.assertEqual(RunRecorder.remembered_run_id(runs_dir), active_run.run_id)
            self.assertEqual(old_run.events_for_run(old_run.run_id)[-1]["type"], "researcher_task_finished")


class EventWakeupGuideContinuityTests(unittest.TestCase):
    def test_wakeup_restores_latest_next_guides_from_same_run(self) -> None:
        app = object.__new__(CockpitApp)
        app.recorder = SimpleNamespace(
            run_id="run-1",
            events_for_run=lambda _run_id: [
                {
                    "type": "guide_context_changed",
                    "effective_paths": ["agent-guide/11-temperature.md"],
                }
            ],
        )
        app.available_guide_shards = lambda: [
            {"path": "agent-guide/11-temperature.md"},
            {"path": "agent-guide/10-imaging-light-vision.md"},
        ]

        self.assertEqual(
            app.continuation_guide_paths("agent_event_wakeup"),
            ["agent-guide/11-temperature.md"],
        )
        self.assertEqual(app.continuation_guide_paths("agent_prompt"), [])


if __name__ == "__main__":
    unittest.main()
