from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.context_builder import (
    build_authoritative_current_state,
    build_historical_timeline,
    build_model_context,
    compact_old_tool_event,
    latest_tool_results_by_tool,
    old_tool_event_indices,
    project_current_state_section,
    project_tool_result,
    compact_status_tool_result,
)
from backend.ai_provider import compact_chat_tool_result
from backend.config import DROPLOGIC_ROOT
from backend.pinned_context import (
    build_guide_expansion_context,
    compact_pinned_context_file,
    guide_shard_catalog,
    parse_guide_shard_selection,
)


class ContextCompactionPolicyTests(unittest.TestCase):
    def test_large_status_replies_keep_executor_and_plan_readouts(self) -> None:
        status = {
            "surface": "execution_status_summary",
            "executor": {"is_executing": False, "current_frame": 42, "total_frames": 100,
                          "progress": 42.0, "last_applied_frame": {"index": 41, "active_droplet_ids": list(range(40))}},
            "plan": {"available": True, "frame_count": 100, "planning_success": True,
                     "active_droplet_ids": list(range(40)), "targets_reached": {str(i): True for i in range(40)},
                     "trajectories": {str(i): {"path": list(range(100))} for i in range(40)}},
            "droplets": {"total_droplets": 40, "active_droplet_ids": list(range(40)),
                         "droplets": [{"id": i, "description": "x" * 1000} for i in range(40)]},
            "matrix": {"shape": [128, 128], "active_count": 20},
        }
        wrapped = {"content": [{"type": "text", "text": json.dumps(status, indent=2)}],
                   "structuredContent": {"result": status}, "isError": False}
        compact = compact_status_tool_result(wrapped, 2500, "execution_status_summary")
        assert compact is not None
        assert compact["executor"]["current_frame"] == 42
        assert compact["plan"]["planning_success"] is True
        assert compact["droplets"]["total_droplets"] == 40
        assert len(json.dumps(compact)) <= 2500
        assert compact_chat_tool_result(wrapped, 2500, tool="execution_status_summary") == compact
        small = {"structuredContent": {"result": {"executor": {"current_frame": 42}}},
                 "content": [{"type": "text", "text": '{"executor":{"current_frame":42}}'}], "isError": False}
        assert compact_chat_tool_result(small, 2500, tool="execution_status_summary") == {
            "executor": {"current_frame": 42}
        }
        assert compact_status_tool_result({**small, "isError": True}, 2500,
                                          "execution_status_summary") is None
    def test_executor_projection_removes_duplicate_queue_trees_but_keeps_outcome(self) -> None:
        duplicated_queues = {
            "matrix": {"pending": [str(index) * 100 for index in range(100)]},
            "stage": {"pending": [str(index) * 100 for index in range(100)]},
        }
        executor = {
            "is_executing": False,
            "current_frame": 42,
            "last_frame": {
                "index": 41,
                "duration_seconds": 0.72,
                "success": True,
                "matrix_queue_wait": {
                    "retry_count": 2,
                    "successful_attempt": 3,
                    "queue_wait": {"pending_count": 0, "queues": duplicated_queues},
                    "attempts": [
                        {"error": "queue busy", "queue_wait": {"queues": duplicated_queues}},
                        {"error": "queue busy", "queue_wait": {"queues": duplicated_queues}},
                        {"success": True, "queue_wait": {"queues": duplicated_queues}},
                    ],
                },
            },
            "last_applied_frame": {
                "index": 41,
                "applied_at": "2026-09-20T10:00:00Z",
                "plan_id": "plan-7",
                "plan_frame_count": 43,
                "active_droplet_ids": [1, 2],
                "matrix": [list(range(128)) for _index in range(128)],
            },
        }

        projected = project_current_state_section("executor", executor)
        encoded = json.dumps(projected)

        self.assertLess(len(encoded), 1_000)
        self.assertNotIn('"queues"', encoded)
        self.assertNotIn('"attempts"', encoded)
        self.assertEqual(projected["last_frame"]["index"], 41)
        self.assertTrue(projected["last_frame"]["success"])
        self.assertEqual(projected["last_frame"]["matrix_queue_wait"]["retry_count"], 2)
        self.assertEqual(projected["last_frame"]["matrix_queue_wait"]["successful_attempt"], 3)
        self.assertEqual(projected["last_applied_frame"]["active_droplet_ids"], [1, 2])

    def test_new_run_marks_existing_physical_plan_as_inherited_baseline(self) -> None:
        events = [
            {
                "type": "cockpit_run_created",
                "t": 1.0,
                "ts": "2026-09-19T05:54:05+00:00",
            },
            {
                "type": "timeline_default_off",
                "t": 2.0,
                "ts": "2026-09-19T05:54:06+00:00",
                "reason": "new_run_started",
                "system_loaded": True,
                "status": {
                    "paused": True,
                    "paused_reason": "Previous run completed",
                    "paused_after_frame_index": 197,
                },
            },
            {
                "type": "goal_set",
                "t": 3.0,
                "ts": "2026-09-19T05:54:22+00:00",
                "objective": "Clear, recreate, and rerun the six-droplet protocol.",
            },
            {
                "type": "agent_prompt",
                "t": 4.0,
                "ts": "2026-09-19T05:54:23+00:00",
                "prompt": "Clear, recreate, and rerun the six-droplet protocol.",
            },
        ]
        live = {
            "updated_at": "2026-09-19T05:54:24+00:00",
            "runtime": {
                "system": {"loaded": True, "system": "boxmini"},
                "plan": {"available": True, "frame_count": 198, "planning_success": True},
                "droplets": {"total_droplets": 6, "active_droplet_ids": [1, 2, 3, 4, 5, 6]},
            },
        }

        current = build_authoritative_current_state(
            events,
            live,
            objective="Clear, recreate, and rerun the six-droplet protocol.",
            objective_source="active_goal",
        )

        self.assertEqual(current["RUN_CONTEXT"]["execution_mode"], "new_run_initial_turn")
        self.assertTrue(current["RUN_CONTEXT"]["physical_state_may_be_inherited"])
        self.assertEqual(current["COMPLETED_STEPS"]["count"], 0)
        self.assertEqual(current["CURRENT_STATE_ESSENTIAL"]["TIMELINE"]["PLAN"]["work_scope"], "inherited_or_unattributed")
        self.assertFalse(current["RUN_CONTEXT"]["completed_execution_in_current_run"])
        self.assertFalse(current["CURRENT_STATE_ESSENTIAL"]["lifecycle"]["initialized_in_current_run"])
        self.assertNotIn("run_execution_rule", current["PENDING_OBJECTIVE"])

    def test_refreshing_inherited_executor_does_not_attribute_old_playback_to_new_run(self) -> None:
        events = [
            {"type": "cockpit_run_created", "run_id": "new-run", "t": 1},
            {"type": "mcp_tool_result", "tool": "execution_status_summary", "ok": True, "t": 2,
             "result": {"executor": {"frames_executed": 117, "total_frames": 117, "is_executing": False}}},
            {"type": "mcp_tool_result", "tool": "pause_timeline", "ok": True, "t": 3, "result": {"ok": True}},
        ]
        state = build_authoritative_current_state(events)
        self.assertEqual(state["RUN_CONTEXT"]["run_id"], "new-run")
        self.assertEqual(state["CURRENT_STATE_ESSENTIAL"]["TIMELINE"]["EXECUTOR"]["work_scope"], "inherited_or_unattributed")
        self.assertFalse(state["RUN_CONTEXT"]["completed_execution_in_current_run"])

    def test_reset_and_execution_have_separate_work_scopes(self) -> None:
        events = [
            {"type": "mcp_tool_call", "tool": "load_system", "t": 1, "arguments": {"reset_matrix": True}},
            {"type": "mcp_tool_result", "tool": "load_system", "call_event_id": 1, "t": 2, "ok": True,
             "result": {"executor": {"is_executing": False, "frames_executed": 0}, "plan": {"frame_count": 1}}},
        ]
        reset = build_authoritative_current_state(events)
        self.assertEqual(reset["CURRENT_STATE_ESSENTIAL"]["TIMELINE"]["EXECUTOR"]["work_scope"], "current_run_reset")
        self.assertFalse(reset["RUN_CONTEXT"]["completed_execution_in_current_run"])
        events.extend([
            {"type": "mcp_tool_result", "tool": "execute_segment_to_breakpoint", "t": 3, "ok": True,
             "result": {"ok": True, "action": "start_plan", "execution_status": {"is_executing": True}}},
            {"type": "execution_wait_finished", "t": 4, "operation_id": "new-op", "source": "execution_wait",
             "state": {"ok": True, "completed": True, "executor_status": {"frames_executed": 20}}},
        ])
        executed = build_authoritative_current_state(events)
        self.assertEqual(executed["CURRENT_STATE_ESSENTIAL"]["TIMELINE"]["EXECUTOR"]["work_scope"], "current_run")
        self.assertTrue(executed["RUN_CONTEXT"]["completed_execution_in_current_run"])

    def test_failed_or_already_complete_execution_does_not_claim_inherited_work(self) -> None:
        for result in ({"ok": False, "action": "start_plan"}, {"ok": True, "action": "already_complete"}):
            state = build_authoritative_current_state([
                {"type": "mcp_tool_result", "tool": "execute_segment_to_breakpoint", "ok": result["ok"], "result": result},
                {"type": "execution_wait_finished", "state": {"ok": True, "completed": True, "executor_status": {"frames_executed": 117}}},
            ])
            self.assertFalse(state["RUN_CONTEXT"]["completed_execution_in_current_run"])

    def test_new_run_boundary_becomes_continuation_after_first_model_turn(self) -> None:
        events = [
            {"type": "cockpit_run_created", "t": 1.0, "ts": "2026-09-19T05:54:05+00:00"},
            {"type": "timeline_default_off", "t": 2.0, "system_loaded": True},
            {"type": "agent_model_response", "t": 3.0, "status": "completed"},
        ]

        current = build_authoritative_current_state(events, objective="Continue the run.")

        self.assertEqual(current["RUN_CONTEXT"]["execution_mode"], "new_run_continuation")
        self.assertTrue(current["RUN_CONTEXT"]["physical_state_may_be_inherited"])
        self.assertEqual(current["PENDING_OBJECTIVE"]["status"], "request")
        self.assertEqual(current["PENDING_OBJECTIVE"]["source"], "current_user_request")
        self.assertNotIn("run_execution_rule", current["PENDING_OBJECTIVE"])

    def test_droplet_names_stay_in_state_but_descriptions_require_targeted_detail(self) -> None:
        summary = {
            "total_droplets": 1,
            "active_droplet_ids": [7],
            "droplets": [{
                "id": 7,
                "name": "DNA",
                "description": "Template DNA in TE",
                "parent": 2,
                "parent_ids": [2],
                "verified": None,
                "current_position": [10, 10],
            }],
        }
        compact = project_current_state_section("droplets", summary)
        self.assertEqual(compact["active_droplets"][0]["name"], "DNA")
        self.assertNotIn("description", compact["active_droplets"][0])

        detailed = project_tool_result(
            "droplets_summary",
            {
                **summary,
                "detail_scope": "requested_droplets",
                "requested_droplet_ids": [7],
                "missing_droplet_ids": [],
            },
        )
        self.assertEqual(detailed["droplets"]["droplets"][0]["description"], "Template DNA in TE")

    def test_current_state_keeps_compact_matrix_voltage_status(self) -> None:
        matrix = {
            "rows": 128,
            "columns": 128,
            "voltage": 40,
            "initial_voltages": [40, 40, 40, 40],
            "matrix": [[1] * 128 for _ in range(128)],
            "voltage_status": {
                "ok": True,
                "source": "hardware_query",
                "values": [40, 41, 40, 39],
                "voltage": 40,
                "count": 4,
                "all_equal": False,
                "display": "40/41/40/39 V",
            },
        }

        projected = project_current_state_section("matrix", matrix)

        self.assertEqual(projected["voltage_status"]["values"], [40, 41, 40, 39])
        self.assertEqual(projected["voltage_status"]["display"], "40/41/40/39 V")
        self.assertNotIn("matrix", projected)

        current = build_authoritative_current_state(
            [],
            {
                "updated_at": "2026-10-05T12:00:00+00:00",
                "state": {"value": {"electrode_matrix": matrix}},
            },
        )
        self.assertEqual(
            current["CURRENT_STATE_ESSENTIAL"]["HARDWARE"]["matrix"]["value"]["voltage_status"]["display"],
            "40/41/40/39 V",
        )

    def test_current_state_supersedes_run_start_false_after_successful_load(self) -> None:
        events = [
            {
                "type": "timeline_default_off",
                "t": 1.0,
                "ts": "2026-09-13T13:54:58+00:00",
                "reason": "mcp_not_running",
                "system_loaded": False,
            },
            {
                "type": "mcp_tool_call",
                "t": 2.0,
                "ts": "2026-09-13T13:57:23+00:00",
                "tool": "load_system",
                "arguments": {"system": "boxmini", "reset_matrix": True},
            },
            {
                "type": "mcp_tool_result",
                "t": 3.0,
                "ts": "2026-09-13T13:57:24+00:00",
                "tool": "load_system",
                "call_event_id": 2.0,
                "ok": True,
                "result": {"ok": True},
            },
        ]
        for index in range(140):
            events.append(
                {
                    "type": "agent_note",
                    "t": 4.0 + index,
                    "ts": f"2026-09-13T14:{index // 60:02d}:{index % 60:02d}+00:00",
                    "message": "long-running protocol step " + ("x" * 300),
                }
            )

        compacted = build_model_context(events, target_chars=20_000, recent_event_target=20)
        current = build_authoritative_current_state(events)
        historical = build_historical_timeline(events)

        self.assertTrue(compacted.compacted)
        essential = current["CURRENT_STATE_ESSENTIAL"]
        self.assertIs(essential["facts"]["system_loaded"]["value"], True)
        self.assertEqual(essential["facts"]["loaded_system"]["value"], "boxmini")
        self.assertEqual(essential["facts"]["system_loaded"]["source"], "successful_tool:load_system")
        self.assertEqual(
            essential["lifecycle"],
            {
                "initialization_completed": True,
                "initialized_at": "2026-09-13T13:57:24+00:00",
                "initialized_in_current_run": True,
                "initialization_tool": "load_system",
                "system": "boxmini",
                "matrix_reset_confirmed": True,
                "do_not_repeat_initialization": True,
            },
        )
        run_start = next(
            event for event in historical["events"]
            if event.get("type") == "timeline_default_off"
        )
        self.assertEqual(run_start["_temporal_semantics"], "past_event")
        self.assertEqual(run_start["_state_relevance"], "superseded_historical_state")
        self.assertEqual(run_start["_superseded_by"]["tool"], "load_system")

    def test_older_live_snapshot_cannot_override_newer_confirmed_tool_result(self) -> None:
        events = [
            {
                "type": "mcp_tool_call",
                "t": 1.0,
                "ts": "2026-09-13T15:36:26+00:00",
                "tool": "load_system",
                "arguments": {"system": "boxmini"},
            },
            {
                "type": "mcp_tool_result",
                "t": 2.0,
                "ts": "2026-09-13T15:36:27+00:00",
                "tool": "load_system",
                "call_event_id": 1.0,
                "ok": True,
                "result": {"ok": True},
            },
        ]
        stale_live = {
            "updated_at": "2026-09-13T15:36:20+00:00",
            "runtime": {"system_loaded": False},
            "scene": {"timeline": {"paused": True}},
        }

        current = build_authoritative_current_state(events, stale_live)

        essential = current["CURRENT_STATE_ESSENTIAL"]
        self.assertIs(essential["facts"]["system_loaded"]["value"], True)
        self.assertEqual(essential["facts"]["system_loaded"]["observed_at"], "2026-09-13T15:36:27+00:00")
        self.assertEqual(essential["live_observation"]["observed_at"], "2026-09-13T15:36:20+00:00")

    def test_degraded_live_snapshot_cannot_replace_confirmed_state(self) -> None:
        events = [
            {
                "type": "mcp_tool_call",
                "t": 1.0,
                "ts": "2026-09-13T15:36:26+00:00",
                "tool": "load_system",
                "arguments": {"system": "boxmini", "reset_matrix": True},
            },
            {
                "type": "mcp_tool_result",
                "t": 2.0,
                "ts": "2026-09-13T15:36:27+00:00",
                "tool": "load_system",
                "call_event_id": 1.0,
                "ok": True,
                "result": {"ok": True, "plan": {"available": True, "frame_count": 400}},
            },
        ]
        degraded_live = {
            "updated_at": "2026-09-13T15:40:00+00:00",
            "live_poll_degraded": True,
            "live_poll_error": "runtime status timed out",
            "runtime": {
                "system": {"loaded": False},
                "plan": {"available": False, "frame_count": 0},
            },
        }

        current = build_authoritative_current_state(events, degraded_live)
        essential = current["CURRENT_STATE_ESSENTIAL"]

        self.assertTrue(essential["facts"]["system_loaded"]["value"])
        self.assertEqual(essential["TIMELINE"]["PLAN"]["value"]["total_frames"], 400)
        self.assertTrue(essential["live_observation"]["degraded"])
        self.assertEqual(essential["live_observation"]["error"], "runtime status timed out")

    def test_current_state_projects_live_progress_without_historical_mcp_envelopes(self) -> None:
        events = [
            {
                "type": "mcp_tool_call",
                "t": 1.0,
                "ts": "2026-09-15T09:11:17+00:00",
                "tool": "load_system",
                "arguments": {"system": "boxmini", "reset_matrix": True},
            },
            {
                "type": "agent_thinking",
                "t": 1.5,
                "text": "**Initialize BoxMini**\nLoad the requested system once and clear its matrix.",
            },
            {
                "type": "mcp_tool_result",
                "t": 2.0,
                "ts": "2026-09-15T09:11:18+00:00",
                "tool": "load_system",
                "call_event_id": 1.0,
                "ok": True,
                "result": {
                    "content": [{"type": "text", "text": "x" * 50_000}],
                    "structuredContent": {
                        "result": {
                            "ok": True,
                            "system": {"loaded": True, "system": "boxmini"},
                            "plan": {"available": True, "frame_count": 1},
                        }
                    },
                },
            },
        ]
        live = {
            "updated_at": "2026-09-15T10:00:00+00:00",
            "runtime": {
                "system": {"loaded": True, "system": "boxmini", "loaded_at": 123.0},
                "executor": {
                    "is_executing": False,
                    "current_frame": 500,
                    "total_frames": 500,
                    "frames_executed": 500,
                    "progress": 100.0,
                    "stage_tracking_mode": "fixed_stage",
                },
                "plan": {
                    "available": True,
                    "frame_count": 755,
                    "planning_success": True,
                    "active_droplet_ids": [5, 6, 7, 9, 10],
                },
                "droplets": {
                    "total_droplets": 5,
                    "active_droplet_ids": [5, 6, 7, 9, 10],
                    "droplets": [
                        {
                            "id": 5,
                            "active": True,
                            "name": "DNA",
                            "description": "Template DNA in TE",
                            "parent": 2,
                            "parent_ids": [2],
                            "verified": True,
                            "current_position": [60, 60],
                            "shape_size": 4,
                        }
                    ],
                },
                "visualizers": {"streamer": {"available": True, "is_running": True, "source": "camera"}},
            },
            "state": {"value": {"temperature": {"target": 25.0, "current": 25.2}}},
            "scene": {"timeline_control": {"paused": False, "system_loaded": True}},
        }

        current = build_authoritative_current_state(
            events,
            live,
            objective="Finish the existing protocol without restarting it.",
            objective_source="active_goal",
        )
        encoded = json.dumps(current)
        essential = current["CURRENT_STATE_ESSENTIAL"]

        self.assertLess(len(encoded), 12_000)
        self.assertNotIn("x" * 1_000, encoded)
        self.assertEqual(essential["TIMELINE"]["EXECUTOR"]["value"]["current_frame"], 500)
        self.assertEqual(essential["TIMELINE"]["PLAN"]["value"]["total_frames"], 755)
        self.assertEqual(essential["TIMELINE"]["DROPLETS"]["value"]["active_droplet_ids"], [5, 6, 7, 9, 10])
        compact_droplet = essential["TIMELINE"]["DROPLETS"]["value"]["active_droplets"][0]
        self.assertEqual(compact_droplet["name"], "DNA")
        self.assertEqual(compact_droplet["parent_ids"], [2])
        self.assertNotIn("verified", compact_droplet)
        self.assertNotIn("description", compact_droplet)
        self.assertEqual(essential["HARDWARE"]["visualizers"]["value"]["streamer"]["source"], "camera")
        self.assertTrue(essential["lifecycle"]["do_not_repeat_initialization"])
        self.assertEqual(current["PENDING_OBJECTIVE"]["source"], "active_goal")
        self.assertEqual(current["PENDING_OBJECTIVE"]["status"], "active")

    def test_current_state_keeps_compact_active_droplet_inventory(self) -> None:
        events = []
        live = {
            "updated_at": "2026-09-15T10:00:00+00:00",
            "runtime": {
                "droplets": {
                    "total_droplets": 3,
                    "active_droplet_ids": [2, 3],
                    "droplets": [
                        {
                            "id": 1,
                            "active": False,
                            "name": "old",
                            "description": "Historical droplet.",
                        },
                        {
                            "id": 2,
                            "active": True,
                            "current_position": [10, 11],
                            "top_left_corner": [9, 10],
                            "target_position": [20, 21],
                            "shape": [[0, 0], [0, 1], [1, 0]],
                            "name": "DNA",
                            "description": "Template DNA in TE.",
                            "verified": True,
                            "parent_ids": [1],
                        },
                        {
                            "id": 3,
                            "active": True,
                            "current_position": [30, 31],
                            "shape": [[0, 0], [0, 1], [1, 0], [1, 1]],
                            "name": "Salt",
                            "description": "NaCl condition.",
                            "parent_ids": [],
                        },
                    ],
                }
            },
        }

        current = build_authoritative_current_state(events, live)
        droplets = current["CURRENT_STATE_ESSENTIAL"]["TIMELINE"]["DROPLETS"]["value"]

        self.assertEqual([item["id"] for item in droplets["active_droplets"]], [2, 3])
        self.assertEqual(droplets["active_droplets"][0]["name"], "DNA")
        self.assertNotIn("verified", droplets["active_droplets"][0])
        self.assertEqual(droplets["active_droplets"][0]["registered_position"], [9, 10])
        self.assertEqual(droplets["position_semantics"], "registered_plan_state_not_physical_observation")
        self.assertEqual(droplets["active_droplets"][0]["parent_ids"], [1])
        self.assertEqual(droplets["active_droplets"][0]["shape_dimensions"], [2, 2])
        self.assertEqual(droplets["active_droplets"][0]["shape_cell_count"], 3)
        self.assertEqual(droplets["active_droplets"][1]["shape_cell_count"], 4)
        self.assertNotIn("old", json.dumps(droplets))
        self.assertTrue(droplets["inventory_complete"])

    def test_active_droplet_inventory_reports_omitted_ids(self) -> None:
        from backend import context_builder

        value = {
            "active_droplet_ids": [1, 2],
            "droplets": [
                {"id": 1, "active": True, "description": "x" * 500},
                {"id": 2, "active": True, "description": "y" * 500},
            ],
        }
        with patch.object(context_builder, "MAX_ACTIVE_DROPLET_STATE_CHARS", 100):
            projected = project_current_state_section("droplets", value)

        self.assertFalse(projected["inventory_complete"])
        self.assertEqual(projected["inventory_omitted_ids"], [2])

    def test_completed_steps_are_bounded_chronological_and_evidence_backed(self) -> None:
        events = []
        for index in range(30):
            tool = "load_system" if index == 0 else ("runtime_status" if index == 1 else f"action_{index}")
            call_t = float(index * 3 + 1)
            events.extend(
                [
                    {
                        "type": "agent_thinking",
                        "t": call_t - 0.5,
                        "text": f"**Step {index}**\nPerform confirmed action {index}.",
                    },
                    {
                        "type": "mcp_tool_call",
                        "t": call_t,
                        "tool": tool,
                        "arguments": {"index": index, "system": "boxmini"} if index == 0 else {"index": index},
                    },
                    {
                        "type": "mcp_tool_result",
                        "t": call_t + 1,
                        "tool": tool,
                        "call_event_id": call_t,
                        "via": "agent",
                        "ok": index != 29,
                        "error": "failed" if index == 29 else None,
                        "result": {"ok": index != 29, "index": index},
                    },
                ]
            )

        current = build_authoritative_current_state(events)
        self.assertEqual(current["COMPLETED_STEPS"]["count"], 24)
        self.assertEqual(current["COMPLETED_STEPS"]["last"]["tool"], "action_28")

    def test_completed_steps_do_not_copy_large_machine_snapshots_or_reasoning(self) -> None:
        events = [{"type": "agent_thinking", "text": "Old reasoning " * 10_000}]
        for index in range(30):
            events.append({"type": "mcp_tool_result", "tool": "plan_move", "ok": True,
                           "via": "agent", "t": float(index + 1),
                           "arguments": {"targets": [[i, i] for i in range(500)]},
                           "result": {"ok": True, "executor": {"is_executing": False,
                               "last_frame": {"large_data": list(range(5_000))}},
                               "plan": {"planning_success": True, "frame_count": 20_000,
                                        "trajectories": {str(i): {"length": 100} for i in range(100)}}}})
        current = build_authoritative_current_state(events)
        ledger = current["COMPLETED_STEPS"]
        self.assertEqual(ledger["count"], 24)
        self.assertNotIn("Old reasoning", json.dumps(ledger))
        self.assertLess(len(json.dumps(ledger)), 15_000)
        self.assertLess(len(json.dumps(ledger["last"])), 650)
        self.assertEqual(current["CURRENT_STATE_ESSENTIAL"]["TIMELINE"]["PLAN"]["value"]["total_frames"], 20_000)

    def test_latest_tool_error_keeps_retry_instructions_without_duplicate_envelope(self) -> None:
        events = [
            {
                "type": "mcp_tool_result",
                "t": 1.0,
                "tool": "plan_mix",
                "ok": False,
                "error": "footprint collision with droplet 3",
                "arguments": {"droplet_id": 7, "method": "2d"},
                "result": {
                    "content": [{"type": "text", "text": "duplicated" * 2_000}],
                    "structuredContent": {
                        "result": {
                            "ok": False,
                            "reason": "footprint_collision",
                            "error": "footprint collision with droplet 3",
                            "required_next_tool": {"tool": "update_droplet_target", "arguments": {"droplet_id": 3}},
                            "recommended_status_call": {"tool": "droplets_summary", "arguments": {}},
                        }
                    },
                },
            }
        ]

        current = build_authoritative_current_state(events)
        latest = current["LATEST_TOOL_RESULT"]
        encoded = json.dumps(latest)

        self.assertFalse(latest["ok"])
        self.assertEqual(latest["result"]["reason"], "footprint_collision")
        self.assertEqual(latest["result"]["required_next_tool"]["tool"], "update_droplet_target")
        self.assertEqual(latest["result"]["recommended_status_call"]["tool"], "droplets_summary")
        self.assertNotIn("duplicatedduplicated", encoded)

    def test_execute_segment_latest_result_keeps_wait_contract_without_snapshots(self) -> None:
        result = project_tool_result(
            "execute_segment_to_breakpoint",
            {
                "ok": True,
                "action": "start_plan",
                "background_wait_started": True,
                "breakpoint_frame": 12,
                "recommended_status_call": {
                    "tool": "execution_wait_status",
                    "arguments": {"wait_seconds": 30},
                },
                "initial_executor_status": {"current_frame": 0, "position": [1, 2]},
                "execution_status": {"execution_id": "e1", "current_frame": 3, "total_frames": 12},
                "wait_status": {
                    "wait_id": "w1", "running": True,
                    "executor_status": {"current_frame": 3, "position": [2, 3]},
                },
                "plan": {
                    "plan_id": "p1", "frame_count": 12, "planning_success": True,
                    "trajectories": {"1": {"path": [[i, i] for i in range(2000)]}},
                },
                "execution_view": {"stage": {"x": 1}},
                "droplets": {"droplets": [{"id": 1, "current_position": [2, 3]}]},
            },
            max_chars=900,
        )
        encoded = json.dumps(result)
        self.assertEqual(result["breakpoint_frame"], 12)
        self.assertEqual(result["recommended_status_call"]["tool"], "execution_wait_status")
        self.assertEqual(result["execution_status"]["current_frame"], 3)
        self.assertEqual(result["wait_status"], {"wait_id": "w1", "running": True})
        self.assertNotIn("initial_executor_status", result)
        self.assertNotIn("execution_view", result)
        self.assertNotIn("droplets", result)
        self.assertNotIn("trajectories", encoded)

    def test_current_state_lists_all_active_event_waits_and_removes_terminal_ones(self) -> None:
        events = [
            {
                "type": "dashboard_event_wakeup_armed",
                "t": 10.0,
                "subscription_id": "wake_capture",
                "event_types": ["melting_curve_capture_finished"],
                "filter": {"routine_id": "r-1"},
                "instruction": "Verify capture and finish the goal.",
                "once": True,
                "max_triggers": 1,
                "created_at": "2026-09-16T15:00:00+00:00",
                "listen_since_t": 5.0,
                "expires_at": 9999999999,
            },
            {
                "type": "dashboard_event_wakeup_armed",
                "t": 11.0,
                "subscription_id": "wake_monitor",
                "event_types": ["melting_curve_capture_monitor_error"],
                "filter": {"routine_id": "r-2"},
                "instruction": "Report the monitor error.",
                "once": True,
                "max_triggers": 1,
                "created_at": "2026-09-16T15:00:01+00:00",
                "expires_at": 9999999999,
            },
            {
                "type": "dashboard_event_wakeup_triggered",
                "t": 12.0,
                "subscription_id": "wake_capture",
                "trigger_count": 1,
            },
        ]

        waits = build_authoritative_current_state(events)["ACTIVE_EVENT_WAITS"]

        self.assertEqual(waits["count"], 1)
        self.assertEqual(waits["waits"][0]["subscription_id"], "wake_monitor")
        self.assertEqual(waits["waits"][0]["filter"], {"routine_id": "r-2"})
        self.assertIn("Pending event-driven continuations", waits["semantics"])

    def test_old_tool_events_keep_only_latest_result_per_tool(self) -> None:
        events = []
        for index in range(10):
            for tool in ("runtime_status", "plan_summary"):
                call_t = float(len(events) + 1)
                events.append({"type": "mcp_tool_call", "t": call_t, "tool": tool, "arguments": {"i": index}})
                events.append(
                    {
                        "type": "mcp_tool_result",
                        "t": float(len(events) + 1),
                        "tool": tool,
                        "ok": True,
                        "call_event_id": call_t,
                        "result": {"i": index},
                    }
                )

        compact_indices = old_tool_event_indices(events)
        raw_results = [
            event
            for index, event in enumerate(events)
            if event.get("type") == "mcp_tool_result" and index not in compact_indices
        ]

        self.assertEqual([event["tool"] for event in raw_results], ["runtime_status", "plan_summary"])
        self.assertEqual([event["result"]["i"] for event in raw_results], [9, 9])

    def test_old_failed_tool_results_are_compacted_by_tool(self) -> None:
        events = []
        for index in range(6):
            call_t = float(len(events) + 1)
            events.append({"type": "mcp_tool_call", "t": call_t, "tool": "executor_status", "arguments": {"i": index}})
            events.append(
                {
                    "type": "mcp_tool_result",
                    "t": float(len(events) + 1),
                    "tool": "executor_status",
                    "ok": False,
                    "call_event_id": call_t,
                    "error": f"executor failed {index}",
                    "result": {"details": "x" * 200},
                }
            )

        compact_indices = old_tool_event_indices(events)
        raw_results = [
            event
            for index, event in enumerate(events)
            if event.get("type") == "mcp_tool_result" and index not in compact_indices
        ]

        self.assertEqual(len(raw_results), 1)
        self.assertEqual(raw_results[0]["tool"], "executor_status")
        self.assertEqual(raw_results[0]["error"], "executor failed 5")

    def test_compacted_old_failed_tool_result_preserves_failure_metadata(self) -> None:
        event = {
            "type": "mcp_tool_result",
            "t": 2.0,
            "tool": "executor_status",
            "ok": False,
            "level": "error",
            "error": "executor crashed before reporting status",
            "result": {"details": "x" * 200},
        }

        compacted = compact_old_tool_event(event)

        self.assertEqual(compacted["type"], "old_mcp_tool_result_omitted")
        self.assertEqual(compacted["ok"], False)
        self.assertEqual(compacted["level"], "error")
        self.assertEqual(compacted["error"], "executor crashed before reporting status")
        self.assertIn("result_summary", compacted)

    def test_latest_tool_results_are_ordered_by_latest_event_index(self) -> None:
        events = [
            {
                "type": "mcp_tool_result",
                "tool": "core_status",
                "ok": True,
                "result": {"generation": 0},
            }
        ]
        for index in range(31):
            events.append(
                {
                    "type": "mcp_tool_result",
                    "tool": f"tool_{index}",
                    "ok": True,
                    "result": {"generation": index},
                }
            )
        events.append(
            {
                "type": "mcp_tool_result",
                "tool": "core_status",
                "ok": True,
                "result": {"generation": 1},
            }
        )

        retained_tools = [item["tool"] for item in latest_tool_results_by_tool(events)[-30:]]

        self.assertIn("core_status", retained_tools)
        self.assertNotIn("tool_0", retained_tools)

    def test_latest_tool_result_is_protected_after_many_non_tool_events(self) -> None:
        events = []
        for index in range(5):
            call_t = float(len(events) + 1)
            events.append({"type": "mcp_tool_call", "t": call_t, "tool": "runtime_status", "arguments": {"i": index}})
            events.append(
                {
                    "type": "mcp_tool_result",
                    "t": float(len(events) + 1),
                    "tool": "runtime_status",
                    "ok": True,
                    "call_event_id": call_t,
                    "result": {"i": index},
                }
            )
        for index in range(100):
            events.append({"type": "agent_note", "message": f"temperature sample {index}"})

        compact_indices = old_tool_event_indices(events)
        latest_result_index = 9

        self.assertNotIn(latest_result_index, compact_indices)

        model_context = build_model_context(events, large_event_chars=1_000)
        latest_result = model_context.events[latest_result_index]

        self.assertEqual(latest_result["type"], "mcp_tool_result")
        self.assertEqual(latest_result["result"], {"i": 4})
        self.assertTrue(latest_result["_protected_latest_tool_output"])

    def test_latest_tool_result_survives_final_history_summary(self) -> None:
        events = []
        for index in range(5):
            call_t = float(len(events) + 1)
            events.append({"type": "mcp_tool_call", "t": call_t, "tool": "runtime_status", "arguments": {"i": index}})
            events.append(
                {
                    "type": "mcp_tool_result",
                    "t": float(len(events) + 1),
                    "tool": "runtime_status",
                    "ok": True,
                    "call_event_id": call_t,
                    "result": {"i": index},
                }
            )
        for index in range(170):
            events.append({"type": "agent_note", "message": f"temperature sample {index}"})

        model_context = build_model_context(events, recent_event_target=80, large_event_chars=1_000)
        retained_events = model_context.events[1:]
        latest_result = next(event for event in retained_events if event.get("type") == "mcp_tool_result")

        self.assertEqual(model_context.events[0]["type"], "run_memory")
        self.assertEqual(model_context.events[0]["retained_recent_event_count"], 80)
        self.assertEqual(len(retained_events), 80)
        self.assertEqual(latest_result["result"], {"i": 4})
        self.assertTrue(latest_result["_protected_latest_tool_output"])

    def test_large_agent_guide_uses_generic_heading_index(self) -> None:
        large_guide = "# BoxMini Agent Guide\n\n" + "\n".join(
            f"## Section {index}\nImportant detail {index}."
            for index in range(500)
        )

        compacted, metadata = compact_pinned_context_file("agent-guide.md", large_guide)

        self.assertTrue(metadata["compacted"])
        self.assertLess(metadata["sent_chars"], metadata["original_chars"])
        self.assertIn("Compacted Pinned Context", compacted)
        self.assertIn("read_context_file", compacted)
        self.assertIn("-   Section 0", compacted)

    def test_large_agent_guide_preserves_explicit_always_pinned_summary(self) -> None:
        safety_rule = (
            "Move liquid-bearing blockers to a parking position; do not delete "
            "droplets merely to create routing space."
        )
        large_guide = "\n".join(
            [
                "# BoxMini Agent Guide",
                "",
                "## Always-Pinned Summary",
                f"- {safety_rule}",
                "",
                "## Detailed Rules",
                "x" * 20_000,
            ]
        )

        compacted, metadata = compact_pinned_context_file("agent-guide.md", large_guide)

        self.assertTrue(metadata["compacted"])
        self.assertIn("## Always-Pinned Summary", compacted)
        self.assertIn(safety_rule, compacted)
        self.assertNotIn("x" * 500, compacted)

    def test_oversized_pinned_summary_never_cuts_a_rule_mid_sentence(self) -> None:
        rule = "- Complete a goal only after current execution proves the requested outcome."
        large_guide = "\n".join([
            "# BoxMini Agent Guide", "", "## Always-Pinned Summary",
            *(["- Keep verified physical state authoritative."] * 110),
            rule, "", "## Details", "x" * 20_000,
        ])

        compacted, metadata = compact_pinned_context_file("agent-guide.md", large_guide)

        self.assertTrue(metadata["compacted"])
        self.assertLessEqual(len(compacted.split("## Always-Pinned Summary\n", 1)[1]), 4_000)
        self.assertIn("[Additional pinned summary rules omitted; read agent-guide.md", compacted)
        self.assertNotIn("- Complete a goal only after current execution proves", compacted)

    def test_agent_guide_entrypoint_is_sent_inline_when_under_limit(self) -> None:
        guide = "\n".join(
            [
                "# BoxMini Agent Guide",
                "This is the pinned entrypoint.",
                "## Guide Expansion Protocol",
                "- Detailed rules live in `agent-guide/*.md`.",
                "## Detailed Guide Files",
                "- `agent-guide/06-planning-execution-rhythm.md`: planning details.",
            ]
        )

        compacted, metadata = compact_pinned_context_file("agent-guide.md", guide)

        self.assertFalse(metadata["compacted"])
        self.assertEqual(compacted, guide)
        self.assertIn("# BoxMini Agent Guide", compacted)
        self.assertIn("agent-guide/06-planning-execution-rhythm.md", compacted)
        self.assertNotIn("Relevant Full Guide Sections", compacted)

    def test_real_agent_guide_shards_catalog_and_expand_routing_docs(self) -> None:
        guide_root = DROPLOGIC_ROOT / "droplogic" / "mcp" / "context" / "boxmini"
        if not Path(guide_root / "agent-guide").exists():
            self.skipTest(f"BoxMini guide shards not found at {guide_root / 'agent-guide'}")

        catalog = guide_shard_catalog(guide_root)
        paths = {item["path"] for item in catalog}

        self.assertIn("agent-guide/05-visualizers-cockpit-stage.md", paths)
        self.assertIn("agent-guide/06-planning-execution-rhythm.md", paths)
        self.assertIn("agent-guide/07-droplets-reservoirs-injection.md", paths)
        self.assertIn("agent-guide/08-reservoir-extraction.md", paths)
        self.assertIn("agent-guide/09-execution-view-modes-diagnostics.md", paths)
        self.assertIn("agent-guide/13-split-mix-merge-geometry.md", paths)
        self.assertIn("agent-guide/14-routing-collisions-recovery.md", paths)

        expanded, metadata = build_guide_expansion_context(
            guide_root,
            [
                "agent-guide/06-planning-execution-rhythm.md",
                "agent-guide/07-droplets-reservoirs-injection.md",
                "agent-guide/13-split-mix-merge-geometry.md",
                "agent-guide/14-routing-collisions-recovery.md",
            ],
            max_chars=40_000,
        )

        self.assertGreater(len(metadata), 0)
        self.assertIn("## Planning And Execution Rhythm", expanded)
        self.assertIn("## Droplets, Reservoirs, And Injection", expanded)
        self.assertIn("intermediate parking position", expanded)
        self.assertIn("## Split, Mix, And Merge Geometry", expanded)
        self.assertIn("force_isometric_shape=true", expanded)
        self.assertIn("## Routing, Collisions, And Recovery", expanded)
        self.assertIn("target_validation.ok=false", expanded)
        self.assertIn("targets_reached", expanded)

    def test_guide_shard_selection_parser_filters_unknown_paths(self) -> None:
        selection = parse_guide_shard_selection(
            '{"paths":["agent-guide/06-planning-execution-rhythm.md","agent-guide/missing.md",'
            '"agent-guide/07-droplets-reservoirs-injection.md"],"reason":"routing"}',
            allowed_paths=[
                "agent-guide/06-planning-execution-rhythm.md",
                "agent-guide/07-droplets-reservoirs-injection.md",
            ],
            max_files=1,
        )

        self.assertEqual(selection["paths"], ["agent-guide/06-planning-execution-rhythm.md"])

    def test_agent_guide_does_not_inject_keyword_selected_sections(self) -> None:
        guide = "\n".join(
            [
                "# BoxMini Agent Guide",
                "## Planning And Execution Rhythm",
                "Use target_validation.suggested_targets and split batches.",
                "## Droplets, Reservoirs, And Injection",
                "Move blockers to intermediate parking positions.",
            ]
        )

        compacted, _metadata = compact_pinned_context_file("agent-guide.md", guide)

        self.assertNotIn("Relevant Full Guide Sections", compacted)
        self.assertIn("Use target_validation.suggested_targets and split batches.", compacted)

    def test_large_json_context_keeps_structured_cartridge_fields(self) -> None:
        cartridge = {
            "cartridge": {
                "name": "boxmini",
                "geometry": {
                    "matrix": {"rows": 32, "columns": 48},
                    "electrode_pitch_um": 550,
                    "injection_holes": [
                        {"id": "left", "row": 4, "column": 2},
                        {"id": "right", "row": 27, "column": 45},
                    ],
                },
                "stage_presets": {
                    "manual_injection": {"row": 4, "column": 2},
                    "whole_chip_camera": {"row": 16, "column": 24},
                },
            },
            "padding": "x" * 13_000,
        }

        compacted, metadata = compact_pinned_context_file("cartridge.default.json", json.dumps(cartridge))

        self.assertTrue(metadata["compacted"])
        self.assertLess(metadata["sent_chars"], metadata["original_chars"])
        self.assertIn("Compacted JSON Pinned Context", compacted)
        self.assertIn("read_context_file", compacted)
        self.assertIn("Top-level keys (2): cartridge, padding", compacted)
        self.assertIn("$.cartridge.geometry.matrix: object with 2 keys (rows, columns)", compacted)
        self.assertIn("$.cartridge.geometry.matrix.rows: 32", compacted)
        self.assertIn("$.cartridge.geometry.matrix.columns: 48", compacted)
        self.assertIn("$.cartridge.geometry.injection_holes: array[2]", compacted)
        self.assertIn("$.cartridge.stage_presets.manual_injection", compacted)
        self.assertNotIn("No markdown headings found", compacted)

    def test_large_markdown_context_still_uses_heading_index(self) -> None:
        large_markdown = "# Root\n\n" + "\n".join(f"## Section {index}\nBody." for index in range(700))

        compacted, metadata = compact_pinned_context_file("operator-notes.md", large_markdown)

        self.assertTrue(metadata["compacted"])
        self.assertIn("## Headings", compacted)
        self.assertIn("- Root", compacted)
        self.assertIn("-   Section 0", compacted)


if __name__ == "__main__":
    unittest.main()
