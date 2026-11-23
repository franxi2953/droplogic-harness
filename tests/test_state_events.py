from __future__ import annotations

import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

# Reuse the dependency-light dashboard import setup.
from test_dashboard_guards import CockpitApp, RunRecorder
from backend.state_events import matches_conditions, terminal_outcome, validate_watch
from backend.context_builder import compact_repeated_noisy_live_events, build_authoritative_current_state


class StateEventTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = object.__new__(CockpitApp)
        self.app.telegram = SimpleNamespace(enabled=False)
        self.app.recorder = RunRecorder(Path(self.tmp.name))
        self.app._event_wakeups = {}
        self.app._init_state_events()
        self.app._melting_curve_seen_captures = set()
        self.app.ensure_state_event_monitoring = lambda: None
        self.app.broadcast_event = AsyncMock()
        self.app.queue_agent_prompt = AsyncMock()
        self.app.emit_melting_curve_capture_events = AsyncMock()
        self.app.mcp = SimpleNamespace(running=True, call_tool=AsyncMock())
        self.run_id = self.app.recorder.run_id

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def start(self, source="execution", state=None, tool="start_plan"):
        state = state or {"execution_id": "exec-1", "is_executing": True, "current_frame": 1, "total_frames": 116}
        result = await self.app.track_mcp_operation(tool, state)
        self.assertIn("dashboard_operation", result)
        hint = result["dashboard_operation"]
        return next(iter(self.app._state_monitors.values())), hint

    async def arm(self, hint, **kwargs):
        return await self.app.arm_event_wakeup({"event_types": hint["event_types"], "filter": hint["filter"], "instruction": "Verify result and continue the same goal.", **kwargs}, None)

    async def test_named_event_rejects_state_conditions_without_arming(self):
        for extra in ({"conditions": [{"path": "state.current_frame", "op": "eq", "value": 0}]},
                      {"watch": {"source": "execution"}}):
            with self.subTest(extra=extra):
                result = await self.app.arm_event_wakeup({
                    "event_types": ["execution_finished"], "instruction": "Inspect actual outcome.", **extra,
                }, None)
                self.assertFalse(result["ok"])
                self.assertFalse(result["armed"])
                self.assertEqual(result["error_code"], "invalid_event_wait_mode")
                self.assertFalse(self.app._event_wakeups)
        self.app.queue_agent_prompt.assert_not_awaited()

    async def test_state_watch_requires_its_exclusive_mode(self):
        for fields in ({"event_types": ["state_changed", "execution_finished"],
                        "watch": {"source": "execution"}},):
            with self.subTest(fields=fields):
                result = await self.app.arm_event_wakeup({"instruction": "Inspect changed state.", **fields}, None)
                self.assertFalse(result["armed"])
                self.assertEqual(result["error_code"], "invalid_event_wait_mode")
                self.assertFalse(self.app._event_wakeups)

    async def test_many_samples_do_not_invoke_model_and_terminal_wakes_once(self):
        monitor, hint = await self.start()
        await self.arm(hint)
        for frame in range(2, 116):
            await self.app.observe_monitor(monitor, {"execution_id": "exec-1", "is_executing": True, "current_frame": frame, "total_frames": 116})
        self.app.queue_agent_prompt.assert_not_awaited()
        await self.app.observe_monitor(monitor, {"execution_id": "exec-1", "is_executing": False, "current_frame": 116, "total_frames": 116})
        self.app.queue_agent_prompt.assert_awaited_once()
        self.assertEqual(self.app.queue_agent_prompt.call_args.kwargs["requested_run_id"], self.run_id)
        self.assertFalse(self.app._state_monitors)
        self.assertFalse(self.app._event_wakeups)

    async def test_background_observer_runs_without_browser_or_model_polling(self):
        awakened = asyncio.Event()
        async def queue(*args, **kwargs):
            awakened.set()
        self.app.queue_agent_prompt.side_effect = queue
        self.app.mcp.call_tool.side_effect = [
            {"execution_id": "exec-1", "is_executing": True, "current_frame": 10, "total_frames": 116},
            {"execution_id": "exec-1", "is_executing": False, "current_frame": 116, "total_frames": 116},
        ]
        _, hint = await self.start()
        await self.arm(hint)
        task = asyncio.create_task(self.app.state_event_loop())
        try:
            await asyncio.wait_for(awakened.wait(), 4)
            self.app.queue_agent_prompt.assert_awaited_once()
            self.assertEqual(self.app.mcp.call_tool.await_count, 2)
            self.assertNotIn("mcp_tool_result", [e["type"] for e in self.app.recorder.events_for_run(self.run_id)])
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_fast_completion_before_arm_is_returned_in_same_turn(self):
        await self.app.record("agent_started")
        monitor, hint = await self.start()
        await self.app.observe_monitor(monitor, {"execution_id": "exec-1", "is_executing": False, "current_frame": 116, "total_frames": 116})
        result = await self.arm(hint)
        self.assertTrue(result["triggered_immediately"])
        self.app.queue_agent_prompt.assert_not_awaited()

    async def test_failure_is_terminal_not_monitor_error_or_success(self):
        monitor, hint = await self.start(state={"routine_id": "temp-1", "running": True}, tool="start_temperature_routine")
        await self.arm(hint)
        self.app.mcp.call_tool.return_value = {"routine_id": "temp-1", "running": False, "completed": True, "ok": False, "error": "settle_timeout"}
        await self.app.state_event_tick()
        events = self.app.recorder.events_for_run(self.run_id)
        terminal = next(e for e in events if e["type"] == "temperature_routine_finished")
        self.assertFalse(terminal["ok"])
        self.assertEqual(terminal["error"], "settle_timeout")
        self.app.queue_agent_prompt.assert_awaited_once()

    async def test_replaced_operation_never_completes_previous_run(self):
        monitor, hint = await self.start()
        await self.arm(hint)
        self.app.recorder = RunRecorder(Path(self.tmp.name))
        await self.app.observe_monitor(monitor, {"execution_id": "exec-2", "is_executing": False, "current_frame": 116, "total_frames": 116})
        events = self.app.recorder.events_for_run(self.run_id)
        self.assertIn("operation_monitor_failed", [e["type"] for e in events])
        self.assertNotIn("execution_finished", [e["type"] for e in events])
        self.assertEqual(self.app.queue_agent_prompt.call_args.kwargs["requested_run_id"], self.run_id)

    async def test_threshold_condition_and_changed_field(self):
        self.app.mcp.call_tool.return_value = {"path": "temperature", "value": {"current": 25}}
        result = await self.app.arm_event_wakeup({"event_types": ["state_changed"], "watch": {"source": "temperature"}, "conditions": [{"path": "state.value.current", "op": "gte", "value": 30}], "instruction": "Inspect temperature"}, None)
        self.assertTrue(result["armed"])
        monitor = next(iter(self.app._state_monitors.values()))
        await self.app.observe_monitor(monitor, {"path": "temperature", "value": {"current": 29}})
        self.app.queue_agent_prompt.assert_not_awaited()
        await self.app.observe_monitor(monitor, {"path": "temperature", "value": {"current": 30}})
        self.app.queue_agent_prompt.assert_awaited_once()
        self.assertTrue(matches_conditions({"state": {"value": 2}, "previous": {"value": 1}}, [{"path": "state.value", "op": "changed"}]))

    async def test_satisfied_condition_is_immediate_but_plain_watch_waits_for_change(self):
        self.app.mcp.call_tool.return_value = {"path": "temperature", "value": {"current": 30}}
        plain = await self.app.arm_event_wakeup({"event_types": ["state_changed"], "watch": {"source": "temperature"}, "instruction": "Observe change"}, None)
        self.assertTrue(plain["armed"])
        conditional = await self.app.arm_event_wakeup({"event_types": ["state_changed"], "watch": {"source": "temperature"}, "conditions": [{"path": "state.value.current", "op": "gte", "value": 30}], "instruction": "Verify level"}, None)
        self.assertTrue(conditional["triggered_immediately"])
        self.app.queue_agent_prompt.assert_not_awaited()
        self.assertEqual(len(self.app._event_wakeups), 1)

    async def test_matrix_changes_are_observable_without_sending_cells(self):
        self.app.mcp.call_tool.return_value = {"matrix_values_sha256": "old"}
        result = await self.app.arm_event_wakeup({"event_types": ["state_changed"], "watch": {"source": "matrix"}, "conditions": [{"path": "state.matrix_values_sha256", "op": "changed"}], "instruction": "Inspect changed matrix"}, None)
        self.assertTrue(result["armed"])
        self.app.mcp.call_tool.assert_awaited_with("matrix_summary", {"include_active_cells": False, "include_hash": True})
        monitor = next(iter(self.app._state_monitors.values()))
        await self.app.observe_monitor(monitor, {"matrix_values_sha256": "new"})
        self.app.queue_agent_prompt.assert_awaited_once()

    async def test_timeout_wakes_without_external_events(self):
        _, hint = await self.start()
        result = await self.arm(hint)
        self.app._event_wakeups[result["subscription_id"]]["expires_at"] = time.time() - 1
        self.app._state_monitors.clear()
        await self.app.state_event_tick()
        self.app.queue_agent_prompt.assert_awaited_once()
        self.assertIn("dashboard_event_wait_timeout", self.app.queue_agent_prompt.call_args.args[1])
        await self.app.state_event_tick()
        self.app.queue_agent_prompt.assert_awaited_once()

    async def test_timeout_is_not_blocked_by_a_slow_mcp_read(self):
        _, hint = await self.start()
        result = await self.arm(hint)
        self.app._event_wakeups[result["subscription_id"]]["expires_at"] = time.time() + 0.1
        blocked = asyncio.Event()
        awakened = asyncio.Event()
        async def slow_read(*args, **kwargs):
            await blocked.wait()
        async def queue(*args, **kwargs):
            awakened.set()
        self.app.mcp.call_tool.side_effect = slow_read
        self.app.queue_agent_prompt.side_effect = queue
        task = asyncio.create_task(self.app.state_event_loop())
        try:
            await asyncio.wait_for(awakened.wait(), 2)
            self.app.queue_agent_prompt.assert_awaited_once()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertIn("dashboard_event_wait_timeout", self.app.queue_agent_prompt.call_args.args[1])

    async def test_unavailable_monitor_retries_then_wakes_with_failure(self):
        monitor, hint = await self.start()
        await self.arm(hint)
        self.app.mcp.call_tool.side_effect = RuntimeError("transport unavailable")
        for index in range(3):
            monitor["next_probe_at"] = 0
            await self.app.state_event_tick()
            if index < 2:
                self.app.queue_agent_prompt.assert_not_awaited()
        self.app.queue_agent_prompt.assert_awaited_once()
        self.assertIn("status_unavailable", self.app.queue_agent_prompt.call_args.args[1])

    async def test_restart_restores_watches_from_other_run_and_pending_wakeup(self):
        monitor, hint = await self.start()
        result = await self.arm(hint)
        self.app.recorder = RunRecorder(Path(self.tmp.name))
        self.app._state_monitors = {}
        self.app._event_wakeups = {}
        await self.app.restore_event_observers()
        restored = self.app._event_wakeups[result["subscription_id"]]
        self.assertEqual(restored["run_id"], self.run_id)
        self.assertEqual(len(self.app._state_monitors), 1)
        await self.app.observe_monitor(monitor, {"execution_id": "exec-1", "is_executing": False, "current_frame": 116, "total_frames": 116})
        self.app.queue_agent_prompt.reset_mock()
        self.app._wakeup_outbox.clear()
        await self.app.restore_event_observers()
        self.app.queue_agent_prompt.assert_awaited_once()
        self.assertEqual(self.app.queue_agent_prompt.call_args.kwargs["requested_run_id"], self.run_id)

    async def test_context_keeps_latest_observation_and_terminal_full_log_unchanged(self):
        monitor, hint = await self.start()
        await self.app.observe_monitor(monitor, {"execution_id": "exec-1", "is_executing": True, "current_frame": 2, "total_frames": 3})
        await self.app.observe_monitor(monitor, {"execution_id": "exec-1", "is_executing": False, "current_frame": 3, "total_frames": 3})
        events = self.app.recorder.events_for_run(self.run_id)
        compact = compact_repeated_noisy_live_events(events)
        self.assertEqual(sum(e["type"] == "state_changed" for e in compact), 1)
        self.assertIn("execution_finished", [e["type"] for e in compact])
        self.assertEqual(sum(e["type"] == "state_changed" for e in events), 2)
        state = build_authoritative_current_state(events)
        self.assertEqual(state["OBSERVED_OPERATIONS"][-1]["state"]["current_frame"], 3)

    def test_invalid_conditions_fail_before_arming(self):
        self.assertIsNotNone(validate_watch({"source": "emergency_stop"}, []))
        self.assertIsNotNone(validate_watch(None, [{"path": "state.value", "op": "gte", "value": None}]))
        self.assertFalse(matches_conditions({"state": {"value": None}}, [{"path": "state.value", "op": "gte", "value": 30}]))
        self.assertFalse(terminal_outcome("execution", {"is_executing": False, "current_frame": 2, "total_frames": 116})["completed"])

    async def test_repeating_timeout_is_delivered_only_once(self):
        _, hint = await self.start()
        result = await self.arm(hint, once=False, max_triggers=3)
        self.app._event_wakeups[result["subscription_id"]]["expires_at"] = time.time() - 1
        self.app._state_monitors.clear()
        await self.app.state_event_tick()
        await self.app.state_event_tick()
        self.app.queue_agent_prompt.assert_awaited_once()

    async def test_completed_goal_does_not_cancel_explicit_wakeup(self):
        await self.app.record("goal_set", objective="Original task")
        monitor, hint = await self.start()
        await self.arm(hint)
        await self.app.record("goal_completed", summary="Finished")
        await self.app.observe_monitor(monitor, {"execution_id": "exec-1", "is_executing": False, "current_frame": 116, "total_frames": 116})
        self.app.queue_agent_prompt.assert_awaited_once()
        delivery = next(iter(self.app._wakeup_outbox.values()))
        self.assertTrue(self.app.acknowledge_wakeup_delivery(self.run_id, delivery["prompt"]))
        self.assertFalse(self.app._event_wakeups)

    async def test_wakeup_without_goal_is_delivered(self):
        monitor, hint = await self.start()
        result = await self.arm(hint)
        self.assertIsNone(self.app._event_wakeups[result["subscription_id"]].get("goal_event_id"))
        await self.app.observe_monitor(monitor, {"execution_id": "exec-1", "is_executing": False, "current_frame": 116, "total_frames": 116})
        self.app.queue_agent_prompt.assert_awaited_once()

    async def test_wakeup_after_completed_goal_is_unbound(self):
        await self.app.record("goal_set", objective="Original task")
        await self.app.record("goal_completed", summary="Finished")
        monitor, hint = await self.start()
        result = await self.arm(hint)
        self.assertIsNone(self.app._event_wakeups[result["subscription_id"]].get("goal_event_id"))
        await self.app.observe_monitor(monitor, {"execution_id": "exec-1", "is_executing": False, "current_frame": 116, "total_frames": 116})
        self.app.queue_agent_prompt.assert_awaited_once()

    async def test_clearing_goal_does_not_cancel_unbound_wakeup(self):
        await self.app.record("goal_set", objective="Original task")
        monitor, hint = await self.start()
        await self.arm(hint)
        await self.app.record("goal_cleared", objective="Original task")
        await self.app.observe_monitor(monitor, {"execution_id": "exec-1", "is_executing": False, "current_frame": 116, "total_frames": 116})
        self.app.queue_agent_prompt.assert_awaited_once()

    async def test_queued_wakeup_does_not_start_a_replaced_goal(self):
        await self.app.record("goal_set", objective="Original task")
        monitor, hint = await self.start()
        await self.arm(hint)
        await self.app.observe_monitor(monitor, {"execution_id": "exec-1", "is_executing": False, "current_frame": 116, "total_frames": 116})
        delivery = next(iter(self.app._wakeup_outbox.values()))
        await self.app.record("goal_set", objective="Different task")
        self.assertFalse(self.app.acknowledge_wakeup_delivery(self.run_id, delivery["prompt"]))
        self.assertFalse(self.app._wakeup_outbox)

    async def test_planning_and_melting_use_same_terminal_contract(self):
        for tool, key, event in [("plan_move", "job_id", "planning_job_finished"), ("start_melting_curve_capture", "routine_id", "melting_curve_capture_finished")]:
            monitor, hint = await self.start(tool=tool, state={key: tool, "running": True, "completed": False})
            await self.arm(hint)
            await self.app.observe_monitor(monitor, {key: tool, "running": False, "completed": True, "ok": True})
            await self.app.observe_monitor(monitor, {key: tool, "running": False, "completed": True, "ok": True})
            events = self.app.recorder.events_for_run(self.run_id)
            self.assertEqual(sum(e["type"] == event for e in events), 1)
        self.assertEqual(self.app.queue_agent_prompt.await_count, 2)
