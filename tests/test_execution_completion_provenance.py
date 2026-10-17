"""Regression coverage for the actual MCP/observer execution lifecycle."""
from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from backend.context_builder import current_run_work_provenance


def execution_events(tool="start_plan", *, segmented=False):
    executor = {"execution_id": "own-execution", "is_executing": True,
                "current_frame": 0, "total_frames": 312, "frames_executed": 0}
    result = {"ok": True, "action": "resume_plan", "execution_status": executor,
              "wait_status": {"wait_id": "own-wait", "running": True}} if segmented else executor
    result = {**result, "dashboard_operation": {"operation_id": "own-operation"}}
    return [
        {"type": "mcp_tool_result", "tool": tool, "ok": True, "result": result},
        {"type": "execution_wait_finished" if segmented else "execution_finished",
         "operation_id": "own-operation", "execution_id": "own-execution", "ok": True,
         "completed": True,
         "state": {"wait_id": "own-wait", "ok": True, "completed": True,
                   "executor_status": {**executor, "is_executing": False,
                                       "frames_executed": 312, "current_frame": 312}}
         if segmented else {"execution_id": "own-execution", "is_executing": False,
                            "current_frame": 312, "total_frames": 312,
                            "last_frame": {"index": 311, "error": None}}},
    ]


class ExecutionCompletionProvenanceTests(unittest.TestCase):
    def test_actual_root_start_and_resume_followed_by_observer_completion(self):
        for tool in ("start_plan", "resume_plan"):
            with self.subTest(tool=tool):
                events = execution_events(tool)
                self.assertFalse(current_run_work_provenance(events[:1])["completed_execution"])
                state = current_run_work_provenance(events)
                self.assertTrue(state["completed_execution"])
                self.assertEqual(state["executor"], "current_run")

    def test_segmented_execution_and_each_later_segment_need_their_own_completion(self):
        events = execution_events("execute_segment_to_breakpoint", segmented=True)
        self.assertTrue(current_run_work_provenance(events)["completed_execution"])
        later = execution_events("execute_segment_to_breakpoint", segmented=True)
        for event in later:
            if event.get("execution_id"):
                event["execution_id"] = "later-execution"
        later[0]["result"]["execution_status"]["execution_id"] = "later-execution"
        later[1]["state"]["executor_status"]["execution_id"] = "later-execution"
        self.assertFalse(current_run_work_provenance(events + later[:1])["completed_execution"])
        self.assertTrue(current_run_work_provenance(events + later)["completed_execution"])

    def test_unrelated_terminal_identity_is_not_evidence_of_own_completion(self):
        for segmented in (False, True):
            for field in ("execution_id", "operation_id"):
                events = execution_events("execute_segment_to_breakpoint" if segmented else "start_plan", segmented=segmented)
                events[-1][field] = "unrelated"
                if field == "execution_id":
                    root = events[-1]["state"]
                    root.get("executor_status", root)[field] = "unrelated"
                self.assertFalse(current_run_work_provenance(events)["completed_execution"])

    def test_inherited_status_and_unstarted_completion_never_count(self):
        events = execution_events()
        inherited = {"type": "mcp_tool_result", "tool": "execution_status_summary", "ok": True,
                     "result": {"executor": events[-1]["state"]}}
        self.assertFalse(current_run_work_provenance([inherited, events[-1]])["completed_execution"])

    def test_wait_timeout_followed_by_matching_applied_executor_does_not_force_replay(self):
        start = execution_events("execute_segment_to_breakpoint", segmented=True)[0]
        executor = {"execution_id": "own-execution", "is_executing": False,
                    "frames_executed": 312, "total_frames": 312,
                    "last_frame": {"index": 311, "error": None}}
        result = {"ok": False, "timed_out": True, "completed": True, "error": None,
                  "wait_id": "own-wait", "executor_status": executor}
        event = {"type": "mcp_tool_result", "tool": "execution_wait_status", "ok": False, "result": result}
        self.assertTrue(current_run_work_provenance([start, event])["completed_execution"])
        executor["execution_id"] = "inherited-execution"
        self.assertFalse(current_run_work_provenance([start, event])["completed_execution"])
        executor["execution_id"] = "own-execution"
        executor["frames_executed"] = 100
        self.assertFalse(current_run_work_provenance([start, event])["completed_execution"])

    def test_status_can_confirm_only_the_executor_started_in_this_run(self):
        start, finish = execution_events()
        for tool in ("execution_status_summary", "executor_status"):
            result = {"executor": finish["state"]} if tool == "execution_status_summary" else finish["state"]
            status = {"type": "mcp_tool_result", "tool": tool, "ok": True, "result": result}
            self.assertFalse(current_run_work_provenance([status])["completed_execution"])
            self.assertTrue(current_run_work_provenance([start, status])["completed_execution"])

    def test_cancelled_failed_incomplete_and_zero_frame_execution_do_not_count(self):
        mutations = [
            {"ok": False}, {"completed": False}, {"error": "cancelled"},
            {"state": {"is_executing": False, "total_frames": 0, "current_frame": 0}},
            {"state": {"is_executing": False, "total_frames": 312, "current_frame": 10}},
            {"state": {"is_executing": False, "total_frames": 312, "current_frame": 312,
                       "cancel_requested": True}},
        ]
        for update in mutations:
            events = execution_events()
            if "state" in update:
                events[-1]["state"].update(update["state"])
            else:
                events[-1].update(update)
            self.assertFalse(current_run_work_provenance(events)["completed_execution"])

    def test_stop_reset_and_new_run_invalidate_prior_execution(self):
        for tool, args in (("clear_droplet_state", {}), ("clear_plan", {}),
                           ("load_system", {"reset_matrix": True}),
                           ("restart_system", {"reset_matrix": True})):
            events = execution_events()
            reset = {"type": "mcp_tool_result", "tool": tool, "ok": True,
                     "arguments": args, "result": {"ok": True}}
            self.assertFalse(current_run_work_provenance(events + [reset, events[-1]])["completed_execution"])
        events = execution_events()
        self.assertFalse(current_run_work_provenance(events + [{"type": "cockpit_run_created"}, events[-1]])["completed_execution"])

    def test_final_stop_keeps_completed_work_but_cannot_complete_cancelled_work(self):
        for tool in ("stop_plan", "emergency_stop"):
            events = execution_events()
            stop = {"type": "mcp_tool_result", "tool": tool, "ok": True, "result": {"ok": True}}
            self.assertTrue(current_run_work_provenance(events + [stop])["completed_execution"])
            self.assertFalse(current_run_work_provenance(events[:1] + [stop, events[-1]])["completed_execution"])


class ActualGoalCompletionTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_async_execution_allows_goal_close_without_replaying(self):
        from backend.recorder import RunRecorder
        from backend.server import CockpitApp

        for segmented in (False, True):
            with tempfile.TemporaryDirectory() as directory:
                recorder = RunRecorder(Path(directory), metadata={"completion_requirements": {"execution_in_current_run": True}})
                app = object.__new__(CockpitApp)
                app.recorder = recorder
                app.goal_status = lambda: {"status": "active", "objective": "Execute this run's plan."}
                app.record = AsyncMock()
                app.broadcast_json = AsyncMock()
                app.status = lambda: {}
                events = execution_events("execute_segment_to_breakpoint" if segmented else "start_plan", segmented=segmented)
                first = copy.deepcopy(events[0])
                recorder.append(first.pop("type"), **first)
                pending = await app.complete_goal_from_agent({"summary": "Pending playback."})
                self.assertFalse(pending["ok"])
                last = copy.deepcopy(events[1])
                recorder.append(last.pop("type"), **last)
                result = await app.complete_goal_from_agent({"summary": "Playback completed."})
                self.assertTrue(result["ok"])
                self.assertEqual(app.record.await_args.args[0], "goal_completed")
